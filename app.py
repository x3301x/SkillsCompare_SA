"""SkillsCompare SA. Run: python app.py  (Flask + SQLite, no other deps).
Routes and business rules live here; seed data is in seed.py; markup in templates/; styling in static/css/."""
import os, sqlite3, csv, io, json, secrets, datetime as dt
from urllib.parse import urlencode
from functools import wraps
from flask import Flask, g, session, request, redirect, url_for, render_template, abort, flash, Response, send_from_directory
from werkzeug.datastructures import MultiDict
from markupsafe import Markup
from seed import seed as seed_db
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.utils import secure_filename

BASE = os.path.dirname(os.path.abspath(__file__)); DB = os.path.join(BASE, 'skillscompare.db'); UP = os.path.join(BASE, 'uploads')
os.makedirs(UP, exist_ok=True)
app = Flask(__name__, static_folder='static', template_folder='templates')
app.secret_key = os.environ.get('SECRET_KEY', 'dev-only-change-me')
app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE='Lax',
                  SESSION_COOKIE_SECURE=bool(os.environ.get('HTTPS')), MAX_CONTENT_LENGTH=5 * 1024 * 1024, SEND_FILE_MAX_AGE_DEFAULT=2592000)

# ---------------------------------------------------------------- data layer (helpers)
def db():
    if 'db' not in g:
        g.db = sqlite3.connect(DB); g.db.row_factory = sqlite3.Row; g.db.execute('pragma foreign_keys=on')
    return g.db
def q(sql, a=(), one=False):
    r = db().execute(sql, a).fetchall()
    return (r[0] if r else None) if one else r
def x(sql, a=()):
    c = db().execute(sql, a); db().commit(); return c.lastrowid
@app.teardown_appcontext
def _close(e):
    d = g.pop('db', None)
    if d: d.close()
now = lambda: dt.datetime.now().strftime('%Y-%m-%d %H:%M')
today = lambda: dt.date.today().isoformat()
def audit(action, target, detail=''):
    x('insert into audit(actor,action,target,detail,at) values(?,?,?,?,?)', (session.get('email', 'system'), action, target, detail, now()))
def mail(to, subject, body):  # stubbed transactional email: stored + logged, never sent
    x('insert into notifications(to_email,subject,body,at) values(?,?,?,?)', (to, subject, body, now())); print(f'[email-stub] to={to} subject={subject}')
def num(v):
    try: return int(v)
    except (TypeError, ValueError): return None

CONSENT = ('I consent to SkillsCompare SA sharing my name, email address and phone number (if provided) with {org} so they can respond to this enquiry. '
           'No other provider will receive them. I can withdraw consent by emailing privacy@skillscompare.example.')
KIND = {'provider_accreditation': 'Provider accreditation', 'programme_accreditation': 'Programme accreditation', 'institutional_status': 'Institutional status',
        'professional_recognition': 'Professional recognition'}

# ---------------------------------------------------------------- credentials, pricing, matching
def creds(c):
    rows = q("select * from credentials where org_id=? and (course_id is null or course_id=?) order by status='verified' desc", (c['org_id'], c['id']))
    out = []
    for k in rows:
        st = 'verified' if k['status'] == 'verified' and k['checked_on'] else 'pending' if k['status'] == 'pending' else 'unverified'  # never "verified" without a recorded check
        lbl = {'verified': 'Verified by SkillsCompare', 'pending': 'Under review', 'unverified': 'Unverified claim'}[st]
        out.append(dict(row=k, kind=KIND.get(k['kind'], k['kind']), state=st, label=lbl, when=k['checked_on'] if st == 'verified' else None))
    return out
def cost(c, n):
    n = n or 1
    if c['price_type'] == 'quote' or c['price'] is None: return dict(quote=True, per=None, total=None, line='Request Quote', basis='Price on request: provider quotes after your enquiry')
    if c['price_unit'] == 'learner': return dict(quote=False, per=c['price'], total=c['price'] * n, line=f"R{c['price']:,} per learner", basis=f"≈ R{c['price'] * n:,} for {n} learner{'' if n == 1 else 's'}")
    return dict(quote=False, per=c['price'] / n, total=c['price'], line=f"R{c['price']:,} per cohort", basis=f"≈ R{c['price'] / n:,.0f} per learner at {n} learners (cohort up to {c['capacity']})")

def run_search(a):
    f = dict(q=a.get('q', '').strip().lower(), cat=num(a.get('cat')), province=a.get('province', ''), city=a.get('city', ''), modes=a.getlist('mode'),
             ptype=a.get('ptype', ''), cred=a.get('cred', ''), ckind=a.get('ckind', ''), start=a.get('start', '')[:10], maxp=num(a.get('maxp')), maxd=num(a.get('maxd')), n=num(a.get('learners')) or 0)
    rows = q("select c.*,o.name org,o.type otype,k.name cat,o.claim,o.source_url osrc,o.collected_on ocol,o.accreditation oacc from courses c join orgs o on o.id=c.org_id join categories k on k.id=c.cat_id where c.status='listed' and o.status='approved'")
    out = []
    for r in rows:
        c = dict(r); s = 0; why = []; flags = []; online = c['mode'] == 'online'
        if f['cat'] and c['cat_id'] != f['cat']: continue
        if f['ptype'] and c['otype'] != f['ptype']: continue
        if f['modes'] and c['mode'] not in f['modes']: continue
        if f['maxd'] and c['days'] > f['maxd']: continue
        if f['province'] and c['province'] != f['province'] and not online: continue
        if f['city'] and c['city'] != f['city'] and not online: continue
        cs = creds(c); c['creds'] = cs; c['cost'] = cost(c, f['n'])
        if f['cred'] == 'verified' and not any(k['state'] == 'verified' for k in cs): continue
        if f['ckind'] in KIND and not any(k['state'] == 'verified' and k['row']['kind'] == f['ckind'] for k in cs): continue   # a required credential counts only once an admin has checked it
        if f['maxp'] and c['cost']['per'] and c['cost']['per'] > f['maxp']: continue
        words = f['q'].split()
        if words:
            t = c['title'].lower(); other = (c['summary'] + ' ' + c['cat'] + ' ' + c['outcomes']).lower()
            th = sum(w in t for w in words); oh = sum((w in other) and (w not in t) for w in words)
            if th + oh < len(words): continue  # every search word must match somewhere
            s += min(40, 15 * th + 8 * oh); why.append(f'Keyword match ({th} in title, {oh} in description) +{min(40, 15 * th + 8 * oh)}')
        else: s += 10
        if f['city'] and c['city'] == f['city']: s += 20; why.append(f"Based in {c['city']} +20")
        elif f['province'] and c['province'] == f['province']: s += 10; why.append(f"Delivers in {c['province']} +10")
        elif online: s += 10; why.append('Online: available in any region +10')
        if f['n']:
            if c['capacity'] >= f['n']: s += 10; why.append(f"Capacity for {f['n']} learners +10")
            else: s -= 10; flags.append(f"Max group {c['capacity']} is below {f['n']}: may need multiple intakes")
        if f['modes']: s += 15; why.append('Delivery format matches +15')
        if any(k['state'] == 'verified' for k in cs): s += 15; why.append('Credential checked by an admin +15')
        if f['ckind'] in KIND: s += 10; why.append(f"Holds a checked {KIND[f['ckind']].lower()} +10")
        if f['start']:
            if not c.get('starts'): flags.append('No intake date published: ask the provider about availability')
            elif c['starts'] >= f['start']: s += 10; why.append(f"Next intake {c['starts']} is on or after your preferred start +10")
            else: flags.append(f"Next intake {c['starts']} is before your preferred start: ask about later intakes")
        if f['maxp'] and c['cost']['per']: s += 10; why.append('Within your per-learner budget +10')
        if c['cost']['quote']: flags.append('Quote-only: budget fit cannot be checked until you enquire')
        c['score'] = s; c['why'] = why; c['flags'] = flags; out.append(c)
    return f, out

def need(*roles):
    def d(fn):
        @wraps(fn)
        def w(*a, **k):
            if not session.get('uid'): return redirect(url_for('login', next=request.path))
            if session['role'] not in roles: abort(403)
            if session['role'] == 'provider':
                u = q('select org_id from users where id=?', (session['uid'],), one=True)
                if u: session['org'] = u['org_id']
            return fn(*a, **k)
        return w
    return d
@app.before_request
def csrf_check():
    if request.method == 'POST' and (not session.get('csrf') or request.form.get('_csrf') != session['csrf']): abort(400)
@app.context_processor
def ctx():
    session.setdefault('csrf', secrets.token_hex(16))
    ids = session.get('cmp', [])
    titles = {r['id']: r['title'] for r in q('select id,title from courses where id in (%s)' % ','.join('?' * len(ids)), ids)} if ids else {}
    asset = lambda f: url_for('static', filename=f, v=int(os.path.getmtime(os.path.join(BASE, 'static', f))))  # versioned URL so long cache headers are safe
    def qs(**over):  # rebuild the current query string, replacing/removing keys (None removes): used for sort and "remove filter" links
        items = [(k, v) for k in request.args for v in request.args.getlist(k) if k not in over and k not in ('go', 'page')]
        items += [(k, v) for k, v in over.items() if v not in (None, '')]
        return urlencode(items)
    newleads = q("select count(*) from enquiries e join courses c on c.id=e.course_id where c.org_id=? and e.status='new' and e.consent_at is not null", (session.get('org'),), one=True)[0] if session.get('role') == 'provider' else 0
    return dict(newleads=newleads, csrf=lambda: Markup(f'<input type="hidden" name="_csrf" value="{session["csrf"]}">'), cmpn=len(session.get('cmp', [])), cmp_items=[dict(id=i, title=titles[i]) for i in ids if i in titles], asset=asset, cmp_ids=session.get('cmp', []), qs=qs,
                user=session.get('email'), role=session.get('role'),
                demo=dict(on=DEMO_ON, pw=DEMO_PW), seo=dict(robots=robots_for(request.endpoint, request.args), canon=site() + request.path, site=site(), og=site() + url_for('static', filename='img/og.png')))

# ---------------------------------------------------------------- SEO, crawler rules and response headers
DEMO_ON, DEMO_PW = bool(os.environ.get('DEMO_ACCOUNTS')), os.environ.get('DEMO_PASSWORD', 'demo1234')   # demo sign-in details are shown only when DEMO_ACCOUNTS is set
SITE_URL = os.environ.get('SITE_URL', '').rstrip('/')   # set to the public address (e.g. https://skillscompare.co.za) so canonical links and the sitemap use it
PUBLIC_EPS = ('home', 'search', 'course', 'provider_page', 'terms', 'privacy')
def site(): return SITE_URL or request.url_root.rstrip('/')
def robots_for(ep, args):
    searched = any(args.get(k) for k in SEARCH_KEYS)
    if ep in ('home', 'search') and searched: return 'noindex,follow'       # filtered result pages are not indexed; the courses they link to are
    if ep in PUBLIC_EPS or (ep == 'guide' and not DEMO_ON): return 'index,follow'
    return 'noindex,nofollow'                                                # log-in, dashboards, enquiries, compare, the demo guide, errors
def ld_json(obj): return Markup(json.dumps(obj, ensure_ascii=False).replace('</', '<\\/'))
@app.after_request
def headers(resp):
    resp.headers.setdefault('X-Content-Type-Options', 'nosniff')
    resp.headers.setdefault('Referrer-Policy', 'strict-origin-when-cross-origin')
    if (resp.status_code == 200 and not resp.direct_passthrough and resp.mimetype in ('text/html', 'application/xml', 'text/plain', 'text/csv') and 'gzip' in request.headers.get('Accept-Encoding', '')
            and 'Content-Encoding' not in resp.headers):   # smaller pages on slow mobile connections; static files are compressed by the host/CDN
        import gzip; data = gzip.compress(resp.get_data(), 5)
        if len(data) < resp.content_length: resp.set_data(data); resp.headers['Content-Encoding'] = 'gzip'; resp.headers['Content-Length'] = len(data); resp.headers.add('Vary', 'Accept-Encoding')
    ep = request.endpoint
    if ep and ep != 'static' and robots_for(ep, request.args).startswith('noindex'): resp.headers['X-Robots-Tag'] = 'noindex'
    return resp
@app.route('/robots.txt')
def robots_txt():
    body = 'User-agent: *\nAllow: /\n' + ''.join(f'Disallow: {p}\n' for p in ('/admin', '/provider/', '/provider$', '/login', '/register', '/logout', '/enquire/', '/enquiries', '/thanks/', '/evidence/', '/compare', '/providers/*/claim', '/search?*')) + f'\nSitemap: {site()}/sitemap.xml\n'
    return Response(body, mimetype='text/plain')
@app.route('/sitemap.xml')
def sitemap_xml():
    base = site(); urls = [(base + url_for('home'), None), (base + url_for('search'), None), (base + url_for('guide'), None), (base + url_for('terms'), None), (base + url_for('privacy'), None)]
    for r in q("select c.id, c.price_updated pu from courses c join orgs o on o.id=c.org_id where c.status='listed' and o.status='approved' order by c.id"):
        urls.append((f"{base}/course/{r['id']}", r['pu']))
    for r in q("select distinct o.id from orgs o join courses c on c.org_id=o.id where o.kind='provider' and o.status='approved' and c.status='listed' order by o.id"):
        urls.append((f"{base}/providers/{r['id']}", None))
    from xml.sax.saxutils import escape
    items = ''.join(f"<url><loc>{escape(u)}</loc>" + (f"<lastmod>{m}</lastmod>" if m and len(m) == 10 else '') + "</url>" for u, m in urls)
    return Response('<?xml version="1.0" encoding="UTF-8"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">' + items + '</urlset>', mimetype='application/xml')
@app.route('/site.webmanifest')
def manifest():
    return Response(json.dumps({'name': 'SkillsCompare SA', 'short_name': 'SkillsCompare', 'start_url': '/', 'display': 'standalone', 'background_color': '#F2F6F3', 'theme_color': '#0A2A21',
                                'icons': [{'src': url_for('static', filename='img/icon-192.png'), 'sizes': '192x192', 'type': 'image/png'}, {'src': url_for('static', filename='img/icon-512.png'), 'sizes': '512x512', 'type': 'image/png'}]}), mimetype='application/manifest+json')

# ---------------------------------------------------------------- public / employer routes
SEARCH_KEYS = ('q', 'cat', 'city', 'province', 'mode', 'ptype', 'cred', 'ckind', 'start', 'maxp', 'maxd', 'learners')
@app.route('/')
def home():
    if any(request.args.get(k) for k in SEARCH_KEYS): return search()   # old behaviour: /?q=... still returns results
    sample_args = [('q', 'project management'), ('city', 'Johannesburg'), ('learners', '25'), ('mode', 'onsite'), ('mode', 'blended')]
    f, res = run_search(MultiDict(sample_args)); res.sort(key=lambda c: -c['score'])
    catn = {r['cat_id']: r['n'] for r in q("select c.cat_id, count(*) n from courses c join orgs o on o.id=c.org_id where c.status='listed' and o.status='approved' group by c.cat_id")}
    return render_template('landing.html', cats=q('select * from categories'), catn=catn, cities=[r[0] for r in q('select distinct city from orgs where kind="provider" order by 1')],
                           sample=res[:5], sample_total=len(res), sample_priced=sum(1 for c in res if not c['cost']['quote']), sample_qs=urlencode(sample_args))
@app.route('/search')
def search():
    a = request.args; f, res = run_search(a)
    searched = any(a.get(k) for k in SEARCH_KEYS)
    if searched: x('insert into events(kind,cat_id,province,at) values(?,?,?,?)', ('search', f['cat'], f['province'] or None, now()))
    sort = a.get('sort', 'relevance')
    if sort == 'price': res.sort(key=lambda c: (c['cost']['per'] is None, c['cost']['per'] or 0))
    else: res.sort(key=lambda c: -c['score'])
    page = max(1, num(a.get('page')) or 1); total = len(res); res = res[:12 * page]   # 12 per page; "Show more" is a plain link so it works without JS
    return render_template('results.html', res=res, total=total, shown=len(res), page=page, f=f, a=a, sort=sort, searched=searched, cats=q('select * from categories'),
                           cities=[r[0] for r in q('select distinct city from orgs where kind="provider" order by 1')], n=f['n'])
@app.route('/course/<int:cid>')
def course(cid):
    c = getc(cid); n = num(request.args.get('learners')) or 0
    ld = {'@context': 'https://schema.org', '@type': 'Course', 'name': c['title'], 'description': (c['summary'] or c['outcomes'] or c['title']), 'url': f"{site()}/course/{cid}",
          'provider': {'@type': 'Organization', 'name': c['org'], 'url': f"{site()}/providers/{c['org_id']}"},
          'hasCourseInstance': dict({'@type': 'CourseInstance', 'courseMode': {'online': 'online', 'onsite': 'onsite', 'blended': ['online', 'onsite']}.get(c['mode'], 'onsite'),
                                     'location': {'@type': 'Place', 'address': {'@type': 'PostalAddress', 'addressLocality': c['city'], 'addressRegion': c['province'], 'addressCountry': 'ZA'}}},
                                    **({'startDate': c['starts']} if c['starts'] else {}),
                                    **({'courseWorkload': f"P{c['days']}D"} if c['days'] else {}))}
    if c['price_type'] == 'fixed' and c['price']:   # only a stated price is ever published; quote-only courses carry none
        ld['offers'] = {'@type': 'Offer', 'priceCurrency': 'ZAR', 'price': c['price'], 'description': 'Price per learner' if c['price_unit'] == 'learner' else 'Price per group (cohort)'}
    return render_template('course.html', c=c, cs=creds(c), cost=cost(c, n or 25), n=n or 25, ld=ld_json(ld))
def getc(cid):
    c = q("select c.*,o.name org,o.type otype,o.email,k.name cat,o.claim,o.source_url osrc,o.collected_on ocol,o.accreditation oacc from courses c join orgs o on o.id=c.org_id join categories k on k.id=c.cat_id where c.id=? and c.status='listed' and o.status='approved'", (cid,), one=True)
    if not c: abort(404)
    return dict(c)
@app.post('/compare/add/<int:cid>')
def cmp_add(cid):
    getc(cid); l = session.get('cmp', [])
    if cid in l: pass
    elif len(l) >= 3: flash('You can compare up to 3 programmes. Remove one first.', 'err')
    else: l.append(cid); flash('Added to comparison.', 'ok')
    session['cmp'] = l; return redirect((request.referrer or url_for('compare')).split('#')[0] + f'#p{cid}')
@app.post('/compare/remove/<int:cid>')
def cmp_rm(cid):
    session['cmp'] = [i for i in session.get('cmp', []) if i != cid]; return redirect((request.referrer or url_for('compare')).split('#')[0])
@app.route('/compare')
def compare():
    n = num(request.args.get('learners')) or 25; items = []
    for cid in session.get('cmp', []):
        try: c = getc(cid)
        except Exception: continue
        c['cost'] = cost(c, n); c['creds'] = creds(c); items.append(c)
    if len(items) >= 2: x('insert into events(kind,cat_id,province,at) values(?,?,?,?)', ('compare', items[0]['cat_id'], items[0]['province'], now()))
    return render_template('compare.html', items=items, n=n)
def consent_for(c):
    t = CONSENT.format(org=c['org'])
    if c.get('claim') == 'unclaimed': t += ' This provider has not yet claimed its profile on SkillsCompare SA, so your details are held securely and shared with them only if and when they claim it.'
    return t
def enq_ctx(c, f): return dict(cr=creds(c), pr=cost(c, num(f.get('learners')) or 25))
@app.route('/enquire/<int:cid>', methods=['GET', 'POST'])
@need('employer')
def enquire(cid):
    c = getc(cid); f = request.form
    if request.method == 'POST':
        errs = {}
        if not f.get('name', '').strip(): errs['name'] = 'Enter your name.'
        if '@' not in f.get('email', ''): errs['email'] = 'Enter a valid email address.'
        if not f.get('consent'): errs['consent'] = 'Consent is required: without it we cannot share your contact details with this provider.'
        if errs: return render_template('enquire.html', c=c, f=f, d=ud(), cs=consent_for(c), errs=errs, **enq_ctx(c, f))
        eid = x('insert into enquiries(course_id,user_id,learners,dates,req_cred,budget,message,contact_name,contact_email,contact_phone,consent_text,consent_at,status,created) values(?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                (cid, session['uid'], num(f.get('learners')), f.get('dates', '')[:100], f.get('req_cred', '')[:100], num(f.get('budget')), f.get('message', '')[:1000],
                 f['name'][:100], f['email'][:150], f.get('phone', '')[:30], consent_for(c), now(), 'new', now()))
        audit('consent_recorded', f'enquiry:{eid}', f"shared only with org {c['org_id']}")
        if c['email']: mail(c['email'], f"New enquiry #{eid}: {c['title']}", 'You have a new lead. Log in to your dashboard to view it. (Contact details are not sent by email.)')
        mail(f['email'], 'We have received your enquiry', f"Your enquiry #{eid} for {c['title']} was sent to {c['org']}.")
        return redirect(url_for('thanks', eid=eid))
    pre = {k: request.args.get(k, '')[:100] for k in ('learners', 'dates', 'req_cred')}   # carry the search into the enquiry
    return render_template('enquire.html', c=c, f=pre, d=ud(), cs=consent_for(c), errs={}, **enq_ctx(c, pre))
def ud(): return q('select * from users where id=?', (session['uid'],), one=True)
@app.route('/thanks/<int:eid>')
@need('employer')
def thanks(eid):
    e = q('select e.*,c.title,o.name org from enquiries e join courses c on c.id=e.course_id join orgs o on o.id=c.org_id where e.id=? and e.user_id=?', (eid, session['uid']), one=True)
    if not e: abort(404)
    return render_template('thanks.html', e=e)

@app.route('/enquiries')
@need('employer')
def my_enquiries():
    rows = q('select e.*,c.title,o.name org from enquiries e join courses c on c.id=e.course_id join orgs o on o.id=c.org_id where e.user_id=? order by e.id desc', (session['uid'],))
    return render_template('my_enquiries.html', rows=rows)
@app.post('/enquiries/<int:eid>/withdraw')
@need('employer')
def withdraw(eid):   # POPIA: withdrawing consent removes the contact details from the provider's view and is audited
    e = q('select e.*,o.email org_email,c.title from enquiries e join courses c on c.id=e.course_id join orgs o on o.id=c.org_id where e.id=? and e.user_id=?', (eid, session['uid']), one=True)
    if not e: abort(404)
    if e['status'] != 'withdrawn':
        x("update enquiries set status='withdrawn', consent_at=null, contact_name='(withdrawn)', contact_email='', contact_phone='', message='' where id=?", (eid,))
        audit('consent_withdrawn', f'enquiry:{eid}', 'contact details removed from provider view')
        mail(e['org_email'], f"Enquiry #{eid} withdrawn", 'The employer withdrew consent. Their contact details are no longer available to you.')
        flash('Consent withdrawn. The provider can no longer see your contact details.', 'ok')
    return redirect(url_for('my_enquiries'))
@app.route('/providers/<int:oid>')
def provider_page(oid):
    o = q("select * from orgs where id=? and kind='provider' and status='approved'", (oid,), one=True)
    if not o: abort(404)
    n = num(request.args.get('learners')) or 25
    cs = []
    for r in q("select c.*,k.name cat from courses c join categories k on k.id=c.cat_id where c.org_id=? and c.status='listed' order by c.id", (oid,)):
        c = dict(r); c['cost'] = cost(c, n); cs.append(c)
    org_creds = creds({'org_id': oid, 'id': 0})   # organisation-level records only (id 0 matches no programme)
    plan = q('select plan from subscriptions where org_id=?', (oid,), one=True)
    return render_template('provider_page.html', o=o, cs=cs, org_creds=org_creds, plan=plan['plan'] if plan else 'free', n=n)
@app.route('/terms')
def terms(): return render_template('terms.html')
@app.route('/privacy')
def privacy(): return render_template('privacy.html')

@app.route('/guide')
def guide():
    nc = q("select count(*) from courses c join orgs o on o.id=c.org_id where c.status='listed' and o.status='approved'", one=True)[0]
    npv = q("select count(distinct o.id) from courses c join orgs o on o.id=c.org_id where c.status='listed' and o.status='approved'", one=True)[0]
    return render_template('guide.html', n_courses=nc, n_providers=npv)

# ---------------------------------------------------------------- auth
def safe_next():
    n = request.args.get('next', ''); return n if n.startswith('/') and not n.startswith('//') else ''
FAILS = {}   # (email, ip) -> recent failure times; in-memory limiter (use a shared store in production)
def too_many(key):
    t = dt.datetime.now().timestamp(); FAILS[key] = [s for s in FAILS.get(key, []) if t - s < 300]; return len(FAILS[key]) >= 8
@app.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        key = (request.form.get('email', '').strip().lower(), request.remote_addr)
        if too_many(key): audit('login_blocked', 'user:' + key[0]); flash('Too many attempts. Please wait five minutes and try again.', 'err'); return render_template('login.html', nxt=safe_next()), 429
        u = q('select * from users where email=?', (request.form.get('email', '').strip().lower(),), one=True)
        if u and check_password_hash(u['pw'], request.form.get('password', '')):
            session.clear(); session.update(uid=u['id'], role=u['role'], email=u['email'], org=u['org_id'], csrf=secrets.token_hex(16)); audit('login', f"user:{u['id']}")
            nxt = request.args.get('next', '')
            return redirect(nxt if nxt.startswith('/') and not nxt.startswith('//') else {'admin': '/admin', 'provider': '/provider'}.get(u['role'], '/'))
        FAILS.setdefault(key, []).append(dt.datetime.now().timestamp()); flash('Incorrect email or password.', 'err')
    return render_template('login.html', nxt=safe_next())
@app.post('/logout')
def logout(): session.clear(); return redirect('/')
@app.route('/register', methods=['GET', 'POST'])
def register():
    if request.method == 'POST':
        f = request.form; e = f.get('email', '').strip().lower(); role = f.get('role')
        if role not in ('employer', 'provider') or '@' not in e or len(f.get('password', '')) < 8 or not f.get('org', '').strip() or not f.get('name', '').strip():
            flash('Please complete all fields; the password needs at least 8 characters.', 'err'); return render_template('register.html', f=f, nxt=safe_next())
        if q('select 1 from users where email=?', (e,), one=True): flash('That email is already registered.', 'err'); return render_template('register.html', f=f, nxt=safe_next())
        oid = x('insert into orgs(name,type,city,province,status,email,kind) values(?,?,?,?,?,?,?)', (f['org'][:120], f.get('type', 'private') if role == 'provider' else 'employer', f.get('city', '')[:60], f.get('province', 'Gauteng'),
                'pending' if role == 'provider' else 'approved', e, role))
        x('insert into users(email,pw,role,name,org_id) values(?,?,?,?,?)', (e, generate_password_hash(f['password']), role, f['name'][:100], oid)); audit('register', f'org:{oid}', role)
        flash('Account created. ' + ('A provider account needs admin approval before listings go live.' if role == 'provider' else ''), 'ok'); return redirect(url_for('login', next=safe_next() or None))
    return render_template('register.html', f={'role': request.args.get('role')}, nxt=safe_next())

# ---------------------------------------------------------------- provider
PROVINCES = ['Gauteng', 'Western Cape', 'KwaZulu-Natal']
def course_values(f, o):
    """Validate the add/edit course form. Returns (values, error). Quote-only courses never store a price."""
    quote = f.get('price_type') == 'quote'; p = None if quote else num(f.get('price'))
    starts = f.get('starts', '')[:10]
    try: dt.date.fromisoformat(starts)
    except ValueError: starts = None
    cat = num(f.get('cat')); cat_ok = bool(cat and q('select 1 from categories where id=?', (cat,), one=True))
    v = dict(cat=cat, title=f.get('title', '').strip()[:120], summary=f.get('summary', '')[:400], outcomes=f.get('outcomes', '')[:400], days=num(f.get('days')),
             mode=f.get('mode') if f.get('mode') in ('onsite', 'blended', 'online') else 'onsite', city=(f.get('city') or o['city'] or '')[:60].strip(),
             province=f.get('province') if f.get('province') in PROVINCES else o['province'], capacity=num(f.get('capacity')) or 20,
             price_type='quote' if quote else 'fixed', price=p, unit=f.get('unit') if f.get('unit') in ('learner', 'cohort') else 'learner', starts=starts)
    ok = v['title'] and v['days'] and v['days'] > 0 and cat_ok and (quote or (p and p > 0))
    return v, (None if ok else 'Title, category, duration and (unless quote-only) a price are required.')
@app.route('/provider')
@need('provider')
def provider():
    o = q('select * from orgs where id=?', (session['org'],), one=True)
    leads = q('select e.*,c.title from enquiries e join courses c on c.id=e.course_id where c.org_id=? and e.consent_at is not null order by e.id desc', (session['org'],))
    cs = q('select * from courses where org_id=?', (session['org'],)); ck = q('select * from credentials where org_id=?', (session['org'],))
    plan = q('select plan from subscriptions where org_id=?', (session['org'],), one=True)
    return render_template('provider.html', o=o, leads=leads, cs=cs, ck=ck, cats=q('select * from categories'), plan=plan['plan'] if plan else 'free',
                           notes=q('select * from notifications where to_email=? order by id desc limit 5', (o['email'],)), provinces=PROVINCES,
                           claims=q('select cl.*,o.name org from claims cl join orgs o on o.id=cl.org_id where cl.user_id=? order by cl.id desc', (session['uid'],)))
@app.post('/provider/course')
@need('provider')
def add_course():
    o = q('select * from orgs where id=?', (session['org'],), one=True); v, err = course_values(request.form, o)
    if err: flash(err, 'err'); return redirect('/provider#add')
    cid = x('insert into courses(org_id,cat_id,title,summary,outcomes,days,mode,city,province,capacity,price_type,price,price_unit,status,starts,price_updated) values(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
            (o['id'], v['cat'], v['title'], v['summary'], v['outcomes'], v['days'], v['mode'], v['city'], v['province'], v['capacity'], v['price_type'], v['price'], v['unit'], 'pending', v['starts'], today() if v['price'] else None))
    audit('course_added', f'course:{cid}', 'pending moderation'); flash('Course submitted: it goes live once an admin approves it.', 'ok'); return redirect('/provider#courses')
def own_course(cid):
    c = q('select * from courses where id=? and org_id=?', (cid, session['org']), one=True)
    if not c: abort(403)
    return c
@app.route('/provider/course/<int:cid>/edit', methods=['GET', 'POST'])
@need('provider')
def edit_course(cid):
    c = own_course(cid); o = q('select * from orgs where id=?', (session['org'],), one=True)
    if request.method == 'POST':
        v, err = course_values(request.form, o)
        if err: flash(err, 'err'); return render_template('provider_course.html', c=dict(c, **request.form), cats=q('select * from categories'), provinces=PROVINCES), 400
        status = 'pending' if c['status'] == 'listed' else c['status']   # a live listing is re-moderated after any edit, so a price cannot change unreviewed
        x('update courses set cat_id=?,title=?,summary=?,outcomes=?,days=?,mode=?,city=?,province=?,capacity=?,price_type=?,price=?,price_unit=?,starts=?,status=?,price_updated=? where id=?',
          (v['cat'], v['title'], v['summary'], v['outcomes'], v['days'], v['mode'], v['city'], v['province'], v['capacity'], v['price_type'], v['price'], v['unit'], v['starts'], status,
           (today() if (v['price'] != c['price'] or v['unit'] != c['price_unit'] or not c['price_updated']) and v['price'] else c['price_updated'] if v['price'] else None), cid))
        audit('course_edited', f'course:{cid}', 'returned to moderation' if status != c['status'] else 'saved')
        flash('Course saved.' + (' It is hidden from search until an admin approves the change.' if status != c['status'] else ''), 'ok'); return redirect('/provider#courses')
    return render_template('provider_course.html', c=dict(c, unit=c['price_unit']), cats=q('select * from categories'), provinces=PROVINCES)
@app.post('/provider/course/<int:cid>/status')
@need('provider')
def course_status(cid):
    c = own_course(cid); do = request.form.get('do')
    if do == 'hide' and c['status'] in ('listed', 'pending'): s2 = 'hidden'
    elif do == 'relist' and c['status'] == 'hidden': s2 = 'pending'   # providers can never set a listing live themselves
    else: abort(400)
    x('update courses set status=? where id=?', (s2, cid)); audit('course_hidden_by_provider' if do == 'hide' else 'course_resubmitted', f'course:{cid}')
    flash('Course hidden from search.' if do == 'hide' else 'Course resubmitted for approval.', 'ok'); return redirect('/provider#courses')
@app.post('/provider/lead/<int:eid>')
@need('provider')
def lead_status(eid):
    e = q('select e.id from enquiries e join courses c on c.id=e.course_id where e.id=? and c.org_id=? and e.consent_at is not null', (eid, session['org']), one=True)
    if not e or request.form.get('status') not in ('new', 'contacted', 'quoted', 'closed'): abort(403)
    x('update enquiries set status=? where id=?', (request.form['status'], eid)); audit('lead_status', f'enquiry:{eid}', request.form['status']); return redirect('/provider')
@app.post('/provider/credential')
@need('provider')
def add_cred():
    f = request.form; file = request.files.get('file'); name = None
    if file and file.filename:
        if not file.filename.lower().endswith(('.pdf', '.png', '.jpg', '.jpeg')): flash('Upload a PDF, PNG or JPG.', 'err'); return redirect('/provider')
        name = f'{secrets.token_hex(6)}_{secure_filename(file.filename)}'; file.save(os.path.join(UP, name))
    if not name or not f.get('authority'): flash('Evidence file and issuing authority are required. Uploading evidence does not make a claim "verified".', 'err'); return redirect('/provider')
    kid = x('insert into credentials(org_id,course_id,kind,authority,scope,valid_from,expires_on,status,evidence) values(?,?,?,?,?,?,?,?,?)',
            (session['org'], num(f.get('course_id')), f.get('kind'), f['authority'][:120], f.get('scope', '')[:200], f.get('valid_from'), f.get('expires_on'), 'pending', name))
    audit('credential_submitted', f'credential:{kid}', 'awaiting admin check'); flash('Evidence submitted: status is "Under review" until an admin checks it.', 'ok'); return redirect('/provider')
@app.route('/evidence/<int:kid>')
@need('provider', 'admin')
def evidence(kid):
    k = q('select * from credentials where id=?', (kid,), one=True)
    if not k or not k['evidence'] or (session['role'] == 'provider' and k['org_id'] != session['org']): abort(403)
    return send_from_directory(UP, k['evidence'])

# ---------------------------------------------------------------- admin
@app.route('/admin')
@need('admin')
def admin():
    one = lambda s: q(s, one=True)[0]
    ev = {k: one(f"select count(*) from events where kind='{k}'") for k in ('search', 'compare')}
    enq = one("select count(*) from enquiries where status!='withdrawn'"); resp = one("select count(*) from enquiries where status in ('contacted','quoted','closed')"); wd = one("select count(*) from enquiries where status='withdrawn'")
    act = q("select o.id, o.name, (select plan from subscriptions s where s.org_id=o.id) plan, count(case when e.status!='withdrawn' then e.id end) leads, sum(e.status in ('contacted','quoted','closed')) responded, (select count(*) from courses c2 where c2.org_id=o.id and c2.status='listed') listed from orgs o left join courses c on c.org_id=o.id left join enquiries e on e.course_id=c.id where o.kind='provider' and o.status='approved' group by o.id order by leads desc, o.name limit 15")
    bycat = q("select k.id, k.name, sum(ev.kind='search') s, sum(ev.kind='compare') c, (select count(*) from courses cc where cc.cat_id=k.id and cc.status='listed') live from categories k left join events ev on ev.cat_id=k.id group by k.id")
    stg = [dict(r, d=json.loads(r['payload'])) for r in q("select * from staging where status='pending' order by id")]
    claimq = q("select cl.*,u.email,o.name org from claims cl join users u on u.id=cl.user_id join orgs o on o.id=cl.org_id where cl.status='pending' order by cl.id")
    return render_template('admin.html', provinces=PROVINCES, stg=stg, claimq=claimq, ev=ev, enq=enq, resp=resp, wd=wd, act=act, bycat=bycat, cats=q('select * from categories'),
        porgs=q("select * from orgs where kind='provider' and status='pending'"), pc=q("select c.*,o.name org from courses c join orgs o on o.id=c.org_id where c.status!='listed' or o.status!='approved'"),
        ck=q("select k.*,o.name org,c.title ctitle from credentials k join orgs o on o.id=k.org_id left join courses c on c.id=k.course_id order by k.status='pending' desc, k.id desc"), aud=q('select * from audit order by id desc limit 40'),
        mails=q('select * from notifications order by id desc limit 8'), lc=q("select c.*,o.name org from courses c join orgs o on o.id=c.org_id where c.status='listed' order by c.id desc limit 12"))
@app.post('/admin/org/<int:oid>')
@need('admin')
def a_org(oid):
    s = 'approved' if request.form.get('do') == 'approve' else 'rejected'; x('update orgs set status=? where id=?', (s, oid)); audit(f'provider_{s}', f'org:{oid}'); return redirect('/admin')
@app.post('/admin/course/<int:cid>')
@need('admin')
def a_course(cid):
    s = {'approve': 'listed', 'hide': 'hidden'}.get(request.form.get('do'));
    if not s: abort(400)
    x('update courses set status=? where id=?', (s, cid)); audit(f'course_{s}', f'course:{cid}'); return redirect('/admin')
@app.post('/admin/credential/<int:kid>')
@need('admin')
def a_cred(kid):
    f = request.form; st = f.get('status'); old = q('select * from credentials where id=?', (kid,), one=True)
    if not old or st not in ('verified', 'pending', 'unverified'): abort(400)
    if st == 'verified' and not (f.get('authority') and f.get('method') and f.get('checked_on')):
        flash('To mark Verified record the issuing authority, method and date checked.', 'err'); return redirect('/admin')
    x('update credentials set status=?,authority=?,scope=?,method=?,checked_on=?,expires_on=? where id=?', (st, f.get('authority') or old['authority'], f.get('scope') or old['scope'], f.get('method') or None, f.get('checked_on') or None, f.get('expires_on') or None, kid))
    audit('credential_status', f'credential:{kid}', f"{old['status']} -> {st}; {f.get('authority')}; {f.get('method')}; {f.get('checked_on')}"); flash('Verification recorded and audited.', 'ok'); return redirect('/admin')
@app.post('/admin/category')
@need('admin')
def a_cat():
    n = request.form.get('name', '').strip()
    if n:
        try: x('insert into categories(name) values(?)', (n[:80],)); audit('category_added', n)
        except sqlite3.IntegrityError: flash('Category exists.', 'err')
    return redirect('/admin')
@app.post('/admin/category/<int:kid>')
@need('admin')
def a_cat_rename(kid):
    n = request.form.get('name', '').strip()[:80]; old = q('select * from categories where id=?', (kid,), one=True)
    if not old or not n: abort(400)
    try: x('update categories set name=? where id=?', (n, kid)); audit('category_renamed', f'category:{kid}', f"{old['name']} -> {n}"); flash('Category renamed.', 'ok')
    except sqlite3.IntegrityError: flash('A category with that name exists.', 'err')
    return redirect('/admin#categories')
@app.post('/admin/plan/<int:oid>')
@need('admin')
def a_plan(oid):   # plan labels only: plan never affects search ranking
    p = request.form.get('plan')
    if p not in ('free', 'premium') or not q("select 1 from orgs where id=? and kind='provider'", (oid,), one=True): abort(400)
    if q('select 1 from subscriptions where org_id=?', (oid,), one=True): x('update subscriptions set plan=? where org_id=?', (p, oid))
    else: x("insert into subscriptions(org_id,plan,status) values(?,?,'active')", (oid, p))
    audit('plan_changed', f'org:{oid}', p); flash('Plan updated.', 'ok'); return redirect('/admin#providers')
@app.route('/admin/export.csv')
@need('admin')
def export():  # anonymised: no names, emails or phones; org and course ids only
    o = io.StringIO(); w = csv.writer(o); w.writerow(['enquiry_id', 'created', 'category', 'province', 'provider_type', 'learners', 'status'])
    for r in q('select e.id,e.created,k.name,c.province,og.type,e.learners,e.status from enquiries e join courses c on c.id=e.course_id join categories k on k.id=c.cat_id join orgs og on og.id=c.org_id'): w.writerow(list(r))
    audit('csv_export', 'funnel'); return Response(o.getvalue(), mimetype='text/csv', headers={'Content-Disposition': 'attachment; filename=funnel_anonymised.csv'})
@app.errorhandler(403)
@app.errorhandler(404)
@app.errorhandler(400)
@app.errorhandler(500)
def err(e): return render_template('err.html', code=getattr(e, 'code', 500)), getattr(e, 'code', 500)

app.jinja_env.filters['mask'] = lambda e: (e.split('@')[0][:1] + '***@' + e.split('@')[-1]) if '@' in e else e  # outbox masks addresses (data minimisation)

PTYPE = {'private': 'Private provider', 'qcto': 'Occupational skills provider', 'university': 'University', 'tvet': 'TVET college', 'exec-ed': 'Executive education'}
app.jinja_env.filters['ptype'] = lambda t: PTYPE.get(t, t)
app.jinja_env.filters['kindlabel'] = lambda k: KIND.get(k, k)

# Initialise database when the application is imported by Gunicorn or run locally.
# ---------------------------------------------------------------- public-source listings: import, review, claim
@app.template_filter('fmtdate')
def _fmtdate(v):
    try: d = dt.date.fromisoformat(str(v)[:10]); return f"{d.day} {d.strftime('%b %Y')}"
    except ValueError: return v or ''
@app.template_filter('stale')
def _stale(v):   # a published price older than six months is flagged as possibly out of date
    try: return (dt.date.today() - dt.date.fromisoformat(str(v)[:10])).days > 180
    except ValueError: return False

PTYPES = ('private', 'qcto', 'university', 'tvet', 'exec-ed')
def migrate():
    with sqlite3.connect(DB) as con:
        have = lambda t: {r[1] for r in con.execute(f'pragma table_info({t})')}
        for t, c, d in [('orgs', 'claim', "text default 'claimed'"), ('orgs', 'source_url', 'text'), ('orgs', 'collected_on', 'text'), ('orgs', 'accreditation', 'text'),
                        ('courses', 'starts', 'text'), ('courses', 'price_updated', 'text'), ('courses', 'source_url', 'text'), ('courses', 'collected_on', 'text')]:
            if c not in have(t): con.execute(f'alter table {t} add column {c} {d}')
        con.execute("create table if not exists staging(id integer primary key, org_name text, payload text, source_url text, collected_on text, status text default 'pending', imported_at text, decided_by text, decided_at text, note text, org_id integer)")
        con.execute("create table if not exists claims(id integer primary key, org_id integer, user_id integer, evidence text, status text default 'pending', requested_at text, decided_at text, decided_by text)")
        con.execute("update orgs set claim='claimed' where claim is null")
        # prices that pre-date the price_updated column get a date (some deliberately old, so the stale-price notice is visible)
        con.execute("update courses set price_updated=case when id % 5 = 0 then '2026-03-12' else '2026-11-03' end where price_type='fixed' and price_updated is null")

def parse_records(text):
    try: data = json.loads(text)
    except ValueError as e: return [], [f'The file is not valid JSON ({e}).']
    if isinstance(data, dict): data = data.get('providers', [data])
    if not isinstance(data, list): return [], ['Expected a list of provider records.']
    ok, errs = [], []
    for i, r in enumerate(data, 1):
        r = r if isinstance(r, dict) else {}; p = r.get('provider') if isinstance(r.get('provider'), dict) else {}
        name = str(p.get('name') or '').strip(); who = name or f'Record {i}'
        if not name: errs.append(f'Record {i}: provider name is missing.'); continue
        if not str(r.get('source_url') or '').startswith(('http://', 'https://')): errs.append(f'{who}: source_url (the page the data came from) is required.'); continue
        try: dt.date.fromisoformat(str(r.get('collected_on') or '')[:10])
        except ValueError: errs.append(f'{who}: collected_on must be a date such as 2026-12-01.'); continue
        if not isinstance(r.get('courses'), list) or not r['courses']: errs.append(f'{who}: at least one programme is required.'); continue
        ok.append(r)
    return ok, errs

def import_records(text):
    """Load scanned records into the review queue. Nothing here is public until an admin approves it."""
    ok, errs = parse_records(text); n = 0
    for r in ok:
        name = r['provider']['name'].strip()
        if q('select 1 from orgs where lower(name)=lower(?)', (name,), one=True): errs.append(f'{name}: a provider with this name is already listed; skipped.'); continue
        if q("select 1 from staging where lower(org_name)=lower(?) and status='pending'", (name,), one=True): errs.append(f'{name}: already waiting in the review queue; skipped.'); continue
        sid = x('insert into staging(org_name,payload,source_url,collected_on,imported_at) values(?,?,?,?,?)', (name, json.dumps(r), r['source_url'], str(r['collected_on'])[:10], now()))
        audit('staging_imported', f'staging:{sid}', name); n += 1
    return n, errs

def approve_staging(sid, form=None, actor='system'):
    """Publish one reviewed record as an UNCLAIMED listing. `form` carries the admin's corrections; None takes the file as it is."""
    s = q('select * from staging where id=?', (sid,), one=True)
    if not s or s['status'] != 'pending': return False, 'That record is no longer waiting for review.'
    r = json.loads(s['payload']); p = r['provider']; f = form if form else {}; cats = {k['name'].lower(): k['id'] for k in q('select * from categories')}
    if q('select 1 from orgs where lower(name)=lower(?)', (p['name'].strip(),), one=True): return False, 'A provider with this name is already listed.'
    org_prov = p.get('province') if p.get('province') in PROVINCES else ''
    rows = []
    for i, c in enumerate(r['courses']):
        if form and not f.get(f'c{i}_include'): continue
        title = str(f.get(f'c{i}_title', c.get('title')) or '').strip()[:120]
        cat = num(f.get(f'c{i}_cat')) if f.get(f'c{i}_cat') is not None else cats.get(str(c.get('category', '')).lower())
        days = num(f.get(f'c{i}_days', c.get('days'))); price = num(f.get(f'c{i}_price', c.get('price'))); upd = str(f.get(f'c{i}_updated', c.get('price_updated')) or '')[:10]
        unit = f.get(f'c{i}_unit', c.get('price_unit')); unit = unit if unit in ('learner', 'cohort') else 'learner'
        label = title or f'programme {i + 1}'
        if not title or not days or days < 1 or cat not in cats.values(): return False, f'“{label}”: a title, a duration in days and a category are required.'
        if price and price > 0:
            try: dt.date.fromisoformat(upd)
            except ValueError: return False, f'“{label}”: a price needs a “price last updated” date. Add the date from the source page, or clear the price to show Request Quote.'
        else: price = None; upd = None
        prov = f.get(f'c{i}_prov', c.get('province') or org_prov); prov = prov if prov in PROVINCES else ''
        city = str(f.get(f'c{i}_city', c.get('city') or p.get('city')) or '')[:60].strip()
        if not prov or not city: return False, f'“{label}”: a city and a province (Gauteng, Western Cape or KwaZulu-Natal) are required. They were not stated in the source, so please add them.'
        mode = f.get(f'c{i}_mode', c.get('mode'))
        cap = num(f.get(f'c{i}_cap', c.get('capacity')))
        if not cap or cap < 1: return False, f'“{label}”: enter a maximum group size. The source did not state one.'
        if mode not in ('onsite', 'blended', 'online'): return False, f'“{label}”: choose a delivery mode. The source did not state one.'
        starts = str(c.get('starts') or '')[:10]
        try: dt.date.fromisoformat(starts)
        except ValueError: starts = None
        rows.append((cat, title, str(c.get('summary') or '')[:400], str(c.get('outcomes') or '')[:400], days, mode,
                     city, prov, cap, 'fixed' if price else 'quote', price, unit, starts, upd, str(c.get('source_url') or s['source_url'])))
    if not rows: return False, 'Select at least one programme to publish.'
    acc = p.get('accreditation') if isinstance(p.get('accreditation'), dict) else {}; acc_txt = ' '.join(x_ for x_ in (acc.get('body'), acc.get('ref')) if x_).strip()
    org_city = str(p.get('city') or rows[0][6])[:60]; org_prov = org_prov or rows[0][7]
    oid = x("insert into orgs(name,type,city,province,status,email,kind,claim,source_url,collected_on,accreditation) values(?,?,?,?,'approved','','provider','unclaimed',?,?,?)",
            (p['name'].strip()[:120], p.get('type') if p.get('type') in PTYPES else 'private', org_city, org_prov, s['source_url'], s['collected_on'], acc_txt))
    if acc_txt:   # recorded as the provider's own claim: it displays as "Unverified claim" until an admin checks it
        x("insert into credentials(org_id,course_id,kind,authority,scope,status) values(?,?,?,?,?,'unverified')", (oid, None, 'provider_accreditation', str(acc.get('body') or 'Not stated')[:120], f'Stated on public source: {acc_txt}'[:200]))
    for v in rows:
        x("insert into courses(org_id,cat_id,title,summary,outcomes,days,mode,city,province,capacity,price_type,price,price_unit,status,starts,price_updated,source_url,collected_on) values(?,?,?,?,?,?,?,?,?,?,?,?,?,'listed',?,?,?,?)",
          (oid,) + v[:12] + (v[12], v[13], v[14], s['collected_on']))
    x("update staging set status='approved', org_id=?, decided_by=?, decided_at=? where id=?", (oid, actor, now(), sid))
    audit('staging_approved', f'staging:{sid}', f"org:{oid}; {len(rows)} programme(s) published as unclaimed")
    return True, f"Published {p['name'].strip()} with {len(rows)} programme(s) as an unclaimed listing."

@app.post('/admin/import')
@need('admin')
def a_import():
    text = ''
    up = request.files.get('file')
    if up and up.filename: text = up.read(2_000_000).decode('utf-8', 'replace')
    if not text.strip(): text = request.form.get('json', '')
    if not text.strip(): flash('Choose a JSON file or paste its contents.', 'err'); return redirect('/admin#import')
    n, errs = import_records(text)
    if n: flash(f'{n} record(s) added to the review queue.', 'ok')
    for e in errs[:6]: flash(e, 'err')
    return redirect('/admin#import')
@app.post('/admin/staging/<int:sid>')
@need('admin')
def a_staging(sid):
    if request.form.get('do') == 'approve': ok, msg = approve_staging(sid, request.form, session['email']); flash(msg, 'ok' if ok else 'err')
    elif request.form.get('do') == 'reject':
        x("update staging set status='rejected', decided_by=?, decided_at=?, note=? where id=? and status='pending'", (session['email'], now(), request.form.get('note', '')[:200], sid))
        audit('staging_rejected', f'staging:{sid}', request.form.get('note', '')[:200]); flash('Record rejected. Nothing was published.', 'ok')
    else: abort(400)
    return redirect('/admin#import')

@app.route('/providers/<int:oid>/claim', methods=['GET', 'POST'])
@need('provider')
def claim(oid):
    o = q("select * from orgs where id=? and kind='provider' and status='approved' and claim='unclaimed'", (oid,), one=True)
    if not o: abort(404)
    has_courses = q('select count(*) from courses where org_id=?', (session['org'],), one=True)[0] > 0
    pend = q("select * from claims where org_id=? and user_id=? and status='pending'", (oid, session['uid']), one=True)
    if request.method == 'POST' and not has_courses and not pend:
        ev = request.form.get('evidence', '').strip()
        if len(ev) < 20: flash('Tell us how we can confirm you represent this provider: your role, a work email at the provider’s domain or a phone number we can call.', 'err'); return render_template('claim.html', o=o, pend=None, blocked=False, ev=ev), 400
        kid = x('insert into claims(org_id,user_id,evidence,requested_at) values(?,?,?,?)', (oid, session['uid'], ev[:800], now()))
        audit('claim_requested', f'org:{oid}', f'claim:{kid}'); mail(session['email'], 'We received your claim request', f'An administrator will confirm that you represent {o["name"]} and then enable editing.')
        flash('Claim request sent. An administrator will confirm it before you can edit this profile.', 'ok'); return redirect(url_for('provider_page', oid=oid))
    return render_template('claim.html', o=o, pend=pend, blocked=has_courses, ev='')
@app.post('/admin/claim/<int:kid>')
@need('admin')
def a_claim(kid):
    cl = q('select cl.*,u.email from claims cl join users u on u.id=cl.user_id where cl.id=?', (kid,), one=True)
    if not cl or cl['status'] != 'pending' or request.form.get('do') not in ('approve', 'reject'): abort(400)
    if request.form['do'] == 'approve':
        if not q("select 1 from orgs where id=? and claim='unclaimed'", (cl['org_id'],), one=True): flash('That profile has already been claimed.', 'err'); return redirect('/admin#import')
        old = q('select org_id from users where id=?', (cl['user_id'],), one=True)['org_id']
        x('update users set org_id=? where id=?', (cl['org_id'], cl['user_id']))
        x("update orgs set claim='claimed', email=? where id=?", (cl['email'], cl['org_id']))
        x("update orgs set status='closed' where id=? and status='pending' and not exists(select 1 from courses where org_id=?)", (old, old))
        x("update claims set status='approved', decided_at=?, decided_by=? where id=?", (now(), session['email'], kid))
        x("update claims set status='rejected', decided_at=?, decided_by=? where org_id=? and status='pending'", (now(), session['email'], cl['org_id']))
        held = q('select count(*) from enquiries e join courses c on c.id=e.course_id where c.org_id=? and e.consent_at is not null', (cl['org_id'],), one=True)[0]
        audit('claim_approved', f"org:{cl['org_id']}", f"claim:{kid}; {cl['email']}"); mail(cl['email'], 'Your claim was approved', f'You can now update your profile and programmes. {held} enquiry(ies) are waiting in your dashboard.')
        flash('Claim approved. The provider can now edit this profile.', 'ok')
    else:
        x("update claims set status='rejected', decided_at=?, decided_by=? where id=?", (now(), session['email'], kid)); audit('claim_rejected', f"org:{cl['org_id']}", f'claim:{kid}'); flash('Claim rejected.', 'ok')
    return redirect('/admin#import')

def load_sample():   # demo catalogue: one scanned provider is published (unclaimed); the others wait in the review queue
    path = os.path.join(BASE, 'sample_data', 'providers_scan.json')
    if not os.path.exists(path): return
    with app.test_request_context():
        import_records(open(path, encoding='utf-8').read())
        first = q("select id from staging where org_name='Kgotla Skills Hub'", one=True)
        if first: approve_staging(first['id'], None, 'system')

def ensure_database():
    with sqlite3.connect(DB) as con:
        tables = {
            row[0] for row in con.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }

    required_tables = {
        'orgs', 'users', 'categories', 'courses', 'credentials',
        'enquiries', 'notifications', 'subscriptions', 'events', 'audit'
    }

    if not tables:
        print("Empty database detected. Creating schema and demo data...")
        seed_db(DB, CONSENT); migrate(); load_sample()
    elif not required_tables.issubset(tables):
        missing = required_tables - tables
        raise RuntimeError(f"Database is missing tables: {missing}")
    else:   # older databases: add the newer columns and tables
        migrate()

    print("Database initialisation complete.")


ensure_database()


if __name__ == '__main__':
    app.run(
        host='0.0.0.0',
        port=int(os.environ.get('PORT', 5000)),
        debug=False
    )