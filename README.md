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

## Demo accounts (password `demo1234`)
| Role | Email | Can |
|---|---|---|
| Employer | employer@demo.co.za | search, compare, enquire, view and withdraw own enquiries |
| Provider | provider@demo.co.za | add/edit/hide courses, submit credential evidence, see leads (Highveld Project Academy) |
| Admin | admin@demo.co.za | approve providers and listings, record verification, view audit trail |

## Sample journey
Open `/guide` (also "How to use this" in the menu) for the scripted walkthrough with deep links. In short: search "project management", Johannesburg, 25 learners. Expect 5 results (3 priced, 2 Request Quote). Compare up to three, enquire with POPIA consent, then log in as the provider to see the lead and as admin to approve a listing and change verification.

## Trust rules kept in the code
- "Verified" shows only when an admin recorded authority, method and date checked.
- Quote-only courses store no price and show Request Quote.
- Editing a live course returns it to moderation; providers can never list themselves.
- Lowest-price sort is labelled as not a quality measure. Plan labels never affect ranking.
- Withdrawing consent removes the contact details from the provider's lead list.

## Project structure
    app.py               routes, trust logic (creds, cost), matching, audit, auth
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
