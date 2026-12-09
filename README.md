# SkillsCompare SA

Search, compare and enquire about South African training programmes. Flask 3 + SQLite, plain CSS, one small JS file. Prototype with fictional data.

## Run on Replit
1. Import the project (or upload the zip) into a new Python Repl.
2. Press **Run**. Replit installs `requirements.txt`; the database seeds itself on first start.
3. Open the preview. Demo accounts (password `demo1234`): `employer@demo.co.za`, `provider@demo.co.za`, `admin@demo.co.za`.

**Secrets** (Tools > Secrets):
- `SECRET_KEY`: a long random string. Without it the app uses an insecure development key.
- `HTTPS`: set to `1` once you serve over https, so session cookies are marked Secure.

## Run locally
    python -m venv .venv && source .venv/bin/activate
    pip install -r requirements.txt
    python app.py            # http://localhost:5000  (PORT env var overrides)

Production: `gunicorn --bind 0.0.0.0:$PORT app:app` (see `Procfile` / `.replit`).

## Demo accounts
Three accounts are created with the sample data. **Before putting the site online, set a private password** with `DEMO_PASSWORD` (default `demo1234`) when the database is first created. Anyone who knows the default can sign in as admin.

The sign-in details are hidden from the public pages. Set `DEMO_ACCOUNTS=1` to show them on the log-in page and to switch on the guided demo steps in `/guide`, for example while presenting. Leave it unset for the public site.

```
DEMO_PASSWORD='choose-something-private' DEMO_ACCOUNTS=1 python app.py
```

| Role | Email | Can |
|---|---|---|
| Employer | employer@demo.co.za | search, compare, enquire, view and withdraw own enquiries |
| Provider | provider@demo.co.za | add/edit/hide courses, submit credential evidence, see leads (Highveld Project Academy) |
| Admin | admin@demo.co.za | approve providers and listings, record verification, view audit trail |

## Sample journey
Open `/guide` (also "How it works" in the menu; the guided steps appear when `DEMO_ACCOUNTS=1`) for the scripted walkthrough with deep links. In short: search "project management", Johannesburg, 25 learners. Expect 5 results (3 priced, 2 Request Quote). Compare up to three, enquire with POPIA consent, then log in as the provider to see the lead and as admin to approve a listing and change verification.

## Listings from public sources
Providers can also be compiled from public accreditation lists and provider websites, then reviewed before they go live.

1. Produce a JSON file like `sample_data/providers_scan.json`. Each record needs `source_url`, `collected_on`, the provider and at least one programme. A price must carry `price_updated`.
2. Load it from the admin dashboard (Imports and claims) or run `python import_providers.py file.json`. Records go to a review queue; nothing is public yet.
3. An admin approves (with corrections) or rejects each record. Approved providers appear as **Unclaimed listings** with the source link and collection date. Stated accreditation is saved as an unverified claim.
4. Every published price shows "Price updated <date>"; prices older than six months are flagged as possibly out of date. No price means Request Quote.
5. A provider account with no programmes can request to claim an unclaimed profile. An admin confirms it, then the provider can edit; edits to live programmes are re-moderated.

The scanning agent itself is not part of this repository: it only needs to write the JSON format above.

## Public registers to scan (checked 3 Dec 2026)
| Register | What it gives | Status when checked |
|---|---|---|
| QCTO database of accredited skills development providers and assessment centres (qcto.org.za, "Databases of SDPs") | Accredited providers; accreditation is valid for five years | Published as an Airtable embed. Not readable by our tools, and its terms of use were not read. Needs a manual export or QCTO's permission. |
| SETA accredited provider lists (each SETA publishes its own; INSETA's is a PDF) | Name, accreditation number and status, dates, region, programmes | INSETA's list is "as at 31 March 2023" and almost every end date is 30 June 2023, so it is stale. Use only as a lead, never as current accreditation. |
| SAQA NLRD provider list and registered qualifications (saqa.org.za, regqs.saqa.org.za) | Registered qualifications and unit standards | The provider list is a download that was not read. Qualification pages are public. |
| DHET registers of private colleges and private higher education institutions (dhet.gov.za) | Whether an institution is legally registered | Current register not retrieved. Search surfaced only old copies and third-party sites, which are not authoritative. |
| Not yet checked | CHE/HEQC accredited programmes, Umalusi, CIPC company status, professional bodies | To do before launch. |

Terms of use for each source must be read before any automated collection.

`sample_data/live_scan_2026-12-03.json` is a real scan of three provider pages. Only stated facts are recorded; missing facts are left blank and explained in notes, so the reviewer has to complete them (city, province, delivery mode, group size, price basis). Load it with `python import_providers.py sample_data/live_scan_2026-12-03.json`.

## Trust rules kept in the code
- "Verified" shows only when an admin recorded authority, method and date checked.
- Quote-only courses store no price and show Request Quote.
- Editing a live course returns it to moderation; providers can never list themselves.
- Lowest-price sort is labelled as not a quality measure. Plan labels never affect ranking.
- Withdrawing consent removes the contact details from the provider's lead list.

## Project structure
    app.py               routes, trust logic (creds, cost), matching, audit, auth
    import_providers.py  load scanned records into the review queue
    sample_data/         example scanner output
    seed.py              fictional providers, 40 courses, credentials, demo users
    templates/           Jinja pages; _macros.html holds seals, price, tiles
    static/css/          tokens, base, components, pages
    static/js/app.js     nav, filter drawer, copy and demo-fill buttons
    static/fonts, svg/   self-hosted fonts and logo mark
    requirements.txt  Procfile  replit.nix  .gitignore

## Notes
- To reset the demo data, delete `skillscompare.db` and restart; it reseeds.
- Uploaded evidence is stored in `uploads/`. Replit's disk may reset on redeploy; use external storage for anything real.
- Business rules live in `app.py`; seed data in `seed.py`; markup in `templates/`; styling in `static/css/` (tokens, base, components, pages).

## Automated scanner

`scanner/scan.py` reads the provider course pages you list and writes the JSON file the admin review queue imports. Nothing it finds is public until an administrator approves it.

```
python scanner/scan.py scanner/sources.json --out scan.json --contact you@example.co.za
python import_providers.py scan.json        # then review under Admin > Import
```

`scanner/sources.json` is a list of `{provider: {name, type, city, province}, url, category, terms_reviewed}`. Copy `scanner/sources.example.json` to start.

What it does and does not do
- Fetches only the listed URLs (no crawling), obeys robots.txt and crawl-delay, waits 3 s between requests to a site, refuses private addresses, and skips any source with an empty `terms_reviewed`. Someone must read each site's terms first.
- Records only what the page states: title, price, duration, delivery mode, next future intake. Several different prices, mixed durations or modes are left blank and explained in the programme's notes with the page text it came from.
- Price date is the day the page was read. Accreditation is never recorded from a page; it is flagged for checking against the register.
- Group size, city and province per course are filled in by the reviewer.
- `--llm` (needs `ANTHROPIC_API_KEY`) asks a model to fill gaps; each answer is kept only if the page text contains it.
- Run it weekly with cron (Linux/Mac) or Task Scheduler (Windows).
- Tests: `python scanner/test_scanner.py` (local fixture pages, no internet needed).

Not built: re-scanning existing listings to refresh prices, and matching register entries to websites (the sources file is that list).

## SEO, speed and responsiveness

- **Set `SITE_URL`** (for example `SITE_URL=https://skillscompare.co.za`) before going live so canonical links, social previews and `sitemap.xml` use the real address.
- Every page has its own title and description, a canonical link, and Open Graph and Twitter tags (share image `static/img/og.png`).
- Course pages carry `Course` structured data. A price is included only when one is stated, and never for quote-only courses. The home page carries `Organization` and `WebSite` data with a search action.
- `/robots.txt` and `/sitemap.xml` are generated from the database. The sitemap lists the home, search, terms and privacy pages, every listed course and every approved provider.
- Only public pages are indexable. Filtered search results, compare, log-in, dashboards, enquiries, evidence files and the demo guide are `noindex` (meta tag and `X-Robots-Tag` header).
- HTML is gzip-compressed (about 24 KB down to 6 KB for the home page). Fonts are preloaded, and CSS, JS and fonts use versioned long-cache URLs. Behind a host or CDN, also enable compression for static files.
- Checked at 320, 375, 414, 768, 1024, 1280 and 1440 px: no horizontal scrolling, one `h1` per page, and axe (WCAG 2.1 A/AA and best-practice) reports 0 violations at 375 and 1280 px.
