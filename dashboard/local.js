const jobs = document.querySelector('#jobs');
const movies = document.querySelector('#movies');
const message = document.querySelector('#message');
let control;
let signature;
const stages = {download:'Source',read:'Read pages',write:'Write script',narrate:'Narration',
                render:'Render',assemble:'Assembly',upload:'Private upload'};

async function update() {
  try {
    const response = await fetch('/api/status');
    if (!response.ok) throw new Error('Dashboard connection lost.');
    const state = await response.json();
    control = state.control;
    document.querySelector('#connection').textContent = 'Local worker ready';
    document.querySelector('#voice-status').textContent = state.gemini ? 'Gemini voice ready on this PC.' : 'Add a Gemini key for narrated jobs.';
    document.querySelector('#reading-status').textContent = state.nvidia ? 'NVIDIA ready on this PC.' : 'Add an NVIDIA key for page reading and writing.';
    const filter = document.querySelector('#job-filter').value;
    const next = JSON.stringify([state.jobs,state.library,filter]);
    if (signature === next) return;
    signature = next;
    const expanded = new Set([...jobs.querySelectorAll('details[open]')].map(item => item.dataset.id));
    jobs.replaceChildren();
    for (const id of ['queued','running']) {
      document.querySelector('#count-'+id).textContent = state.jobs.filter(j=>j.status.toLowerCase()===id).length;
    }
    document.querySelector('#count-chapters').textContent = state.jobs.reduce((total,job)=>total+job.chapters,0);
    document.querySelector('#count-movies').textContent = state.library.length;
    for (const job of state.jobs.filter(job=>!filter || job.status===filter)) {
      const row = element('article', '', 'row');
      const details = element('div', '', 'stack');
      const first = job.first || 1;
      details.append(element('strong',job.label),element('span',`${job.status} · chapters ${first}–${job.last}`,'meta'));
      if (job.source_chapters || job.chapters || job.parts) {
        const total = job.last-first+1;
        details.append(element('span', job.source_chapters + '/' + total + ' downloaded · ' +
                               job.chapters + ' rendered · ' + job.parts + ' parts','meta'));
        if (job.source_pages) details.append(element('span',job.source_pages + ' source images cached','meta'));
      }
      if (job.stage?.stage) {
        const timeline = element('div','','stage-list');
        for (const [id,label] of Object.entries(stages)) {
          const record = job.stage.stages?.[id];
          const state = job.status==='Completed' && record ? 'done' : record?.state;
          const item = element('span',label,`stage ${state || ''}`);
          if (record?.total && state==='running') {
            item.append(' ' + record.current + '/' + record.total);
            const meter = element('progress');
            meter.max = record.total;
            meter.value = record.current || 0;
            meter.setAttribute('aria-label',label);
            item.append(meter);
          }
          timeline.append(item);
        }
        details.append(timeline);
      }
      if (job.progress) details.append(element('span', job.progress, 'meta'));
      if (job.log) {
        const log = element('details');
        log.dataset.id = job.id;
        log.open = expanded.has(job.id);
        log.append(element('summary', 'Worker log'), element('pre', job.log));
        details.append(log);
      }
      row.append(details);
      if (['Queued','Running'].includes(job.status)) row.append(button('Pause', () => send('/api/control', {id:job.id,action:'pause'})));
      if (['Paused','Needs attention'].includes(job.status)) row.append(button('Resume', () => send('/api/control', {id:job.id,action:'resume'})));
      jobs.append(row);
    }
    if (!jobs.children.length) jobs.append(element('p',filter?'No jobs with this status.':'No recaps queued yet.','meta'));
    movies.replaceChildren();
    for (const item of state.library) {
      const row = element('div', '', 'row');
      row.append(element('span', item.label),button('Play', () => send('/api/open',{file:item.file})));
      movies.append(row);
    }
    if (!state.library.length) movies.append(element('p','Finished videos will appear here.', 'meta'));
  } catch {
    document.querySelector('#connection').textContent = 'Worker disconnected';
  }
}

function element(tag,text='',className='') {
  const item = document.createElement(tag);
  item.textContent = text;
  item.className = className;
  return item;
}

function button(label, callback) {
  const item = element('button', label, 'secondary');
  item.addEventListener('click', callback);
  return item;
}

async function request(path, data) {
  const response = await fetch(path, {method:'POST', headers:{'Content-Type':'application/json','X-Recap-Control':control}, body:JSON.stringify(data)});
  const reply = await response.json();
  if (!response.ok) throw new Error(reply.error || 'The request could not be completed.');
  return reply;
}

async function send(path, data) {
  try {
    await request(path,data);
    message.textContent = '';
    await update();
    return true;
  } catch (error) {
    message.textContent = error.message;
    return false;
  }
}

document.querySelector('#job').addEventListener('submit', async event => {
  event.preventDefault();
  const form = event.currentTarget;
  const data = Object.fromEntries(new FormData(form));
  data.narrate = form.elements.narrate.checked;
  if (await send('/api/queue', data)) { form.elements.source.value = ''; form.elements.closing.value = ''; }
});
document.querySelector('#key').addEventListener('submit', async event => {
  event.preventDefault();
  const form = event.currentTarget;
  if (await send('/api/voice', Object.fromEntries(new FormData(form)))) form.reset();
});
document.querySelector('#reading-key').addEventListener('submit', async event => {
  event.preventDefault();
  const form = event.currentTarget;
  if (await send('/api/reading-key',Object.fromEntries(new FormData(form)))) form.reset();
});
const cloudMessage = document.querySelector('#cloud-message');
const cloudStatus = document.querySelector('#cloud-status');
const importForm = document.querySelector('#cloud-secret');
const settingsForm = document.querySelector('#cloud-settings');
const cloudKeyField = document.querySelector('#cloud-key');
const cloudFileField = document.querySelector('#cloud-file');
const usingFile = () => ['drive','colab','youtube'].includes(importForm.elements.kind.value);
const settingHints = {
  MANHWA_DRIVE_REMOTE:'manhwa:', MANHWA_SUPABASE_URL:'https://project.supabase.co',
  MANHWA_SUPABASE_OWNER_ID:'User UUID from Supabase Auth', MANHWA_YOUTUBE_CHANNEL_ID:'UC…',
  MANHWA_BACKEND:'auto, github or colab', MANHWA_PRODUCTION_ENABLED:'1 to enable or 0 to pause',
  MANHWA_YOUTUBE_ENABLED:'1 to enable or 0 to pause', MANHWA_UPLOAD_PARTS:'1 for parts and full, 0 for full only',
};

function importFields() {
  cloudFileField.hidden = !usingFile();
  cloudKeyField.hidden = usingFile();
  document.querySelector('#import-slot').hidden = importForm.elements.kind.value !== 'colab';
}

async function cloudAction(event, task) {
  event.preventDefault();
  const button = event.currentTarget.matches('button') ? event.currentTarget : event.currentTarget.querySelector('button');
  button.disabled = true;
  cloudMessage.textContent = '';
  try {
    await task();
  } catch (error) {
    cloudMessage.textContent = error.message;
  } finally {
    button.disabled = false;
  }
}

document.querySelector('#hosted-run').addEventListener('submit',event => cloudAction(event,async () => {
  await request('/api/hosted-run',Object.fromEntries(new FormData(event.target)));
  cloudMessage.textContent = 'GitHub accepted the worker run.';
}));
document.querySelector('#google-login').addEventListener('submit',event => cloudAction(event,async () => {
  await request('/api/google-login',Object.fromEntries(new FormData(event.target)));
  cloudMessage.textContent = 'Continue in the new sign-in window, then check hosted readiness.';
}));
importForm.addEventListener('submit',event => cloudAction(event,async () => {
  const {kind,slot,key,file} = importForm.elements;
  const content = usingFile() ? await file.files[0]?.text() : key.value;
  if (!content) throw new Error('Choose a credentials file or enter the key.');
  await request('/api/cloud-secret',{kind:kind.value,slot:slot.value,content});
  key.value = file.value = '';
  cloudMessage.textContent = 'Connection saved in Manhwa’s GitHub repository.';
}));
settingsForm.addEventListener('submit',event => cloudAction(event,async () => {
  await request('/api/cloud-settings',Object.fromEntries(new FormData(settingsForm)));
  settingsForm.elements.value.value = '';
  cloudMessage.textContent = 'Production setting saved.';
}));
settingsForm.elements.name.addEventListener('change',event => {
  settingsForm.elements.value.placeholder = settingHints[event.target.value] || '';
});
document.querySelector('#cloud-check').addEventListener('click',event => cloudAction(event,async () => {
  const state = await request('/api/cloud-status',{});
  const present = new Set(state.secrets);
  const settings = state.settings;
  const rows = [
    ['Drive',present.has('MANHWA_RCLONE_CONFIG'),settings.MANHWA_DRIVE_REMOTE || 'manhwa:'],
    ['Colab',state.secrets.some(name=>name.startsWith('MANHWA_COLAB_ADC')),state.secrets.filter(name=>name.startsWith('MANHWA_COLAB_ADC')).length+' saved accounts'],
    ['Supabase',present.has('MANHWA_SUPABASE_SECRET') && settings.MANHWA_SUPABASE_URL && settings.MANHWA_SUPABASE_OWNER_ID,''],
    ['NVIDIA',present.has('NVIDIA_API_KEY'),''],
    ['Gemini voice',present.has('GEMINI_API_KEY'),''],
    ['YouTube',present.has('MANHWA_YOUTUBE_TOKEN_JSON') && settings.MANHWA_YOUTUBE_CHANNEL_ID,settings.MANHWA_YOUTUBE_ENABLED==='1'?'private uploads enabled':''],
    ['Schedule',settings.MANHWA_PRODUCTION_ENABLED==='1',''],
  ];
  cloudStatus.replaceChildren(...rows.map(([name,ready,detail]) => element('p',
    name+' · '+(ready?'Configured':'Needs setup')+(ready && detail?' · '+detail:''),'meta')));
}));
importForm.elements.kind.addEventListener('change',importFields);
importFields();
document.querySelector('#job-filter').addEventListener('change',update);
document.querySelector('[name=mode]').addEventListener('change', event => {
  document.querySelector('[name=source]').placeholder =
    event.target.value === 'folder' ? 'D:\\Comics\\Series' : 'https://weebcentral.com/series/…';
});
await update();
setInterval(update, 2600);
