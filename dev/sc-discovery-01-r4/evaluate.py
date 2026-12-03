"""SC-DISCOVERY-01 R4 offline evaluation on synthetic projects (no Workspace data, no visitor data).

    python dev/sc-discovery-01-r4/evaluate.py --library http://localhost:18487 --out r4-eval.json

Synthetic projects are made from the Library's own series: two publications of a series are the project's
references, the rest of the series is held out. Measures recall of held-out series members, relatedness, diversity,
coverage, duplicates and explanation accuracy (every reason re-checked against the catalogue), and compares with
a single-reference baseline (the Library engine's own related list for the first reference).
"""
from __future__ import annotations

import argparse
import json
import random
import statistics
import sys
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'backend'))
from app import project_discovery as pd  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument('--library', default='http://localhost:18487')
ap.add_argument('--out', default='r4-eval.json')
ap.add_argument('--projects', type=int, default=120)
args = ap.parse_args()

cat = pd.parse_manifest(json.loads(urllib.request.urlopen(args.library + pd.MANIFEST_PATH, timeout=60).read()))
by_series: dict[str, list[int]] = {}
for pub in cat.publications.values():
    if pub.series:
        by_series.setdefault(pub.series, []).append(pub.post_id)
rng = random.Random(20261203)
eligible = sorted(s for s, ids in by_series.items() if len(ids) >= 6)
chosen = rng.sample(eligible, min(args.projects, len(eligible)))


def package(ref_ids, question='', objectives=()):
    items = [{'key': f'k{i}', 'title': cat.publications[i].title, 'url': cat.publications[i].url,
              'provenance': {'libraryRecordId': cat.publications[i].record_id}} for i in ref_ids]
    return {'project': {'objects': [
        {'id': 'citation-collection', 'type': 'citation-collection',
         'collection': {'schema': 'sc-citation-collection/1.0', 'items': items}},
        {'id': 'research-project-profile', 'type': 'research-project-profile',
         'profile': {'schema': 'sc-research-project-profile/1.0', 'researchQuestion': question,
                     'objectives': list(objectives)}}]}}


def verify(result, seeds) -> tuple[int, int]:
    ok = total = 0
    t = cat.publications[pd._post_id(result['recordId'])]
    for reason in result['reasons']:
        basis = reason['basis'].get('via') or reason['basis']  # anchor-expanded reasons cite the anchor
        seed = cat.publications.get(pd._post_id(basis.get('recordId') or ''))
        for c in reason['codes']:
            total += 1
            good = {
                'same_series': c.get('series') == t.series and (seed is None or seed.series == t.series),
                'same_field': c.get('field') == t.field and (seed is None or seed.field == t.field),
                'shared_tags': seed is not None and set(c.get('tags', [])) <= set(t.tags) & set(seed.tags),
                'similar_text': seed is not None and set(c.get('terms', [])) <= set(pd.terms(t.title)) & set(pd.terms(seed.title)),
                'context_terms': all(x in t.vector for x in c.get('terms', [])),
                'topic_field': c.get('field') == t.field, 'topic_series': c.get('series') == t.series,
                'topic_tag': set(c.get('tags', [])) <= set(t.tags),
            }.get(c['code'], False)
            ok += bool(good)
    return ok, total


rows, base_rows, timings, verified, reasons_total, reached, base_reached = [], [], [], 0, 0, set(), set()
for series in chosen:
    ids = sorted(by_series[series])
    refs = rng.sample(ids, 2)
    held = set(ids) - set(refs)
    pkg = package(refs)
    ctx = {'references': [cat.publications[i].record_id for i in refs]}
    t0 = time.perf_counter()
    out = pd.suggest(cat, pkg, ctx)['results']
    timings.append((time.perf_counter() - t0) * 1000)
    got = [pd._post_id(r['recordId']) for r in out]
    reached.update(got)
    for r in out:
        a, b = verify(r, refs)
        verified += a
        reasons_total += b
    seed_tags = set(cat.publications[refs[0]].tags) | set(cat.publications[refs[1]].tags)
    fields = {cat.publications[i].field for i in refs}

    def stats(lst):
        pubs = [cat.publications[i] for i in lst]
        return {'n': len(lst), 'held_out_hits': len(set(lst) & held),
                'connected': sum(1 for p in pubs if p.series == series or set(p.tags) & seed_tags),
                'cross_field': sum(1 for p in pubs if p.field not in fields),
                'series': len({p.series for p in pubs}), 'dupes': len(lst) - len(set(lst)),
                'refs_included': len(set(lst) & set(refs))}
    rows.append(stats(got))
    base = [t for t, _, _ in cat.related.get(refs[0], [])][:pd.LIMIT]
    base = [b for b in base if b != refs[1]]
    base_reached.update(base)
    base_rows.append(stats(base))


def summary(rs):
    n = sum(r['n'] for r in rs) or 1
    return {'mean_results': round(statistics.mean(r['n'] for r in rs), 2),
            'held_out_recall_at_8': round(sum(r['held_out_hits'] for r in rs) /
                                          sum(len(by_series[s]) - 2 for s in chosen), 3),
            'held_out_hits_per_list': round(statistics.mean(r['held_out_hits'] for r in rs), 2),
            'connected_share': round(sum(r['connected'] for r in rs) / n, 3),
            'cross_field_share': round(sum(r['cross_field'] for r in rs) / n, 3),
            'distinct_series_per_list': round(statistics.mean(r['series'] for r in rs), 2),
            'duplicates': sum(r['dupes'] for r in rs), 'references_suggested_back': sum(r['refs_included'] for r in rs),
            'empty_lists': sum(1 for r in rs if r['n'] == 0)}


# Question only: a held-out series member's title stands in for the research question (no references). The probe is
# removed from the catalogue first (leave-one-out), so it can neither be suggested nor act as an anchor.
def without(c, probe):
    return pd.Catalogue(c.fingerprint, c.scoring_version, {k: v for k, v in c.publications.items() if k != probe},
                        {k: [x for x in v if x[0] != probe] for k, v in c.related.items() if k != probe}, c.idf,
                        {t: [x for x in v if x != probe] for t, v in c.postings.items()}, c.fields, c.series)


def question_only(anchor_max):
    saved, pd.ANCHOR_MAX = pd.ANCHOR_MAX, anchor_max
    q_rng, rows_, times_, ok_, tot_ = random.Random(20261204), [], [], 0, 0
    for series in chosen:
        probe = q_rng.choice(sorted(by_series[series]))
        p = cat.publications[probe]
        c = without(cat, probe)
        t0 = time.perf_counter()
        out = pd.suggest(c, package([], question=p.title), {'useQuestion': True})['results']
        times_.append((time.perf_counter() - t0) * 1000)
        for r in out:
            a, b = verify(r, [])
            ok_, tot_ = ok_ + a, tot_ + b
        got = [cat.publications[pd._post_id(r['recordId'])] for r in out]
        rows_.append({'n': len(got), 'same_series': sum(1 for g in got if g.series == series),
                      'same_field': sum(1 for g in got if g.field == p.field),
                      'shared_tag': sum(1 for g in got if set(g.tags) & set(p.tags))})
    pd.ANCHOR_MAX = saved
    qn = sum(r['n'] for r in rows_) or 1
    return {'mean_results': round(statistics.mean(r['n'] for r in rows_), 2),
            'empty_lists': sum(1 for r in rows_ if r['n'] == 0),
            'same_series_hits_per_list': round(statistics.mean(r['same_series'] for r in rows_), 2),
            'same_series_share': round(sum(r['same_series'] for r in rows_) / qn, 3),
            'same_field_share': round(sum(r['same_field'] for r in rows_) / qn, 3),
            'shared_tag_share': round(sum(r['shared_tag'] for r in rows_) / qn, 3),
            'explanations_verified': f'{ok_}/{tot_}',
            'suggest_ms_p95': round(sorted(times_)[int(0.95 * len(times_)) - 1], 2)}


question_only_report = {'anchors_off': question_only(0), 'anchors_on': question_only(pd.ANCHOR_MAX)}

report = {'question_only_leave_one_out': question_only_report, 'schema': 'sc-discovery-r4-eval/1.0', 'catalogue_fingerprint': cat.fingerprint,
          'synthetic_projects': len(chosen), 'references_per_project': 2,
          'r4_two_references': summary(rows), 'baseline_one_reference': summary(base_rows),
          'coverage_distinct_records': {'r4': len(reached), 'baseline': len(base_reached)},
          'explanations_verified': f'{verified}/{reasons_total}',
          'suggest_ms': {'p50': round(statistics.median(timings), 2),
                         'p95': round(sorted(timings)[int(0.95 * len(timings)) - 1], 2)}}
Path(args.out).write_text(json.dumps(report, indent=1))
print(json.dumps(report, indent=1))
