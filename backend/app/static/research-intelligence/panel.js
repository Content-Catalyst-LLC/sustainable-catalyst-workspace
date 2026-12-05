// SC-RI-01: Research intelligence. Uses the dashboard's own helpers ($, h, api, say, busy, PURL, PID, D, reload, CITE).
const RIURL=PURL+'/intelligence';let RI=null,RIGRAPH=false;
const RIV=['literature','influence','relations','fields','network','methods','export'];
const riPlural=(n,w,p)=>n+' '+(n===1?w:(p||w+'s'));
const riSrc=k=>RI&&RI.sources.find(s=>s.key===k);
const riPub=id=>RI&&RI.related.find(p=>p.publication_record_id===id);
function riOpenLink(href,text){return h('a',{href,rel:'noopener noreferrer',target:'_blank'},text,h('span',{class:'ri-sr'},' (opens in a new tab)'))}
function riSrcButton(k,label){return h('button',{type:'button',class:'ri-link',onclick:()=>riShowSource(k)},label||((riSrc(k)||{}).title||k))}
function riView(name,focus){for(const v of RIV){const on=v===name,t=$('ri-t-'+v);t.setAttribute('aria-selected',on?'true':'false');t.tabIndex=on?0:-1;$('ri-'+v).hidden=!on}
 if(focus)$('ri-t-'+name).focus();if(name==='network')riDrawGraph()}
for(const v of RIV){const t=$('ri-t-'+v);t.onclick=()=>riView(v);t.onkeydown=e=>{const i=RIV.indexOf(v);
 const n=e.key==='ArrowRight'?RIV[(i+1)%RIV.length]:e.key==='ArrowLeft'?RIV[(i+RIV.length-1)%RIV.length]:e.key==='Home'?RIV[0]:e.key==='End'?RIV[RIV.length-1]:null;
 if(n){e.preventDefault();riView(n,true)}}}
function riStats(){const c=RI.coverage,d=$('ri-stats');d.hidden=false;
 const st=[['Sources collected',c.items],['Comparable (DOI, URL or Library)',c.comparable],['Found in public corpus',c.found_in_public_corpus],
  ['Related publications',RI.related.length],['Co-cited pairs',RI.cocitation.length],['Fields reached',RI.interdisciplinary.fields.length]];
 d.replaceChildren(...st.map(([k,v])=>h('div',{},h('dt',{},k),h('dd',{},String(v)))))}
function riLiterature(){const q=$('ri-q').value.trim().toLowerCase(),only=$('ri-only-linked').checked;
 const rows=RI.sources.filter(s=>(!q||(s.title+' '+s.authors+' '+s.key).toLowerCase().includes(q))&&(!only||s.publicCiters||s.cocitedWith.length||s.coupledPublications));
 $('ri-sources').replaceChildren(...rows.map(s=>h('tr',{},
  h('td',{},riSrcButton(s.key,s.title),h('div',{class:'ri-meta'},[s.authors,s.year].filter(Boolean).join(' · ')),
   s.foundational?h('span',{class:'ri-pill warn'},'Foundational'):null,!s.comparable?h('span',{class:'ri-pill warn'},'Not comparable'):null),
  h('td',{},{'library-record':'Library record','doi':'DOI','url':'URL','text-only':'Text only'}[s.identifier]),
  h('td',{class:'num'},String(s.publicCiters)),h('td',{class:'num'},String(s.cocitedWith.length)),h('td',{class:'num'},String(s.coupledPublications)),
  h('td',{},s.citingFields.length?s.citingFields.map(f=>f.field+' ('+f.publications+')').join(', '):'—'))));
 if(!rows.length)$('ri-sources').append(h('tr',{},h('td',{colspan:'6',class:'muted'},'No sources match.')))}
function riInfluence(){const r=$('ri-rank');
 r.replaceChildren(...RI.influential.map(x=>h('li',{},riSrcButton(x.key,x.title),h('div',{class:'ri-meta'},x.inText),h('p',{class:'ri-why'},x.why.join('; ')+'.'))));
 if(!RI.influential.length)r.replaceChildren(h('li',{class:'muted'},'None of this project’s sources is cited in the public corpus.'))}
function riPubItem(p){const pub=p.publication;return h('li',{},
 pub.url?riOpenLink(pub.url,pub.title):h('span',{},pub.title),h('span',{class:'ri-meta'},[pub.field,pub.series,pub.published].filter(Boolean).join(' · ')),
 h('span',{class:'ri-measures'},riPlural(p.shared_references,'shared source')+' · Salton '+p.salton.toFixed(3)+' · Jaccard '+p.jaccard.toFixed(3)+' · IDF '+p.idf.toFixed(2)),
 h('div',{},'Shares: ',...p.shared.flatMap((s,i)=>[i?', ':'',riSrcButton(s.key,s.title)])),
 h('div',{class:'row'},h('button',{type:'button',class:'secondary',onclick:()=>riShowPublication(p.publication_record_id)},'Details'),
  p.inProject?h('span',{class:'ri-pill'},'In this project'):riAddButton(p)))}
function riAddButton(p){return h('button',{type:'button',class:'secondary','aria-label':'Add “'+p.publication.title+'” to project',onclick:ev=>busy(ev.target,async()=>{
 await api(CITE+'/projects/'+encodeURIComponent(PID)+'/import-library',{method:'POST',body:JSON.stringify({recordId:p.publication_record_id,expectedProjectRevision:D.project.revision})});
 await reload();p.inProject=true;ev.target.replaceWith(h('span',{class:'ri-pill'},'Added; analyse again to include it'));say('Added “'+p.publication.title+'” to this project’s library.')})},'Add to project')}
function riRelations(){$('ri-related').replaceChildren(...RI.related.map(riPubItem));
 if(!RI.related.length)$('ri-related').replaceChildren(h('li',{class:'muted'},'No public publication shares '+RI.parameters.min_shared+' or more sources with this project. Try a lower minimum.'));
 $('ri-cocited').replaceChildren(...RI.cocitation.map(c=>h('li',{},h('div',{},riSrcButton(c.a,c.aTitle),' and ',riSrcButton(c.b,c.bTitle)),
  h('span',{class:'ri-measures'},'Cited together by '+riPlural(c.co_citing_publications,'public publication')))));
 if(!RI.cocitation.length)$('ri-cocited').replaceChildren(h('li',{class:'muted'},'No pair of project sources is cited together often enough.'))}
function riFields(){const x=RI.interdisciplinary,max=Math.max(1,...x.fields.map(f=>f.relatedPublications+f.projectSources));
 $('ri-field-bars').replaceChildren(...x.fields.map(f=>h('div',{class:'ri-bar'},h('span',{},f.field),
  h('span',{class:'track',role:'img','aria-label':f.relatedPublications+' related publications, '+f.projectSources+' project sources'},
   h('span',{class:'a',style:'width:'+(100*f.relatedPublications/max)+'%'}),h('span',{class:'b',style:'width:'+(100*f.projectSources/max)+'%'})),
  h('span',{class:'ri-meta'},f.relatedPublications+' related · '+f.projectSources+' own'))));
 if(!x.fields.length)$('ri-field-bars').replaceChildren(h('p',{class:'muted'},'No field information: no related or Library sources yet.'));
 else $('ri-field-bars').prepend(h('p',{class:'hint'},'Dark: related publications. Grey: this project’s own Library sources.'));
 $('ri-bridges').replaceChildren(...x.bridgingSources.map(b=>h('li',{},riSrcButton(b.key,b.title),h('span',{class:'ri-meta'},'Cited in '+b.fields.map(f=>f.field+' ('+f.publications+')').join(', ')))));
 if(!x.bridgingSources.length)$('ri-bridges').replaceChildren(h('li',{class:'muted'},'No project source is cited in more than one field.'));
 $('ri-crosspairs').replaceChildren(...x.crossFieldCocitation.map(c=>h('li',{},h('div',{},riSrcButton(c.a,c.aTitle),' and ',riSrcButton(c.b,c.bTitle)),h('span',{class:'ri-meta'},c.fields.map(f=>f.field+' ('+f.publications+')').join(', ')))));
 if(!x.crossFieldCocitation.length)$('ri-crosspairs').replaceChildren(h('li',{class:'muted'},'No cross-field co-citation.'));
 const c=x.communities;$('ri-communities').replaceChildren(...(c.status==='deferred'?[h('p',{class:'muted'},c.reason)]:[
  h('p',{},h('span',{class:'ri-pill warn'},'Local evaluation · expert review pending'),' Method: '+((c.method||{}).used||'unknown')+'. '+riPlural(c.spanning,'related publication')+' span several communities.'),
  h('ul',{class:'items ri-list'},...c.communities.map(m=>h('li',{},h('span',{},m.label),h('span',{class:'ri-meta'},riPlural(m.relatedPublications,'related publication'))))),
  ...(c.limitations||[]).map(l=>h('p',{class:'hint'},l))]))}
function riDrawGraph(){if(RIGRAPH||!RI)return;const el=$('ri-graph');
 if(!window.SCSharedResearchGraphRuntime){el.replaceChildren(h('p',{class:'muted',style:'padding:12px'},'The network view is unavailable (the shared renderer did not pass its integrity check). All relationships are listed in the other views.'));RIGRAPH=true;return}
 if(RI.graph.nodeCount<2){el.replaceChildren(h('p',{class:'muted',style:'padding:12px'},'No relationships to draw yet.'));RIGRAPH=true;return}
 const m=document.createElement('div');el.replaceChildren(m);
 window.SCSharedResearchGraphRuntime.create().render(m,RI.graph,{title:'Project citation network',inspector:false,colorBy:RI.graph.communities?'community':'group',
  labels:{kicker:'WORKSPACE / RESEARCH INTELLIGENCE',footLeft:'Shared renderer · Citation Studio and the Library remain the records',footRight:'Select a source or publication'},
  onSelect:n=>{if(n.sourceKey)riShowSource(n.sourceKey);else if(n.id&&n.id.startsWith('pub:'))riShowPublication(n.id.slice(4))}});
 $('ri-graph-note').textContent=RI.graph.nodeCount+' nodes, '+RI.graph.edgeCount+' relationships. '+(RI.graph.limitations||[]).join(' ');RIGRAPH=true}
function riDefs(pairs){return h('dl',{class:'ri-defs'},...pairs.flatMap(([k,v])=>[h('dt',{},k),h('dd',{},v)]))}
function riMethods(){const m=RI.methods,u=m.uncertainty,p=m.provenance,pct=x=>Math.round(100*x)+'%';
 $('ri-method-body').replaceChildren(h('h4',{},'Measures'),riDefs(m.measures.map(x=>[x.name,x.definition])),
  h('h4',{},'Parameters'),riDefs([['Minimum shared sources',String(RI.parameters.min_shared)],['Foundational threshold','cited by more than '+RI.parameters.max_citers+' publications, this project included'],['Relation',RI.parameters.relation]]),
  h('h4',{},'Uncertainty and coverage'),riDefs([['Comparable sources',pct(u.comparableShare)],['Sources found in the public corpus',pct(u.foundInCorpusShare)],['Note',u.note]]),
  h('h4',{},'Limitations'),h('ul',{},...m.limitations.map(l=>h('li',{},l))),
  h('h4',{},'Interpretation'),h('p',{},typeof m.interpretation==='string'?m.interpretation:JSON.stringify(m.interpretation)),
  h('h4',{},'Provenance'),riDefs([['Public corpus','fingerprint '+p.corpus.fingerprint_sha256.slice(0,16)+'…, '+p.corpus.citations+' citations'],
   ['Library catalogue',p.catalogue.fingerprint?'fingerprint '+String(p.catalogue.fingerprint).slice(0,16)+'…':'unavailable (titles and fields omitted)'],
   ['Analysis package',p.analysisPackage],['Computed in','Workspace (this project’s sources never leave it)'],['Stored','No, unless you save it']]),
  h('h4',{},'Guardrails'),riDefs(Object.entries(m.guardrails).map(([k,v])=>[k.replace(/_/g,' '),String(v)])),
  h('details',{},h('summary',{},'Core run record (sc-library-analysis provider run)'),h('pre',{},JSON.stringify(RI.coreRun,null,1))))}
function riDialog(title,...body){$('ri-source-title').textContent=title;$('ri-source-body').replaceChildren(...body);const d=$('ri-source');if(!d.open)d.showModal()}
$('ri-source-close').onclick=()=>$('ri-source').close();
function riShowSource(k){const s=riSrc(k);if(!s)return;
 riDialog(s.title,h('p',{class:'ri-src-ref'},s.reference),
  riDefs([['Citation key',s.key],['In-text',s.inText],['Identifier',s.doi?'DOI '+s.doi:s.url||'none (text only; not comparable)'],
   ['Public citing publications',String(s.publicCiters)],['Related publications',String(s.coupledPublications)],
   ['Cited in fields',s.citingFields.map(f=>f.field+' ('+f.publications+')').join(', ')||'—'],
   ...(s.foundational?[['Foundational','Cited by more than '+RI.parameters.max_citers+' publications (this project included), so excluded from coupling']]:[]),
   ...Object.entries(s.provenance).map(([k2,v])=>['Provenance: '+k2,String(v)])]),
  s.cocitedWith.length?h('div',{},h('h4',{},'Co-cited with'),h('ul',{},...s.cocitedWith.map(c=>h('li',{},riSrcButton(c.key),' — '+riPlural(c.count,'publication'))))):'',
  h('div',{class:'row'},...s.links.map(l=>riOpenLink(l.url,l.label)),h('a',{href:'#library',onclick:()=>$('ri-source').close()},'Show in project library')))}
function riShowPublication(id){const p=riPub(id);if(!p)return;const pub=p.publication;
 riDialog(pub.title,riDefs([['Field',pub.field||'—'],['Series',pub.series||'—'],['Published',pub.published||'—'],['Library record',pub.recordId],
  ['Shared sources',String(p.shared_references)],['Salton',p.salton.toFixed(4)],['Jaccard',p.jaccard.toFixed(4)],['IDF-weighted',p.idf.toFixed(3)],
  ...(p.community?[['Topic community (local evaluation)',p.community]]:[])]),
  h('h4',{},'Sources it shares with this project'),h('ul',{},...p.shared.map(s=>h('li',{},riSrcButton(s.key,s.title)))),
  h('div',{class:'row'},pub.url?riOpenLink(pub.url,'Open Library publication'):'',p.inProject?h('span',{class:'ri-pill'},'In this project'):riAddButton(p)))}
function riRender(){riStats();$('ri-body').hidden=false;RIGRAPH=false;riLiterature();riInfluence();riRelations();riFields();riMethods();
 $('ri-saved').replaceChildren();if(!$('ri-network').hidden)riDrawGraph()}
$('ri-q').oninput=riLiterature;$('ri-only-linked').onchange=riLiterature;
$('ri-form').onsubmit=e=>{e.preventDefault();busy($('ri-run'),async()=>{$('ri-state').textContent='Reading the public citation corpus and analysing…';
 try{RI=await api(RIURL+'?min_shared='+encodeURIComponent($('ri-min').value))}catch(err){$('ri-state').textContent='';throw err}
 $('ri-state').textContent=RI.state==='no-sources'?'This project has no sources yet. Add references in the Library tab.':
  'Analysed '+riPlural(RI.coverage.items,'source')+' against '+RI.methods.provenance.corpus.citations.toLocaleString()+' public citations.';
 riRender()})};
$('ri-save').onclick=e=>busy(e.target,async()=>{if(!RI)return;
 const r=await api(RIURL+'/export',{method:'POST',body:JSON.stringify({expectedProjectRevision:D.project.revision,minShared:RI.parameters.min_shared})});
 await reload();
 $('ri-saved').replaceChildren(...r.files.map(f=>h('li',{},h('a',{href:HOME+'/'+encodeURIComponent(PID)+'/files/'+encodeURIComponent(f.artifactId)},f.filename),h('span',{class:'ri-meta'},' sha256 '+f.sha256.slice(0,12)+'…'))));
 say('Saved the analysis to this project ('+r.files.length+' files).')});
