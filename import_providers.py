"""Load scanned provider records into the admin review queue.

    python import_providers.py sample_data/providers_scan.json

Nothing is published by this script. An administrator approves, corrects or rejects each
record in the admin dashboard (Public-source imports)."""
import sys
import app as sc

if len(sys.argv) != 2:
    sys.exit(__doc__)
with sc.app.test_request_context():
    added, problems = sc.import_records(open(sys.argv[1], encoding='utf-8').read())
print(f'{added} record(s) added to the review queue.')
for p in problems:
    print('  skipped:', p)
