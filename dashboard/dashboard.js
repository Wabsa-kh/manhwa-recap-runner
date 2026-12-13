const form = document.querySelector('#connect');
const status = document.querySelector('#status');
const production = document.querySelector('#production');
const logout = document.querySelector('#logout');
const queue = document.querySelector('#queue');
let session;
let loading = false;
const labels = {download:'Source',read:'Reading',write:'Writing',narrate:'Narration',
                render:'Rendering',assemble:'Assembly',upload:'Private upload'};

async function hold(job, button) {
  if (!session) return;
  button.disabled = true;
  try {
    const response = await fetch(session.url+'/rest/v1/rpc/set_production_hold',{
      method:'POST',headers:{apikey:session.key,Authorization:'Bearer '+session.token,
                            'Content-Type':'application/json','Content-Profile':'manhwa'},
      body:JSON.stringify({job:job.id,held:!job.operator_hold}),
    });
    if (!response.ok || await response.json()!==true) throw new Error('This job could not be updated.');
    await refresh();
  } catch (error) {
    status.textContent = error.message;
  } finally {
    button.disabled = false;
  }
}

async function refresh() {
  if (!session || loading) return;
  loading = true;
  try {
    const {url, key, token} = session;
    const response = await fetch(url + '/rest/v1/production_runs?select=run_id,status,backend,chapters,updated_at,progress,outputs&order=updated_at.desc&limit=25', {
      headers: {apikey: key, Authorization: 'Bearer ' + token, 'Accept-Profile':'manhwa'},
    });
    if (!response.ok) throw new Error('Could not read your runs. Check access or sign in again.');
    const rows = await response.json();
    const queueResponse = await fetch(url + '/rest/v1/production_queue?select=id,title,series_url,first_chapter,last_chapter,status,operator_hold&order=created_at.desc&limit=20', {
      headers: {apikey: key, Authorization: 'Bearer ' + token, 'Accept-Profile':'manhwa'},
    });
    if (!queueResponse.ok) throw new Error('Could not read the queue.');
    const queued = document.querySelector('#queued');
    queued.replaceChildren();
    for (const job of await queueResponse.json()) {
      const entry = document.createElement('li');
      const title = job.title || new URL(job.series_url).pathname.split('/').filter(Boolean).at(-1);
      entry.textContent = `${title} · chapters ${job.first_chapter}–${job.last_chapter} · ${job.operator_hold?'on hold':job.status}`;
      if (job.status!=='completed') {
        const button = document.createElement('button');
        button.textContent = job.operator_hold?'Resume':'Hold';
        button.addEventListener('click',()=>hold(job,button));
        entry.append(' ',button);
      }
      queued.append(entry);
    }
    const body = document.querySelector('#runs');
    body.replaceChildren();
    for (const row of rows) {
      const line = body.insertRow();
      const stage = row.progress?.stage;
      const detail = row.progress?.stages?.[stage];
      const active = labels[stage] || '—';
      for (const field of [row.run_id, `${row.status} · ${row.backend}`,
                           detail?.total?`${active} ${detail.current}/${detail.total}`:active,
                           row.chapters,new Date(row.updated_at).toLocaleString()]) {
        line.insertCell().textContent = field;
      }
      const outputs = line.insertCell();
      for (const item of row.outputs || []) {
        const node = document.createElement(/^[A-Za-z0-9_-]{11}$/.test(item.youtube_id || '')?'a':'span');
        node.textContent = item.name;
        if (node.tagName==='A') {
          node.href = 'https://www.youtube.com/watch?v='+item.youtube_id;
          node.target = '_blank';
          node.rel = 'noopener noreferrer';
        }
        outputs.append(node,document.createElement('br'));
      }
    }
    status.textContent = rows.length ? '' : 'Your first worker run will appear here.';
  } catch (error) {
    status.textContent = error.message;
  } finally {
    loading = false;
  }
}

form.addEventListener('submit', async event => {
  event.preventDefault();
  const values = Object.fromEntries(new FormData(form));
  const button = form.querySelector('button');
  button.disabled = true;
  try {
    const url = new URL(values.url);
    if (url.protocol !== 'https:' || !/^([a-z0-9-]+)\.supabase\.co$/i.test(url.hostname)
        || !values.key.startsWith('sb_publishable_')) {
      throw new Error('Enter a hosted Supabase project URL and its publishable key.');
    }
    const response = await fetch(url.origin + '/auth/v1/token?grant_type=password', {
      method: 'POST',
      headers: {apikey: values.key, 'Content-Type': 'application/json'},
      body: JSON.stringify({email: values.email, password: values.password}),
    });
    if (!response.ok) throw new Error('Sign-in failed. Check your account details.');
    session = {url: url.origin, key: values.key, token: (await response.json()).access_token};
    form.elements.password.value = '';
    form.hidden = true;
    logout.hidden = production.hidden = false;
    await refresh();
  } catch (error) {
    status.textContent = error.message;
  } finally {
    button.disabled = false;
  }
});
queue.addEventListener('submit', async event => {
  event.preventDefault();
  if (!session) return;
  const values = Object.fromEntries(new FormData(queue));
  const words = (values.closing_message || "").trim().split(/\s+/).filter(Boolean).length;
  if (words && (words < 12 || words > 90)) {
    status.textContent = 'Write 12 to 90 words for the optional closing message.';
    return;
  }
  const button = queue.querySelector('button');
  button.disabled = true;
  try {
    const response = await fetch(session.url + '/rest/v1/production_queue', {
      method: 'POST',
      headers: {apikey: session.key, Authorization: 'Bearer ' + session.token, 'Content-Type': 'application/json', 'Content-Profile':'manhwa'},
      body: JSON.stringify({series_url: values.series_url.trim(), title:values.title.trim() || null,
                            first_chapter:Number(values.first_chapter), target_minutes:Number(values.target_minutes),
                            ...((values.closing_message || "").trim() ? {closing_message:(values.closing_message || "").trim()} : {}),
                            last_chapter: Number(values.last_chapter)}),
    });
    if (!response.ok) throw new Error('Use a WeebCentral series link and a valid ending chapter.');
    queue.reset();
    await refresh();
  } catch (error) {
    status.textContent = error.message;
  } finally {
    button.disabled = false;
  }
});

logout.addEventListener('click', () => {
  session = undefined;
  form.hidden = false;
  logout.hidden = production.hidden = true;
  document.querySelector('#runs').replaceChildren();
  document.querySelector('#queued').replaceChildren();
  status.textContent = '';
});
document.querySelector('#refresh').addEventListener('click', refresh);
setInterval(()=>{if (!document.hidden) refresh();},30000);
