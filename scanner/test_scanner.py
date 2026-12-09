import datetime as dt, http.server, json, os, sys, threading, unittest, functools
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE); sys.path.insert(0, os.path.dirname(HERE))
import scan
TODAY = dt.date(2026, 12, 9)

class Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a): pass

class T(unittest.TestCase):
    @classmethod
    def setUpClass(c):
        h = functools.partial(Quiet, directory=os.path.join(HERE, 'fixtures'))
        c.srv = http.server.ThreadingHTTPServer(('127.0.0.1', 0), h); c.base = f'http://127.0.0.1:{c.srv.server_port}'
        threading.Thread(target=c.srv.serve_forever, daemon=True).start()
    @classmethod
    def tearDownClass(c): c.srv.shutdown()
    def run_scan(self, srcs, **kw):
        return scan.scan(srcs, scan.Fetcher('t@example.com', 0, True), TODAY, log=lambda *_: None, **kw)
    def src(self, path, **o):
        d = {'provider': {'name': 'P ' + path, 'type': 'private', 'city': 'Sandton', 'province': 'Gauteng'}, 'url': f'{self.base}/{path}', 'terms_reviewed': 'KM 2026-12-09'}; d.update(o); return d
    def course(self, path, **kw):
        out, rep = self.run_scan([self.src(path)], **kw); return (out['providers'][0]['courses'][0] if out['providers'] else None), rep

    def test_clean(self):
        c, _ = self.course('clean.html')
        self.assertEqual((c['title'], c['price'], c['days'], c['mode'], c['starts'], c['price_unit'], c['price_updated']),
                         ('Project Management Essentials', 8500, 3, 'onsite', '2027-02-20', 'learner', '2026-12-09'))
        self.assertNotIn('accreditation', c); self.assertNotIn('999', c['notes'])   # nav text ignored
        self.assertIn('Nothing is recorded as accreditation', c['notes'])
    def test_messy_leaves_blank(self):
        c, _ = self.course('messy.html')
        for k in ('price', 'days', 'mode', 'starts'): self.assertNotIn(k, c)
        self.assertIn('several different amounts', c['notes'])
    def test_no_price_is_quote_only(self):
        c, _ = self.course('noprice.html'); self.assertNotIn('price', c); self.assertNotIn('price_updated', c); self.assertEqual((c['days'], c['mode']), (2, 'online'))
    def test_jsonld(self):
        c, _ = self.course('ld.html'); self.assertEqual((c['price'], c['mode'], c['days']), (3500, 'online', 2))
    def test_robots_blocks(self):
        c, rep = self.course('private/x.html'); self.assertIsNone(c); self.assertIn('robots.txt', rep[0][2])
    def test_404(self):
        c, rep = self.course('nope.html'); self.assertIsNone(c); self.assertEqual(rep[0][1], 'skipped')
    def test_terms_gate(self):
        out, rep = self.run_scan([self.src('clean.html', terms_reviewed='')]); self.assertEqual(out['providers'], []); self.assertIn('terms', rep[0][2])
    def test_private_blocked_by_default(self):
        out, rep = scan.scan([self.src('clean.html')], scan.Fetcher('t@x', 0, False), TODAY, log=lambda *_: None); self.assertEqual(out['providers'], [])
    def test_llm_guards(self):
        good = {'content': [{'text': json.dumps({'days': 2, 'mode': 'online', 'price_zar': 9999, 'starts': '2027-01-01', 'outcomes': 'Invented sentence.'})}]}
        c, _ = self.course('noprice.html', use_llm=True, llm_call=lambda p: good)
        self.assertNotIn('price', c); self.assertNotIn('starts', c); self.assertNotIn('outcomes', c); self.assertIn('dropped', c['notes'])
        q = {'content': [{'text': json.dumps({'outcomes': 'A two day virtual programme.'})}]}
        c, _ = self.course('noprice.html', use_llm=True, llm_call=lambda p: q); self.assertEqual(c['outcomes'], 'A two day virtual programme.')
        def boom(p): raise RuntimeError
        c, _ = self.course('noprice.html', use_llm=True, llm_call=boom); self.assertIn('heuristics only', c['notes'])
    def test_import_into_app(self):
        out, _ = self.run_scan([self.src('clean.html'), self.src('noprice.html'), self.src('ld.html')])
        sys.path.insert(0, os.path.dirname(HERE)); import app, tempfile
        app.DB = os.path.join(tempfile.mkdtemp(), 't.db')
        app.seed_db(app.DB, app.CONSENT); app.migrate()
        with app.app.test_request_context():
            r = app.import_records(json.dumps(out))
        print('import result:', r)
        import sqlite3; con = sqlite3.connect(app.DB); base = 0
        self.assertEqual(con.execute("select count(*) from staging where status='pending' and org_name like 'P %'").fetchone()[0], 3)
        self.assertEqual(con.execute("select count(*) from orgs where name like 'P %'").fetchone()[0], 0)   # nothing public
if __name__ == '__main__': unittest.main(verbosity=1)
