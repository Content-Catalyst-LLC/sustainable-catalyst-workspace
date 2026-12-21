// SC-AUTHOR-01 / AUTHOR-02B: analyse a dataset revision with the existing Workspace runtime and register the result
// through SC-OUTPUT. The Studio only composes requests: the notebook, its execution, verification, registration and
// insertion are the existing Workspace contracts. Nothing is re-run or replaced when the data changes.
const AN={list:[],timer:null};
function anEl(tag,text,cls){const n=document.createElement(tag);if(text!==undefined&&text!==null)n.textContent=String(text);if(cls)n.className=cls;return n}
function anPath(s){return pub+'/analyses/projects/'+encodeURIComponent(state.project)+s}
function anFmt(v){return v===null||v===undefined?'—':(typeof v==='number'?(Number.isInteger(v)?String(v):v.toPrecision(6).replace(/\.?0+$/,'')):String(v))}
E('anOpen').onclick=run(async()=>{const p=E('anPanel');p.hidden=!p.hidden;E('anOpen').setAttribute('aria-expanded',String(!p.hidden));if(!p.hidden)await anLoad()});
E('projects').addEventListener('change',run(async()=>{if(!E('anPanel').hidden)await anLoad()}));
async function anDatasets(){
 const r=await api(wbPath(''));const out=[];
 for(const w of r.workbooks)for(const d of w.datasets)out.push({...d,workbookTitle:w.title});
 return out;
}
async function anLoad(){
 if(!state.project){E('anBody').replaceChildren(anEl('div','Choose a research project first.','empty'));return}
 const [list,datasets]=await Promise.all([api(anPath('')),anDatasets()]);AN.list=list.analyses;
 const box=E('anBody');box.replaceChildren();
 // start
 const start=anEl('div',null,'asset-row');
 if(!datasets.length)start.append(anEl('span','No datasets yet. In Workbooks, make a dataset from a range first.','minor'));
 else{
  const ds=anEl('select');ds.setAttribute('aria-label','Dataset revision');
  for(const d of datasets){const o=anEl('option',d.name+' · r'+d.datasetRevision+' · '+d.sheet+'!'+d.range+' ('+d.workbookTitle+' r'+d.workbookRevision+')');o.value=d.datasetId+'@'+d.datasetRevision;ds.append(o)}
  const x=anEl('input');x.placeholder='x column (e.g. rate)';x.maxLength=64;x.setAttribute('aria-label','x column');
  const y=anEl('input');y.placeholder='y column (e.g. removal)';y.maxLength=64;y.setAttribute('aria-label','y column');
  const t=anEl('input');t.placeholder='Analysis title';t.maxLength=200;t.setAttribute('aria-label','Analysis title');
  const go=anEl('button','Run analysis','primary');go.type='button';
  go.onclick=run(async()=>{const [id,rev]=ds.value.split('@');if(!x.value.trim()||!y.value.trim()||t.value.trim().length<8)throw Error('Choose two numeric columns and a title of at least 8 characters.');
   go.disabled=true;try{const r=await wbApi(anPath(''),{datasetId:id,datasetRevision:+rev,x:{name:x.value.trim()},y:{name:y.value.trim()},title:t.value.trim(),expectedProjectRevision:await wbProjRev()});
    status(r.replayed?'This analysis already exists for that dataset revision; it was not run again.':'Analysis submitted to the Workspace runtime (notebook '+r.analysis.notebookId+').');await anLoad()}finally{go.disabled=false}});
  start.append(ds,x,y,t,go);
 }
 box.append(start,anEl('p','Runs descriptive statistics and the plotted records with the existing Workspace compute runtime, as a notebook in this project (open it in Notebook Desk). Units and missing-value rules come from the dataset revision. Results are a computation, not a scientific conclusion.','minor'));
 for(const a of AN.list)box.append(anCard(a));
 clearTimeout(AN.timer);if(AN.list.some(a=>a.planStatus==='running'||a.planStatus==='queued'))AN.timer=setTimeout(run(anLoad),4000);
}
function anCard(a){
 const c=anEl('div',null,'an-card');
 c.append(anEl('strong',a.title),anEl('div','Dataset '+a.datasetName+' ('+a.datasetId+' r'+a.datasetRevision+', SHA-256 '+a.datasetSha256.slice(0,12)+')'+(a.workbook?' · from '+a.workbook.sheet+'!'+a.workbook.range+' of workbook r'+a.workbook.workbookRevision:'')+' · notebook '+a.notebookId+' r'+a.notebookRevision,'minor'));
 const st=anEl('div',null,'minor');st.append('Run: '+a.planStatus+(a.summaryRun?' · statistics '+a.summaryRun.integrity+' ('+a.summaryRun.engine+', input '+a.summaryRun.inputLineage+')':'')+(a.figureRun?' · plotted records '+a.figureRun.integrity+' ('+a.figureRows+' rows)':''));c.append(st);
 for(const s of a.stale)c.append(anEl('p',s,'hint warn'));
 if(a.statistics){const t=anEl('table');const h=anEl('tr');for(const k of ['Column','Unit','n','Missing','Mean','SD','Min','Median','Max'])h.append(anEl('th',k));t.append(h);
  for(const [k,s] of Object.entries(a.statistics)){const tr=anEl('tr');for(const v of [k,s.unit,s.count,s.missing,s.mean,s.std,s.min,s.median,s.max])tr.append(anEl('td',anFmt(v)));t.append(tr)}
  c.append(t,anEl('p','SD is the sample standard deviation (n − 1). Missing values are excluded, not imputed.','minor'))}
 if(a.ready)c.append(anRegister(a));
 return c;
}
function anRegister(a){
 const d=anEl('details');d.append(anEl('summary','Register as a scientific output (figure + table) for the manuscript'));
 const f=anEl('div',null,'an-form');const fields={};
 const add=(k,label,val,max)=>{const l=anEl('label',label);const i=anEl('input');i.value=val||'';i.maxLength=max||300;i.setAttribute('aria-label',label);l.append(i);fields[k]=i;f.append(l)};
 const xu=a.columns[a.x].unit,yu=a.columns[a.y].unit;
 add('figureId','Output id (letters, digits, -)',(a.y+'-by-'+a.x).toLowerCase().replace(/[^a-z0-9-]/g,'-'),60);
 add('title','Figure title',a.title,200);add('caption','Caption (15–160 characters, no brackets)','',160);
 add('alt','Alternative text','',600);add('interp','Interpretation (what the figure shows)','',1200);add('limit','Limitation','Small synthetic or illustrative set; no model fitted.',300);
 add('xl','x label',a.x,120);add('yl','y label',a.y,120);
 add('tcap','Table caption (15–300 characters)','',300);
 add('lic','Licence of this output (e.g. CC-BY-4.0)','',120);add('holder','Rights holder','',200);add('stmt','Rights statement (20+ characters)','',600);
 add('dslic','Licence of the input dataset (e.g. CC0-1.0)','',120);
 add('cite','Citation of the output (20+ characters)','',600);
 const mark=anEl('select');mark.setAttribute('aria-label','Mark');for(const v of ['point','line','bar']){const o=anEl('option',v);o.value=v;mark.append(o)}
 const ev=anEl('select');ev.setAttribute('aria-label','Evidence class');for(const [v,l] of [['hypothetical','Hypothetical / synthetic'],['modelled','Modelled']]){const o=anEl('option',l);o.value=v;ev.append(o)}
 const sf=anEl('select');sf.setAttribute('aria-label','Significant figures');for(const v of [2,3,4,5,6]){const o=anEl('option',v+' significant figures');o.value=v;if(v===3)o.selected=true;sf.append(o)}
 const row=anEl('div',null,'asset-row');row.append(mark,ev,sf);f.append(row);
 f.append(anEl('p','Axis units: '+a.x+' ('+xu+'), '+a.y+' ('+yu+') from the dataset revision. Registration re-verifies the run receipt and input bytes. The dataset’s declared rights: '+((a.rights&&a.rights.basis)||'none')+' — '+((a.rights&&a.rights.statement)||''),'minor'));
 const go=anEl('button','Register output','primary');go.type='button';
 go.onclick=run(async()=>{
  const v=k=>fields[k].value.trim();const source='workspace-dataset:'+a.datasetId+'@r'+a.datasetRevision;
  const body={notebookId:a.notebookId,revision:a.notebookRevision,cellId:'figure',
   figure:{figureId:v('figureId'),title:v('title'),rowsPath:'result.rows',mark:mark.value,x:{field:a.x,label:v('xl'),unit:xu},y:{field:a.y,label:v('yl'),unit:yu},
    evidenceClass:ev.value,caption:v('caption'),altText:v('alt'),interpretation:v('interp'),limitations:[v('limit')]},
   table:{caption:v('tcap'),significantFigures:+sf.value},
   rights:{status:'owner-declared',license:v('lic'),rightsHolder:v('holder'),statement:v('stmt'),sourceLicences:v('dslic')?{[source]:v('dslic')}:{}},
   citation:v('cite'),expectedProjectRevision:await wbProjRev()};
  go.disabled=true;try{const r=await wbApi(pub+'/scientific-outputs/projects/'+encodeURIComponent(state.project)+'/register',body);
   const o=r.output;d.append(anEl('p',(r.created?'Registered ':'Already registered: ')+body.figure.figureId+' version '+o.version+(o.insertable?'. Insert it with “Insert → Scientific output”.':'. Not insertable yet: '+o.blockers.join(' ')),o.insertable?'hint':'hint warn'));
   status('Scientific output '+body.figure.figureId+' v'+o.version+' registered from analysis '+a.analysisId+'.')}finally{go.disabled=false}});
 f.append(go);d.append(f);return d;
}
