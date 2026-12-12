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
    document.querySelector('#voice-status').textContent = state.gemini ? 'Gemini voice connected for this session.' : 'Add a Gemini key for narrated jobs.';
    document.querySelector('#reading-status').textContent = state.nvidia ? 'NVIDIA connected for this session.' : 'Add an NVIDIA key for page reading and writing.';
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
      if (job.chapters || job.parts) details.append(element('span',`${job.chapters}/${job.last-first+1} chapters saved · ${job.parts} parts`,'meta'));
      if (job.stage?.stage) {
        const timeline = element('div','','stage-list');
        for (const [id,label] of Object.entries(stages)) {
          const record = job.stage.stages?.[id];
          const state = job.status==='Completed' && record ? 'done' : record?.state;
          const item = element('span',label,`stage ${state || ''}`);
          if (record?.total && state==='running') item.textContent += ` ${record.current}/${record.total}`;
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

async function send(path, data) {
  try {
    const response = await fetch(path, {method:'POST', headers:{'Content-Type':'application/json','X-Recap-Control':control}, body:JSON.stringify(data)});
    if (!response.ok) throw new Error((await response.json()).error);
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
  if (await send('/api/queue', data)) form.elements.source.value = '';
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
document.querySelector('#hosted-run').addEventListener('submit',async event=>{
  event.preventDefault();
  const button = event.currentTarget.querySelector('button');
  button.disabled = true;
  const ok = await send('/api/hosted-run',Object.fromEntries(new FormData(event.currentTarget)));
  if (ok) message.textContent = 'GitHub accepted the production run.';
  button.disabled = false;
});
document.querySelector('#job-filter').addEventListener('change',update);
document.querySelector('[name=mode]').addEventListener('change', event => {
  document.querySelector('[name=source]').placeholder =
    event.target.value === 'folder' ? 'D:\\Comics\\Series' : 'https://weebcentral.com/series/…';
});
await update();
setInterval(update, 2600);
