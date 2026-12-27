'use strict';
// Print history: every print Forma recorded from live printers, at /history, and the Alerts settings.
const JOB_STATES = {
  printing: ['printing', 'Printing'],
  paused: ['paused', 'Paused'],
  success: ['finished', 'Finished'],
  failed: ['failed', 'Failed'],
  cancelled: ['off', 'Cancelled'],
  unknown: ['off', 'Unknown'],
};
const HISTORY_PAGE = 50;
let historyJobs = [],
  historyMore = false,
  historyLoad = 0,
  historyCurrency = 'USD',
  editingJob = null;
const historyOpen = () => document.body.classList.contains('viewing-history');
const isRunning = (job) => job.state === 'printing' || job.state === 'paused';

// ---------- Opening and leaving ----------
function openHistory({ push = true } = {}) {
  if (modelPageId) leaveModelPage({ replace: true });
  closeBoard();
  closePrinters();
  if (typeof closeFilament === 'function') closeFilament();
  if (typeof closeStats === 'function') closeStats();
  document.body.classList.add('viewing-history');
  $('#history').hidden = false;
  $('#history-nav').classList.add('active');
  $$('.nav-item[data-view]').forEach((b) => b.classList.remove('active'));
  if (push && location.pathname !== '/history') history.pushState({ history: true }, '', '/history');
  document.title = 'Print history · Forma';
  window.scrollTo(0, 0);
  return loadHistory();
}
function closeHistory() {
  if (!historyOpen()) return;
  historyLoad++;
  document.body.classList.remove('viewing-history');
  $('#history').hidden = true;
  $('#history-nav').classList.remove('active');
  libraryTitle();
}
function historyRoute() {
  if (/^\/history\/?$/.test(location.pathname)) openHistory({ push: false });
  else closeHistory();
}
$('#history-nav').onclick = () => openHistory();
$('#history-printers').onclick = () => openPrinterDashboard();
window.addEventListener('popstate', historyRoute);
document.addEventListener(
  'click',
  (e) => {
    if (!historyOpen() || !e.target.closest('[data-view], [data-collection], [data-saved-view]')) return;
    closeHistory();
    if (location.pathname.startsWith('/history')) history.pushState({}, '', '/');
  },
  true
);

// ---------- Loading ----------
function historyQuery(offset, limit) {
  const query = new URLSearchParams({ limit, offset });
  for (const [key, id] of [
    ['days', '#history-days'],
    ['printer', '#history-printer'],
    ['result', '#history-result'],
  ])
    if ($(id).value) query.set(key, $(id).value);
  return '/api/print-jobs?' + query;
}
async function loadHistory({ more = false } = {}) {
  const load = ++historyLoad;
  try {
    // A refresh keeps as many rows as are already on screen.
    const limit = more ? HISTORY_PAGE : Math.min(200, Math.max(HISTORY_PAGE, historyJobs.length));
    const [result, printers] = await Promise.all([
      api(historyQuery(more ? historyJobs.length : 0, limit)),
      more ? null : api('/api/printers'),
    ]);
    if (load !== historyLoad || !historyOpen()) return;
    historyJobs = more ? [...historyJobs, ...result.jobs] : result.jobs;
    historyMore = result.more;
    if (printers) fillHistoryPrinters(printers);
    $('#history-message').hidden = true;
    renderHistory(result.summary);
  } catch (error) {
    if (load !== historyLoad) return;
    $('#history-message').textContent = 'Could not load your print history. ' + error.message;
    $('#history-message').hidden = false;
  }
}
function fillHistoryPrinters(printers) {
  const select = $('#history-printer'),
    chosen = select.value;
  select.innerHTML =
    '<option value="">All printers</option>' +
    printers.map((p) => `<option value="${escapeHTML(p.id)}">${escapeHTML(p.name)}</option>`).join('');
  select.value = printers.some((p) => p.id === chosen) ? chosen : '';
}

// ---------- Drawing ----------
function jobBadge(job) {
  const [key, label] = JOB_STATES[job.state] || JOB_STATES.unknown;
  return `<span class="printer-badge badge-${key}"><i></i>${label}</span>`;
}
const jobTime = (job) => (job.approx ? 'about ' : '') + (liveDuration(job.minutes) || '0m');
function jobDay(iso) {
  const date = new Date(iso),
    days = Math.round((new Date().setHours(0, 0, 0, 0) - new Date(date).setHours(0, 0, 0, 0)) / 86400000);
  if (days === 0) return 'Today';
  if (days === 1) return 'Yesterday';
  const year = date.getFullYear() === new Date().getFullYear() ? undefined : 'numeric';
  return date.toLocaleDateString([], { weekday: 'long', month: 'long', day: 'numeric', year });
}
const clockTime = (iso) => new Date(iso).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });
const showGrams = (n) => (n >= 1000 ? (n / 1000).toFixed(2).replace(/\.?0+$/, '') + ' kg' : n < 10 ? Number(n.toFixed(1)) + ' g' : Math.round(n) + ' g');
const showMoney = (n, currency) => new Intl.NumberFormat([], { style: 'currency', currency: currency || 'USD' }).format(n);
const jobEnergy = (e) =>
  (e.approx ? 'about ' : '') + showEnergy(e.kwh) + (e.cost == null ? '' : ' · ' + showMoney(e.cost, historyCurrency));
function filamentList(job) {
  // What it used, once that is known; until then what fed it.
  return (job.usage?.length ? job.usage : job.filaments || [])
    .map(
      (f) =>
        `<span class="job-filament"><i${f.color ? ` data-swatch="${escapeHTML(f.color)}"` : ''}></i>${escapeHTML(f.name || 'Filament')}${f.grams ? ` · ${f.approx ? 'about ' : ''}${showGrams(f.grams)}` : ''}</span>`
    )
    .join('');
}
function jobPicture(job) {
  if (job.photo) return `<img src="/api/print-jobs/${escapeHTML(job.id)}/photo" alt="" loading="lazy">`;
  const m = job.model_id && models.find((x) => x.id === job.model_id);
  if (m?.cover_id) return `<img src="/api/files/${escapeHTML(m.cover_id)}" alt="" loading="lazy">`;
  if (m && canPreview(m)) return `<img data-thumbnail="/api/models/${escapeHTML(m.id)}/thumbnail" alt="">`;
  return '';
}
function jobRow(job) {
  const running = isRunning(job),
    where = [job.project_name, job.plate_title ? job.plate_title !== job.name && job.plate_title : job.plate_number && 'Plate ' + job.plate_number].filter(Boolean).join(' · ');
  let detail = `${jobTime(job)} · started ${clockTime(job.started_at)}`;
  if (running)
    detail = [job.percent != null && job.percent + '%', job.remaining && liveDuration(job.remaining) + ' left']
      .filter(Boolean)
      .join(' · ');
  else if (job.state !== 'success' && job.percent != null) detail += ` · stopped at ${job.percent}%`;
  return (
    `<article class="job-row"><div class="job-picture">${jobPicture(job)}</div><div class="job-main">` +
    `<div class="job-title"><button data-job="${escapeHTML(job.id)}">${escapeHTML(job.name)}</button>${jobBadge(job)}</div>` +
    `<p class="job-meta">${[escapeHTML(job.printer_name), escapeHTML(detail)].filter(Boolean).join(' · ')}</p>` +
    (running && job.percent != null
      ? `<div class="printer-progress"><span data-progress="${Number(job.percent)}"></span></div>`
      : '') +
    `<p class="job-meta job-extra">${filamentList(job)}${where ? `<span>${escapeHTML(where)}</span>` : ''}${job.model_id && job.model_title ? `<a href="/models/${escapeHTML(job.model_id)}" data-open="${escapeHTML(job.model_id)}">${escapeHTML(job.model_title)}</a>` : ''}</p>` +
    (job.notes ? `<p class="job-notes">${escapeHTML(job.notes)}</p>` : '') +
    '</div></article>'
  );
}
function renderHistory(summary) {
  const filtered = $('#history-days').value || $('#history-printer').value || $('#history-result').value;
  const tiles = [
    ['Prints', summary.prints],
    ['Finished', summary.success],
    ['Failed', summary.failed],
    ['Success rate', summary.success_rate == null ? '—' : summary.success_rate + '%'],
    ['Print time', liveDuration(summary.minutes) || '0m'],
  ];
  if (summary.grams) tiles.push(['Filament', showGrams(summary.grams)]);
  if (summary.cost != null) tiles.push(['Filament cost', showMoney(summary.cost, summary.currency)]);
  if (summary.kwh != null)
    tiles.push(
      summary.energy_cost == null
        ? ['Electricity', showEnergy(summary.kwh)]
        : [`Electricity · ${showEnergy(summary.kwh)}`, showMoney(summary.energy_cost, summary.currency)]
    );
  historyCurrency = summary.currency;
  $('#history-summary').innerHTML = tiles
    .map(([k, v]) => `<div><dt>${k}</dt><dd>${escapeHTML(String(v))}</dd></div>`)
    .join('');
  $('#history-summary').hidden = !summary.prints;
  let day = null;
  $('#history-list').innerHTML = historyJobs
    .map((job) => {
      const heading = jobDay(job.started_at),
        first = heading !== day;
      day = heading;
      return (first ? `<h3 class="history-day">${escapeHTML(heading)}</h3>` : '') + jobRow(job);
    })
    .join('');
  $('#history-more').hidden = !historyMore;
  $('#history-empty').hidden = Boolean(historyJobs.length || summary.prints || $('#history-printer').value);
  $('#history-none').hidden = Boolean(historyJobs.length) || !$('#history-empty').hidden || !filtered;
  paintLive($('#history-list'));
  loadThumbnails($('#history-list'));
}
for (const id of ['#history-days', '#history-printer', '#history-result'])
  $(id).onchange = () => {
    historyJobs = [];
    loadHistory();
  };
$('#history-more').onclick = () => loadHistory({ more: true });
$('#history-list').addEventListener('click', (e) => {
  const button = e.target.closest('[data-job]');
  if (button) openJob(historyJobs.find((j) => j.id === button.dataset.job));
});
setInterval(() => {
  if (!historyOpen() || modelPageId || document.visibilityState === 'hidden' || $$('dialog').some((d) => d.open))
    return;
  if (!$('#history-list').contains(document.activeElement)) loadHistory();
}, 15000);

// ---------- One print ----------
function fillJobModels(selected = '') {
  const query = $('#job-model-search').value.toLocaleLowerCase().trim();
  const matches = models.filter((m) => !query || m.title.toLocaleLowerCase().includes(query)).slice(0, 100);
  const current = selected && models.find((m) => m.id === selected);
  if (current && !matches.includes(current)) matches.unshift(current);
  $('#job-model').innerHTML =
    '<option value="">No model</option>' +
    matches.map((m) => `<option value="${escapeHTML(m.id)}">${escapeHTML(m.title)}</option>`).join('');
  $('#job-model').value = current ? selected : '';
}
function openJob(job) {
  if (!job) return;
  editingJob = job;
  const form = $('#job-form'),
    running = isRunning(job),
    photo = $('#job-photo');
  form.reset();
  $('#job-heading').textContent = job.name;
  photo.hidden = !job.photo;
  if (job.photo) photo.src = '/api/print-jobs/' + encodeURIComponent(job.id) + '/photo';
  else photo.removeAttribute('src');
  const when = (iso) =>
    new Date(iso).toLocaleString([], { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' });
  const facts = [
    ['Printer', escapeHTML(job.printer_name)],
    ['Started', escapeHTML((job.approx ? 'about ' : '') + when(job.started_at))],
    ['Ended', job.ended_at ? escapeHTML((job.approx ? 'about ' : '') + when(job.ended_at)) : 'Still printing'],
    ['Time', escapeHTML(jobTime(job))],
    ['Filament', filamentList(job) || 'Not reported'],
    ['Electricity', job.energy ? escapeHTML(jobEnergy(job.energy)) : ''],
    ['Plate', escapeHTML([job.project_name, job.plate_title || (job.plate_number && 'Plate ' + job.plate_number)].filter(Boolean).join(' · '))],
    ['Error', escapeHTML(job.error)],
  ];
  $('#job-facts').innerHTML = facts
    .filter(([, v]) => v)
    .map(([k, v]) => `<div><dt>${k}</dt><dd>${v}</dd></div>`)
    .join('');
  paintLive($('#job-facts'));
  $('#job-result-row').hidden = $('#job-usage').hidden = running;
  form.elements.state.disabled = running;
  if (!running) form.elements.state.value = job.state;
  form.elements.notes.value = job.notes || '';
  fillJobModels(job.model_id || '');
  $('#delete-job').hidden = running;
  $('#job-message').textContent = '';
  $('#job-dialog').showModal();
}
$('#job-model-search').oninput = () => fillJobModels($('#job-model').value);
$('#job-form').onsubmit = async (e) => {
  e.preventDefault();
  const form = e.currentTarget,
    body = { model_id: form.elements.model_id.value || null, notes: form.elements.notes.value };
  if (!isRunning(editingJob)) body.state = form.elements.state.value;
  try {
    await api('/api/print-jobs/' + editingJob.id, { method: 'PATCH', body: JSON.stringify(body) });
    $('#job-dialog').close();
    await loadHistory();
  } catch (error) {
    $('#job-message').textContent = error.message;
  }
};
$('#job-usage').onclick = () => {
  $('#job-dialog').close();
  openUsage(editingJob);
};
$('#delete-job').onclick = async () => {
  if (!confirm('Remove this print and its photo from your history? This can’t be undone.')) return;
  try {
    await api('/api/print-jobs/' + editingJob.id, { method: 'DELETE' });
    $('#job-dialog').close();
    await loadHistory();
  } catch (error) {
    $('#job-message').textContent = error.message;
  }
};

// ---------- Alerts ----------
const ALERT_EVENTS = ['finished', 'failed', 'paused', 'error', 'low', 'spool'];
const alertService = (key) => (key === 'discord' ? 'Discord' : 'Phone');
function showAlertSettings(s) {
  const form = $('#alerts-form'),
    f = form.elements;
  form.reset();
  f.ntfy_topic.value = s.ntfy_topic;
  f.ntfy_server.value = s.ntfy_server;
  for (const event of ALERT_EVENTS) f['event_' + event].checked = s.events[event];
  f.photos.checked = s.photos;
  f.auto_board.checked = s.auto_board;
  // Saved secrets never come back to the page; say only that they exist.
  $('#discord-saved').hidden = $('#discord-clear-row').hidden = !s.has_discord;
  $('#ntfy-token-saved').hidden = $('#ntfy-clear-row').hidden = !s.has_ntfy_token;
}
async function openAlerts() {
  try {
    const s = await api('/api/alerts');
    showAlertSettings(s);
    $('#alerts-form .alert-advanced').open = s.has_ntfy_token || s.ntfy_server !== 'https://ntfy.sh';
    const problems = Object.entries(s.last || {}).filter(([, r]) => !r.ok);
    $('#alerts-message').textContent = problems
      .map(([key, r]) => `${alertService(key)}: the last alert didn’t arrive. ${r.error}`)
      .join(' ');
    $('#alerts-dialog').showModal();
  } catch (error) {
    notify(error.message);
  }
}
async function saveAlerts() {
  const f = $('#alerts-form').elements;
  const body = {
    ntfy_topic: f.ntfy_topic.value.trim(),
    ntfy_server: f.ntfy_server.value.trim(),
    events: Object.fromEntries(ALERT_EVENTS.map((event) => [event, f['event_' + event].checked])),
    photos: f.photos.checked,
    auto_board: f.auto_board.checked,
  };
  if (f.discord_url.value.trim()) body.discord_url = f.discord_url.value.trim();
  else if (f.clear_discord.checked) body.clear_discord = true;
  if (f.ntfy_token.value.trim()) body.ntfy_token = f.ntfy_token.value.trim();
  else if (f.clear_ntfy_token.checked) body.clear_ntfy_token = true;
  showAlertSettings(await api('/api/alerts', { method: 'PATCH', body: JSON.stringify(body) }));
}
$('#alerts-button').onclick = $('#history-alerts').onclick = openAlerts;
$('#ntfy-generate').onclick = () => {
  const letters = 'abcdefghjkmnpqrstuvwxyz23456789',
    random = crypto.getRandomValues(new Uint8Array(20));
  $('#alerts-form').elements.ntfy_topic.value = 'forma-' + [...random].map((n) => letters[n % letters.length]).join('');
};
$('#alerts-form').onsubmit = async (e) => {
  e.preventDefault();
  try {
    await saveAlerts();
    $('#alerts-dialog').close();
    notify('Alert settings saved.');
  } catch (error) {
    $('#alerts-message').textContent = error.message;
  }
};
$('#alerts-test').onclick = async (e) => {
  const button = e.currentTarget;
  button.disabled = true;
  $('#alerts-message').textContent = 'Sending a test…';
  try {
    await saveAlerts();
    const { results } = await api('/api/alerts/test', { method: 'POST' });
    $('#alerts-message').textContent = Object.entries(results)
      .map(([key, problem]) => `${alertService(key)}: ${problem || 'test sent.'}`)
      .join(' ');
  } catch (error) {
    $('#alerts-message').textContent = error.message;
  } finally {
    button.disabled = false;
  }
};

if (location.pathname.startsWith('/history')) historyRoute();
