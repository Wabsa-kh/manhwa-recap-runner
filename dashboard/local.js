const $ = id => document.getElementById(id);
const hostedOnly = document.documentElement.dataset.mode==='hosted';
const actionsUrl = 'https://github.com/Wabsa-kh/manhwa-recap-runner/actions/workflows/production.yml';
const tracks = [
  ['download','Downloads'], ['read','Page reading'], ['write','Script'], ['narrate','Narration'],
  ['render','Renders'], ['assemble','Videos'], ['upload','Private uploads'],
];
const labels = Object.fromEntries(tracks);
const views = ['overview','library','project','activity','usage'];
let view = 'overview', projectId = null, track = 'download', local = {jobs:[],library:[]}, hosted = [];
let control, session, details, revision = '', loading = false, runList = [], runsChecked = false;

function node(tag, text, css) {
  const el = document.createElement(tag);
  if (text != null) el.textContent = text;
  if (css) el.className = css;
  return el;
}
function button(text, fn) {
  const el = node('button',text);
  el.type = 'button';
  el.onclick = fn;
  return el;
}
function link(text, href) {
  const el = node('a',text);
  const url = new URL(href);
  if (url.protocol !== 'https:') throw new Error('Delivery link requires HTTPS.');
  el.href = url.href;
  el.target = '_blank';
  el.rel = 'noopener noreferrer';
  return el;
}
function entries(id, items, draw, empty='No records yet.') {
  $(id).replaceChildren(...(items.length ? items.map(draw) : [node('p',empty,'note')]));
}
function card(title, detail, css='work-card') {
  const el = node('div',null,css);
  el.append(node('strong',title),node('small',detail));
  return el;
}
function meter(el, current, total, label) {
  if (!Number.isFinite(+current) || !(total > 0)) return;
  const progress = node('progress');
  progress.max = total;
  progress.value = current;
  progress.setAttribute('aria-label',label);
  el.append(progress);
}
function time(value) {
  return value ? new Date(typeof value === 'number' ? value*1000 : value).toLocaleString() : '';
}
function lastChapter(job) {
  return job.last===10000?(job.catalog_end || job.stage?.counts?.catalog_end || null):job.last;
}
function span(job) {
  const last = lastChapter(job);
  return last?'Chapters '+job.first+'–'+last:'From chapter '+job.first+' through the available catalog';
}
function currentProject() {
  return [...local.jobs,...hosted].find(job=>job.id===projectId);
}
function showView(name) {
  view = name;
  for (const item of views) $('view-'+item).hidden = name !== item;
  for (const item of document.querySelectorAll('[data-view]')) {
    const selected = item.dataset.view === (name==='project'?'library':name);
    if (selected) item.setAttribute('aria-current','page');
    else item.removeAttribute('aria-current');
  }
  render();
  window.scrollTo(0,0);
  if (name==='usage') refreshUsage();
}
for (const item of document.querySelectorAll('[data-view]')) item.onclick = () => showView(item.dataset.view);
for (const item of document.querySelectorAll('[data-close]')) item.onclick = () => $(item.dataset.close).close();
for (const field of ['release','editorial']) {
  for (const item of document.querySelectorAll('[data-'+field+']')) item.append($(field+'-fields').content.cloneNode(true));
}
$('library-back').onclick = () => showView('library');

async function request(path, data={}) {
  const response = await fetch(path,{method:'POST',headers:{'Content-Type':'application/json','X-Recap-Control':control},
                                      body:JSON.stringify(data)});
  if (!response.ok) throw new Error((await response.json().catch(()=>({}))).error || 'The local worker could not complete the request.');
  return response.json();
}
async function remote(path, data, method='GET', active=session) {
  if (!active) throw new Error('Connect the hosted queue in Usage first.');
  const headers = {apikey:active.key,Authorization:'Bearer '+active.token,'Content-Type':'application/json','Accept-Profile':'manhwa','Content-Profile':'manhwa'};
  if (path==='/rest/v1/production_queue' && method==='POST') headers.Prefer='return=minimal';
  const response = await fetch(active.url+path,{method,headers,body:data===undefined?undefined:JSON.stringify(data)});
  if (response.status === 401) throw new Error('Your Supabase session expired. Sign in again from Usage.');
  if (!response.ok) throw new Error(response.status===404? 'Apply the current Supabase migrations first.' :
                                    'The hosted queue rejected the action. Check the project status and settings.');
  return response.status===204 || response.status===201 ? null : response.json();
}
async function getHosted() {
  if (!session) return [];
  const [queue, history] = await Promise.all([
    remote('/rest/v1/production_queue?select=*&order=created_at.desc&limit=80'),
    remote('/rest/v1/production_runs?select=run_id,queue_id,status,backend,chapters,progress,updated_at,outputs&order=updated_at.desc&limit=32'),
  ]);
  const newest = new Map();
  for (const event of history) if (!newest.has(event.queue_id)) newest.set(event.queue_id,event);
  return queue.map(item => {
    const run = newest.get(item.id) || {};
    const latest = run.progress || {};
    const rendered = +run.chapters || 0;
    const stage = latest.stages?.download;
    const status = item.operator_hold ? 'Paused' : {queued:'Queued',running:'Running',paused:'Paused',completed:'Completed'}[item.status];
    return {id:item.id,where:'GitHub production',remote:true,label:item.title || item.series_url.split('/').filter(Boolean).at(-1),
            status,first:item.first_chapter,last:item.last_chapter,
            part_min:item.part_min ?? item.target_minutes,part_max:item.part_max ?? item.target_minutes,
            release_mode:item.release_mode || 'parts_and_full',closing:item.closing_message || '',editorial:item.editorial || {},
            backend:run.backend,stage:latest,updated:run.updated_at,outputs:run.outputs || [],chapters:rendered,
            source_chapters:Math.max(rendered,latest.counts?.download || 0,stage?.current || 0),
            chapter_receipts:latest.chapter_receipts || [],error:latest.error || '',held:item.operator_hold};
  });
}
async function refresh(force=false) {
  if (hostedOnly) {
    $('connection').textContent = session?'Hosted queue connected':'Connect the hosted queue in Usage';
    $('logout-hosted').hidden = !session;
    $('show-hosted-login').textContent = session?'Change hosted account':'Connect hosted queue';
    render();
    return;
  }
  if (loading) return;
  loading = true;
  try {
    const response = await fetch('/api/status');
    if (!response.ok) throw new Error();
    local = await response.json();
    control = local.control;
    $('connection').textContent = session ? 'Local worker ready · Hosted queue connected' : 'Local worker ready';
    $('reading-status').textContent = local.nvidia?'NVIDIA ready on this PC.':'Connect an NVIDIA key to read and write.';
    $('voice-status').textContent = local.gemini?'Gemini voice ready on this PC.':'Connect a Gemini key for narration.';
    $('pause').textContent = local.paused?'Resume local queue':'Pause local queue';
    $('logout-hosted').hidden = !session;
    $('show-hosted-login').textContent = session?'Change hosted account':'Connect hosted queue';
    const found = currentProject();
    const next = JSON.stringify([local.jobs,local.library,hosted,local.paused]);
    if (force || revision!==next) {
      revision = next;
      render();
      if (found && view==='project' && !found.remote) await loadProject(found);
    }
  } catch {
    $('connection').textContent = 'Local worker disconnected';
  } finally {
    loading = false;
  }
}
async function refreshHosted(force=false) {
  if (session) {
    try {
      hosted = await getHosted();
      render();
    } catch (error) { $('message').textContent = error.message; }
  }
  if (hostedOnly) {
    $('hosted-runs').textContent = 'Run status and logs are available in GitHub Actions.';
    return;
  }
  if (!control || (runsChecked && !force && document.hidden)) return;
  try {
    runList = await request('/api/runs');
    runsChecked = true;
    renderRuns();
  } catch { $('hosted-runs').textContent = 'GitHub run information is unavailable. Check the GitHub CLI sign-in.'; }
}
function renderRuns() {
  entries('hosted-runs',runList,row=>{
    const el = card(row.conclusion || row.status, time(row.createdAt),'row');
    el.append(link('View run #'+row.databaseId,row.url));
    return el;
  },'No hosted production runs yet.');
}
function statusAction(job,action) {
  return perform(async ()=>{
    if (job.remote) {
      if (!await remote('/rest/v1/rpc/set_production_hold',{job:job.id,held:action==='pause'},'POST'))
        throw new Error('This project could not be updated.');
      await refreshHosted();
    } else {
      if (action==='archive' && !window.confirm('Archive this project? You can restore it from the library.')) return;
      await request('/api/control',{id:job.id,action});
      await refresh(true);
    }
  });
}
const projectStatus = job => tracks.find(([id])=>id===job.stage?.stage)?.[1] || 'Waiting for worker';
function openProject(job) {
  projectId = job.id;
  track = job.stage?.stage || 'download';
  details = null;
  showView('project');
  if (!job.remote) loadProject(job);
}
async function loadProject(job) {
  try {
    const result = await request('/api/project',{id:job.id});
    if (projectId===job.id && view==='project') { details = result; renderProject(job); }
  } catch (error) { $('message').textContent = error.message; }
}
function libraryCard(job) {
  const el = card(job.label,span(job)+' · '+(job.remote?'GitHub production':'This PC')+' · '+job.status,'project-card');
  el.append(node('small',(job.chapters || 0)+' chapters rendered'),button('Open project',()=>openProject(job)));
  meter(el,job.chapters || 0,(lastChapter(job) || job.first-1)-job.first+1,'Chapters rendered');
  return el;
}
function render() {
  const projects = [...local.jobs,...hosted], visible = projects.filter(j=>!j.archived);
  const live = visible.filter(j=>j.status==='Running');
  const first = live[0] || visible.find(j=>j.status==='Queued');
  $('hero-project').textContent = first?'Now working on '+first.label:'No projects currently running.';
  $('active-project').hidden = !first;
  $('active-project').onclick = first?()=>openProject(first):null;
  $('kpi-running').textContent = live.length;
  $('kpi-queued').textContent = visible.filter(j=>j.status==='Queued').length;
  $('kpi-review').textContent = visible.filter(j=>j.status==='Needs attention' || j.error).length;
  const exports = [...local.library,...hosted.flatMap(job=>job.outputs
    .filter(x=>/^[A-Za-z0-9_-]{11}$/.test(x.youtube_id || ''))
    .map(x=>({label:x.name,youtube:x.youtube_id})))];
  $('kpi-videos').textContent = exports.length;
  $('coverage-panel').hidden = !visible.length;
  entries('coverage-overview',visible.slice(0,6),libraryCard);
  entries('active-work',live,job=>{
    const el = card(labels[job.stage?.stage] || 'Production',job.label+' · '+(job.backend || job.where || 'This PC'));
    const progress = job.stage?.stages?.[job.stage?.stage];
    if (progress?.total) el.append(node('small',progress.current+' / '+progress.total));
    meter(el,progress?.current,progress?.total,'Current stage');
    return el;
  },'No active workers.');
  entries('exports',exports,item=>{
    const el = card(item.label,item.youtube?'Private YouTube':'Saved on this PC','row');
    el.append(item.youtube?link('Watch','https://www.youtube.com/watch?v='+item.youtube):
              button('Play',()=>perform(()=>request('/api/open',{file:item.file}))));
    return el;
  },'Completed videos appear here.');
  const query = $('project-search').value.trim().toLowerCase();
  entries('projects',projects.filter(j=>(!j.archived || $('show-archive').checked) &&
                                        (!query || (j.label+' '+j.status).toLowerCase().includes(query))),libraryCard,
          'No projects match this view.');
  entries('stage-activity',tracks,([id,label])=>card(label,live.filter(j=>j.stage?.stage===id).length+' running','row'));
  entries('tasks',visible.filter(j=>!$('recent-filter').value || $('recent-filter').value===j.status),job=>{
    const el = card(job.label,job.status+' · '+projectStatus(job),'row');
    el.append(button('Inspect',()=>openProject(job)));
    return el;
  });
  entries('metrics',Array.from(new Set(visible.map(j=>j.status))),status=>card(status,visible.filter(j=>j.status===status).length+' projects','row'));
  entries('events',visible.filter(j=>j.progress || j.error || j.stage?.stage).slice(0,10),job=>
    card(job.label,job.error || job.progress || (projectStatus(job)+' · '+time(job.stage?.updated || job.updated)),'row'));
  if (view==='project' && currentProject()) renderProject(currentProject());
}
function renderProject(job) {
  const chapterList = job.remote?job.chapter_receipts:(details?.chapters || []);
  const parts = job.remote?job.outputs:(details?.parts || []);
  const marks = Object.fromEntries(tracks.map(([id])=>[
    id, chapterList.filter(row=>row[id]).length,
  ]));
  const total = (lastChapter(job) || job.first-1)-job.first+1;
  marks.download = Math.max(marks.download,job.source_chapters || 0);
  marks.render = Math.max(marks.render,job.chapters || 0);
  $('project-title').textContent = job.label;
  $('project-subtitle').textContent = span(job)+' · '+(job.where || 'This PC')+' · '+job.status;
  $('project-freshness').textContent = job.stage?.updated?'Updated '+time(job.stage.updated):'';
  const actions = [];
  if (job.archived) actions.push(button('Restore project',()=>statusAction(job,'restore')));
  else {
    if (['Running','Queued'].includes(job.status)) actions.push(button('Pause project',()=>statusAction(job,'pause')));
    if (['Paused','Needs attention'].includes(job.status)) actions.push(button('Resume project',()=>statusAction(job,'resume')));
    if (!['Completed','Running'].includes(job.status)) actions.push(button('Project settings',()=>openSettings(job)));
    if (!job.remote && ['Paused','Needs attention','Completed'].includes(job.status)) actions.push(button('Archive project',()=>statusAction(job,'archive')));
  }
  $('project-actions').replaceChildren(...actions);
  const coverage = $('project-final-progress');
  coverage.replaceChildren(node('strong',marks.render+(total?' / '+total:'')+' chapters rendered'));
  meter(coverage,marks.render,total,'Rendered chapter coverage');
  $('next-video-progress').replaceChildren(node('strong','Current volume'),
    node('small',job.stage?.volume || projectStatus(job)));
  entries('project-stages',tracks,([id,label])=>{
    const progress = job.stage?.stages?.[id];
    const tile = button(label,()=>{track=id;renderProject(job)});
    tile.className = 'stage-tile';
    tile.setAttribute('aria-pressed',String(track===id));
    tile.append(node('small',progress?.state==='running' && progress.total &&
      job.status==='Running'?progress.current+' / '+progress.total+' in current volume':
      id==='assemble'||id==='upload'?'Output stage':marks[id]+(total?' / '+total:'')+' chapters'));
    meter(tile,marks[id],total,label);
    return tile;
  });
  $('project-track-title').textContent = labels[track] || 'Production';
  const progress = job.stage?.stages?.[track];
  $('project-track-caption').textContent = progress?.total && job.stage?.stage===track
    ? progress.current+' / '+progress.total+' in this stage'
    : (job.error || '');
  if (track==='assemble'||track==='upload') {
    const selected = track==='assemble'?
        [...parts.filter(p=>!p.youtube_id),...local.library.filter(p=>p.project===job.id)]:parts.filter(p=>p.youtube_id);
    entries('project-task-rows',selected,item=>{
      const el = card(item.name || item.label || ('Chapters '+item.first+'–'+item.last),item.youtube_id?'Verified private upload':'Saved video');
      if (item.file) el.append(button('Play',()=>perform(()=>request('/api/open',{project:job.id,file:item.file}))));
      if (/^[A-Za-z0-9_-]{11}$/.test(item.youtube_id || '')) el.append(link('Watch','https://www.youtube.com/watch?v='+item.youtube_id));
      return el;
    },'No verified outputs for this stage.');
  } else {
    entries('project-task-rows',chapterList.filter(row=>row[track]),row=>
      card(row.name || 'Chapter '+row.chapter,track==='read'?row.evidence+' evidence windows':
          track==='download'?row.pages+' source images':'Complete'),'No saved chapter receipts for this stage yet.');
  }
  if ($('chapters-panel').open) entries('project-chapters',chapterList,row=>
    card(row.name || 'Chapter '+row.chapter,tracks.filter(([id])=>row[id]).map(([,label])=>label).join(' · ') || 'Waiting for intake'),
    'Chapter detail appears when the worker saves its first receipts.');
  const hostedLog = (job.stage?.events || []).map(entry => time(entry.time)+' · '+entry.message).join('\n');
  $('project-logs').hidden = !(job.log || hostedLog);
  $('recent-log').textContent = job.log || hostedLog;
}
$('chapters-panel').addEventListener('toggle',()=>{const job=currentProject();if(job) renderProject(job);});
$('recent-filter').onchange = () => render();
$('show-archive').onchange = () => render();
$('project-search').oninput = () => { if(view!=='library') showView('library'); else render(); };
$('refresh-now').onclick = () => { refresh(true); refreshHosted(true); };
$('pause').onclick = () => perform(async()=>{await request('/api/queue-hold',{paused:!local.paused});await refresh(true);});
$('check-accounts').onclick = () => {showView('usage');if(!hostedOnly)$('cloud-check').click();};
$('open-intake').onclick = () => {
  if (hostedOnly && !session) {
    $('show-hosted-login').click();
    return;
  }
  $('job').elements.queue.value = session || hostedOnly?'hosted':'local';
  syncIntake();
  $('intake-message').textContent = '';
  $('intake').showModal();
};
$('run-now').onclick = () => {
  if (hostedOnly) { window.open(actionsUrl,'_blank','noopener,noreferrer'); return; }
  $('run-message').textContent='';
  $('run-dialog').showModal();
};
function syncIntake() {
  const form = $('job').elements;
  const cloud = form.queue.value==='hosted';
  if (cloud) form.mode.value = 'link';
  form.mode.disabled = cloud;
  $('narration-option').hidden = cloud;
  form.source.placeholder = form.mode.value==='folder'?'D:\\Comics\\Series':'https://weebcentral.com/series/…';
}
$('job').elements.queue.onchange = syncIntake;
$('job').elements.mode.onchange = syncIntake;

async function perform(action, feedback='message') {
  $(feedback).textContent = '';
  try { await action(); return true; }
  catch (error) { $(feedback).textContent = error.message; return false; }
}
function submit(formId, action, feedback='message') {
  $(formId).onsubmit = async event => {
    event.preventDefault();
    const submitter = event.submitter;
    if (submitter) submitter.disabled = true;
    try { await perform(()=>action(event.target,Object.fromEntries(new FormData(event.target))),feedback); }
    finally { if (submitter) submitter.disabled = false; }
  };
}
function release(data) {
  const low = Number(data.part_min), high = Number(data.part_max);
  if (!Number.isInteger(low) || !Number.isInteger(high) || low<1 || high>120 || low>high)
    throw new Error('Choose a valid minimum and maximum duration.');
  const closing = data.closing.trim();
  const count = closing.split(/\s+/).filter(Boolean).length;
  if (count && (count<12 || count>90)) throw new Error('The optional closing needs 12 to 90 spoken words.');
  const editorial = {intro:data.intro.trim(),cta:data.cta.trim(),credits:data.credits.trim(),
                     previous_recap:Boolean(data.previous_recap),include_outro:Boolean(data.include_outro),
                     include_cta:Boolean(data.include_cta)};
  return {part_min:low,part_max:high,release_mode:data.release_mode,closing,editorial};
}
submit('job',async(form,data)=>{
  const settings = release(data);
  if (data.queue==='hosted') {
    if (!session) throw new Error('Connect the hosted queue in Usage before adding a hosted project.');
    const link = data.source.trim();
    if (!/^https:\/\/(?:www\.)?weebcentral\.com\/series\/[a-z0-9_-]+(?:\/[a-z0-9_-]+)?\/?$/i.test(link))
      throw new Error('Enter a WeebCentral series URL.');
    await remote('/rest/v1/production_queue',{series_url:link,title:data.title.trim() || null,
      first_chapter:Number(data.first),last_chapter:Number(data.last || 10000),
      target_minutes:Math.round((settings.part_min+settings.part_max)/2),part_min:settings.part_min,
      part_max:settings.part_max,release_mode:settings.release_mode,closing_message:settings.closing || null,video_height:1080,
      editorial:settings.editorial},'POST');
    await refreshHosted();
  } else await request('/api/queue',{...data,...settings,narrate:form.elements.narrate.checked});
  form.reset();
  $('intake').close();
  await refresh(true);
  showView('library');
},'intake-message');
function openSettings(job) {
  const form = $('edit-project').elements;
  form.title.value = job.label;
  form.part_min.value = job.part_min ?? job.minutes ?? 10;
  form.part_max.value = job.part_max ?? job.minutes ?? 10;
  form.release_mode.value = job.release_mode || 'parts_and_full';
  form.closing.value = job.closing || '';
  for (const key of ['intro','cta','credits']) form[key].value = job.editorial?.[key] || '';
  for (const key of ['previous_recap','include_outro','include_cta']) form[key].checked = job.editorial?.[key] ?? true;
  $('settings-message').textContent = '';
  $('project-settings').showModal();
}
submit('edit-project',async(form,data)=>{
  const job = currentProject();
  const next = release(data);
  if (job.remote) {
    const ok = await remote('/rest/v1/rpc/edit_production_project',{job:job.id,label:data.title.trim(),
      minimum:next.part_min,maximum:next.part_max,mode:next.release_mode,closing:next.closing || null,messages:next.editorial},'POST');
    if (!ok) throw new Error('Pause the project before editing settings.');
    await refreshHosted();
  } else await request('/api/project-settings',{id:job.id,title:data.title,...next});
  $('project-settings').close();
  await refresh(true);
},'settings-message');

submit('hosted-run',async(form,data)=>{
  await request('/api/hosted-run',data);
  $('run-dialog').close();
  $('message').textContent = 'GitHub accepted the production run.';
  refreshHosted(true);
},'run-message');
$('show-hosted-login').onclick = () => { $('login-message').textContent=''; $('hosted-login').showModal(); };
$('logout-hosted').onclick = () => { session=null;hosted=[];if(view==='project'&&!currentProject())showView('library');refresh(true); };
async function connectedHosted(identity) {
  session = identity;
  $('hosted-login').close();
  await refresh(true);
  await refreshHosted();
}
$('saved-hosted-signin').onclick = () => perform(async () => {
  await connectedHosted(await request('/api/saved-hosted-signin'));
}, 'login-message');
submit('hosted-identity',async(form,data)=>{
  const url = new URL(data.url.trim());
  if (url.protocol!=='https:' || !/^[a-z0-9-]+\.supabase\.co$/i.test(url.hostname) || !data.key.startsWith('sb_publishable_'))
    throw new Error('Use your hosted Supabase project URL and publishable key.');
  const response = await fetch(url.origin+'/auth/v1/token?grant_type=password',{method:'POST',
    headers:{apikey:data.key,'Content-Type':'application/json'},body:JSON.stringify({email:data.email,password:data.password})});
  if (!response.ok) throw new Error('Supabase sign-in failed.');
  const identity = {url:url.origin,key:data.key,token:(await response.json()).access_token};
  form.reset();
  await connectedHosted(identity);
},'login-message');

for (const [id,path] of [['key','voice'],['reading-key','reading-key']]) submit(id,async(form,data)=>{
  await request('/api/'+path,data);form.reset();await refresh(true);
});
submit('google-login',async(form,data)=>{
  await request('/api/google-login',data);
  $('cloud-message').textContent = 'Continue in the new Google sign-in window.';
},'cloud-message');
const importForm = $('cloud-secret');
const usingFile = () => ['drive','colab','youtube'].includes(importForm.elements.kind.value);
function importFields() {
  $('cloud-file').hidden = !usingFile();
  $('cloud-key').hidden = usingFile();
  $('import-slot').hidden = importForm.elements.kind.value!=='colab';
}
submit('cloud-secret',async(form,data)=>{
  const content = usingFile()?await form.elements.file.files[0]?.text():data.key;
  if (!content) throw new Error('Choose a credential file or enter the provider key.');
  await request('/api/cloud-secret',{kind:data.kind,slot:data.slot,content});
  form.elements.key.value = form.elements.file.value = '';
  $('cloud-message').textContent = 'Connection saved in Manhwa’s GitHub repository.';
},'cloud-message');
importForm.elements.kind.onchange = importFields;
importFields();
submit('cloud-settings',async(form,data)=>{
  await request('/api/cloud-settings',data);
  form.elements.value.value='';
  $('cloud-message').textContent='Production setting saved.';
},'cloud-message');
$('cloud-check').onclick = () => perform(async()=>{
  const state = await request('/api/cloud-status');
  const names = new Set(state.secrets), values = state.settings;
  const blomp = values.MANHWA_STORAGE_BACKEND === 'blomp';
  const storageReady = blomp ? (names.has('MANHWA_BLOMP_BUCKET') || Boolean(values.MANHWA_BLOMP_BUCKET)) &&
    ['MANHWA_BLOMP_ACCESS_KEY_ID','MANHWA_BLOMP_SECRET_ACCESS_KEY','MANHWA_BLOMP_CRYPT_PASSWORD'].every(name=>names.has(name)) :
    names.has('MANHWA_RCLONE_CONFIG');
  const flags = [[blomp ? 'Blomp storage' : 'Drive',storageReady],
    ['Colab',state.secrets.some(s=>s.startsWith('MANHWA_COLAB_ADC'))],
    ['Supabase',names.has('MANHWA_SUPABASE_SECRET')&&values.MANHWA_SUPABASE_OWNER_ID&&values.MANHWA_SUPABASE_URL],
    ['NVIDIA',names.has('NVIDIA_API_KEY')],['Gemini voice',names.has('GEMINI_API_KEY')],
    ['YouTube',names.has('MANHWA_YOUTUBE_TOKEN_JSON')&&values.MANHWA_YOUTUBE_CHANNEL_ID],
    ['Daily production',values.MANHWA_PRODUCTION_ENABLED==='1']];
  entries('cloud-status',flags,([label,ready])=>card(label,ready?'Configured':'Needs setup','row'));
},'cloud-message');
async function refreshUsage() {
  entries('models',[
    ['Page reading','NVIDIA Nemotron Nano Omni'],['Script and continuity','NVIDIA Nemotron Ultra'],
    ['Narration','Gemini 3.8 Flash TTS · Charon'],
  ],([stage,model])=>card(stage,model,'row'));
  if (!hostedOnly && control) await perform(async()=>{
    const counts = await request('/api/usage');
    entries('monthly',counts,row=>card(row.model,row.requests+' unique saved responses · '+row.input+' in / '+row.output+' out','row'),
      'No validated local NVIDIA responses saved this month.');
  });
}
if (hostedOnly) {
  document.querySelectorAll('[data-local-only]').forEach(el=>{el.hidden=true});
  $('hosted-account-help').hidden = false;
  const form = $('job').elements;
  form.queue.querySelector('option[value="local"]').remove();
}
await refresh();
refreshHosted();
if (!hostedOnly) setInterval(()=>{if(!document.hidden) refresh();},3000);
setInterval(()=>{if(!document.hidden) refreshHosted();},45000);
