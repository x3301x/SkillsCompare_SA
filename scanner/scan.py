"""SkillsCompare SA provider scanner.

Reads a list of provider course pages, records only what each page states, and writes a JSON file in the
format the admin review queue imports (see ../sample_data/providers_scan.json). Nothing it produces is public
until an administrator approves it.

    python scanner/scan.py scanner/sources.example.json --out scan.json
    python import_providers.py scan.json

Rules built into the scanner
  * It fetches only the URLs you list. It does not crawl.
  * It obeys robots.txt, waits between requests to the same site, and identifies itself.
  * A source is skipped unless it carries "terms_reviewed" (who read that site's terms, and when).
  * A value is recorded only if the page says it. Anything unclear is left blank and explained in "notes",
    with the page text the value came from, so a reviewer can check it quickly.
  * Optional --llm mode asks a model to fill gaps. Every model answer is checked against the page text and
    dropped if the page does not support it.

Standard library only.
"""
import argparse, datetime as dt, html, ipaddress, json, os, re, socket, sys, time, urllib.error, urllib.parse, urllib.request, urllib.robotparser
from html.parser import HTMLParser

UA = 'SkillsCompareSA-Scanner/1.0 (+mailto:{contact})'
MAX_BYTES = 2_000_000
MONTHS = {m: i for i, m in enumerate(['jan', 'feb', 'mar', 'apr', 'may', 'jun', 'jul', 'aug', 'sep', 'oct', 'nov', 'dec'], 1)}
WORDNUM = {'one': 1, 'two': 2, 'three': 3, 'four': 4, 'five': 5, 'six': 6, 'seven': 7, 'eight': 8, 'nine': 9, 'ten': 10}
CATEGORIES = ('Project management', 'Occupational health & safety', 'IT, AI & digital skills')   # hint only; the admin chooses


# ------------------------------------------------------------------ page parsing
class Page(HTMLParser):
    """Collects visible text (skipping navigation, footers and scripts), the title, h1 and JSON-LD blocks."""
    SKIP = {'script', 'style', 'noscript', 'svg', 'nav', 'footer', 'header', 'form', 'template'}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.depth, self.skip_stack, self.text, self.ld, self.h1, self.title, self.meta = 0, [], [], [], [], '', ''
        self._in, self._buf = None, []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == 'script' and a.get('type', '').lower() == 'application/ld+json': self._in = 'ld'; self._buf = []; return
        if tag in self.SKIP: self.skip_stack.append(tag)
        if tag == 'title': self._in = 'title'; self._buf = []
        if tag == 'h1' and not self.skip_stack: self._in = 'h1'; self._buf = []
        if tag == 'meta' and (a.get('name') or '').lower() == 'description': self.meta = a.get('content') or ''
        if tag in ('p', 'br', 'li', 'div', 'tr', 'h1', 'h2', 'h3', 'h4'): self.text.append('\n')

    def handle_endtag(self, tag):
        if self._in == 'ld' and tag == 'script': self.ld.append(''.join(self._buf)); self._in = None; return
        if self._in == 'title' and tag == 'title': self.title = ' '.join(''.join(self._buf).split()); self._in = None
        if self._in == 'h1' and tag == 'h1': self.h1.append(' '.join(''.join(self._buf).split())); self._in = None
        if self.skip_stack and self.skip_stack[-1] == tag: self.skip_stack.pop()

    def handle_data(self, d):
        if self._in in ('ld', 'title', 'h1'): self._buf.append(d)
        if self._in == 'ld' or self.skip_stack: return
        self.text.append(d)

    def visible(self):
        t = html.unescape(''.join(self.text)).replace(' ', ' ')
        return re.sub(r'[ \t]+', ' ', re.sub(r'\n\s*\n+', '\n', t)).strip()


def json_ld(blocks):
    """Flatten JSON-LD into a list of dicts (handles @graph and lists)."""
    out = []
    def walk(o):
        if isinstance(o, list): [walk(i) for i in o]
        elif isinstance(o, dict):
            out.append(o); walk(o.get('@graph', [])); [walk(v) for k, v in o.items() if k in ('hasCourseInstance', 'offers', 'provider')]
    for b in blocks:
        try: walk(json.loads(b))
        except ValueError: pass
    return out


# ------------------------------------------------------------------ extraction (heuristics)
AMOUNT = re.compile(r'(?<![\w.])(?:R|ZAR)\s?(\d{1,3}(?:[ ,]\d{3})+|\d{2,6})(?:[.,]\d{2})?(?!\d)')
def snippet(text, start, end, pad=60):
    return '“…' + ' '.join(text[max(0, start - pad):end + pad].split()) + '…”'


def find_amounts(text):
    seen = {}
    for m in AMOUNT.finditer(text):
        v = int(re.sub(r'[ ,]', '', m.group(1)))
        if v >= 50: seen.setdefault(v, m)
    return seen


def find_days(text):
    seen = {}
    for m in re.finditer(r'\b(\d{1,2}|' + '|'.join(WORDNUM) + r')[\s-]*day(?:s)?\b', text, re.I):
        w = m.group(1).lower(); n = WORDNUM.get(w) or int(w)
        if 1 <= n <= 30: seen.setdefault(n, m)
    return seen


def find_dates(text, today):
    found = {}
    pat = r'(\d{1,2})(?:\s*(?:-|–|to|and)\s*\d{1,2})?\s+(' + '|'.join(MONTHS) + r')[a-z]*\.?,?\s+(20\d\d)'
    for m in re.finditer(pat, text, re.I):
        try: d = dt.date(int(m.group(3)), MONTHS[m.group(2)[:3].lower()], int(m.group(1)))
        except ValueError: continue
        found.setdefault(d, m)
    for m in re.finditer(r'\b(20\d\d)-(\d\d)-(\d\d)\b', text):
        try: found.setdefault(dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3))), m)
        except ValueError: pass
    return found


MODE_WORDS = {'online': r'\b(?:online|virtual|e-?learning|remote)\b', 'onsite': r'\b(?:in[- ]person|on-?site|face[- ]to[- ]face|classroom|on campus)\b', 'blended': r'\b(?:blended|hybrid)\b'}


def extract(page, text, today):
    """Return (course dict, notes list). Only stated facts; each is accompanied by the page text it came from."""
    notes, c = [], {}
    ld = [d for d in json_ld(page.ld) if str(d.get('@type', '')).lower() in ('course', 'courseinstance', 'offer', 'product', 'event')]
    title = next((d['name'] for d in ld if isinstance(d.get('name'), str)), None) or (page.h1[0] if page.h1 else None) or (page.title.split('|')[0].split(' - ')[0].strip() if page.title else None)
    if title: c['title'] = title[:120]
    else: notes.append('No course title found on the page.')

    # price: JSON-LD offer first, otherwise the page text. Several different amounts = no price recorded.
    price, why = None, ''
    for d in ld:
        off = d.get('offers') if isinstance(d.get('offers'), dict) else d
        if str(off.get('priceCurrency', '')).upper() == 'ZAR' and off.get('price') not in (None, ''):
            try: price = int(float(str(off['price']).replace(',', ''))); why = 'price in the page’s structured data (ZAR ' + str(off['price']) + ')'
            except ValueError: pass
    if price is None:
        amts = find_amounts(text)
        if len(amts) == 1:
            v, m = next(iter(amts.items())); price, why = v, f'page text {snippet(text, m.start(), m.end())}'
        elif len(amts) > 1: notes.append('No price recorded: several different amounts appear (' + ', '.join(f'R{v:,}' for v in sorted(amts)) + '). Pick the right one from the source page.')
        else: notes.append('No price stated on the page, so the listing will show Request Quote.')
    if price:
        c['price'] = price; c['price_updated'] = today.isoformat()
        notes.append(f'Price R{price:,} from {why}. The price date is the date this page was read. VAT status and whether it is per person are not assumed.')
        m = re.search(r'per\s+(?:person|delegate|learner|participant|student)', text, re.I)
        g = re.search(r'per\s+(?:group|cohort)|in-?house', text, re.I)
        if m and not g: c['price_unit'] = 'learner'; notes.append(f'Price basis per person: {snippet(text, m.start(), m.end(), 40)}')
        elif g and not m: c['price_unit'] = 'cohort'; notes.append(f'Price basis per group: {snippet(text, g.start(), g.end(), 40)}')
        else: notes.append('Price basis (per person or per group) is not stated; confirm before publishing.')

    days = find_days(text)
    if len(days) == 1: n, m = next(iter(days.items())); c['days'] = n; notes.append(f'Duration {n} day(s) from {snippet(text, m.start(), m.end(), 40)}')
    elif days: notes.append('No duration recorded: the page mentions ' + ', '.join(f'{n} days' for n in sorted(days)) + '.')
    else: notes.append('Duration not stated on the page.')

    hits = {k: re.findall(p, text, re.I) for k, p in MODE_WORDS.items()}; hits = {k: v for k, v in hits.items() if v}
    cm = next((str(d.get('courseMode', '')).lower() for d in ld if d.get('courseMode')), '')
    if cm in ('online', 'onsite', 'blended'): c['mode'] = cm
    elif len(hits) == 1: k = next(iter(hits)); c['mode'] = k; notes.append(f'Delivery mode “{k}” inferred from the words {sorted({h.lower() for h in hits[k]})} on the page.')
    elif hits: notes.append('Delivery mode not recorded: the page mentions ' + ', '.join(sorted(hits)) + '. Choose one.')
    else: notes.append('Delivery mode not stated.')

    dates = find_dates(text, today); future = sorted(d for d in dates if d >= today)
    if future:
        c['starts'] = future[0].isoformat(); m = dates[future[0]]; notes.append(f'Next intake {future[0].isoformat()} from {snippet(text, m.start(), m.end(), 40)}')
    if dates and (len(dates) > 1 or not future):
        notes.append('Dates found on the page: ' + ', '.join(d.isoformat() for d in sorted(dates)) + (' (all in the past, so no intake recorded)' if not future else ' (past dates ignored; confirm the intake)') + '.')
    elif not dates: notes.append('No intake dates stated.')

    if page.meta.strip(): c['summary'] = ' '.join(page.meta.split())[:400]
    claims = [snippet(text, m.start(), m.end(), 50) for m in re.finditer(r'accredit\w*|\bSAQA\b|\bQCTO\b|\bSETA\b|unit standard\s*\d*|\bregistered with\b', text, re.I)][:3]
    if claims: notes.append('The page mentions accreditation: ' + ' '.join(claims) + '. Nothing is recorded as accreditation. Check it against the register.')
    notes.append('Maximum group size is not extracted; enter it when reviewing.')
    return c, notes


# ------------------------------------------------------------------ optional model step, with verification
LLM_PROMPT = ('You extract facts from a South African training course web page. Return ONLY a JSON object with keys: '
              'title, days (integer), mode (online|onsite|blended), price_zar (integer), price_unit (learner|cohort), starts (YYYY-MM-DD), '
              'outcomes (one sentence copied word for word from the page). Use null for anything the page does not state. Never guess or calculate.')


def llm_extract(text, url, call=None):
    """Ask a model for the fields. `call` is injectable for tests. Returns a dict or {} on any failure."""
    key = os.environ.get('ANTHROPIC_API_KEY')
    if call is None:
        if not key: return {}
        def call(payload):
            req = urllib.request.Request('https://api.anthropic.com/v1/messages', data=json.dumps(payload).encode(), method='POST',
                                         headers={'x-api-key': key, 'anthropic-version': '2023-06-01', 'content-type': 'application/json'})
            with urllib.request.urlopen(req, timeout=60) as r: return json.load(r)
    payload = {'model': os.environ.get('SCANNER_MODEL', 'claude-sonnet-5-5'), 'max_tokens': 600, 'system': LLM_PROMPT,
               'messages': [{'role': 'user', 'content': f'Page URL: {url}\n\nPage text:\n{text[:12000]}'}]}
    try:
        out = call(payload)['content'][0]['text']
        return json.loads(out[out.index('{'):out.rindex('}') + 1])
    except Exception:
        return {}


def verify_llm(ans, text, today, course, notes):
    """Keep a model value only if the page text supports it, and only to fill a gap the heuristics left."""
    flat = ' '.join(text.split()); amounts = find_amounts(text); days = find_days(text); dates = find_dates(text, today)
    def drop(k, why): notes.append(f'Model suggestion for {k} dropped: {why}.')
    if 'price' not in course and ans.get('price_zar') is not None:
        if ans['price_zar'] in amounts: course['price'] = ans['price_zar']; course['price_updated'] = today.isoformat(); notes.append(f'Price R{ans["price_zar"]:,} suggested by the model and found on the page.')
        else: drop('price', 'that amount is not on the page')
    if 'days' not in course and ans.get('days') is not None:
        if ans['days'] in days: course['days'] = ans['days']; notes.append(f'Duration {ans["days"]} day(s) suggested by the model and found on the page.')
        else: drop('duration', 'not found on the page')
    if 'mode' not in course and ans.get('mode') in MODE_WORDS:
        if re.search(MODE_WORDS[ans['mode']], text, re.I): course['mode'] = ans['mode']; notes.append(f'Delivery mode “{ans["mode"]}” suggested by the model; the page uses matching words.')
        else: drop('delivery mode', 'no matching words on the page')
    if 'starts' not in course and ans.get('starts'):
        try: d = dt.date.fromisoformat(ans['starts'])
        except ValueError: d = None
        if d and d >= today and d in dates: course['starts'] = d.isoformat(); notes.append(f'Intake {d.isoformat()} suggested by the model and found on the page.')
        else: drop('intake date', 'not a future date found on the page')
    q = ' '.join(str(ans.get('outcomes') or '').split())
    if q:
        if q in flat: course['outcomes'] = q[:400]
        else: drop('outcomes', 'the quote is not word for word on the page')


# ------------------------------------------------------------------ fetching
class Fetcher:
    def __init__(self, contact, delay, allow_local):
        self.ua, self.delay, self.allow_local, self.robots, self.last = UA.format(contact=contact), delay, allow_local, {}, {}

    def _check_host(self, host):
        if self.allow_local: return
        for info in socket.getaddrinfo(host, None):
            ip = ipaddress.ip_address(info[4][0])
            if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved: raise ValueError(f'{host} resolves to a private address; refusing')

    def allowed(self, url):
        p = urllib.parse.urlsplit(url); base = f'{p.scheme}://{p.netloc}'
        if base not in self.robots:
            rp = urllib.robotparser.RobotFileParser(); rp.set_url(base + '/robots.txt')
            try:
                req = urllib.request.Request(base + '/robots.txt', headers={'User-Agent': self.ua})
                with urllib.request.urlopen(req, timeout=15) as r: rp.parse(r.read(300000).decode('utf-8', 'replace').splitlines())
            except urllib.error.HTTPError as e:
                rp.parse([] if e.code in (404, 410) else ['User-agent: *', 'Disallow: /'])   # unreadable robots.txt (not "missing") = stay away
            except Exception:
                rp.parse(['User-agent: *', 'Disallow: /'])
            self.robots[base] = rp
        return self.robots[base].can_fetch(self.ua, url), self.robots[base].crawl_delay(self.ua)

    def get(self, url):
        p = urllib.parse.urlsplit(url)
        if p.scheme not in ('http', 'https') or not p.hostname: raise ValueError('only http(s) URLs are fetched')
        self._check_host(p.hostname)
        ok, cd = self.allowed(url)
        if not ok: raise PermissionError('robots.txt does not allow this page')
        wait = max(self.delay, cd or 0) - (time.time() - self.last.get(p.netloc, 0))
        if wait > 0: time.sleep(wait)
        self.last[p.netloc] = time.time()
        req = urllib.request.Request(url, headers={'User-Agent': self.ua, 'Accept': 'text/html'})
        with urllib.request.urlopen(req, timeout=25) as r:
            if 'html' not in r.headers.get('Content-Type', ''): raise ValueError('not an HTML page')
            raw = r.read(MAX_BYTES + 1)
            if len(raw) > MAX_BYTES: raise ValueError('page is larger than 2 MB')
            cs = r.headers.get_content_charset() or 'utf-8'
        return raw.decode(cs, 'replace')


# ------------------------------------------------------------------ run
def scan(sources, fetcher, today, use_llm=False, allow_unreviewed=False, llm_call=None, log=print):
    records, report = {}, []
    for s in sources:
        url = s.get('url', ''); prov = s.get('provider') or {}; name = (prov.get('name') or '').strip()
        def skip(why): report.append((url, 'skipped', why)); log(f'  skipped  {url}: {why}')
        if not name or not url: skip('needs a provider name and a url'); continue
        if not (s.get('terms_reviewed') or '').strip() and not allow_unreviewed: skip('no "terms_reviewed" entry: someone must read this site’s terms first'); continue
        try: raw = fetcher.get(url)
        except PermissionError as e: skip(str(e)); continue
        except (urllib.error.URLError, ValueError, OSError) as e: skip(f'could not fetch ({getattr(e, "reason", e)})'); continue
        pg = Page(); pg.feed(raw); text = pg.visible()
        course, notes = extract(pg, text, today)
        if use_llm:
            ans = llm_extract(text, url, llm_call)
            if ans: verify_llm(ans, text, today, course, notes)
            else: notes.append('Model step returned nothing (no API key or an error); heuristics only.')
        if s.get('category'): course['category'] = s['category']
        course['source_url'] = url; course['notes'] = ' '.join(notes)
        rec = records.setdefault(name, {'source_url': url, 'collected_on': today.isoformat(), 'provider': {k: v for k, v in prov.items() if k in ('name', 'type', 'city', 'province')}, 'courses': []})
        rec['courses'].append(course)
        got = [k for k in ('title', 'price', 'days', 'mode', 'starts') if k in course]
        report.append((url, 'read', 'found: ' + ', '.join(got))); log(f'  read     {url}: found {", ".join(got) or "nothing usable"}')
    return {'about': f'Scanner output, {today.isoformat()}. Values are as stated on each source page; see each programme’s notes.', 'providers': list(records.values())}, report


def main(argv=None):
    ap = argparse.ArgumentParser(description='Scan listed provider pages into a review-queue import file.')
    ap.add_argument('sources', help='JSON file listing the pages to read (see sources.example.json)')
    ap.add_argument('--out', default='scan.json'); ap.add_argument('--contact', default=os.environ.get('SCANNER_CONTACT', 'set-a-contact-email'), help='contact email shown in the User-Agent')
    ap.add_argument('--delay', type=float, default=3.0, help='seconds between requests to the same site'); ap.add_argument('--llm', action='store_true', help='ask a model to fill gaps (needs ANTHROPIC_API_KEY); answers are verified against the page')
    ap.add_argument('--allow-unreviewed', action='store_true', help='fetch sources with no terms_reviewed entry (testing only)'); ap.add_argument('--allow-local', action='store_true', help='allow private/localhost addresses (testing only)')
    a = ap.parse_args(argv)
    if a.contact == 'set-a-contact-email': print('Tip: pass --contact you@example.co.za so site owners can reach you.')
    srcs = json.load(open(a.sources, encoding='utf-8')); srcs = srcs.get('sources', []) if isinstance(srcs, dict) else srcs
    print(f'Scanning {len(srcs)} page(s)')
    out, report = scan(srcs, Fetcher(a.contact, a.delay, a.allow_local), dt.date.today(), a.llm, a.allow_unreviewed)
    json.dump(out, open(a.out, 'w', encoding='utf-8'), indent=2, ensure_ascii=False)
    print(f'\nWrote {a.out}: {sum(len(p["courses"]) for p in out["providers"])} programme(s) from {len(out["providers"])} provider(s); {sum(1 for r in report if r[1] == "skipped")} skipped.\nNext: python import_providers.py {a.out}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
