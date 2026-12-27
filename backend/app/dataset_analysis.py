"""SC-AUTHOR-01 / AUTHOR-02B: from a typed dataset revision to an analysis the manuscript can cite.

No new compute engine, notebook format or output registry. The Studio writes an ordinary Workspace notebook
(``sc-workspace-notebook/3.0``) in the project with two cells bound to one exact dataset revision:

* ``summary`` — ``workspace.compute.describe`` (pandas) on the two declared columns: count, missing, mean, sd, quartiles;
* ``figure`` — ``workspace.compute.transform`` selecting and sorting the same columns: the records the figure plots.

It compiles and dispatches them through the existing notebook execution plan. The existing worker executes them,
writes the result artifacts and receipts, and the existing run verification marks them executed-verified. Registration
of the figure and table goes through SC-OUTPUT (``/scientific-outputs/.../register``), which re-verifies the run, and
insertion through the existing Insert → Scientific output flow.

Units, missing-value treatment and the dataset's rights come from the dataset revision (AUTHOR-02A mapping). A newer
dataset or workbook revision marks the analysis as stale; nothing is re-run or replaced automatically.
"""
import hashlib
import json
from copy import deepcopy
from datetime import datetime, timezone
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

REGISTRY_TYPE = 'dataset-analysis-registry'
SCHEMA = 'sc-dataset-analysis/1.0'
DESCRIBE = 'workspace.compute.describe'
TRANSFORM = 'workspace.compute.transform'


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def notebook_document(ds, x: dict, y: dict, title: str) -> dict:
    bound = {'datasetId': ds.dataset_id, 'datasetRevision': ds.revision, 'format': 'json-records',
             'artifactSha256': ds.artifact_sha256}
    policy = (ds.schema_json or {}).get('missingPolicy') or 'Blank cells and declared tokens are null; no imputation.'
    method = (f"Dataset `{ds.dataset_id}` revision {ds.revision} (SHA-256 {ds.artifact_sha256[:12]}), "
              f"{(ds.schema_json or {}).get('rowCount', '?')} rows. Columns: `{x['name']}` ({x['unit']}) and "
              f"`{y['name']}` ({y['unit']}). Missing values: {policy} Descriptive statistics use non-missing values "
              f"only (sample standard deviation, ddof = 1); the figure plots each row as recorded, sorted by "
              f"`{x['name']}`. No model is fitted.")
    return {'schema': 'sc-workspace-notebook/3.0', 'title': title, 'cells': [
        {'id': 'method', 'type': 'markdown', 'source': method},
        {'id': 'summary', 'type': 'code', 'language': 'python',
         'source': f"describe(rows, columns=[{x['name']!r}, {y['name']!r}])  # pandas, Workspace compute",
         'execution': {'operation': DESCRIBE, 'maxAttempts': 1,
                       'payload': {'datasetInput': bound, 'columns': [x['name'], y['name']]}}},
        {'id': 'figure', 'type': 'code', 'language': 'python',
         'source': f"transform(rows, select=[{x['name']!r}, {y['name']!r}], sort={x['name']!r})  # pandas, Workspace compute",
         'execution': {'operation': TRANSFORM, 'maxAttempts': 1,
                       'payload': {'datasetInput': bound, 'select': [x['name'], y['name']],
                                   'sort': [{'column': x['name'], 'direction': 'asc'}]}}},
    ]}


def build_router(deps: dict) -> APIRouter:
    """``deps``: subject, write, project, locked_project, store, session, headers, workbooks (registry reader)."""
    from . import compute
    from .notebook_orchestration import create_plan, dispatch_plan, get_plan
    from .object_store import get_artifact, read_artifact_content
    from .registry import get_dataset, get_dataset_revision
    from .repository import get_notebook, store_notebook
    from .schemas import NotebookExecutionPlanRequest, NotebookStoreRequest

    router = APIRouter(prefix='/analyses', tags=['Dataset analyses'])
    H = deps['headers']

    class Column(BaseModel):
        model_config = ConfigDict(extra='forbid')
        name: str = Field(pattern=r'^[A-Za-z_][A-Za-z0-9_]{0,63}$')

    class Start(BaseModel):
        model_config = ConfigDict(extra='forbid')
        datasetId: str = Field(min_length=3, max_length=160)
        datasetRevision: int = Field(ge=1)
        x: Column
        y: Column
        title: str = Field(min_length=8, max_length=200)
        expectedProjectRevision: int = Field(ge=1)

    def registry_of(package):
        for obj in package.get('project', {}).get('objects', []):
            if isinstance(obj, dict) and obj.get('type') == REGISTRY_TYPE and (obj.get('registry') or {}).get('schema') == SCHEMA:
                return deepcopy(obj['registry'])
        return {'schema': SCHEMA, 'analyses': []}

    def save(db, owner, row, reg, operation):
        project = deepcopy(row.package['project'])
        project['objects'] = [o for o in project.get('objects', []) if not (isinstance(o, dict) and o.get('type') == REGISTRY_TYPE)]
        project['objects'].append({'id': REGISTRY_TYPE, 'type': REGISTRY_TYPE, 'registry': reg})
        return deps['store'](db, owner, row, project, operation)

    def column(ds, name):
        spec = next((c for c in (ds.schema_json or {}).get('columns', []) if c.get('name') == name), None)
        if spec is None:
            raise HTTPException(422, f'Column {name!r} is not in dataset revision {ds.revision}.')
        if spec.get('type') not in ('number', 'integer') or not spec.get('unit'):
            raise HTTPException(422, f'Column {name!r} must be numeric with a declared unit.')
        return {'name': name, 'unit': spec['unit'], 'type': spec['type'], 'role': spec.get('role', 'raw'),
                'missing': (((ds.schema_json or {}).get('columnStats') or {}).get(name) or {}).get('missing', 0)}

    def result_of(db, owner, step):
        """The verified result of one executed step: receipt → artifact, re-hashed."""
        if step.get('state') != 'succeeded' or not step.get('jobId'):
            return None
        receipt = compute.get_compute_receipt(db, owner, f"compute-receipt-{step['jobId']}")
        if receipt is None:
            return None
        art = get_artifact(db, owner, receipt.result_artifact_id)
        if art is None or art.sha256 != receipt.result_sha256:
            return {'integrity': 'failed'}
        raw = read_artifact_content(art)
        if hashlib.sha256(raw).hexdigest() != receipt.result_sha256:
            return {'integrity': 'failed'}
        env = json.loads(raw)
        return {'integrity': 'verified', 'runId': step.get('runId'), 'resultSha256': receipt.result_sha256,
                'engine': f"{env.get('engine')} {env.get('engineVersion')}", 'result': env.get('result'),
                'inputLineage': (receipt.metadata_json or {}).get('inputLineage')}

    def staleness(db, owner, package, a):
        notes = []
        head = get_dataset(db, owner, a['datasetId'])
        if head is not None and head.revision > a['datasetRevision']:
            notes.append(f"Dataset {a['datasetId']} is now at revision {head.revision}; this analysis used revision "
                         f"{a['datasetRevision']}. It was not re-run.")
        wb = a.get('workbook')
        if wb:
            reg = deps['workbooks'](package)
            w = next((x for x in reg.get('workbooks', []) if x['workbookId'] == wb['workbookId']), None)
            if w and w['revisions'][-1]['revision'] > wb['workbookRevision']:
                notes.append(f"Workbook “{w['title']}” is now at revision {w['revisions'][-1]['revision']}; the dataset "
                             f"was made from revision {wb['workbookRevision']}. Register the dataset again and start a "
                             'new analysis to update.')
        return notes

    def view(db, owner, package, a):
        plan = get_plan(db, owner, a['planId'])
        steps = {s['cellId']: s for s in (plan.steps_json if plan is not None else [])}
        summary, figure = (result_of(db, owner, steps[c]) if c in steps else None for c in ('summary', 'figure'))
        stats = None
        if summary and summary.get('integrity') == 'verified':
            cols = (summary['result'] or {}).get('columns') or {}
            stats = {k: {'unit': a['columns'][k]['unit'], **{m: v for m, v in cols.get(k, {}).items() if m != 'numeric'},
                         **(cols.get(k, {}).get('numeric') or {})} for k in a['columns']}
        return {**a, 'planStatus': plan.status if plan is not None else 'missing',
                'steps': {k: {'state': s.get('state'), 'runId': s.get('runId')} for k, s in steps.items()},
                'statistics': stats, 'summaryRun': {k: v for k, v in (summary or {}).items() if k != 'result'} or None,
                'figureRun': {k: v for k, v in (figure or {}).items() if k != 'result'} or None,
                'figureRows': (figure or {}).get('result', {}).get('rowCount') if figure and figure.get('integrity') == 'verified' else None,
                'ready': bool(figure and figure.get('integrity') == 'verified' and stats),
                'stale': staleness(db, owner, package, a)}

    @router.get('/projects/{project_id}')
    def list_analyses(project_id: str, request: Request):
        owner = deps['subject'](request)
        with deps['session']() as db:
            row = deps['project'](db, owner, project_id)
            reg = registry_of(row.package)
            return JSONResponse({'analyses': [view(db, owner, row.package, a) for a in reg['analyses']],
                                 'projectRevision': row.revision}, headers=H)

    @router.post('/projects/{project_id}', status_code=201)
    def start(project_id: str, body: Start, request: Request):
        owner = deps['subject'](request); deps['write'](request)
        if body.x.name == body.y.name:
            raise HTTPException(422, 'Choose two different columns.')
        with deps['session']() as db:
            row = deps['locked_project'](db, owner, project_id)
            if row.revision != body.expectedProjectRevision:
                raise HTTPException(409, 'Workspace project changed. Reload before starting an analysis.')
            ds = get_dataset_revision(db, owner, body.datasetId, body.datasetRevision)
            if ds is None or ds.project_id != project_id:
                raise HTTPException(404, 'Dataset revision not found in this project.')
            if ds.source_kind != 'artifact' or not ds.artifact_sha256:
                raise HTTPException(409, 'Only byte-pinned dataset revisions can be analysed.')
            x, y = column(ds, body.x.name), column(ds, body.y.name)
            reg = registry_of(row.package)
            key = hashlib.sha256(f'{project_id}|{ds.dataset_id}|{ds.revision}|{x["name"]}|{y["name"]}'.encode()).hexdigest()[:20]
            existing = next((a for a in reg['analyses'] if a['analysisId'] == 'analysis-' + key), None)
            if existing is not None:
                return JSONResponse({'analysis': view(db, owner, row.package, existing), 'replayed': True,
                                     'projectRevision': row.revision}, headers=H)
            notebook_id = 'nb-analysis-' + key
            doc = notebook_document(ds, x, y, body.title.strip())
            current = get_notebook(db, owner, notebook_id)
            nb, _ = store_notebook(db, owner, NotebookStoreRequest.model_validate({
                'schema': 'sc-workspace-notebook-sync-push/1.0', 'sourceNotebookId': notebook_id,
                'sourceProjectId': project_id, 'notebookTitle': body.title.strip(),
                'expectedRevision': current.revision if current is not None else 0, 'operationId': uuid4().hex,
                'notebook': doc}))
            plan = create_plan(db, owner, NotebookExecutionPlanRequest.model_validate({
                'schema': 'sc-workspace-notebook-execution-plan-request/1.0', 'notebookId': notebook_id,
                'expectedNotebookRevision': nb.revision, 'selectedCellIds': ['summary', 'figure']}))
            plan = dispatch_plan(db, owner, plan.plan_id, 'author02b-' + key, 'owner-requested-analysis')
            lineage = ds.lineage_json or {}
            a = {'analysisId': 'analysis-' + key, 'title': body.title.strip(), 'createdAt': _now(),
                 'notebookId': notebook_id, 'notebookRevision': nb.revision, 'planId': plan.plan_id,
                 'datasetId': ds.dataset_id, 'datasetRevision': ds.revision, 'datasetSha256': ds.artifact_sha256,
                 'datasetName': ds.name, 'rights': (ds.metadata_json or {}).get('rights'),
                 'columns': {x['name']: x, y['name']: y}, 'x': x['name'], 'y': y['name'],
                 'operations': [DESCRIBE, TRANSFORM],
                 **({'workbook': {'workbookId': lineage['workbookId'], 'workbookRevision': lineage['workbookRevision'],
                                  'sheet': lineage.get('sheet'), 'range': lineage.get('range')}}
                    if lineage.get('workbookId') else {})}
            reg['analyses'].append(a)
            row = save(db, owner, row, reg, 'dataset-analysis-' + uuid4().hex)
            return JSONResponse({'analysis': view(db, owner, row.package, a), 'replayed': False,
                                 'projectRevision': row.revision}, status_code=201, headers=H)

    return router
