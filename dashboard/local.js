const jobs = document.querySelector('#jobs');
const movies = document.querySelector('#movies');
const message = document.querySelector('#message');
let control;
let signature;

async function update() {
  try {
    const response = await fetch('/api/status');
    if (!response.ok) throw new Error('Dashboard connection lost.');
    const state = await response.json();
    control = state.control;
    document.querySelector('#connection').textContent = 'Local worker ready';
    document.querySelector('#voice-status').textContent = state.gemini ? 'Gemini voice connected for this session.' : 'Add a Gemini key for narrated jobs.';
    const next = JSON.stringify([state.jobs, state.library]);
    if (signature === next) return;
    signature = next;
    const expanded = new Set([...jobs.querySelectorAll('details[open]')].map(item => item.dataset.id));
    jobs.replaceChildren();
    for (const job of state.jobs) {
      const row = element('article', '', 'row');
      const details = element('div', '', 'stack');
      details.append(element('strong', job.label), element('span', `${job.status} · through chapter ${job.last}`, 'meta'));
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
    if (!state.jobs.length) jobs.append(element('p', 'No recaps queued yet.', 'meta'));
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
document.querySelector('[name=mode]').addEventListener('change', event => {
  document.querySelector('[name=source]').placeholder =
    event.target.value === 'folder' ? 'D:\\Comics\\Series' : 'https://weebcentral.com/series/…';
});
await update();
setInterval(update, 2600);
