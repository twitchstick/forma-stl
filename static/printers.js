'use strict';
// Printers: live, read-only status for connected printers. A dashboard of cards at /printers
// and a live page per printer at /printers/<id>. Nothing here can control a printer.
let livePrinters = [],
  liveMode = null, // 'dashboard' | 'page' | null
  livePageId = null,
  livePollTimer = null,
  liveLoad = 0,
  liveLoaded = false,
  livePollSeconds = 3,
  snapshotTimer = null;
const SNAPSHOT_SECONDS = 5;
const printersOpen = () => document.body.classList.contains('viewing-printers');
const visibleSnapshots = new Set();
const snapshotObserver =
  'IntersectionObserver' in window
    ? new IntersectionObserver(
        (entries) => {
          for (const { target, isIntersecting } of entries)
            isIntersecting ? visibleSnapshots.add(target) : visibleSnapshots.delete(target);
        },
        { rootMargin: '200px' }
      )
    : null;

// ---------- Formatting ----------
function liveDuration(minutes) {
  if (minutes == null) return '';
  const h = Math.floor(minutes / 60),
    m = minutes % 60;
  return h ? (m ? `${h}h ${m}m` : `${h}h`) : `${m}m`;
}
function liveTemp(t) {
  if (!t || t.current == null) return '—';
  return Math.round(t.current) + '°' + (t.target ? ' / ' + Math.round(t.target) + '°' : '');
}
function liveEta(iso) {
  if (!iso) return '';
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return '';
  const time = date.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });
  const days = Math.round((new Date(date).setHours(0, 0, 0, 0) - new Date().setHours(0, 0, 0, 0)) / 86400000);
  return days === 0 ? time : (days === 1 ? 'tomorrow ' : date.toLocaleDateString([], { weekday: 'short' }) + ' ') + time;
}
function liveAgo(iso) {
  if (!iso) return 'never';
  const seconds = Math.max(0, Math.round((Date.now() - new Date(iso).getTime()) / 1000));
  if (seconds < 5) return 'just now';
  if (seconds < 90) return seconds + ' s ago';
  if (seconds < 5400) return Math.round(seconds / 60) + ' min ago';
  return new Date(iso).toLocaleString([], { hour: 'numeric', minute: '2-digit', month: 'short', day: 'numeric' });
}
const STATE_KEYS = { RUNNING: 'printing', PREPARE: 'preparing', PAUSE: 'paused', FINISH: 'finished', FAILED: 'failed', IDLE: 'idle' };
function liveState(p) {
  const c = p.connection || {},
    s = p.status;
  if (c.state === 'not_configured') return { key: 'none', label: 'Not connected' };
  if (c.state === 'disabled') return { key: 'off', label: 'Live status off' };
  if (c.state === 'auth_failed') return { key: 'error', label: 'Access code refused' };
  if (c.state === 'offline') return { key: 'offline', label: 'Offline' };
  if (!s) return { key: 'connecting', label: 'Connecting…' };
  return { key: STATE_KEYS[s.state] || 'idle', label: s.state_label || 'Unknown', stale: Boolean(c.stale) };
}
const hasCamera = (p) => p.connection?.kind === 'bambu' && p.connection.enabled;
const isActive = (p) => ['printing', 'preparing', 'paused'].includes(liveState(p).key);
// Colours and widths go through the DOM: inline style attributes are blocked by the page's security policy.
function paintLive(root) {
  root.querySelectorAll('[data-swatch]').forEach((el) => {
    if (/^#[0-9a-f]{6}$/i.test(el.dataset.swatch)) el.style.setProperty('--swatch', el.dataset.swatch);
  });
  root.querySelectorAll('[data-progress]').forEach((el) => {
    el.style.width = Math.max(0, Math.min(100, Number(el.dataset.progress) || 0)) + '%';
  });
}
function badge(p) {
  const state = liveState(p);
  return `<span class="printer-badge badge-${state.key}${state.stale ? ' is-stale' : ''}"><i></i>${escapeHTML(state.label)}${state.stale ? ' · no recent data' : ''}</span>`;
}
function progressBar(s, label) {
  const percent = s?.job?.percent;
  if (percent == null) return '';
  return `<div class="printer-progress" role="progressbar" aria-label="${escapeHTML(label)}" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${percent}"><span data-progress="${percent}"></span></div>`;
}
function timeLine(s) {
  const job = s?.job || {},
    parts = [];
  if (job.percent != null) parts.push(job.percent + '%');
  if (job.remaining_minutes) parts.push(liveDuration(job.remaining_minutes) + ' left');
  if (job.eta) parts.push('ETA ' + liveEta(job.eta));
  return parts;
}
function layerText(job) {
  return job?.layer != null && job.total_layers ? `Layer ${job.layer} / ${job.total_layers}` : '';
}
function swatch(t, large = false) {
  const title = [t.material || 'Empty', t.name, t.remaining != null ? t.remaining + '% left' : ''].filter(Boolean).join(' · ');
  return `<span class="ams-swatch${t.empty ? ' is-empty' : ''}${t.active ? ' is-active' : ''}${large ? ' is-large' : ''}" title="${escapeHTML(title)}"${t.color ? ` data-swatch="${escapeHTML(t.color)}"` : ''}><i></i>${large ? '' : `<small>${t.remaining != null ? t.remaining + '%' : t.empty ? '' : '?'}</small>`}</span>`;
}
function alertsFor(s) {
  const e = s?.errors || {};
  return (e.print_error ? 1 : 0) + (e.hms?.length || 0);
}
function wikiLink(entry) {
  const url = String(entry.url || '');
  return url.startsWith('https://wiki.bambulab.com/')
    ? `<a href="${escapeHTML(url)}" target="_blank" rel="noopener noreferrer">${escapeHTML(entry.code)} ↗</a>`
    : escapeHTML(entry.code);
}

// ---------- Loading ----------
async function loadLiveStatus() {
  const load = ++liveLoad;
  try {
    const result = await api('/api/printers/status');
    if (load !== liveLoad) return;
    livePrinters = Array.isArray(result.printers) ? result.printers : [];
    liveLoaded = true;
    livePollSeconds = Math.max(2, Number(result.poll_seconds) || 3);
    $('#printer-dashboard-message').hidden = true;
    updatePrintersCount();
    if (liveMode === 'dashboard') renderPrinterDashboard();
    if (liveMode === 'page' && typeof renderPrinterPage === 'function') renderPrinterPage();
  } catch (error) {
    if (load !== liveLoad) return;
    $('#printer-dashboard-message').textContent = 'Could not load printer status. ' + error.message;
    $('#printer-dashboard-message').hidden = liveMode !== 'dashboard';
  }
}
function updatePrintersCount() {
  const busy = livePrinters.filter(isActive).length;
  $('#printers-nav-count').textContent = busy || '';
  $('#printers-nav-count').title = busy ? busy + ' printing' : '';
}
function schedulePoll() {
  clearTimeout(livePollTimer);
  if (!printersOpen() || document.visibilityState === 'hidden') return;
  livePollTimer = setTimeout(async () => {
    await loadLiveStatus();
    schedulePoll();
  }, livePollSeconds * 1000);
}

// ---------- Opening and leaving ----------
function enterPrinters() {
  if (typeof modelPageId !== 'undefined' && modelPageId) leaveModelPage({ replace: true });
  if (typeof closeBoard === 'function') closeBoard();
  document.body.classList.add('viewing-printers');
  $('#printers-nav').classList.add('active');
  $$('.nav-item[data-view]').forEach((b) => b.classList.remove('active'));
}
function openPrinterDashboard({ push = true } = {}) {
  if (typeof leavePrinterPage === 'function') leavePrinterPage();
  enterPrinters();
  liveMode = 'dashboard';
  if (push && location.pathname !== '/printers') history.pushState({ printers: true }, '', '/printers');
  $('#printer-dashboard').hidden = false;
  document.title = 'Printers · Forma';
  window.scrollTo(0, 0);
  renderPrinterDashboard();
  loadLiveStatus().then(schedulePoll);
  startSnapshots();
}
function closePrinters() {
  if (!printersOpen()) return;
  if (typeof leavePrinterPage === 'function') leavePrinterPage();
  liveMode = null;
  stopSnapshots();
  clearTimeout(livePollTimer);
  document.body.classList.remove('viewing-printers');
  $('#printer-dashboard').hidden = true;
  $('#printer-page').hidden = true;
  $('#printers-nav').classList.remove('active');
  document.title = 'Forma · Your print library';
}
$('#printers-nav').onclick = () => openPrinterDashboard();
// Library views, collections, saved views and the project board all leave the printers.
document.addEventListener(
  'click',
  (e) => {
    if (!printersOpen()) return;
    if (!e.target.closest('[data-view], [data-collection], [data-saved-view], #projects-button')) return;
    closePrinters();
    if (location.pathname.startsWith('/printers')) history.pushState({}, '', '/');
  },
  true
);
function printerRoute() {
  const match = location.pathname.match(/^\/printers(?:\/([A-Za-z0-9-]+))?\/?$/);
  if (!match) return closePrinters();
  if (match[1] && typeof openPrinterPage === 'function') return openPrinterPage(match[1], { push: false });
  openPrinterDashboard({ push: false });
}
window.addEventListener('popstate', printerRoute);
document.addEventListener('visibilitychange', () => {
  if (!printersOpen()) return;
  if (document.visibilityState === 'hidden') {
    clearTimeout(livePollTimer);
    stopSnapshots();
    if (typeof pauseLiveCamera === 'function') pauseLiveCamera();
  } else {
    loadLiveStatus().then(schedulePoll);
    if (liveMode === 'dashboard') startSnapshots();
    if (typeof resumeLiveCamera === 'function') resumeLiveCamera();
  }
});
document.addEventListener('forma:printers-changed', () => {
  if (printersOpen()) loadLiveStatus();
});
$('#printer-dashboard-settings').onclick = () => openPrinters();
$('#printer-dashboard-add').onclick = () => openPrinters();

// ---------- Dashboard ----------
function printerCard(p) {
  const state = liveState(p),
    s = p.status,
    id = escapeHTML(p.id),
    name = escapeHTML(p.name);
  const camera = hasCamera(p)
    ? `<img class="printer-snapshot" data-snapshot="/api/printers/${id}/camera.jpg" alt="Camera view of ${name}" hidden><span class="camera-placeholder">${state.key === 'offline' || state.key === 'error' ? 'Camera unavailable' : 'Loading camera…'}</span>`
    : `<span class="camera-placeholder">No camera connected</span>`;
  let body;
  if (state.key === 'none' || state.key === 'off') {
    body = `<div class="printer-connect"><p>${state.key === 'none' ? 'See live status and the camera for this printer.' : 'Live status is turned off for this printer.'}</p><button class="button primary" data-connect-printer="${id}">${state.key === 'none' ? 'Connect this printer' : 'Turn on live status'}</button></div>`;
  } else {
    const job = s?.job || {},
      temps = s?.temperatures || {},
      trays = (s?.ams?.units || []).flatMap((u) => u.trays),
      alerts = alertsFor(s);
    const nozzleTemps = (temps.nozzles || []).map(
      (n) => `<div><dt>${escapeHTML(n.label === 'Nozzle' ? 'Nozzle' : n.label.replace(' nozzle', ''))}</dt><dd>${liveTemp(n)}</dd></div>`
    );
    body =
      (job.name && isActive(p) ? `<p class="printer-job" title="${escapeHTML(job.name)}">${escapeHTML(job.name)}</p>` : '') +
      (isActive(p) ? progressBar(s, 'Progress of ' + p.name) : '') +
      (isActive(p)
        ? `<p class="printer-times">${timeLine(s).map(escapeHTML).join(' · ')}${layerText(job) ? `<span>${escapeHTML(layerText(job))}</span>` : ''}</p>`
        : s?.stage
          ? `<p class="printer-times">${escapeHTML(s.stage)}</p>`
          : '') +
      (s
        ? `<dl class="printer-temps">${nozzleTemps.join('')}<div><dt>Bed</dt><dd>${liveTemp(temps.bed)}</dd></div><div><dt>Chamber</dt><dd>${liveTemp(temps.chamber)}</dd></div></dl>`
        : '') +
      (trays.length ? `<div class="ams-strip" aria-label="AMS filament">${trays.map((t) => swatch(t)).join('')}</div>` : '') +
      (alerts
        ? `<a class="printer-alert" href="/printers/${id}" data-printer-open="${id}">${alerts} ${alerts === 1 ? 'alert' : 'alerts'} · ${escapeHTML(s.errors.print_error?.code || s.errors.hms[0]?.code || '')}</a>`
        : '') +
      (p.connection.error && !s ? `<p class="printer-error">${escapeHTML(p.connection.error)}</p>` : '');
  }
  return (
    `<article class="printer-card state-${state.key}" data-printer-card="${id}">` +
    `<a class="printer-camera" href="/printers/${id}" data-printer-open="${id}" aria-label="Open ${name}">${camera}</a>` +
    `<div class="printer-card-body"><div class="printer-card-title"><h3><a href="/printers/${id}" data-printer-open="${id}">${name}</a></h3>${badge(p)}</div>${body}</div></article>`
  );
}
function renderPrinterDashboard() {
  const grid = $('#printer-grid');
  $('#printer-dashboard-empty').hidden = livePrinters.length !== 0 || !liveLoaded;
  // Keep camera pictures already on screen while the numbers refresh.
  const pictures = new Map(
    [...grid.querySelectorAll('img.printer-snapshot[src]')].map((img) => [img.closest('[data-printer-card]').dataset.printerCard, img])
  );
  grid.innerHTML = livePrinters.map(printerCard).join('');
  grid.querySelectorAll('img.printer-snapshot').forEach((img) => {
    const id = img.closest('[data-printer-card]').dataset.printerCard,
      old = pictures.get(id);
    if (old && old.dataset.snapshot === img.dataset.snapshot) img.replaceWith(old);
  });
  grid.querySelectorAll('img.printer-snapshot').forEach((img) => {
    if (!img.dataset.watched) {
      img.dataset.watched = '1';
      img.addEventListener('load', () => {
        img.hidden = false;
        img.nextElementSibling?.classList.add('is-behind');
      });
      img.addEventListener('error', () => {
        img.hidden = true;
        const note = img.nextElementSibling;
        if (note) {
          note.classList.remove('is-behind');
          note.textContent = 'Camera unavailable';
        }
      });
    }
    if (snapshotObserver) snapshotObserver.observe(img);
    else visibleSnapshots.add(img);
    if (img.hidden && !img.getAttribute('src')) refreshSnapshot(img);
    else if (!img.hidden) img.nextElementSibling?.classList.add('is-behind');
  });
  for (const img of [...visibleSnapshots]) if (!img.isConnected) visibleSnapshots.delete(img);
  paintLive(grid);
}
function refreshSnapshot(img) {
  if (img.dataset.loading === '1') return;
  img.dataset.loading = '1';
  const done = () => (img.dataset.loading = '');
  img.addEventListener('load', done, { once: true });
  img.addEventListener('error', done, { once: true });
  img.src = img.dataset.snapshot + '?t=' + Date.now();
}
function startSnapshots() {
  clearInterval(snapshotTimer);
  // Only cards on screen refresh, and only while the dashboard is open and the tab is visible.
  snapshotTimer = setInterval(() => {
    if (liveMode !== 'dashboard' || document.visibilityState === 'hidden') return;
    for (const img of visibleSnapshots) if (img.isConnected) refreshSnapshot(img);
  }, SNAPSHOT_SECONDS * 1000);
}
function stopSnapshots() {
  clearInterval(snapshotTimer);
  snapshotTimer = null;
}
$('#printer-grid').addEventListener('click', (e) => {
  const open = e.target.closest('[data-printer-open]'),
    connect = e.target.closest('[data-connect-printer]');
  if (connect) return openPrinters(connect.dataset.connectPrinter);
  if (!open || e.metaKey || e.ctrlKey || e.shiftKey || e.button > 0) return;
  e.preventDefault();
  if (typeof openPrinterPage === 'function') openPrinterPage(open.dataset.printerOpen);
});

// The sidebar shows how many printers are busy; deep links open straight away.
loadLiveStatus().catch(() => {});
if (location.pathname.startsWith('/printers')) printerRoute();
