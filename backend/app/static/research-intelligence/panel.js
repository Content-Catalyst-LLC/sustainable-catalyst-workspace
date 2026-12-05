// SC-RI-01: Research intelligence. Uses the dashboard's own helpers ($, h, api, say, busy, PURL, PID, D, reload, CITE, HOME).
const RIURL=PURL+'/intelligence';let RI=null,RIGRAPH=false,RIFOCUS=null,RIOPENER=null;
const RIV=['literature','influence','relations','fields','network','methods','export'];
const RIF={field:'',series:'',strength:0,shared:1,sort:'salton'};
const riPlural=(n,w,p)=>n+' '+(n===1?w:(p||w+'s'));
const riSrc=k=>RI&&RI.sources.find(s=>s.key===k);
const riPub=id=>RI&&RI.related.find(p=>p.publication_record_id===id);
const riMeasure=id=>RI&&RI.methods.measures.find(m=>m.id===id);
function riOpenLink(href,text){return h('a',{href,rel:'noopener noreferrer',target:'_blank'},text,h('span',{class:'ri-sr'},' (opens in a new tab)'))}
function riSrcButton(k,label){return h('button',{type:'button',class:'ri-link',onclick:ev=>riShowSource(k,ev.currentTarget)},label||((riSrc(k)||{}).title||k))}
function riPubButton(id,label){return h('button',{type:'button',class:'ri-link',onclick:ev=>riShowPublication(id,ev.currentTarget)},label)}
function riNetButton(nodeId,label){return h('button',{type:'button',class:'secondary ri-small',onclick:()=>riFocusOn(nodeId)},label||'Show in network')}
function riView(name,focus){for(const v of RIV){const on=v===name,t=$('ri-t-'+v);t.setAttribute('aria-selected',on?'true':'false');t.tabIndex=on?0:-1;$('ri-'+v).hidden=!on}
 if(focus)$('ri-t-'+name).focus();if(name==='network')riDrawGraph()}
for(const v of RIV){const t=$('ri-t-'+v);t.onclick=()=>riView(v);t.onkeydown=e=>{const i=RIV.indexOf(v);
 const n=e.key==='ArrowRight'?RIV[(i+1)%RIV.length]:e.key==='ArrowLeft'?RIV[(i+RIV.length-1)%RIV.length]:e.key==='Home'?RIV[0]:e.key==='End'?RIV[RIV.length-1]:null;
 if(n){e.preventDefault();riView(n,true)}}}

// Plain-language explanations, filled from the server's method definitions (the same text is saved with exports).
function riExplain(){for(const d of document.querySelectorAll('#intelligence .ri-explain')){const m=riMeasure(d.dataset.measure);if(!m)continue;
 d.replaceChildren(h('summary',{},'What does this show? ('+m.name+')'),h('p',{},m.plain),h('p',{class:'ri-meta'},'Example: '+m.example),
  h('p',{class:'ri-meta'},'Definition: '+m.definition),h('p',{},h('strong',{},'Limitations')),h('ul',{},...m.limits.map(l=>h('li',{},l))))}}
$('ri-howto').onclick=()=>{if(RI){riView('methods',true)}else say('Analyse the collected literature first; the explanations then appear beside each view.')};

function riStats(){const c=RI.coverage,d=$('ri-stats');d.hidden=false;
 const st=[['Sources collected',c.items],['Comparable (DOI, URL or Library)',c.comparable],['Found in public corpus',c.found_in_public_corpus],
  ['Related publications',RI.related.length],['Co-cited pairs',RI.cocitation.length],['Fields reached',RI.interdisciplinary.fields.length]];
 d.replaceChildren(...st.map(([k,v])=>h('div',{},h('dt',{},k),h('dd',{},String(v)))))}
function riOptions(sel,values,allLabel){const cur=sel.value;sel.replaceChildren(h('option',{value:''},allLabel),...values.map(v=>h('option',{value:v},v)));sel.value=values.includes(cur)?cur:''}

// Literature
function riLiterature(){const q=$('ri-q').value.trim().toLowerCase(),only=$('ri-only-linked').checked,f=$('ri-lit-field').value;
 const rows=RI.sources.filter(s=>(!q||(s.title+' '+s.authors+' '+s.key).toLowerCase().includes(q))&&(!only||s.publicCiters||s.cocitedWith.length||s.coupledPublications)
  &&(!f||s.citingFields.some(x=>x.field===f)));
 $('ri-lit-count').textContent='Showing '+rows.length+' of '+riPlural(RI.sources.length,'source')+'.';
 $('ri-sources').replaceChildren(...rows.map(s=>h('tr',{},
  h('td',{},riSrcButton(s.key,s.title),h('div',{class:'ri-meta'},[s.authors,s.year].filter(Boolean).join(' · ')),
   s.foundational?h('span',{class:'ri-pill warn'},'Foundational'):null,!s.comparable?h('span',{class:'ri-pill warn'},'Not comparable'):null,
   s.library?h('span',{class:'ri-pill'},'Library publication'):null),
  h('td',{},{'library-record':'Library record','doi':'DOI','url':'URL','text-only':'Text only'}[s.identifier]),
  h('td',{class:'num'},String(s.publicCiters)),h('td',{class:'num'},String(s.cocitedWith.length)),h('td',{class:'num'},String(s.coupledPublications)),
  h('td',{},s.citingFields.length?s.citingFields.map(f=>f.field+' ('+f.publications+')').join(', '):'—'))));
 if(!rows.length)$('ri-sources').append(h('tr',{},h('td',{colspan:'6',class:'muted'},'No sources match.')))}

// Shared and influential
function riInfluence(){const r=$('ri-rank');
 r.replaceChildren(...RI.influential.map(x=>h('li',{},riSrcButton(x.key,x.title),h('div',{class:'ri-meta'},x.inText),h('p',{class:'ri-why'},x.why.join('; ')+'.'),
  riNetButton('src:'+x.key))));
 if(!RI.influential.length)r.replaceChildren(h('li',{class:'muted'},'None of this project’s sources is cited in the public corpus.'))}

// Relationships, with filters shared by the network view
function riPasses(p){const pub=p.publication;return(!RIF.field||pub.field===RIF.field)&&(!RIF.series||pub.series===RIF.series)&&p.salton>=RIF.strength&&p.shared_references>=RIF.shared}
function riFiltered(){const k={salton:p=>p.salton,jaccard:p=>p.jaccard,idf:p=>p.idf,shared:p=>p.shared_references}[RIF.sort];
 return RI.related.filter(riPasses).sort((a,b)=>k(b)-k(a)||b.salton-a.salton||a.publication_record_id.localeCompare(b.publication_record_id))}
function riStrength(s){return s>=0.5?'very strong':s>=0.3?'strong':s>=0.1?'moderate':'weak'}
function riPubItem(p){const pub=p.publication;return h('li',{},
 riPubButton(p.publication_record_id,pub.title),h('span',{class:'ri-meta'},[pub.field,pub.series,pub.published].filter(Boolean).join(' · ')),
 h('span',{class:'ri-measures'},riPlural(p.shared_references,'shared source')+' · Salton '+p.salton.toFixed(3)+' ('+riStrength(p.salton)+') · Jaccard '+p.jaccard.toFixed(3)+' · IDF '+p.idf.toFixed(2)),
 h('div',{},'Shares: ',...p.shared.flatMap((s,i)=>[i?', ':'',riSrcButton(s.key,s.title)])),
 h('div',{class:'row'},pub.url?riOpenLink(pub.url,'Open publication'):'',riNetButton('pub:'+p.publication_record_id),
  p.inProject?h('span',{class:'ri-pill'},'In this project'):riAddButton(p)))}
function riAddButton(p){return h('button',{type:'button',class:'secondary ri-small','aria-label':'Add “'+p.publication.title+'” to project',onclick:ev=>busy(ev.target,async()=>{
 await api(CITE+'/projects/'+encodeURIComponent(PID)+'/import-library',{method:'POST',body:JSON.stringify({recordId:p.publication_record_id,expectedProjectRevision:D.project.revision})});
 await reload();p.inProject=true;ev.target.replaceWith(h('span',{class:'ri-pill'},'Added; analyse again to include it'));say('Added “'+p.publication.title+'” to this project’s library.')})},'Add to project')}
function riRelations(){const rows=riFiltered();
 $('ri-rel-count').textContent='Showing '+rows.length+' of '+riPlural(RI.related.length,'related publication')+(rows.length<RI.related.length?' (filtered).':'.');
 $('ri-related').replaceChildren(...rows.map(riPubItem));
 if(!rows.length)$('ri-related').replaceChildren(h('li',{class:'muted'},RI.related.length?'No related publication matches these filters.':'No public publication shares '+RI.parameters.min_shared+' or more sources with this project. Try a lower minimum.'));
 $('ri-cocited').replaceChildren(...RI.cocitation.map(c=>h('li',{},h('div',{},riSrcButton(c.a,c.aTitle),' and ',riSrcButton(c.b,c.bTitle)),
  h('span',{class:'ri-measures'},'Cited together by '+riPlural(c.co_citing_publications,'public publication')))));
 if(!RI.cocitation.length)$('ri-cocited').replaceChildren(h('li',{class:'muted'},'No pair of project sources is cited together often enough.'))}
function riSetFilters(){RIF.field=$('ri-f-field').value;RIF.series=$('ri-f-series').value;RIF.strength=Number($('ri-f-strength').value)||0;
 RIF.shared=Math.max(1,Number($('ri-f-shared').value)||1);RIF.sort=$('ri-f-sort').value;riRelations();RIGRAPH=false;if(!$('ri-network').hidden)riDrawGraph()}
for(const id of ['ri-f-field','ri-f-series','ri-f-strength','ri-f-shared','ri-f-sort'])$(id).onchange=riSetFilters;
$('ri-f-reset').onclick=()=>{$('ri-f-field').value='';$('ri-f-series').value='';$('ri-f-strength').value='0';$('ri-f-shared').value='1';$('ri-f-sort').value='salton';riSetFilters()};
function riFilterField(f){$('ri-f-field').value=f;riSetFilters();riView('relations',true)}

// Interdisciplinary
function riFields(){const x=RI.interdisciplinary,max=Math.max(1,...x.fields.map(f=>f.relatedPublications+f.projectSources));
 $('ri-field-bars').replaceChildren(...x.fields.map(f=>h('div',{class:'ri-bar'},h('button',{type:'button',class:'ri-link',onclick:()=>riFilterField(f.field),'aria-label':'Show related publications in '+f.field},f.field),
  h('span',{class:'track',role:'img','aria-label':f.relatedPublications+' related publications, '+f.projectSources+' project sources'},
   h('span',{class:'a',style:'width:'+(100*f.relatedPublications/max)+'%'}),h('span',{class:'b',style:'width:'+(100*f.projectSources/max)+'%'})),
  h('span',{class:'ri-meta'},f.relatedPublications+' related · '+f.projectSources+' own'))));
 if(!x.fields.length)$('ri-field-bars').replaceChildren(h('p',{class:'muted'},'No field information: no related or Library sources yet.'));
 else $('ri-field-bars').prepend(h('p',{class:'hint'},'Dark: related publications. Grey: this project’s own Library sources.'));
 $('ri-bridges').replaceChildren(...x.bridgingSources.map(b=>h('li',{},riSrcButton(b.key,b.title),h('span',{class:'ri-meta'},'Cited in '+b.fields.map(f=>f.field+' ('+f.publications+')').join(', ')),riNetButton('src:'+b.key))));
 if(!x.bridgingSources.length)$('ri-bridges').replaceChildren(h('li',{class:'muted'},'No project source is cited in more than one field.'));
 $('ri-crosspairs').replaceChildren(...x.crossFieldCocitation.map(c=>h('li',{},h('div',{},riSrcButton(c.a,c.aTitle),' and ',riSrcButton(c.b,c.bTitle)),h('span',{class:'ri-meta'},c.fields.map(f=>f.field+' ('+f.publications+')').join(', ')))));
 if(!x.crossFieldCocitation.length)$('ri-crosspairs').replaceChildren(h('li',{class:'muted'},'No cross-field co-citation.'));
 const c=x.communities;$('ri-communities').replaceChildren(...(c.status==='deferred'?[h('p',{class:'muted'},c.reason)]:[
  h('p',{},h('span',{class:'ri-pill warn'},'Local evaluation · expert review pending'),' Method: '+((c.method||{}).used||'unknown')+'. '+riPlural(c.spanning,'related publication')+' span several communities.'),
  h('ul',{class:'items ri-list'},...c.communities.map(m=>h('li',{},h('span',{},m.label),h('span',{class:'ri-meta'},riPlural(m.relatedPublications,'related publication'))))),
  ...(c.limitations||[]).map(l=>h('p',{class:'hint'},l))]))}

// Network: the authoritative shared renderer draws either the filtered network or one item's neighbourhood.
function riSubgraph(){const g=RI.graph,max=Number($('ri-g-max').value)||30,useF=$('ri-g-filtered').checked;
 let pubs=g.nodes.filter(n=>n.kind==='publication'&&(!useF||riPasses(riPub(n.id.slice(4))||{publication:{},salton:0,shared_references:0})));
 pubs.sort((a,b)=>(b.salton||0)-(a.salton||0));const total=pubs.length;pubs=pubs.slice(0,max);
 let keep=new Set(['project',...pubs.map(n=>n.id),...g.nodes.filter(n=>n.kind==='citation').map(n=>n.id)]);
 if(RIFOCUS){const nb=new Set([RIFOCUS]);for(const e of g.edges){if(e.source===RIFOCUS)nb.add(e.target);if(e.target===RIFOCUS)nb.add(e.source)}
  if(RIFOCUS.startsWith('src:')||RIFOCUS.startsWith('pub:'))nb.add('project');keep=nb}
 const nodes=g.nodes.filter(n=>keep.has(n.id)),edges=g.edges.filter(e=>keep.has(e.source)&&keep.has(e.target));
 const used=new Set(nodes.map(n=>n.community).filter(Boolean));
 return {graph:{...g,nodes,edges,nodeCount:nodes.length,edgeCount:edges.length,...(g.communities?{communities:g.communities.filter(c=>used.has(c.id))}:{})},total,drawn:pubs.length}}
function riLabelOf(id){const n=RI.graph.nodes.find(x=>x.id===id);return n?n.label:id}
function riFocusOn(id){if(!RI.graph.nodes.some(n=>n.id===id)){say('This item has no relationships to draw.',true);return}
 RIFOCUS=id;RIGRAPH=false;const d=$('ri-source');if(d.open)d.close();riView('network',true)}
$('ri-focus-clear').onclick=()=>{RIFOCUS=null;RIGRAPH=false;riDrawGraph();$('ri-t-network').focus()};
$('ri-g-filtered').onchange=$('ri-g-max').onchange=()=>{RIGRAPH=false;riDrawGraph()};
function riDrawGraph(){if(RIGRAPH||!RI)return;const el=$('ri-graph');RIGRAPH=true;
 $('ri-focus').hidden=!RIFOCUS;if(RIFOCUS)$('ri-focus-text').textContent='Showing the neighbourhood of “'+riLabelOf(RIFOCUS)+'”.';
 if(!window.SCSharedResearchGraphRuntime){el.replaceChildren(h('p',{class:'muted',style:'padding:12px'},'The network view is unavailable (the shared renderer did not pass its integrity check). All relationships are listed in the other views.'));return}
 const sub=riSubgraph();
 if(sub.graph.nodeCount<2){el.replaceChildren(h('p',{class:'muted',style:'padding:12px'},'No relationships to draw with these filters.'));$('ri-graph-note').textContent='';return}
 const m=document.createElement('div');el.replaceChildren(m);
 window.SCSharedResearchGraphRuntime.create().render(m,sub.graph,{title:RIFOCUS?'Neighbourhood of '+riLabelOf(RIFOCUS):'Project citation network',inspector:false,colorBy:sub.graph.communities&&sub.graph.communities.length?'community':'group',
  labels:{kicker:'WORKSPACE / RESEARCH INTELLIGENCE',footLeft:'Shared renderer · Citation Studio and the Library remain the records',footRight:'Select a source or publication'},
  onSelect:n=>{if(n.sourceKey)riShowSource(n.sourceKey);else if(n.id&&n.id.startsWith('pub:'))riShowPublication(n.id.slice(4))}});
 $('ri-graph-note').textContent=sub.graph.nodeCount+' nodes, '+sub.graph.edgeCount+' relationships'+(RIFOCUS?'.':'; '+sub.drawn+' of '+sub.total+' related publications drawn (strongest first).')+' '+(RI.graph.limitations||[]).join(' ')}

// Methods and limits
function riDefs(pairs){return h('dl',{class:'ri-defs'},...pairs.flatMap(([k,v])=>[h('dt',{},k),h('dd',{},v)]))}
function riMethods(){const m=RI.methods,u=m.uncertainty,p=m.provenance,v=p.versions||{},pct=x=>Math.round(100*x)+'%';
 $('ri-method-body').replaceChildren(h('h4',{},'How to read these results'),
  ...m.measures.map(x=>h('section',{class:'ri-measure'},h('h5',{},x.name),h('p',{},x.plain),h('p',{class:'ri-meta'},'Example: '+x.example),h('p',{class:'ri-meta'},'Definition: '+x.definition),
   h('ul',{},...x.limits.map(l=>h('li',{},l))))),
  h('h4',{},'Parameters'),riDefs([['Minimum shared sources',String(RI.parameters.min_shared)],['Foundational threshold','cited by more than '+RI.parameters.max_citers+' publications, this project included'],['Relation',RI.parameters.relation]]),
  h('h4',{},'Uncertainty and coverage'),riDefs([['Comparable sources',pct(u.comparableShare)],['Sources found in the public corpus',pct(u.foundInCorpusShare)],['Note',u.note]]),
  h('h4',{},'Limitations of this analysis'),h('ul',{},...m.limitations.map(l=>h('li',{},l))),
  h('h4',{},'Interpretation'),h('p',{},typeof m.interpretation==='string'?m.interpretation:JSON.stringify(m.interpretation)),
  h('h4',{},'Provenance'),riDefs([['Public corpus','fingerprint '+p.corpus.fingerprint_sha256.slice(0,16)+'…, '+p.corpus.citations.toLocaleString()+' citations'],
   ['Library catalogue',p.catalogue.fingerprint?'fingerprint '+String(p.catalogue.fingerprint).slice(0,16)+'…':'unavailable (titles and fields omitted)'],
   ['Analysis package','sc-library-analysis '+(v.sc_library_analysis||'')+' (shared_references)'],['Network renderer','shared research graph runtime '+(v.sharedRenderer||'unavailable')],
   ['Computed in','Workspace (this project’s sources never leave it)'],['Stored','No, unless you save it']]),
  h('h4',{},'Guardrails'),riDefs(Object.entries(m.guardrails).map(([k,x])=>[k.replace(/_/g,' '),String(x)])),
  h('details',{},h('summary',{},'Core run record (sc-library-analysis provider run)'),h('pre',{},JSON.stringify(RI.coreRun,null,1))))}

// Records: Citation Studio sources and Library publications, with links to the originals and to the network
function riDialog(opener,title,...body){RIOPENER=opener||document.activeElement;$('ri-source-title').textContent=title;$('ri-source-body').replaceChildren(...body);const d=$('ri-source');if(!d.open)d.showModal()}
$('ri-source-close').onclick=()=>$('ri-source').close();
$('ri-source').addEventListener('close',()=>{if(RIOPENER&&RIOPENER.isConnected&&!$('ri-network').contains(RIOPENER))RIOPENER.focus()});
function riShowSource(k,opener){const s=riSrc(k);if(!s)return;
 const related=RI.related.filter(p=>p.shared_project_keys.includes(k));
 riDialog(opener,s.title,h('p',{class:'ri-src-ref'},s.reference),
  riDefs([['Citation key',s.key],['In-text',s.inText],['Identifier',s.doi?'DOI '+s.doi:s.url||'none (text only; not comparable)'],
   ['Public citing publications',String(s.publicCiters)],['Related publications',String(s.coupledPublications)],
   ['Cited in fields',s.citingFields.map(f=>f.field+' ('+f.publications+')').join(', ')||'—'],
   ...(s.foundational?[['Foundational','Cited by more than '+RI.parameters.max_citers+' publications (this project included), so excluded from coupling']]:[]),
   ...Object.entries(s.provenance).map(([k2,v])=>['Provenance: '+k2,String(v)])]),
  s.cocitedWith.length?h('div',{},h('h4',{},'Co-cited with'),h('ul',{},...s.cocitedWith.map(c=>h('li',{},riSrcButton(c.key),' — '+riPlural(c.count,'publication'))))):'',
  related.length?h('div',{},h('h4',{},'Related publications that share it'),h('ul',{},...related.slice(0,8).map(p=>h('li',{},riPubButton(p.publication_record_id,p.publication.title)))),
   related.length>8?h('p',{class:'ri-meta'},'and '+(related.length-8)+' more in Relationships.'):''):'',
  h('div',{class:'row'},...s.links.map(l=>riOpenLink(l.url,l.label)),riNetButton('src:'+k),h('a',{href:'#library',onclick:()=>$('ri-source').close()},'Show in project library')))}
function riShowPublication(id,opener){const p=riPub(id);if(!p)return;const pub=p.publication;
 riDialog(opener,pub.title,riDefs([['Field',pub.field||'—'],['Series',pub.series||'—'],['Published',pub.published||'—'],['Library record',pub.recordId],
  ['Shared sources',String(p.shared_references)],['Salton',p.salton.toFixed(4)+' ('+riStrength(p.salton)+')'],['Jaccard',p.jaccard.toFixed(4)],['IDF-weighted',p.idf.toFixed(3)],
  ...(p.community?[['Topic community (local evaluation)',p.communityLabel||p.community]]:[])]),
  h('h4',{},'Sources it shares with this project'),h('ul',{},...p.shared.map(s=>h('li',{},riSrcButton(s.key,s.title)))),
  h('div',{class:'row'},pub.url?riOpenLink(pub.url,'Open Library publication'):'',riNetButton('pub:'+id),p.inProject?h('span',{class:'ri-pill'},'In this project'):riAddButton(p)))}

function riRender(){riStats();$('ri-body').hidden=false;RIGRAPH=false;RIFOCUS=null;riExplain();
 riOptions($('ri-lit-field'),[...new Set(RI.sources.flatMap(s=>s.citingFields.map(f=>f.field)))].sort(),'Any field');
 riOptions($('ri-f-field'),[...new Set(RI.related.map(p=>p.publication.field).filter(Boolean))].sort(),'All fields');
 riOptions($('ri-f-series'),[...new Set(RI.related.map(p=>p.publication.series).filter(Boolean))].sort(),'All series');
 RIF.field=$('ri-f-field').value;RIF.series=$('ri-f-series').value;
 riLiterature();riInfluence();riRelations();riFields();riMethods();$('ri-saved').replaceChildren();if(!$('ri-network').hidden)riDrawGraph()}
$('ri-q').oninput=riLiterature;$('ri-only-linked').onchange=riLiterature;$('ri-lit-field').onchange=riLiterature;
$('ri-form').onsubmit=e=>{e.preventDefault();busy($('ri-run'),async()=>{$('ri-state').textContent='Reading the public citation corpus and analysing…';
 try{RI=await api(RIURL+'?min_shared='+encodeURIComponent($('ri-min').value))}catch(err){$('ri-state').textContent='';throw err}
 $('ri-state').textContent=RI.state==='no-sources'?'This project has no sources yet. Add references in the Library tab.':
  'Analysed '+riPlural(RI.coverage.items,'source')+' against '+RI.methods.provenance.corpus.citations.toLocaleString()+' public citations.';
 riRender()})};
$('ri-save').onclick=e=>busy(e.target,async()=>{if(!RI)return;
 const r=await api(RIURL+'/export',{method:'POST',body:JSON.stringify({expectedProjectRevision:D.project.revision,minShared:RI.parameters.min_shared})});
 await reload();
 $('ri-saved').replaceChildren(...r.files.map(f=>h('li',{},h('a',{href:HOME+'/'+encodeURIComponent(PID)+'/files/'+encodeURIComponent(f.artifactId)},f.filename),h('span',{class:'ri-meta'},' sha256 '+f.sha256.slice(0,12)+'…'))),
  h('li',{class:'ri-meta'},'Results fingerprint '+r.resultsSha256.slice(0,16)+'… (a re-run with the same inputs gives the same fingerprint).'));
 say('Saved the analysis to this project ('+r.files.length+' files).')});
