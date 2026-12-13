'use strict';
const $=id=>document.getElementById(id), node=(tag,text,cls)=>{
  const e=document.createElement(tag); e.textContent=text??''; if(cls)e.className=cls;return e;
};
let timer,toast,current,busy=false,sequence=0;
const fmt=n=>n==null?'—':Number(n.toFixed(2)).toString();
const clock=n=>[Math.floor(n/3600),Math.floor(n/60)%60,Math.floor(n)%60].map(x=>String(x).padStart(2,'0')).join(':');
function notify(text){clearTimeout(toast);$('notice').hidden=false;$('notice').textContent=text;toast=setTimeout(()=>$('notice').hidden=true,5000);}
function signedIn(ok){$('login').hidden=ok;$('app').hidden=!ok;if(!ok){clearTimeout(timer);$('live').textContent='Locked';$('live').className='';$('elapsed').textContent='';$('link').value='';$('link').hidden=true;}}
async function api(action,extra={}){
 const r=await fetch('/api',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({action,...extra}),signal:AbortSignal.timeout(18000)});
 if(r.status===401){signedIn(false);throw Error(action==='login'?'Invalid login key':'Sign in to continue');}
 if(r.status===403)throw Error('Check the console HTTPS origin');
 if(!r.ok)throw Error(await r.json().catch(()=> 'Request failed'));
 return action==='report'?r.blob():r.json();
}
const cards=[
 ['cpu','CPU load','%','M5 5h14v14H5z M9 9h6v6H9z M9 2v3m6-3v3M9 19v3m6-3v3M2 9h3m-3 6h3m14-6h3m-3 6h3'],
 ['ram','RAM',' MiB','M2 6h20v12H2z M6 10v4m4-4v4m4-4v4m4-4v4M6 18v2m6-2v2m6-2v2'],
 ['guests','Guests','','M14 7a4 4 0 1 1-8 0 4 4 0 1 1 8 0M2 21v-2q0-5 8-5t8 5v2zM18 4q6 4 0 7m2 4q3 1 2 6'],
 ['outbound','Outbound',' Mbps','M12 16V2m-6 6 6-6 6 6M3 14v7h18v-7'],
 ['inbound','Inbound',' Mbps','M12 2v14m-6-6 6 6 6-6M3 14v7h18v-7'],
 ['ffmpeg','FFmpeg','','M3 3h18v18H3z M7 3v18M17 3v18M3 9h4m10 0h4M3 15h4m10 0h4']];
for(const [k,label,u,path] of cards){
 const card=node('div','','card');
 card.innerHTML='<svg viewBox="0 0 24 24"><path d="'+path+'"/></svg><div>'+label+'<b id="'+k+'"></b><small id="'+k+'peak"></small></div>';
 $('cards').append(card);
}
function graph(rows){
 const c=document.querySelector('canvas'),g=c.getContext('2d');
 g.clearRect(0,0,1100,350);g.font='22px system-ui';
 const max=(k,min)=>Math.max(min,Math.ceil(Math.max(0,...rows.map(r=>r[k]))/5)*5);
 const cpu=max('cpu',100),out=max('outbound',5);
 for(let i=0;i<5;i++){
   let y=30+i*67;g.fillStyle='#2c405c';g.fillRect(90,y,915,1);
   g.fillStyle='#8bddb4';g.fillText(fmt(cpu*(4-i)/4)+'%',5,y+6);
   g.fillStyle='#71bbff';g.fillText(fmt(out*(4-i)/4),1015,y+6);
 }
 for(const [k,scale,color] of [['cpu',cpu,'#45eb8e'],['outbound',out,'#4caaff']]){
   g.beginPath();g.strokeStyle=color;g.lineWidth=5;g.lineJoin='round';
   rows.forEach((r,i)=>{if(r[k]!=null)g.lineTo(1005-(rows.length-1-i)*915/59,298-268*r[k]/scale);});g.stroke();
 }
 g.fillStyle='#adbed4';g.fillText('−5 min',90,335);g.fillText('Now',956,335);
}
function row(...children){let r=node('div','','row');r.append(...children);return r;}
let savedLanguages='';
function subtitleSettings(d){
 const key=JSON.stringify(d.subtitle_languages);
 if(!key||savedLanguages===key)return;
 savedLanguages=key;
 const names=typeof Intl.DisplayNames==='function'?new Intl.DisplayNames(['en'],{type:'language'}):null;
 const choices=d.subtitle_choices.map(c=>[names?names.of(c):c,c]).sort();
 $('subtitleLanguages').replaceChildren(...[0,1,2,3].map(i=>{
   const label=node('label',i?'Extra '+i+' ':'Default ');
   const sel=node('select');
   if(i)sel.add(new Option('None',''));
   for(const [name,c] of choices)sel.add(new Option(name,c));
   sel.value=d.subtitle_languages[i]||'';
   label.append(sel);return label;
 }));
 $('subtitleProvider').textContent=d.subtitle_provider?'Local tracks and HTTPS provider':'Local and embedded tracks only';
}
$('saveSubtitles').onclick=()=>run('subtitle-settings',{languages:[...$('subtitleLanguages').querySelectorAll('select')].map(s=>s.value).filter(Boolean)});
function render(d){
 subtitleSettings(d);
 current=d;signedIn(true);
 const stats=d.stats,last=d.rows.at(-1)||{},party=d.party,idle=d.state==='idle';
 $('live').textContent=d.state==='playing'?'Live':d.state[0].toUpperCase()+d.state.slice(1);
 $('live').className=d.state==='playing'?'on':'';
 $('elapsed').textContent='Session '+clock(d.seconds);
 for(const [k,,u] of cards){
   const val=k==='guests'?d.guests.length:last[k];
   $(k).textContent=fmt(val)+(val==null?'':u);
   $(k+'peak').textContent=k==='guests'?stats.joined+' total joined':'Peak '+fmt(stats[k+'_peak'])+u;
 }
 graph(d.rows);
 $('caption').textContent=d.waiting_for_media?'Waiting for full movie':d.opening?'Playing opening · preparing full movie':idle?'Select a movie to begin':party?'Watch party':'Independent stream';
 $('title').textContent=shortName(d.title)||'No active party';
 $('progress').value=d.duration?d.position/d.duration:0;
 $('times').textContent=clock(d.position||0)+' / '+clock(d.duration||0)
   +(d.history_error?' · Save failed':d.saved_position!=null?' · Saved at '+clock(d.saved_position):'');
 $('toggle').textContent=d.state==='playing'?'Ⅱ':'▶';
 $('toggle').title=d.state==='playing'?'Pause everyone':'Play for everyone';
 $('toggle').disabled=!party||d.state==='ended';
 document.querySelectorAll('[data-act]').forEach(b=>b.disabled=b.dataset.act==='stop'?idle:!party||d.basic||(b.dataset.act==='queue-next'&&!d.queue.length));
 const pending=d.scan.job.pending||[];
 $('count').textContent=(d.queue.length+pending.length)+' queued';
 libraryStatus(d);
 const select=$('catalog');
 $('add').textContent=idle&&!pending.length?'▶ Play':'＋ Add to queue';
 $('add').disabled=(!idle&&!party)||!select.value||version!==d.scan.version||d.scan.running;
 const room=!!d.join_code;
 $('watchNow').disabled=!room;
 $('roomControls').hidden=$('joinCode').hidden=$('endSession').hidden=!room;
 $('joinCode').textContent=room?d.join_url+' · '+d.join_code:'';
 if(room&&idle){$('live').textContent='Room open';$('caption').textContent='Room open · Select a title to play';}
 if(!room){$('link').hidden=true;$('link').value='';}
 document.querySelector('[data-act="stop"]').disabled=idle&&!pending.length;
 $('pending').replaceChildren(...pending.map((name,i)=>{
   const j=d.scan.job;
   const item=row(node('span',shortName(name)),node('small',i||j.opening?'Waiting':(j.mode+' '+j.percent+'%')));
   if(j.pending_id){
     const skip=node('button',!i&&!j.opening&&/Converting|Remuxing|Checking output/.test(j.mode)?'Skip conversion':'Remove');
     skip.onclick=()=>run('remove-pending',{index:i,pending_id:j.pending_id});
     item.append(skip);
   }
   return item;
 }));
 $('auto').checked=d.auto;$('auto').disabled=!party||d.basic;$('invite').disabled=!room;
 if(!party){$('link').hidden=true;$('link').value='';}
 const q=$('items');
 if(q.dataset.queue!==JSON.stringify([d.queue,d.revision])){
   q.dataset.queue=JSON.stringify([d.queue,d.revision]);
   q.replaceChildren(...d.queue.map((t,index)=>{
     const item=row(node('span',(index+1)+'. '+shortName(t)));
     for(const [symbol,delta,title] of [['↑',-1,'Move up'],['↓',1,'Move down'],['×',0,'Remove']]){
       let b=node('button',symbol);b.title=title;b.setAttribute('aria-label',title+' '+t);
       b.disabled=index+delta<0||index+delta>=d.queue.length;
       b.onclick=()=>run(delta?'queue-move':'queue-remove',{index,to:index+delta,revision:d.revision});item.append(b);
     }
     return item;
   }));
 }
 $('connected').textContent=d.guests.length+' connected';
 $('people').replaceChildren(...d.guests.map(p=>{
    const label=node('span',p.name);label.append(node('small','Connected '+clock(p.seconds)));
    return row(label,node('em',p.state,p.state));
 }));
 if(!d.guests.length)$('people').append(row('No connected guests'));
 $('events').replaceChildren(...d.events.map(([t,msg])=>row(node('time',new Date(t).toLocaleTimeString([], {hour12:false})),node('span',msg))));
 const fields=[['Average CPU load',fmt(stats.cpu_avg)+'%'],['Peak CPU load',fmt(stats.cpu_peak)+'%'],['Average RAM',fmt(stats.ram_avg)+' MiB'],['Peak RAM',fmt(stats.ram_peak)+' MiB'],['Total outbound',fmt(stats.tx/1e6)+' MB'],['Total inbound',fmt(stats.rx/1e6)+' MB'],['Peak guests',fmt(stats.guests_peak)],['Buffering events',stats.buffering],['Encoder restarts',stats.restarts],['Titles started',stats.played]];
 $('stats').replaceChildren(...fields.map(([name,value])=>row(node('span',name),node('b',value))));
}
async function run(action='status',data={}){
 if(busy&&action==='status')return;
 if(busy){notify('Command pending · try again');return;}
 clearTimeout(timer);busy=action!=='status';const id=++sequence;
 try{const view=await api(action,data);if(id===sequence)render(view);}
 catch(err){if(id===sequence&&$('login').hidden){notify(err.message);if(action==='status'){$('live').textContent='Offline';$('live').className='';}}}
 finally{if(id!==sequence)return;busy=false;if($('login').hidden)timer=setTimeout(()=>run(),Number($('rate').value));}
}
$('login').onsubmit=async e=>{
 e.preventDefault();try{await api('login',{key:$('secret').value});$('fail').textContent='';signedIn(true);run('login-scan');}
 catch(err){$('fail').textContent=err.message;}finally{$('secret').value='';}
};
$('logout').onclick=async()=>{try{await api('logout');location.reload();}catch(err){notify(err.message);}};
$('add').onclick=()=>choose([library[Number($('catalog').value)]]);
$('quick').oninput=quickSelect;
$('quick').onkeydown=e=>{if(e.key==='Enter'&&!$('add').disabled)$('add').click();};
$('watchNow').onclick=async()=>{
 const tab=window.open('about:blank','_blank');
 if(!tab)return notify('Allow a new tab or use Copy guest link');
 tab.opener=null;
 try{tab.location.replace((await api('invite')).url);}catch(err){tab.close();notify(err.message);}
};
$('toggle').onclick=()=>run(current.state==='playing'?'pause':'resume');
$('auto').onchange=()=>run('auto',{value:$('auto').checked});
$('endSession').onclick=()=>{
 if(confirm('End the session for everyone and revoke the link and code?'))run('end-session');
};
document.querySelectorAll('[data-act]').forEach(b=>b.onclick=()=>{
 if(b.dataset.act==='stop'&&!confirm('Stop playback and clear the queue? The screening room stays open.'))return;
 run(b.dataset.act,{revision:current.revision});
});
$('invite').onclick=async()=>{
 try{const {url}=await api('invite');try{await navigator.clipboard.writeText(url);notify('Guest link copied');}
 catch{$('link').hidden=false;$('link').value=url;$('link').select();}}
 catch(err){notify(err.message);}
};
$('export').onclick=async()=>{
 try{const a=node('a');a.href=URL.createObjectURL(await api('report'));a.download='screening-session.csv';a.click();setTimeout(()=>URL.revokeObjectURL(a.href),2000);}
 catch(err){notify(err.message);}
};
function navigation(){
 const browse=location.hash==='#library';
 $('overview').hidden=browse;
 $('library').hidden=!browse;
 document.querySelectorAll('nav a').forEach(a=>a.classList.toggle('active',a.hash===(location.hash||'#overview')));}
window.addEventListener('hashchange',navigation);navigation();

let library=[],version='',loading=false,page=0,previousMode='';
let names=new Map();
const shortName=t=>names.get(t)||t;
function shortTitle(t){
 let title=t.kind==='show'?t.title:t.name;
 title=title.replace(/[ ._-]+(?:REPACK|PROPER|MULTI|10bit|8bit|HDR10|UHD|BDRIP|BRRIP|DVDRIP|REMUX|HEVC|DTS|EAC3|AAC|AC3|XVID|AVC|TRUEHD)\b.*/i,'');
 return title.length>72?title.slice(0,69)+'…':title;
}
const typeOf=t=>t.kind==='show'?'Episode':'Movie';
function idleNow(){return current.state==='idle'&&!current.scan.job.pending?.length;}
function choose(list,resume=true){
 if(!list.length||!list[0])return;
 run(idleNow()?'play-selection':'queue-selection',{indices:list.map(t=>t.i),version,resume:idleNow()&&resume});
}
function matches(t,q){
 return !q||q.split(/\s+/).every(term=>[t.name,t.title,t.group,t.file,t.source].join(' ').toLowerCase().replace(/[._]/g,' ').includes(term)||t.file.toLowerCase().includes(term));
}
function quickSelect(){
 const q=$('quick').value.trim().toLowerCase(),select=$('catalog'),old=select.value;
 const options=library.filter(t=>matches(t,q)).sort((a,b)=>sortText(shortName(a.title),shortName(b.title)));
 select.replaceChildren(...options.map(t=>new Option(shortName(t.title)+' · '+typeOf(t),String(t.i))));
 if(options.some(t=>String(t.i)===old))select.value=old;
 $('add').disabled=!select.value||!current||current.scan.running||version!==current.scan.version||(!current.party&&current.state!=='idle');
}
const sortText=(a,b)=>a.localeCompare(b,undefined,{numeric:true,sensitivity:'base'});
let progress={},historyKey='',historyBusy=false;
function renderHistory(data){
 progress=data.progress;
 $('plays').replaceChildren(...data.recent.map(h=>{
   const label=node('span',shortName(h.title));
   label.append(node('small',new Date(h.updated*1000).toLocaleString()+' · '+(h.state==='ended'?'Completed':clock(h.position)+' / '+clock(h.duration))));
   const r=row(label),t=library.find(x=>x.title===h.title);
   if(t)r.append(button(idleNow()?(progress[h.title]?.ended?'Replay':'Resume'):'+ Queue',()=>choose([t])));
   return r;
 }));
 if(!data.recent.length)$('plays').append(row('No plays recorded yet.'));
}
const seenWorkers=new Map();
function renderActivity(panel,j,ready){
 const workers=j.workers||[],now=Date.now();
 for(const w of workers)seenWorkers.set(w.name,now);
 const waiting=j.mode==='Waiting for next slot';
 const active=j.busy&&!waiting;
 const heading=node('div','','activityLine');
 const pending=j.pending?.length||0;
 heading.append(node('strong','Conversion activity'),node('small',ready+' ready · '+pending+' pending'));
 const parts=[heading];
 if(active){
   const line=node('div','','activityLine');
   line.append(node('b',j.title||'Checking media'),node('strong',(j.percent||0)+'%'));
   const bar=node('progress');bar.max=100;bar.value=j.percent||0;bar.setAttribute('aria-label','Preparation progress');
   const mode=j.mode?.split(' · ')[0];
   parts.push(line,bar,node('small',[mode,j.assigned||j.mode?.split(' · ').slice(1).join(' · '),j.elapsed!=null?clock(j.elapsed)+' elapsed':''].filter(Boolean).join(' · ')));
   if(j.fallback)parts.push(node('small','Retry after '+j.fallback+(j.retry_reason?' · '+j.retry_reason:''),'warn'));
 }else parts.push(node('small',waiting?'Waiting for a queue slot':'No conversion running'));
 const list=node('div','','machines');
 for(const w of workers){
   const assigned=active&&j.assigned===w.name;
   const state=assigned?(j.mode==='Contacting worker'?'Contacting':j.mode.startsWith('Checking output')?'Validating':'Assigned'):w.busy?'Busy':w.roots?.length===0?'No media':'Idle';
   const item=node('div','','machine');
   const line=node('div','','activityLine');
   line.append(node('b',w.name),node('strong',state,state==='Idle'?'idle':state==='No media'?'warn':'working'));
   const roots=w.roots?.map(r=>r==='tv'?'TV':'Movies').join(' + ')||'';
   item.append(line,node('small',[roots,w.age!=null?'Last seen '+w.age+'s ago':''].filter(Boolean).join(' · ')));
   list.append(item);
 }
 for(const [name,last] of seenWorkers){
   if(now-last>300000)seenWorkers.delete(name);
   else if(!workers.some(w=>w.name===name))list.append(node('small',name+' · Offline','warn'));
 }
 if(!workers.length)list.append(node('small','No Mac connected · Ubuntu available'));
 parts.push(list);
 panel.replaceChildren(...parts);
}
function libraryStatus(d){
 const s=d.scan,j=s.job;
 renderActivity($('libraryWorkers'),j,d.queue.length);
 renderActivity($('queueWorkers'),j,d.queue.length);
 const key=[d.history_revision,version,idleNow()].join();
 if(!historyBusy&&historyKey!==key){
   historyBusy=true;
   api('history').then(data=>{
     historyKey=key;renderHistory(data);
     if(idleNow())showRows();
   }).catch(err=>notify(err.message)).finally(()=>historyBusy=false);
 }
 $('nowTitle').textContent=d.title?d.state.toUpperCase()+' · '+shortName(d.title):'Ready to play';
 $('queueLink').textContent='Queue ('+(d.queue.length+(j.pending?.length||0))+') →';
 $('scan').disabled=s.running;
 $('scan').textContent=s.running?'Scanning…':'↻ Scan for new content';
 $('libCount').textContent=s.total+' titles';
 $('scanInfo').textContent=('Movies'+(s.smb?' + SMB':'')+(s.tv?' + TV':' · no TV mount'))+' · '+(s.error||
   (s.running?'Scanning in background…':s.last?new Date(s.last).toLocaleString()+' · '+s.added+' added · '+s.removed+' removed':'Waiting for first scan'));
 $('job').hidden=!j.error;
 $('job').textContent=j.error||[j.mode,j.step,j.title,j.busy?j.percent+'%':''].filter(Boolean).join(' · ');
 if(version!==s.version&&!loading){
   loading=true;
   api('catalogue').then(data=>{
     version=data.version;
     library=data.items.map((item,i)=>({...item,i}));
     names=new Map(library.map(t=>[t.title,shortTitle(t)]));
     quickSelect();
     showRows();
   }).catch(err=>notify(err.message)).finally(()=>loading=false);
 }
 $('checkAll').disabled=!s.checking&&(s.running||!library.length||version!==s.version);
 $('checkAll').textContent=s.checking?'Stop media check · '+s.check_done+' / '+s.check_total:'Check media · entire library';
 if(!$('library').hidden)refreshDetails();
 const mode=[s.checking,s.detail_revision,j.mode,j.percent,j.title,j.failed?.join(),idleNow(),d.party,d.basic,j.pending?.length,d.queue.length,s.running,s.version].join();
 if(previousMode!==mode){previousMode=mode;showRows();}
}
let kind='all',group='',season='',filter='all',checking=false,lastCheck='';
$('checkAll').onclick=()=>current.scan.checking?run('stop-check'):run('check-media',{all:true,version});
async function refreshDetails(){
 if(checking||!current||current.scan.running||version!==current.scan.version||$('library').hidden||!version)return;
 const key=version+'/'+current.scan.detail_revision;
 if(lastCheck===key)return;
 checking=true;
 const requested=version;
 try{
   const response=await api('media-details',{version});
   if(requested!==version)return;
   for(const [i,info,prepared] of response.items)Object.assign(library[i],info,{prepared});
   lastCheck=version+'/'+response.revision;
   showRows();
 }catch(e){notify(e.message);}
 finally{checking=false;}
}
function catalogueStates(){
 const j=current.scan.job,queued=new Set([...current.queue,...(j.pending||[])]),failed=new Set(j.failed||[]);
 const counts={all:library.length,ready:0,needs:0,active:0,queued:0,failed:0,unknown:0};
 for(const t of library){
   const active=j.busy&&j.title===t.title&&j.mode!=='Waiting for next slot';
   t.state=active?'active':queued.has(t.title)?'queued':failed.has(t.title)?'failed':
     t.prepared||t.requirement==='Ready'?'ready':!t.requirement?'unknown':t.requirement==='Check failed'?'failed':'needs';
   counts[t.state]++;
 }
 const labels={all:'All',ready:'Ready to play',needs:'Requires processing',active:'Converting',queued:'Queued',failed:'Failed',unknown:'Unchecked'};
 $('readiness').replaceChildren(...Object.keys(labels).map(k=>{
   const b=button('',()=>{filter=k;page=0;showRows();},false,filter===k);
   b.dataset.state=k;b.setAttribute('aria-pressed',String(filter===k));
   b.append(node('small',labels[k]),node('strong',counts[k].toLocaleString()));return b;
 }));
 $('coverage').textContent='Login finds new files. Check media reads codecs and duration without converting.';
}
function mediaDetails(t,info){
 const j=current.scan.job;
 const quality=t.height&&t.width?t.width+'×'+t.height:null;
 const size=t.size?(t.size>=1073741824?(t.size/1073741824).toFixed(1)+' GB':Math.ceil(t.size/1048576)+' MB'):null;
 const detail=[t.source,t.format,quality,t.video,t.audio,t.seconds?clock(t.seconds):null,size].filter(Boolean);
 if(detail.length)info.append(node('small',detail.join(' · '),'tech'));
 const label={active:j.mode+' · '+j.percent+'%',ready:t.prepared?'Ready · Prepared':'Ready',queued:'Queued',
   needs:t.requirement+' required',failed:t.requirement==='Check failed'?'Check failed':'Failed',unknown:'Unchecked'}[t.state];
 const badge=node('em',label,'badge');badge.dataset.state=t.state;info.append(badge);
 if(t.state==='active'&&j.assigned&&!j.mode.includes(j.assigned))info.append(node('small',j.assigned));
}
function button(text,fn,disabled=false,active=false){
 const b=node('button',text);b.disabled=disabled;b.onclick=fn;
 if(active)b.className='selected';
 return b;
}
function enter(k,g='',n=''){
 kind=k;group=g;season=n;page=0;
 $('search').value='';$('sort').value='default';showRows();
}
const categories={all:'All titles',movie:'Movies',show:'TV shows',collection:'Collections',new:'New this scan'};
function showRows(){
 if(!current)return;
 catalogueStates();
 const query=$('search').value.trim().toLowerCase(),sort=$('sort').value;
 const grouping=!group&&(kind==='show'||kind==='collection');
 const idle=idleNow(),locked=current.scan.running||current.scan.version!==version||(!current.party&&current.state!=='idle');
 $('types').replaceChildren(...Object.entries(categories).map(([k,v])=>button(v,()=>enter(k),false,k===kind)));
 let rows=library.filter(t=>(kind==='all'||kind===t.kind||(kind==='new'&&t.fresh)||
   (kind==='collection'&&t.kind==='movie'&&t.group))&&(!group||t.group===group));
 const seasons=[...new Set(rows.filter(t=>t.season!=null).map(t=>t.season))].sort((a,b)=>a-b);
 $('trail').replaceChildren();$('seasons').replaceChildren();
 if(group){
   $('trail').append(button('‹ '+categories[kind],()=>enter(kind)),node('h3',group));
   if(kind==='show'&&seasons.length){
     $('seasons').append(button('All seasons',()=>enter(kind,group),false,season===''));
     for(const n of seasons)$('seasons').append(button(n?'Season '+n:'Specials',()=>enter(kind,group,n),false,season===n));
   }
 }
 rows=rows.filter(t=>(filter==='all'||t.state===filter)&&(season===''||t.season===season)&&matches(t,query));
 if(grouping){
   const index=new Map();
   for(const t of rows){
     if(!index.has(t.group))index.set(t.group,{title:t.group,count:0,ready:0,seasons:new Set(),year:0});
     const item=index.get(t.group);
     item.count++;if(t.state==='ready')item.ready++; if(t.season!=null)item.seasons.add(t.season);
     item.year=Math.max(item.year,t.year||0);
   }
   rows=[...index.values()];
 }
 const title=t=>grouping?t.title:shortName(t.title);
 rows.sort((a,b)=>{
   const alpha=sortText(title(a),title(b));
   if(sort==='az')return alpha;
   if(sort==='za')return -alpha;
   if(sort==='year')return (b.year||0)-(a.year||0)||alpha;
   if(group&&kind==='show')return (a.season??999)-(b.season??999)||(a.episode??999)-(b.episode??999)||alpha;
   if(group&&kind==='collection')return (a.year||9999)-(b.year||9999)||alpha;
   return alpha;
 });
 const batch=$('batch');
 batch.replaceChildren(node('small',rows.length+(rows.length===1?' result':' results')));
 if(group&&rows.length){
   const available=1000-current.queue.length-(current.scan.job.pending?.length||0);
   const scope=query||filter!=='all'?'selection':kind==='collection'?'collection':season===''?'show':'season';
   const ordered=kind==='show'?[...rows].sort((a,b)=>(a.season??999)-(b.season??999)||(a.episode??999)-(b.episode??999)||sortText(a.title,b.title)):rows;
   const previous=ordered.reduce((latest,t,i)=>(progress[t.title]?.order||0)>(progress[ordered[latest]?.title]?.order||0)?i:latest,0);
   const h=progress[ordered[previous].title];
   if(idle&&h){
     const next=ordered[h.ended?(previous+1)%ordered.length:previous];
     batch.append(node('small',(h.ended?'Next · ':'Resume · ')+shortName(next.title)+(h.ended?'':' at '+clock(h.position))));
     batch.append(button('Start over',()=>choose(ordered,false),locked||ordered.length>available));
   }
   batch.append(button((idle?'▶ Play ':'＋ Queue ')+scope+' ('+rows.length+')',()=>choose(ordered),locked||rows.length>available));
   if(kind==='show'&&season!==''&&ordered.some(t=>!t.prepared&&t.requirement!=='Ready')){
     const prepare=button(scope==='season'?'Prepare season':'Prepare selection',()=>run('prepare-selection',{indices:ordered.map(t=>t.i),version}),locked||current.scan.job.busy||ordered.length>1000);
     prepare.title='Prepare files without starting playback';batch.append(prepare);
   }
   if(rows.length>available)batch.append(node('small','Narrow the selection to '+available+' titles or fewer.'));
 }
 const results=$('results'); results.replaceChildren();
 results.className=grouping?'groupGrid':'titleList';
 const size=24;
 page=Math.min(page,Math.max(0,Math.ceil(rows.length/size)-1));
 const slice=rows.slice(page*size,page*size+size);
 if(!grouping&&slice.length){
   const wholeSeason=group&&kind==='show'&&season!==''&&!query&&filter==='all'&&rows.length<=1000;
   const scope=wholeSeason?rows:slice;
   const indices=scope.filter(t=>!t.requirement||t.requirement==='Check failed').map(t=>t.i);
   if(indices.length)batch.append(button(wholeSeason?'Check season':'Check this page',()=>run('check-media',{indices,version}),current.scan.checking||current.scan.running||version!==current.scan.version));
 }
 for(const t of slice){
   if(grouping){
     const tile=button('',()=>enter(kind,t.title));
     tile.append(node('span',kind==='show'?'TV SHOW':'COLLECTION','eyebrow'),node('b',t.title),
       node('small',kind==='show'?t.seasons.size+' seasons · '+t.count+' episodes':t.count+' movies'));
     tile.append(node('small',t.ready+' ready to play'));results.append(tile);continue;
   }
   const info=node('span',group&&t.episode!=null?t.name:title(t));
   info.title=t.file;
   const code=t.episode!=null?'S'+String(t.season).padStart(2,'0')+' E'+String(t.episode).padStart(2,'0')+(t.end?'–'+t.end:''):typeOf(t);
   const h=progress[t.title];
   info.append(node('small',(group?code:typeOf(t))+(h?(h.ended?' · Watched':' · '+clock(h.position)) : '')));
   mediaDetails(t,info);
   const entry=row(info,button(idle?(h&&!h.ended?'Resume':'▶ Play'):'＋ Queue',()=>choose([t]),locked));
   if(idle&&h&&!h.ended)entry.insertBefore(button('Start over',()=>choose([t],false),locked),entry.lastChild);
   if(t.group&&!group)entry.insertBefore(button(t.group,()=>enter(t.kind==='show'?'show':'collection',t.group)),entry.lastChild);
   results.append(entry);
 }
 if(!rows.length)results.append(row(current.scan.running?'Scanning your media…':'No titles found',button('Clear filters',()=>{filter='all';enter('all');})));
 $('pages').replaceChildren();
 function turn(delta){page+=delta;showRows();$('batch').scrollIntoView({block:'start'});}
 if(rows.length>size)$('pages').append(button('Previous',()=>turn(-1),!page),node('small',(page+1)+' / '+Math.ceil(rows.length/size)),button('Next',()=>turn(1),(page+1)*size>=rows.length));
}
$('scan').onclick=()=>run('scan');
$('sort').onchange=$('search').oninput=()=>{page=0;showRows();};
run();
