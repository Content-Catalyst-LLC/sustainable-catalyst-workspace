// SC-AUTHOR-01 / AUTHOR-02A: scientific workbooks in the Studio (import, view, bounded edits, offline Calc copy and
// reviewed return, CSV of one range, and an explicit typed range -> dataset snapshot). Formulas are shown as text with
// their cached value; nothing is recalculated or executed here. Every save is a new workbook revision.
const WB={list:[],cur:null,sheet:null,pending:{},sel:null,ret:null,limits:null};
function wbEl(tag,text,cls){const n=document.createElement(tag);if(text!==undefined&&text!==null)n.textContent=String(text);if(cls)n.className=cls;return n}
function wbPath(s){return pub+'/workbooks/projects/'+encodeURIComponent(state.project)+s}
function wbB64(buf){const b=new Uint8Array(buf);let s='';for(let i=0;i<b.length;i+=0x8000)s+=String.fromCharCode.apply(null,b.subarray(i,i+0x8000));return btoa(s)}
function wbCol(n){let s='';while(n){const r=(n-1)%26;s=String.fromCharCode(65+r)+s;n=Math.floor((n-1)/26)}return s}
function wbParse(ref){const m=/^([A-Z]+)(\d+)$/.exec(ref);let c=0;for(const ch of m[1])c=c*26+ch.charCodeAt(0)-64;return[+m[2],c]}
function wbText(c){if(!c||c.t==='blank')return'';if(c.t==='b')return c.v?'TRUE':'FALSE';return String(c.v)}
// Writes from these panels change the project package. The manuscript's own conflict guard (state.projectRevision)
// moves forward only when nothing else changed the project since this page last saw it; otherwise it still warns.
function wbProjRev(){return api(wbPath('')).then(r=>{WB.seenRev=r.projectRevision;return r.projectRevision})}
async function wbApi(url,body){const r=await api(url,body);
 if(r&&typeof r.projectRevision==='number'&&WB.seenRev!==undefined&&state.projectRevision===WB.seenRev)state.projectRevision=r.projectRevision;
 return r}
async function wbLoad(){
 if(!state.project){E('wbList').replaceChildren(wbEl('div','Choose a research project first.','empty'));return}
 const r=await api(wbPath(''));WB.list=r.workbooks;WB.limits=r.limits;const box=E('wbList');box.replaceChildren();
 if(!WB.list.length)box.append(wbEl('div','No workbooks in this project yet. Import an XLSX, ODS or CSV file.','empty'));
 for(const w of WB.list){const b=wbEl('button',w.title+' · r'+w.latestRevision+' · '+w.revisions[0].format.toUpperCase()+(w.datasets.length?' · '+w.datasets.length+' dataset(s)':''),'asset');
  b.type='button';b.onclick=run(()=>wbOpen(w.workbookId));if(WB.cur&&WB.cur.workbook.workbookId===w.workbookId)b.classList.add('selected');box.append(b)}
}
E('wbOpen').onclick=run(async()=>{const p=E('wbPanel');p.hidden=!p.hidden;E('wbOpen').setAttribute('aria-expanded',String(!p.hidden));if(!p.hidden)await wbLoad()});
E('projects').addEventListener('change',run(async()=>{WB.cur=null;E('wbView').replaceChildren();if(!E('wbPanel').hidden)await wbLoad()}));
E('wbFile').onchange=()=>{const f=E('wbFile').files[0];E('wbImport').disabled=!f;E('wbCsv').hidden=!(f&&/\.(csv|tsv|txt)$/i.test(f.name));
 if(f&&!E('wbTitle').value)E('wbTitle').value=f.name.replace(/\.[^.]+$/,'')};
E('wbImport').onclick=run(async()=>{
 const f=E('wbFile').files[0];if(!f)throw Error('Choose a workbook file.');
 if(f.size>(WB.limits?.bytes||10485760))throw Error('The workbook exceeds the 10 MB limit.');
 const body={title:E('wbTitle').value.trim()||f.name,filename:f.name,contentBase64:wbB64(await f.arrayBuffer()),expectedProjectRevision:await wbProjRev()};
 if(!E('wbCsv').hidden)body.csv={encoding:E('wbEnc').value,delimiter:E('wbDelim').value==='tab'?'\t':E('wbDelim').value};
 E('wbImport').disabled=true;
 try{const r=await wbApi(wbPath('/import'),body);status('Imported “'+r.workbook.title+'” as revision 1. The original file is kept unchanged.');
  E('wbFile').value='';E('wbTitle').value='';await wbLoad();await wbOpen(r.workbook.workbookId)}finally{E('wbImport').disabled=false}
});
E('wbNew').onclick=run(async()=>{
 const title=E('wbTitle').value.trim()||(E('wbTemplate').selectedOptions[0].textContent);
 const r=await wbApi(wbPath('/new'),{title,template:E('wbTemplate').value,expectedProjectRevision:await wbProjRev()});
 status('Created “'+r.workbook.title+'” (revision 1) from the '+E('wbTemplate').selectedOptions[0].textContent.toLowerCase()+' template.');
 E('wbTitle').value='';await wbLoad();await wbOpen(r.workbook.workbookId)});
async function wbOpen(id,revision){
 const r=await api(wbPath('/workbooks/'+encodeURIComponent(id)+(revision?'?revision='+revision:'')));
 WB.cur=r;WB.pending={};WB.sel=null;WB.ret=null;if(!WB.sheet||!r.snapshot.sheets.some(s=>s.name===WB.sheet))WB.sheet=r.snapshot.sheets[0]?.name;
 wbRender();await wbLoad();
}
function wbLatest(){return WB.cur.revision.revision===WB.cur.workbook.latestRevision}
function wbRender(){
 const box=E('wbView');box.replaceChildren();const {workbook:w,revision:rev,snapshot:snap}=WB.cur;
 const head=wbEl('div',null,'asset-row');head.append(wbEl('strong',w.title));
 const sel=wbEl('select');sel.setAttribute('aria-label','Workbook revision');
 for(const x of [...w.revisions].reverse()){const o=wbEl('option','Revision '+x.revision+' · '+x.origin+' · '+x.createdAt.slice(0,16).replace('T',' '));o.value=x.revision;if(x.revision===rev.revision)o.selected=true;sel.append(o)}
 sel.onchange=run(()=>wbOpen(w.workbookId,+sel.value));head.append(sel);
 const dl=wbEl('button','Offline copy (.xlsx)');dl.type='button';dl.title='Download this revision for LibreOffice Calc or Excel';
 dl.onclick=()=>{const a=document.createElement('a');a.href=wbPath('/workbooks/'+encodeURIComponent(w.workbookId)+'/export.xlsx?revision='+rev.revision);a.download='';document.body.append(a);a.click();a.remove();
  status('Offline copy of workbook revision '+rev.revision+' downloaded. Edit it in Calc, save as XLSX, then use “Return edited workbook”.')};
 const od=wbEl('button','ODS copy');od.type='button';od.title='OpenDocument exchange copy (values; XLSX formulas are written as values). Return offline edits as XLSX.';
 od.onclick=()=>{const a=document.createElement('a');a.href=wbPath('/workbooks/'+encodeURIComponent(w.workbookId)+'/export.ods?revision='+rev.revision);a.download='';document.body.append(a);a.click();a.remove();
  status('ODS copy of workbook revision '+rev.revision+' downloaded. Formulas imported from XLSX are written as values in ODS; use the XLSX copy for offline editing.')};
 head.append(dl,od);box.append(head);
 const meta=wbEl('p',rev.summary.cells.toLocaleString()+' cells · '+rev.summary.formulas+' formulas'+(rev.summary.formulasWithoutCachedValue?' ('+rev.summary.formulasWithoutCachedValue+' without a cached result — open in Calc to calculate)':'')+
  ' · snapshot SHA-256 '+rev.snapshot.sha256.slice(0,12)+(w.revisions[0].original?' · original '+w.revisions[0].original.filename+' kept unchanged':''),'minor');box.append(meta);
 const unsup=(rev.unsupported||w.revisions[0].unsupported||[]);
 if(unsup.length){const u=wbEl('div',null,'hint warn');u.append(wbEl('strong','Kept only in the original file / not evaluated: '),unsup.map(x=>x.feature+' ('+x.count+') — '+x.detail).join(' · '));box.append(u)}
 if(!wbLatest())box.append(wbEl('p','You are viewing an earlier revision. It cannot be edited; open the latest revision to edit.','hint'));
 const tabs=wbEl('div',null,'asset-row');tabs.setAttribute('role','tablist');
 for(const s of snap.sheets){const t=wbEl('button',s.name+(s.hidden?' (hidden)':''));t.type='button';t.setAttribute('role','tab');t.setAttribute('aria-selected',String(s.name===WB.sheet));if(s.name===WB.sheet)t.classList.add('selected');
  t.onclick=()=>{WB.sheet=s.name;WB.sel=null;wbRender()};tabs.append(t)}
 box.append(tabs);
 const bar=wbEl('div',null,'asset-row wb-bar');bar.id='wbBar';box.append(bar);
 box.append(wbGrid(snap.sheets.find(s=>s.name===WB.sheet)));
 const n=Object.keys(WB.pending).length;
 if(n){const save=wbEl('button','Save '+n+' cell edit(s) as revision '+(w.latestRevision+1),'primary');save.type='button';
  const cancel=wbEl('button','Discard cell edits');cancel.type='button';cancel.onclick=()=>{WB.pending={};wbRender()};
  save.onclick=run(async()=>{save.disabled=true;try{
   const edits=Object.entries(WB.pending).map(([k,e])=>({sheet:k.split('!')[0],cell:k.split('!')[1],...e}));
   const r=await wbApi(wbPath('/workbooks/'+encodeURIComponent(w.workbookId)+'/edits'),{edits,expectedProjectRevision:await wbProjRev(),expectedWorkbookRevision:w.latestRevision});
   status('Saved workbook revision '+r.revision.revision+' ('+r.revision.changes.cellsChanged+' cells). Earlier revisions are unchanged.');await wbOpen(w.workbookId)}finally{save.disabled=false}});
  const row=wbEl('div',null,'asset-row');row.append(save,cancel);box.append(row)}
 wbBar();box.append(wbTools());
}
function wbGrid(sheet){
 const wrap=wbEl('div',null,'wb-grid');const t=wbEl('table');const keys=Object.keys(sheet.cells).map(wbParse);
 const rows=Math.min(Math.max(10,...keys.map(k=>k[0]))+2,200),cols=Math.min(Math.max(5,...keys.map(k=>k[1]))+1,40);
 const hr=wbEl('tr');hr.append(wbEl('th',''));for(let c=1;c<=cols;c++)hr.append(wbEl('th',wbCol(c)));t.append(hr);
 for(let r=1;r<=rows;r++){const tr=wbEl('tr');tr.append(wbEl('th',r));
  for(let c=1;c<=cols;c++){const ref=wbCol(c)+r,key=sheet.name+'!'+ref,p=WB.pending[key],cell=sheet.cells[ref];
   const td=wbEl('td',p?(p.type==='blank'?'':String(p.value)):wbText(cell));
   if(cell&&cell.f)td.classList.add('wb-f');if(cell&&cell.t==='n')td.classList.add('wb-n');if(cell&&cell.t==='e')td.classList.add('wb-e');if(p)td.classList.add('wb-p');
   if(WB.sel===ref)td.classList.add('wb-sel');td.title=ref+(cell&&cell.f?' · '+cell.f:'');
   td.onclick=()=>{WB.sel=ref;wrap.querySelectorAll('.wb-sel').forEach(x=>x.classList.remove('wb-sel'));td.classList.add('wb-sel');wbBar()};tr.append(td)}
  t.append(tr)}
 wrap.append(t);
 if(rows===200||cols===40)wrap.append(wbEl('p','Showing the first 200 rows and 40 columns. CSV and dataset ranges use the whole sheet.','minor'));
 return wrap;
}
function wbBar(){
 const bar=E('wbBar');if(!bar)return;bar.replaceChildren();
 if(!WB.sel){bar.append(wbEl('span','Select a cell to see its value, type and formula.','minor'));return}
 const sheet=WB.cur.snapshot.sheets.find(s=>s.name===WB.sheet),cell=sheet.cells[WB.sel];
 const kinds={s:'text',n:'number',b:'TRUE/FALSE',d:'date',e:'error',blank:'formula without cached result'};
 bar.append(wbEl('strong',WB.sheet+'!'+WB.sel));
 bar.append(wbEl('span',cell?(kinds[cell.t]||cell.t)+(cell.fmt?' · format '+cell.fmt:''):'blank','minor'));
 if(cell&&cell.f)bar.append(wbEl('code',cell.f+'  → cached '+(wbText(cell)||'(none)')));
 if(!wbLatest())return;
 const type=wbEl('select');type.setAttribute('aria-label','Cell type');for(const [v,l] of [['number','Number'],['string','Text'],['boolean','TRUE/FALSE'],['blank','Blank']]){const o=wbEl('option',l);o.value=v;type.append(o)}
 type.value=cell?({n:'number',b:'boolean'}[cell.t]||'string'):'number';
 const input=wbEl('input');input.type='text';input.maxLength=4000;input.setAttribute('aria-label','New cell value');input.value=cell&&!cell.f?wbText(cell):'';
 const ok=wbEl('button','Stage edit');ok.type='button';
 const replace=cell&&cell.f?wbEl('label'):null;let box=null;
 if(replace){box=wbEl('input');box.type='checkbox';replace.append(box,' replace the formula with this value')}
 ok.onclick=run(async()=>{
  const t=type.value,raw=input.value.trim();let value=null;
  if(t==='number'){if(!/^[-+]?(\d+\.?\d*|\.\d+)([eE][-+]?\d+)?$/.test(raw))throw Error('Enter a number with a dot as decimal separator (no thousands separators).');value=Number(raw)}
  else if(t==='boolean'){if(!/^(true|false)$/i.test(raw))throw Error('Enter TRUE or FALSE.');value=/^true$/i.test(raw)}
  else if(t==='string')value=input.value;
  if(cell&&cell.f&&!box.checked)throw Error('This cell holds a formula. Tick “replace the formula” or edit formulas offline in Calc.');
  WB.pending[WB.sheet+'!'+WB.sel]={type:t,value,replaceFormula:!!(box&&box.checked)};wbRender()});
 bar.append(type,input);if(replace)bar.append(replace);bar.append(ok);
}
function wbTools(){
 const {workbook:w,revision:rev,snapshot:snap}=WB.cur;const box=wbEl('div',null,'wb-tools');
 // CSV of one range
 const csv=wbEl('details');csv.append(wbEl('summary','Download one table as CSV'));
 const cr=wbEl('div',null,'asset-row');const rng=wbEl('input');rng.placeholder='A1:E20 (blank = whole sheet)';rng.setAttribute('aria-label','CSV range');rng.maxLength=20;
 const dlm=wbEl('select');dlm.setAttribute('aria-label','CSV delimiter');for(const [v,l] of [[',','Comma'],[';','Semicolon'],['tab','Tab']]){const o=wbEl('option',l);o.value=v;dlm.append(o)}
 const dec=wbEl('select');dec.setAttribute('aria-label','Decimal separator');for(const [v,l] of [['.','Decimal .'],[',','Decimal ,']]){const o=wbEl('option',l);o.value=v;dec.append(o)}
 const go=wbEl('button','Download CSV');go.type='button';
 go.onclick=run(async()=>{const q=new URLSearchParams({sheet:WB.sheet,revision:rev.revision,delimiter:dlm.value,decimal:dec.value});if(rng.value.trim())q.set('range',rng.value.trim().toUpperCase());
  const a=document.createElement('a');a.href=wbPath('/workbooks/'+encodeURIComponent(w.workbookId)+'/export.csv?'+q);a.download='';document.body.append(a);a.click();a.remove();
  status('CSV of '+WB.sheet+(rng.value?' '+rng.value.toUpperCase():'')+' downloaded (values only; text that a spreadsheet would run is prefixed with an apostrophe).')});
 cr.append(rng,dlm,dec,go);csv.append(cr,wbEl('p','CSV carries one table of values: other sheets, formulas and formatting are not included.','minor'));box.append(csv);
 // Return edited workbook
 const ret=wbEl('details');ret.append(wbEl('summary','Return edited workbook (.xlsx from Calc or Excel)'));
 const rr=wbEl('div',null,'asset-row');const f=wbEl('input');f.type='file';f.accept='.xlsx';f.setAttribute('aria-label','Edited workbook');
 const chk=wbEl('button','Review changes');chk.type='button';chk.disabled=true;f.onchange=()=>{chk.disabled=!f.files[0]};
 const out=wbEl('div');out.setAttribute('aria-live','polite');
 chk.onclick=run(async()=>{const file=f.files[0];if(!file)return;
  WB.ret={file,raw:wbB64(await file.arrayBuffer())};
  const r=await api(wbPath('/workbooks/'+encodeURIComponent(w.workbookId)+'/portable-return/preview'),{filename:file.name,contentBase64:WB.ret.raw});wbReview(out,r)});
 rr.append(f,chk);ret.append(rr,out);box.append(ret);
 // Dataset snapshot
 const ds=wbEl('details');ds.append(wbEl('summary','Make a dataset from a range'));
 ds.append(wbEl('p','Choose an exact range and declare every column. Values are never guessed or converted: text in a numeric column, a missing unit or a spreadsheet error must be fixed or declared. The dataset is a new private revision in the project registry; the workbook is unchanged.','minor'));
 const dr=wbEl('div',null,'asset-row');const range=wbEl('input');range.placeholder='A1:E6';range.maxLength=20;range.setAttribute('aria-label','Dataset range');
 const hdr=wbEl('label');const hb=wbEl('input');hb.type='checkbox';hb.checked=true;hdr.append(hb,' first row is the header');
 const map=wbEl('button','Map columns');map.type='button';dr.append(range,hdr,map);ds.append(dr);
 const cols=wbEl('div');const res=wbEl('div');res.setAttribute('aria-live','polite');ds.append(cols,res);
 map.onclick=run(async()=>{
  const m=/^([A-Z]+)(\d+):([A-Z]+)(\d+)$/.exec(range.value.trim().toUpperCase());if(!m)throw Error('A range looks like A1:E6.');
  const [r1,c1]=wbParse(m[1]+m[2]),[,c2]=wbParse(m[3]+m[4]);const sheet=snap.sheets.find(s=>s.name===WB.sheet);
  const t=wbEl('table');const h=wbEl('tr');for(const x of ['Column','Name','Type','Unit','Role','Missing tokens'])h.append(wbEl('th',x));t.append(h);
  for(let c=c1;c<=c2;c++){const head=hb.checked?wbText(sheet.cells[wbCol(c)+r1]):'column_'+(c-c1+1);const sample=sheet.cells[wbCol(c)+(r1+(hb.checked?1:0))];
   const tr=wbEl('tr');tr.dataset.col='1';
   const name=wbEl('input');name.value=head.replace(/[^A-Za-z0-9_]/g,'_').replace(/^([^A-Za-z_])/,'c_$1').slice(0,64);name.setAttribute('aria-label','Name of column '+wbCol(c));
   const type=wbEl('select');type.setAttribute('aria-label','Type of column '+wbCol(c));for(const v of ['','number','integer','string','date','boolean']){const o=wbEl('option',v||'— choose —');o.value=v;type.append(o)}
   type.value=sample?({n:'number',d:'date',b:'boolean',s:'string'}[sample.t]||''):'';
   const unit=wbEl('input');unit.placeholder='e.g. t/ha, 1';unit.maxLength=60;unit.setAttribute('aria-label','Unit of column '+wbCol(c));
   const role=wbEl('select');role.setAttribute('aria-label','Role of column '+wbCol(c));for(const v of ['raw','derived','identifier','time','spatial']){const o=wbEl('option',v);o.value=v;role.append(o)}
   if(/(^|_)id$/i.test(head)){role.value='identifier';type.value='string'}if(type.value==='date')role.value='time';
   const miss=wbEl('input');miss.placeholder='NA, -999';miss.maxLength=120;miss.setAttribute('aria-label','Missing-value tokens of column '+wbCol(c));
   const td=x=>{const d=wbEl('td');d.append(x);return d};tr.append(wbEl('td',wbCol(c)+(head?' · '+head:'')),td(name),td(type),td(unit),td(role),td(miss));t.append(tr)}
  cols.replaceChildren(t);
  const pv=wbEl('button','Check mapping');pv.type='button';const reg=wbEl('div',null,'asset-row');
  const dname=wbEl('input');dname.placeholder='Dataset name';dname.maxLength=200;dname.setAttribute('aria-label','Dataset name');
  const basis=wbEl('select');basis.setAttribute('aria-label','Rights basis');for(const v of ['','synthetic','author-owned','licensed','public-domain','other']){const o=wbEl('option',v||'— rights basis —');o.value=v;basis.append(o)}
  const stmt=wbEl('input');stmt.placeholder='Rights statement (who owns the data, under what terms)';stmt.maxLength=1000;stmt.setAttribute('aria-label','Rights statement');stmt.style.minWidth='320px';
  const rg=wbEl('button','Register dataset','primary');rg.type='button';rg.disabled=true;reg.append(dname,basis,stmt,rg);cols.append(pv,reg);
  const body=()=>({revision:rev.revision,sheet:WB.sheet,range:range.value.trim().toUpperCase(),header:hb.checked,
   columns:[...t.querySelectorAll('tr[data-col]')].map(tr=>{const [n,ty,u,ro,mi]=tr.querySelectorAll('input,select');
    return{name:n.value.trim(),type:ty.value||'string',unit:u.value.trim(),role:ro.value,missing:mi.value.split(',').map(s=>s.trim()).filter(Boolean)}})});
  const show=r=>{res.replaceChildren();const errs=r.problems.filter(p=>p.severity==='error');
   res.append(wbEl('p',r.schema.rowCount+' rows · '+r.schema.columns.length+' columns · '+(errs.length?errs.length+' problem(s) to fix':'no problems')+' · records SHA-256 '+r.recordsSha256.slice(0,12),errs.length?'hint warn':'hint'));
   if(r.problems.length){const ul=wbEl('ul');for(const p of r.problems.slice(0,40))ul.append(wbEl('li',(p.severity==='error'?'Fix: ':'Note: ')+p.column+(p.cell?' '+p.cell:'')+' — '+p.message));res.append(ul)}
   if(r.sample&&r.sample.length){const st=wbEl('table');const h2=wbEl('tr');for(const c of r.schema.columns)h2.append(wbEl('th',c.name+(c.unit?' ('+c.unit+')':'')));st.append(h2);
    for(const rec of r.sample.slice(0,8)){const tr=wbEl('tr');for(const c of r.schema.columns)tr.append(wbEl('td',rec[c.name]===null?'∅ missing':String(rec[c.name])));st.append(tr)}res.append(st)}
   rg.disabled=errs.length>0;};
  pv.onclick=run(async()=>{show(await api(wbPath('/workbooks/'+encodeURIComponent(w.workbookId)+'/datasets/preview'),body()))});
  rg.onclick=run(async()=>{if(!dname.value.trim()||!basis.value||stmt.value.trim().length<10)throw Error('Name the dataset and state its rights basis and statement.');
   rg.disabled=true;try{const r=await wbApi(wbPath('/workbooks/'+encodeURIComponent(w.workbookId)+'/datasets'),{...body(),name:dname.value.trim(),rights:{basis:basis.value,statement:stmt.value.trim()},expectedProjectRevision:await wbProjRev()});
    res.prepend(wbEl('p',(r.replayed?'Already registered: ':'Registered ')+r.dataset.datasetId+' revision '+r.dataset.datasetRevision+' ('+r.dataset.rowCount+' rows, SHA-256 '+r.dataset.artifactSha256.slice(0,12)+'). Private; usable by the analysis runtimes by exact revision.','hint'));
    status('Dataset '+r.dataset.datasetId+' revision '+r.dataset.datasetRevision+' registered from workbook revision '+r.dataset.workbookRevision+'.');await wbLoad();
    WB.cur.workbook=(await api(wbPath(''))).workbooks.find(x=>x.workbookId===w.workbookId)}finally{rg.disabled=false}});
 });
 box.append(ds);
 if(w.datasets.length){const l=wbEl('div');l.append(wbEl('strong','Datasets from this workbook'));const ul=wbEl('ul');
  for(const d of w.datasets)ul.append(wbEl('li',d.name+' — '+d.datasetId+' r'+d.datasetRevision+' · '+d.sheet+'!'+d.range+' of workbook r'+d.workbookRevision+' · '+d.rowCount+' rows'+(d.newerWorkbookRevision?' · workbook now at r'+d.newerWorkbookRevision+' — register again to update':'')));
  l.append(ul);box.append(l)}
 return box;
}
function wbReview(out,r){
 out.replaceChildren();const t=wbEl('table');const row=(k,v)=>{const tr=wbEl('tr');tr.append(wbEl('th',k),wbEl('td',v));t.append(tr)};
 row('Returned file',r.file.filename+' · '+r.file.bytes.toLocaleString()+' bytes · SHA-256 '+r.file.sha256.slice(0,16));
 row('Made from','Workbook revision '+r.base.revision);row('Current revision',r.head.revision+(r.head.revision!==r.base.revision?' — newer than this copy':''));
 row('Cells changed',String(r.changes.cellsChanged)+(r.changes.formulaResultsRecalculated?' · '+r.changes.formulaResultsRecalculated+' formula result(s) recalculated by Calc (kept as cached values)':''));
 if(r.changes.sheetsAdded.length||r.changes.sheetsRemoved.length)row('Sheets','Added: '+(r.changes.sheetsAdded.join(', ')||'none')+' · Removed: '+(r.changes.sheetsRemoved.join(', ')||'none'));
 out.append(t);
 if(r.alreadyReturnedAs){out.append(wbEl('p','This exact file was already saved as revision '+r.alreadyReturnedAs+'. Nothing to save again.','hint'));return}
 if(r.unsupported.length)out.append(wbEl('p','Kept only in the returned file: '+r.unsupported.map(x=>x.feature+' ('+x.count+')').join(' · '),'hint warn'));
 if(r.unchanged){out.append(wbEl('p','No cell changed compared with revision '+r.base.revision+'. Nothing to save.','hint'));return}
 if(r.changes.cells.length){const c=wbEl('table');const h=wbEl('tr');for(const x of ['Sheet','Cell','Saved','Returned'])h.append(wbEl('th',x));c.append(h);
  for(const x of r.changes.cells){const tr=wbEl('tr');tr.append(wbEl('td',x.sheet),wbEl('td',x.cell),wbEl('td',x.before),wbEl('td',x.after));if(x.formulaChanged)tr.classList.add('chg-added');c.append(tr)}
  out.append(c);if(r.changes.truncated)out.append(wbEl('p','Showing the first '+r.changes.cells.length+' changed cells.','minor'))}
 if(r.merge.status==='conflict'){out.append(wbEl('p','Revision '+r.head.revision+' was saved after this copy was made and changed the same cells. Nothing can be saved from this file.','hint warn'));
  for(const x of r.merge.conflicts)out.append(wbEl('pre',x.sheet+'!'+x.cell+'\nSaved online: '+x.online+'\nReturned:     '+x.returned));return}
 if(r.merge.status==='clean')out.append(wbEl('p','Revision '+r.head.revision+' was saved after this copy was made. The changed cells do not overlap; saving combines both.','hint warn'));
 const save=wbEl('button',r.merge.status==='clean'?'Save on top of revision '+r.head.revision:'Save as revision '+(r.head.revision+1),'primary');save.type='button';
 save.onclick=run(async()=>{save.disabled=true;try{
  const x=await wbApi(wbPath('/workbooks/'+encodeURIComponent(r.workbookId)+'/portable-return'),{filename:WB.ret.file.name,contentBase64:WB.ret.raw,
   expectedProjectRevision:await wbProjRev(),expectedWorkbookRevision:r.head.revision,changesSHA256:r.changesSHA256,mergeOntoNewer:r.merge.status==='clean'});
  status(x.replayed?'Already saved as revision '+x.revision.revision+'.':'Offline workbook edits saved as revision '+x.revision.revision+'. The returned file is kept unchanged.');await wbOpen(r.workbookId)}finally{save.disabled=false}});
 out.append(save);
}
