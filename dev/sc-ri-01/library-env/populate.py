"""SC-RI-01 disposable Library integration environment: populate `library_citations` with the Library's own producer.

    DATABASE_URL=postgresql://...disposable... python populate.py --library-backend <Library checkout>/library-backend \
        [--site-host sustainablecatalyst.com] [--limit N]

Runs the B1-B3 producer (`publication_reference_extraction.ingest_publication_references`, Library #33, through
`citation_graph.upsert_citation`) for every published public post in the DISPOSABLE database, fetching each page's
HTML from its canonical URL (the local development WordPress). Refuses any database that is not on localhost.
Nothing here is used in production; the database is thrown away by `env.sh down`.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.request
from urllib.parse import urlsplit

ap = argparse.ArgumentParser()
ap.add_argument('--library-backend', required=True)
ap.add_argument('--site-host', action='append', default=['sustainablecatalyst.com'])
ap.add_argument('--limit', type=int, default=0)
args = ap.parse_args()

url = os.environ.get('DATABASE_URL', '')
if urlsplit(url).hostname not in ('127.0.0.1', 'localhost'):
    sys.exit('Refusing: DATABASE_URL must point at the local disposable database.')
sys.path.insert(0, args.library_backend)

from app.db import get_pool  # noqa: E402
from app.publication_reference_extraction import ingest_publication_references  # noqa: E402

with get_pool().connection() as conn, conn.cursor() as cur:
    cur.execute("SELECT record_id, canonical_url FROM library_records WHERE source_key='wordpress-main' "
                "AND publication_status='published' AND visibility='public' AND object_type='post' ORDER BY record_id")
    records = [(r['record_id'], r['canonical_url']) if isinstance(r, dict) else tuple(r) for r in cur.fetchall()]
paths = {urlsplit(u).path.rstrip('/') + '/': rid for rid, u in records}
hosts = set(args.site_host) | {urlsplit(records[0][1]).hostname}
totals = {'pages': 0, 'written': 0, 'failed': 0, 'cites': 0}
t0 = time.time()
for rid, page_url in records[:args.limit or None]:
    try:
        html = urllib.request.urlopen(page_url, timeout=30).read().decode('utf-8', 'replace')
        r = ingest_publication_references(rid, page_url, html, site_hosts=hosts, publication_paths=paths, dry_run=False)
        totals['pages'] += 1
        totals['written'] += r['written']
    except Exception as exc:  # noqa: BLE001 - report and continue; the environment is disposable
        totals['failed'] += 1
        print(f'{rid}: {type(exc).__name__}: {exc}'[:300], file=sys.stderr)
with get_pool().connection() as conn, conn.cursor() as cur:
    cur.execute("SELECT relation_type, count(*) FROM library_citations GROUP BY 1")
    totals['by_relation'] = {(r['relation_type'] if isinstance(r, dict) else r[0]): (r['count'] if isinstance(r, dict) else r[1]) for r in cur.fetchall()}
totals['seconds'] = round(time.time() - t0, 1)
print(json.dumps(totals))
