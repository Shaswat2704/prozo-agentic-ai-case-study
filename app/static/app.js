const $ = s => document.querySelector(s);
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => `&#${c.charCodeAt(0)};`);
let currentJob = null, timer = null, reviewKey = '';

function toast(text) {
  $('#toast').textContent = text;
  $('#toast').classList.add('show');
  setTimeout(() => $('#toast').classList.remove('show'), 3500);
}

async function api(url, options) {
  const r = await fetch(url, options);
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw Error(typeof data.detail === 'string' ? data.detail : 'Something went wrong. Check the files and try again.');
  return data;
}

function table(heads, rows) {
  return `<table><thead><tr>${heads.map(h => `<th>${h}</th>`).join('')}</tr></thead><tbody>${rows.map(r =>
    `<tr>${r.map(c => `<td>${esc(c ?? '—')}</td>`).join('')}</tr>`).join('')}</tbody></table>`;
}

document.querySelectorAll('.tab').forEach(tab => tab.onclick = () => {
  document.querySelectorAll('.tab, .panel').forEach(x => x.classList.remove('active'));
  tab.classList.add('active');
  $('#' + tab.dataset.tab).classList.add('active');
  closeJob();
  if (tab.dataset.tab === 'history') loadJobs();
});

const drop = $('.drop'), images = $('#images');
const showCount = () => $('#fileNames').textContent = images.files.length ? `${images.files.length} image(s) selected` : '';
images.onchange = showCount;
drop.ondragover = e => e.preventDefault();
drop.ondrop = e => { e.preventDefault(); images.files = e.dataTransfer.files; showCount(); };

function upload(form, url) {
  form.onsubmit = async e => {
    e.preventDefault();
    if ([...form.querySelectorAll('input[type=file]')].some(i => !i.files.length)) return toast('Choose the files first.');
    const button = form.querySelector('button'), label = button.innerHTML, body = new FormData(form);
    button.disabled = true;
    button.textContent = 'Uploading…';
    try {
      const d = await api(url, {method: 'POST', body});
      form.reset();
      showCount();
      openJob(d.job_id);
    } catch (err) {
      toast(err.message);
    }
    button.disabled = false;
    button.innerHTML = label;
  };
}
upload($('#parcelForm'), '/api/case1/upload');
upload($('#complianceForm'), '/api/case2/upload');

async function loadJobs() {
  const jobs = await api('/api/jobs');
  $('#jobsList').innerHTML = jobs.length ? jobs.map(j => `<div class="job-row"><div><strong>${j.case_name === 'case1' ? 'Parcel image extraction' : 'Wagesheet / ECR reconciliation'}</strong>
    <small>${new Date(j.created_at + 'Z').toLocaleString()} · ${esc(j.message)}</small></div>
    <div><span class="status">${esc(j.status)}</span> <button class="secondary" data-job="${esc(j.id)}">Open</button></div></div>`).join('')
    : '<p class="muted">No jobs yet.</p>';
}
$('#jobsList').onclick = e => e.target.dataset.job && openJob(e.target.dataset.job);
$('#refreshJobs').onclick = loadJobs;

function closeJob() {
  clearTimeout(timer);
  currentJob = null;
  history.replaceState(null, '', location.pathname);
  $('#jobView').classList.add('hidden');
}
$('#closeJob').onclick = closeJob;

function openJob(id) {
  currentJob = id;
  reviewKey = '';
  location.hash = 'job=' + id;
  $('#imageTable').innerHTML = $('#reviewList').innerHTML = '';
  $('#jobView').classList.remove('hidden');
  refresh().then(() => $('#jobView').scrollIntoView({behavior: 'smooth'}));
}

async function refresh() {
  clearTimeout(timer);
  const id = currentJob;
  if (!id) return;
  let job;
  try {
    job = await api('/api/jobs/' + id);
  } catch (err) {
    return toast(err.message);
  }
  if (id !== currentJob) return;
  const parcel = job.case_name === 'case1';
  const busy = ['queued', 'processing'].includes(job.status);
  const done = (job.completed || 0) + (job.failed || 0) + (job.review_required || 0);
  $('#jobTitle').textContent = parcel ? 'Parcel processing' : 'ECR compliance verification';
  $('#jobMessage').textContent = job.message || job.status;
  $('#metrics').innerHTML = parcel ? [['Total', job.total], ['Completed', job.completed], ['Failed', job.failed], ['Review', job.review_required]]
    .map(([name, n]) => `<div class="metric"><strong>${n || 0}</strong><span>${name}</span></div>`).join('') : '';
  $('#progressBar').style.width = (busy ? Math.round(done / (job.total || 1) * 100) : 100) + '%';
  $('#downloadBtn').classList.toggle('hidden', !job.download_url);
  $('#downloadBtn').href = job.download_url || '#';
  $('#retryBtn').classList.toggle('hidden', !job.failed);
  $('#recordsHeading').textContent = parcel ? 'Image records' : 'Employee verification';
  $('#reviewHeading').classList.toggle('hidden', !parcel);
  if (parcel) {
    $('#imageTable').innerHTML = table(['Image', 'Status', 'AWB', 'Weight', 'Dimensions', 'Error / reason'], job.images.map(i => {
      const v = {...i.result, ...i.result.reviewed_values};
      return [i.filename, i.status, v.tracking_awb || null, v.weight || null, v.dimensions || null, i.error_message || v.details];
    }));
    await loadReviews(id);
  } else if (job.status === 'completed') {
    await showCompliance(id);
  }
  if (busy && id === currentJob) {
    clearTimeout(timer);
    timer = setTimeout(refresh, 2500);
  }
}

async function showCompliance(id) {
  const d = await api(`/api/jobs/${id}/results`);
  if (id !== currentJob) return;
  $('#imageTable').innerHTML =
    table(['Result', 'PF', 'ESIC'], d.summary.map(s => [s.Metric, s.PF, s.ESIC])) + '<br>' +
    table(['Name', 'PF status', 'PF reason', 'ESIC status', 'ESIC reason'],
      d.employees.map(e => [e.Name, e['PF Status'], e['PF Reason'], e['ESIC Status'], e['ESIC Reason']]));
}

async function loadReviews(id) {
  const open = (await api(`/api/jobs/${id}/reviews`)).filter(r => r.review_status === 'OPEN');
  const key = open.map(r => r.id).join() || 'none';
  if (id !== currentJob || key === reviewKey) return;  // redraw only when the queue changes
  reviewKey = key;
  const typed = {};
  document.querySelectorAll('#reviewList input').forEach(i => typed[i.id] = i.value);
  const field = (r, name, label) => `<label>${label}<input id="${name}-${esc(r.id)}" name="${name}" value="${esc(typed[`${name}-${r.id}`] ?? r.original[name])}"></label>`;
  $('#reviewList').innerHTML = open.map(r => `<form class="review-card" data-review="${esc(r.id)}"><b>${esc(r.filename)}</b><p class="muted">${esc(r.reason)}</p>
    <div class="review-grid">${field(r, 'tracking_awb', 'AWB')}${field(r, 'weight', 'Weight')}${field(r, 'dimensions', 'Dimensions')}</div>
    <button class="secondary">Save correction &amp; approve</button>
    <select data-flag aria-label="Photo problem"><option value="">Or mark a photo problem…</option><option value="NO_PARCEL">No parcel</option><option value="MULTIPLE_PARCELS">Multiple parcels</option><option value="PARTIAL_PARCEL">Parcel partly visible</option><option value="LABEL_BLOCKED">Label blocked</option></select></form>`).join('') || '<p class="muted">No open manual-review records.</p>';
}

$('#reviewList').onsubmit = async e => {
  e.preventDefault();
  try {
    await api(`/api/reviews/${e.target.dataset.review}/approve`, {method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(Object.fromEntries(new FormData(e.target)))});
    toast('Review approved and saved');
    refresh();
  } catch (err) {
    toast(err.message);
  }
};

$('#reviewList').onchange = async e => {
  if (!e.target.matches('[data-flag]') || !e.target.value) return;
  try {
    await api(`/api/reviews/${e.target.closest('form').dataset.review}/flag`, {method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({flag: e.target.value})});
    toast('Photo problem saved');
    refresh();
  } catch (err) {
    toast(err.message);
  }
};

$('#retryBtn').onclick = async () => {
  try {
    await api(`/api/jobs/${currentJob}/retry`, {method: 'POST'});
    refresh();
  } catch (err) {
    toast(err.message);
  }
};

if (location.hash.startsWith('#job=')) openJob(location.hash.slice(5));
