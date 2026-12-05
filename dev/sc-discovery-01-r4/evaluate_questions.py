"""SC-DISCOVERY-01 R4: question-only evaluation on hand-written research questions (synthetic; no project data).

    python dev/sc-discovery-01-r4/evaluate_questions.py --library http://localhost:18487 [--review review.md] [--set K=V ...]

Each question in questions.json is labelled, before results were seen, with the Library field and the acceptable
series. Measures, over the 8 suggestions per question:
- field precision (P@3 and P@8);
- series precision (P@8);
- the share of questions with an on-series result in the top 3;
- MRR of the first on-series result;
- empty lists;
- explanation accuracy.

--set overrides module constants for experiments (e.g. --set ANCHOR_WEIGHT=0.8).
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / 'backend'))
from app import project_discovery as pd  # noqa: E402


def package(question: str, refs=()) -> dict:
    items = [{'key': f'k{p.post_id}', 'title': p.title, 'url': p.url,
              'provenance': {'libraryRecordId': p.record_id}} for p in refs]
    return {'project': {'objects': [
        {'id': 'citation-collection', 'type': 'citation-collection',
         'collection': {'schema': 'sc-citation-collection/1.0', 'items': items}},
        {'id': 'research-project-profile', 'type': 'research-project-profile',
         'profile': {'schema': 'sc-research-project-profile/1.0', 'researchQuestion': question, 'objectives': []}}]}}


def explanation_ok(cat, result) -> tuple[int, int]:
    t = cat.publications[pd._post_id(result['recordId'])]
    ok = total = 0
    for reason in result['reasons']:
        basis = reason['basis'].get('via') or reason['basis']
        seed = cat.publications.get(pd._post_id(basis.get('recordId') or ''))
        for c in reason['codes']:
            total += 1
            ok += bool({
                'same_series': c.get('series') == t.series and (seed is None or seed.series == t.series),
                'same_field': c.get('field') == t.field and (seed is None or seed.field == t.field),
                'shared_tags': seed is not None and set(c.get('tags', [])) <= set(t.tags) & set(seed.tags),
                'similar_text': seed is not None and set(c.get('terms', [])) <= set(pd.terms(t.title)) & set(pd.terms(seed.title)),
                'context_terms': all(x in t.vector for x in c.get('terms', [])),
                'topic_field': c.get('field') == t.field, 'topic_series': c.get('series') == t.series,
                'topic_tag': set(c.get('tags', [])) <= set(t.tags),
            }.get(c['code'], False))
    return ok, total


def run(cat, questions) -> tuple[dict, list]:
    rows, review, ok, total = [], [], 0, 0
    for item in questions:
        out = pd.suggest(cat, package(item['q']), {'useQuestion': True})['results']
        pubs = [cat.publications[pd._post_id(r['recordId'])] for r in out]
        on_series = [p.series in item['series'] for p in pubs]
        first = next((i for i, x in enumerate(on_series) if x), None)
        rows.append({'n': len(pubs), 'field3': sum(p.field == item['field'] for p in pubs[:3]),
                     'n3': len(pubs[:3]), 'field8': sum(p.field == item['field'] for p in pubs),
                     'series8': sum(on_series), 'top3': first is not None and first < 3,
                     'rr': 0 if first is None else 1 / (first + 1)})
        for r in out:
            a, b = explanation_ok(cat, r)
            ok, total = ok + a, total + b
        review.append((item, out, pubs))
    n = sum(r['n'] for r in rows) or 1
    return {'questions': len(rows), 'mean_results': round(statistics.mean(r['n'] for r in rows), 2),
            'empty_lists': sum(r['n'] == 0 for r in rows),
            'field_p_at_3': round(sum(r['field3'] for r in rows) / (sum(r['n3'] for r in rows) or 1), 3),
            'field_p_at_8': round(sum(r['field8'] for r in rows) / n, 3),
            'series_p_at_8': round(sum(r['series8'] for r in rows) / n, 3),
            'on_series_in_top3': round(sum(r['top3'] for r in rows) / len(rows), 3),
            'series_mrr': round(statistics.mean(r['rr'] for r in rows), 3),
            'explanations_verified': f'{ok}/{total}'}, review


def workflow(cat, questions, rounds: int = 5) -> dict:
    """Simulated research loop: start from the question; each round the researcher adds the highest-ranked
    on-series suggestion (oracle = the labelled series) and selects all added references plus the question."""
    accepted, ranks, stalls = [], [], 0
    for item in questions:
        refs = []
        for _ in range(rounds):
            ctx = {'useQuestion': True, 'references': [p.record_id for p in refs]}
            out = pd.suggest(cat, package(item['q'], refs), ctx)['results']
            hit = next(((i, r) for i, r in enumerate(out)
                        if cat.publications[pd._post_id(r['recordId'])].series in item['series']), None)
            if hit is None:
                stalls += 1
                break
            ranks.append(hit[0] + 1)
            refs.append(cat.publications[pd._post_id(hit[1]['recordId'])])
        accepted.append(len(refs))
    return {'rounds': rounds, 'mean_references_collected': round(statistics.mean(accepted), 2),
            'questions_reaching_all_rounds': sum(a == rounds for a in accepted),
            'stalled': stalls, 'mean_rank_of_accepted': round(statistics.mean(ranks), 2) if ranks else None,
            'accepted_at_rank_1': round(sum(r == 1 for r in ranks) / (len(ranks) or 1), 3)}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--library', default='http://localhost:18487')
    ap.add_argument('--questions', default=str(HERE / 'questions.json'))
    ap.add_argument('--review')
    ap.add_argument('--set', action='append', default=[])
    ap.add_argument('--workflow', action='store_true')
    args = ap.parse_args()
    for kv in args.set:
        k, v = kv.split('=', 1)
        setattr(pd, k, type(getattr(pd, k))(v))
    cat = pd.parse_manifest(json.loads(urllib.request.urlopen(args.library + pd.MANIFEST_PATH, timeout=60).read()))
    questions = json.loads(Path(args.questions).read_text())['questions']
    summary, review = run(cat, questions)
    if args.workflow:
        summary['workflow'] = workflow(cat, questions)
    print(json.dumps(summary, indent=1))
    if args.review:
        lines = ['# R4 question-only review sheet', '',
                 'Rate each suggestion: R = relevant, P = partly relevant, N = not relevant, M = misleading explanation.', '']
        for item, out, pubs in review:
            lines += [f"## {item['q']}", f"Expected: {item['field']} / {', '.join(item['series'])}", '',
                      '| # | Suggestion | Field · series | Why (first reason) | Rating |', '|---|---|---|---|---|']
            for r, p in zip(out, pubs):
                why = r['reasons'][0]
                basis = why['basis'].get('via', {}).get('title') or why['basis'].get('label', '')
                codes = '; '.join(c['code'] + ': ' + ', '.join(c.get('terms') or c.get('tags') or [c.get('series') or c.get('field') or ''])
                                  for c in why['codes'])
                lines.append(f"| {r['rank']} | {p.title} | {p.field} · {p.series} | {basis}: {codes} | |")
            lines.append('')
        Path(args.review).write_text('\n'.join(lines))
    return 0


if __name__ == '__main__':
    sys.exit(main())
