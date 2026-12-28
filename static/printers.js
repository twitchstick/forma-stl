'use strict';
// Printers: live, read-only status for connected printers. A dashboard of cards at /printers
// and a live page per printer at /printers/<id>. Nothing here can control a printer.
let livePrinters = [],
  liveMode = null, // 'dashboard' | 'page' | null
  livePageId = null,
  livePollTimer = null,
  liveLoad = 0,
  liveLoaded = false,
  livePollSeconds = 3;
const PICTURE_PAUSE = 1000; // between pictures from a camera that has no video
const CAMERA_RETRY = 10000;
const printersOpen = () => document.body.classList.contains('viewing-printers');
const cameraAddress = (id) => '/api/printers/' + encodeURIComponent(id) + '/camera';
const pictureCameras = new Set(); // printers whose camera sends pictures, not video
const canPlay = (id) => !pictureCameras.has(id) && typeof LiveVideo === 'function' && LiveVideo.supported();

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
  return days === 0
    ? time
    : (days === 1 ? 'tomorrow ' : date.toLocaleDateString([], { weekday: 'short' }) + ' ') + time;
}
function liveAgo(iso) {
  if (!iso) return 'never';
  const seconds = Math.max(0, Math.round((Date.now() - new Date(iso).getTime()) / 1000));
  if (seconds < 5) return 'just now';
  if (seconds < 90) return seconds + ' s ago';
  if (seconds < 5400) return Math.round(seconds / 60) + ' min ago';
  return new Date(iso).toLocaleString([], { hour: 'numeric', minute: '2-digit', month: 'short', day: 'numeric' });
}
const STATE_KEYS = {
  RUNNING: 'printing',
  PREPARE: 'preparing',
  PAUSE: 'paused',
  FINISH: 'finished',
  FAILED: 'failed',
  IDLE: 'idle',
};
function liveState(p) {
  const c = p.connection || {},
    s = p.status;
  if (c.state === 'not_configured') return { key: 'none', label: 'Not connected' };
  if (c.state === 'disabled') return { key: 'off', label: 'Live status off' };
  if (c.state === 'auth_failed') return { key: 'error', label: isU1(p) ? 'API key needed' : 'Access code refused' };
  if (c.state === 'offline') return { key: 'offline', label: 'Offline' };
  if (!s) return { key: 'connecting', label: 'Connecting…' };
  return { key: STATE_KEYS[s.state] || 'idle', label: s.state_label || 'Unknown', stale: Boolean(c.stale) };
}
const isU1 = (p) => p.connection?.kind === 'moonraker';
const hasCamera = (p) => Boolean(p.connection?.kind && p.connection.enabled);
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
  const title = [t.material || 'Empty', t.name, t.remaining != null ? t.remaining + '% left' : '']
    .filter(Boolean)
    .join(' · ');
  return `<span class="ams-swatch${t.empty ? ' is-empty' : ''}${t.active ? ' is-active' : ''}${large ? ' is-large' : ''}" title="${escapeHTML(title)}"${t.color ? ` data-swatch="${escapeHTML(t.color)}"` : ''}><i></i>${large ? '' : `<small>${t.remaining != null ? t.remaining + '%' : t.empty || t.tracked === false ? '' : '?'}</small>`}</span>`;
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
    renderNowPrinting();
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
// The library shows what is printing right now, above the models.
function progressRing(percent) {
  const known = percent != null,
    share = Math.max(0, Math.min(100, Number(percent) || 0));
  return `<svg class="progress-ring" viewBox="0 0 62 62" aria-hidden="true"><circle cx="31" cy="31" r="26"/>${share ? `<circle cx="31" cy="31" r="26" pathLength="100" stroke-dasharray="${share} 200" transform="rotate(-90 31 31)"/>` : ''}<text x="31" y="36">${known ? share + '%' : '…'}</text></svg>`;
}
function nowPrintingCard(p) {
  const job = p.status?.job || {},
    state = liveState(p),
    time = job.remaining_minutes ? liveDuration(job.remaining_minutes) + ' left' : state.label;
  return `<a class="now-card${state.key === 'paused' ? ' is-paused' : ''}" href="/printers/${escapeHTML(p.id)}" data-now-printer="${escapeHTML(p.id)}">${progressRing(job.percent)}<span><strong>${escapeHTML(job.name || 'Printing')}</strong><small>${escapeHTML([p.name, state.key === 'paused' ? 'Paused' : time].join(', '))}</small></span></a>`;
}
function renderNowPrinting() {
  const busy = livePrinters.filter(isActive),
    markup = busy.map(nowPrintingCard).join(''),
    strip = $('#now-printing');
  strip.hidden = !busy.length;
  if (strip.dataset.shown !== markup) strip.innerHTML = markup;
  strip.dataset.shown = markup;
}
$('#now-printing').addEventListener('click', (e) => {
  const card = e.target.closest('[data-now-printer]');
  if (!card || e.metaKey || e.ctrlKey || e.shiftKey || e.button > 0) return;
  e.preventDefault();
  openPrinterPage(card.dataset.nowPrinter);
});
// Away from the printer pages the numbers matter less, so they refresh less often.
const IDLE_POLL_SECONDS = 20;
function schedulePoll() {
  clearTimeout(livePollTimer);
  if (document.visibilityState === 'hidden') return;
  if (!printersOpen() && !livePrinters.some((p) => p.connection?.kind && p.connection.enabled)) return;
  livePollTimer = setTimeout(
    async () => {
      await loadLiveStatus();
      schedulePoll();
    },
    (printersOpen() ? livePollSeconds : IDLE_POLL_SECONDS) * 1000
  );
}

// ---------- Opening and leaving ----------
function enterPrinters() {
  if (typeof modelPageId !== 'undefined' && modelPageId) leaveModelPage({ replace: true });
  if (typeof closeBoard === 'function') closeBoard();
  if (typeof closeHistory === 'function') closeHistory();
  if (typeof closeFilament === 'function') closeFilament();
  if (typeof closeStats === 'function') closeStats();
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
  startCardCameras();
}
function closePrinters() {
  if (!printersOpen()) return;
  if (typeof leavePrinterPage === 'function') leavePrinterPage();
  liveMode = null;
  stopCardCameras();
  document.body.classList.remove('viewing-printers');
  schedulePoll();
  $('#printer-dashboard').hidden = true;
  $('#printer-page').hidden = true;
  $('#printers-nav').classList.remove('active');
  libraryTitle();
}
$('#printers-nav').onclick = () => openPrinterDashboard();
// Library views, collections and saved views all leave the printers.
document.addEventListener(
  'click',
  (e) => {
    if (!printersOpen()) return;
    if (!e.target.closest('[data-view], [data-collection], [data-saved-view]')) return;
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
    stopCardCameras();
    if (typeof pauseLiveCamera === 'function') pauseLiveCamera();
  } else {
    loadLiveStatus().then(schedulePoll);
    if (liveMode === 'dashboard') startCardCameras();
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
    ? `<img class="printer-snapshot" data-snapshot="/api/printers/${id}/camera.jpg" alt="Camera view of ${name}" hidden><video class="printer-snapshot" aria-label="Camera view of ${name}" muted playsinline hidden></video><span class="camera-placeholder">${state.key === 'offline' || state.key === 'error' ? 'Camera unavailable' : 'Loading camera…'}</span>`
    : `<span class="camera-placeholder">No camera connected</span>`;
  return (
    `<article class="printer-card state-${state.key}" data-printer-card="${id}">` +
    `<a class="printer-camera" href="/printers/${id}" data-printer-open="${id}" aria-label="Open ${name}">${camera}</a>` +
    `<div class="printer-card-body">${printerCardBody(p)}</div></article>`
  );
}
function printerCardBody(p) {
  const state = liveState(p),
    s = p.status,
    id = escapeHTML(p.id),
    name = escapeHTML(p.name);
  let body;
  if (state.key === 'none' || state.key === 'off') {
    body = `<div class="printer-connect"><p>${state.key === 'none' ? 'See live status and the camera for this printer.' : 'Live status is turned off for this printer.'}</p><button class="button primary" data-connect-printer="${id}">${state.key === 'none' ? 'Connect this printer' : 'Turn on live status'}</button></div>`;
  } else {
    const job = s?.job || {},
      temps = s?.temperatures || {},
      trays = (s?.ams?.units || []).flatMap((u) => u.trays),
      alerts = alertsFor(s);
    const nozzleTemps = (temps.nozzles || []).map(
      (n) =>
        `<div><dt>${escapeHTML(n.label.replace(' nozzle', '').replace('Toolhead', 'Tool'))}</dt><dd>${liveTemp(n)}</dd></div>`
    );
    body =
      (job.name && isActive(p)
        ? `<p class="printer-job" title="${escapeHTML(job.name)}">${escapeHTML(job.name)}</p>`
        : '') +
      (isActive(p) ? progressBar(s, 'Progress of ' + p.name) : '') +
      (isActive(p)
        ? `<p class="printer-times">${timeLine(s).map(escapeHTML).join(' · ')}${layerText(job) ? `<span>${escapeHTML(layerText(job))}</span>` : ''}</p>`
        : s?.stage
          ? `<p class="printer-times">${escapeHTML(s.stage)}</p>`
          : '') +
      (s
        ? `<dl class="printer-temps">${nozzleTemps.join('')}<div><dt>Bed</dt><dd>${liveTemp(temps.bed)}</dd></div>${temps.chamber && temps.chamber.current != null ? `<div><dt>Chamber</dt><dd>${liveTemp(temps.chamber)}</dd></div>` : ''}</dl>`
        : '') +
      (trays.length
        ? `<div class="ams-strip" aria-label="Loaded filament">${trays.map((t) => swatch(t)).join('')}</div>`
        : '') +
      (alerts
        ? `<a class="printer-alert" href="/printers/${id}" data-printer-open="${id}">${alerts} ${alerts === 1 ? 'alert' : 'alerts'} · ${escapeHTML(s.errors.print_error?.code || s.errors.hms[0]?.code || '')}</a>`
        : '') +
      (p.connection.error && !s ? `<p class="printer-error">${escapeHTML(p.connection.error)}</p>` : '');
  }
  return `<div class="printer-card-title"><h3><a href="/printers/${id}" data-printer-open="${id}">${name}</a></h3>${badge(p)}</div>${body}`;
}
function renderPrinterDashboard() {
  const grid = $('#printer-grid'),
    shown = JSON.stringify(livePrinters.map((p) => [p.id, p.name, hasCamera(p)]));
  $('#printer-dashboard-empty').hidden = livePrinters.length !== 0 || !liveLoaded;
  if (grid.dataset.shown === shown) {
    // The same printers: only the numbers change, so the cameras play on undisturbed.
    livePrinters.forEach((p, i) => {
      const card = grid.children[i],
        state = liveState(p).key;
      card.className = 'printer-card state-' + state;
      card.querySelector('.printer-card-body').innerHTML = printerCardBody(p);
      if (hasCamera(p) && (state === 'offline' || state === 'error'))
        card.querySelector('.camera-placeholder').textContent = 'Camera unavailable';
    });
  } else {
    stopCardCameras();
    cardCameras.forEach((camera) => cardObserver?.unobserve(camera.link));
    cardCameras.clear();
    grid.innerHTML = livePrinters.map(printerCard).join('');
    grid.dataset.shown = shown;
    livePrinters.filter(hasCamera).forEach((p) => {
      const card = [...grid.children].find((el) => el.dataset.printerCard === p.id),
        camera = new CardCamera(p.id, card.querySelector('.printer-camera'));
      cardCameras.set(camera.link, camera);
      camera.onScreen = !cardObserver;
      cardObserver?.observe(camera.link);
    });
    startCardCameras();
  }
  paintLive(grid);
}
// The camera on a card: video if the printer sends it, otherwise one picture after another.
class CardCamera {
  constructor(id, link) {
    Object.assign(this, { id, link, running: false, onScreen: false });
    this.img = link.querySelector('img');
    this.video = link.querySelector('video');
    this.note = link.querySelector('.camera-placeholder');
    this.img.addEventListener('load', () => {
      if (!this.running || this.live) return;
      this.show(this.img);
      this.later(() => this.picture(), PICTURE_PAUSE);
    });
    this.img.addEventListener('error', () => this.running && !this.live && this.unavailable());
  }
  show(element) {
    this.img.hidden = element !== this.img;
    this.video.hidden = element !== this.video;
    this.note.classList.toggle('is-behind', Boolean(element));
  }
  unavailable() {
    this.show(null);
    this.note.textContent = 'Camera unavailable';
    this.later(() => this.play(), CAMERA_RETRY);
  }
  later(run, wait) {
    clearTimeout(this.timer);
    this.timer = setTimeout(() => this.running && run(), wait);
  }
  start() {
    if (this.running) return;
    this.running = true;
    this.play();
  }
  stop() {
    this.running = false;
    clearTimeout(this.timer);
    this.live?.stop();
    this.live = null;
    if (!this.video.hidden) this.show(null);
  }
  play() {
    if (!canPlay(this.id)) return this.picture();
    // Laid out behind the note until it plays: phones do not start a video that is hidden.
    this.img.hidden = true;
    this.video.hidden = false;
    this.live = new LiveVideo(this.video, cameraAddress(this.id) + '/video', {
      onPlaying: () => this.show(this.video),
      onPictures: (always) => {
        this.live = null;
        if (always) pictureCameras.add(this.id);
        this.picture();
      },
      onProblem: () => {
        this.live = null;
        this.unavailable();
      },
    });
  }
  picture() {
    this.img.src = this.img.dataset.snapshot + '?t=' + Date.now();
  }
}
// Only cards on screen play, and only while the dashboard is open and the tab is visible.
const cardCameras = new Map();
const cardObserver =
  'IntersectionObserver' in window
    ? new IntersectionObserver(
        (entries) => {
          for (const { target, isIntersecting } of entries) {
            const camera = cardCameras.get(target);
            if (!camera) continue;
            camera.onScreen = isIntersecting;
            if (!isIntersecting) camera.stop();
          }
          startCardCameras();
        },
        { rootMargin: '100px' }
      )
    : null;
function startCardCameras() {
  if (liveMode !== 'dashboard' || document.visibilityState === 'hidden') return;
  for (const camera of cardCameras.values()) if (camera.onScreen) camera.start();
}
function stopCardCameras() {
  for (const camera of cardCameras.values()) camera.stop();
}
$('#printer-grid').addEventListener('click', (e) => {
  const open = e.target.closest('[data-printer-open]'),
    connect = e.target.closest('[data-connect-printer]');
  if (connect) return openPrinters(connect.dataset.connectPrinter);
  if (!open || e.metaKey || e.ctrlKey || e.shiftKey || e.button > 0) return;
  e.preventDefault();
  if (typeof openPrinterPage === 'function') openPrinterPage(open.dataset.printerOpen);
});

// ---------- Live printer page ----------
// Its own address (/printers/<id>), a large live camera and every reported value. No controls.
let liveCamera = { id: null, mode: null, timers: [] };
function openPrinterPage(id, { push = true } = {}) {
  enterPrinters();
  stopCardCameras();
  $('#printer-dashboard').hidden = true;
  $('#printer-page').hidden = false;
  if (livePageId !== id) {
    stopLiveCamera();
    $('#printer-page-content').innerHTML = '';
    $('#printer-page-content').dataset.printer = '';
    window.scrollTo(0, 0);
  }
  liveMode = 'page';
  livePageId = id;
  if (push && location.pathname !== '/printers/' + id)
    history.pushState({ printers: true, printer: id }, '', '/printers/' + id);
  renderPrinterPage();
  loadLiveStatus().then(schedulePoll);
}
function leavePrinterPage() {
  if (liveMode !== 'page') return;
  stopLiveCamera();
  liveMode = null;
  livePageId = null;
  $('#printer-page').hidden = true;
  $('#printer-page-content').innerHTML = '';
  $('#printer-page-content').dataset.printer = '';
}
const pageBar = () =>
  `<div class="model-page-bar printer-page-bar"><a class="back-link" href="/printers" data-printers-back>${typeof backIcon === 'string' ? backIcon : ''}Printers</a><span class="readonly-chip" title="Forma shows status and the camera; it never sends commands to your printers">Read-only</span></div>`;
function switcher() {
  return livePrinters
    .map((p) => {
      const state = liveState(p),
        current = p.id === livePageId;
      return `<a class="switch-printer${current ? ' is-current' : ''}" href="/printers/${escapeHTML(p.id)}" data-printer-open="${escapeHTML(p.id)}"${current ? ' aria-current="page"' : ''}><i class="switch-dot badge-${state.key}"></i><span>${escapeHTML(p.name)}</span><small>${escapeHTML(state.label)}</small></a>`;
    })
    .join('');
}
function row(label, value, extra = '') {
  return `<div class="live-row${extra}"><dt>${escapeHTML(label)}</dt><dd>${value}</dd></div>`;
}
const dash = '<span class="live-none">—</span>';
function tempValue(t) {
  if (!t || t.current == null) return dash;
  return `<strong>${Math.round(t.current)}°C</strong>${t.target ? `<small>target ${Math.round(t.target)}°C</small>` : t.target === 0 ? '<small>off</small>' : ''}`;
}
function fanValue(percent) {
  if (percent == null) return dash;
  return `<span class="fan-meter"><span data-progress="${percent}"></span></span><strong>${percent}%</strong>`;
}
function wifiText(dbm) {
  if (dbm == null) return dash;
  const quality = dbm >= -60 ? 'strong' : dbm >= -70 ? 'fair' : 'weak';
  return `<strong>${dbm} dBm</strong><small>${quality}</small>`;
}
function trayRow(t, label) {
  return `<li class="tray-row${t.active ? ' is-active' : ''}">${swatch(t, true)}<div class="tray-text"><strong>${escapeHTML(label)} · ${escapeHTML(t.material || 'Empty')}</strong><small>${escapeHTML([t.name, t.active ? 'in use' : ''].filter(Boolean).join(' · '))}</small></div><div class="tray-remaining">${t.remaining != null ? `<span class="fan-meter"><span data-progress="${t.remaining}"></span></span><small>${t.remaining}%</small>` : `<small>${t.empty || t.tracked === false || t.spool ? '' : 'Unknown'}</small>`}${t.spool ? `<small class="${t.spool.low ? 'spool-low' : ''}" title="${escapeHTML(t.spool.label)}">${Math.round(t.spool.left_grams)} g left</small>` : ''}</div></li>`;
}
function liveStats(p) {
  const state = liveState(p),
    s = p.status,
    c = p.connection || {};
  const heading = `<header class="printer-live-heading"><div><h2>${escapeHTML(p.name)}</h2><p class="printer-stage">${escapeHTML(s?.stage || (s ? s.state_label || '' : ''))}</p></div>${badge(p)}</header>`;
  if (state.key === 'none' || state.key === 'off')
    return (
      heading +
      `<section class="live-panel"><h3>Not connected</h3><div class="printer-connect"><p>${state.key === 'none' ? 'Connect this printer over your network to see its status and camera here. Forma only reads; it never controls the printer.' : 'Live status is turned off for this printer.'}</p><button class="button primary" data-connect-printer="${escapeHTML(p.id)}">${state.key === 'none' ? 'Connect this printer' : 'Turn on live status'}</button></div></section>`
    );
  const panels = [];
  let alertsPanel = '',
    amsPanel = '';
  if (!s || c.state !== 'online')
    panels.push(
      `<section class="live-panel live-problem"><h3>${escapeHTML(state.label)}</h3><p>${escapeHTML(c.error || (state.key === 'connecting' ? 'Waiting for the printer to report its status.' : 'The printer is not answering.'))}</p>${c.state === 'auth_failed' ? `<button class="button secondary" data-connect-printer="${escapeHTML(p.id)}">Check connection settings</button>` : ''}${s ? '<p class="hint">Showing the last values received.</p>' : ''}</section>`
    );
  if (s) {
    const job = s.job || {},
      temps = s.temperatures || {},
      active = isActive(p);
    panels.push(
      `<section class="live-panel live-job"><h3>Print job</h3>${active || job.name ? `<p class="live-job-name">${escapeHTML(job.name || job.file || 'Untitled job')}</p>` : '<p class="live-job-name is-idle">No print running</p>'}${active ? progressBar(s, 'Print progress') : ''}<dl class="live-grid">${row('Progress', job.percent != null ? `<strong>${job.percent}%</strong>` : dash)}${row('Remaining', job.remaining_minutes ? `<strong>${escapeHTML(liveDuration(job.remaining_minutes))}</strong>` : dash)}${row('Finishes', job.eta && active ? `<strong>${escapeHTML(liveEta(job.eta))}</strong>` : dash)}${row('Layer', job.layer != null && job.total_layers ? `<strong>${job.layer}</strong><small>of ${job.total_layers}</small>` : dash)}${row('Stage', s.stage ? escapeHTML(s.stage) : dash)}${row('File', job.file ? `<span class="live-file">${escapeHTML(job.file)}</span>` : dash)}</dl></section>`
    );
    const errors = s.errors || {},
      items = [
        ...(errors.print_error
          ? [
              `<li class="alert-item"><strong>Print error ${escapeHTML(errors.print_error.code)}</strong><small>${escapeHTML(errors.print_error.text)}</small></li>`,
            ]
          : []),
        ...(errors.hms || []).map(
          (h) =>
            `<li class="alert-item severity-${escapeHTML(h.severity)}"><strong>${wikiLink(h)}</strong><small>${escapeHTML(h.text)}</small></li>`
        ),
      ];
    alertsPanel = `<section class="live-panel${items.length ? ' has-alerts' : ''}"><h3>Alerts${items.length ? ' · ' + items.length : ''}</h3>${items.length ? `<ul class="alert-list">${items.join('')}</ul>` : `<p class="hint">${isU1(p) ? 'No errors reported.' : 'No errors or HMS messages.'}</p>`}</section>`;
    if (items.length) panels.push(alertsPanel);
    const nozzles = temps.nozzles || [];
    panels.push(
      `<section class="live-panel"><h3>Temperatures</h3><dl class="live-grid">${nozzles.map((n) => row(n.label + (s.active_nozzle === n.index && nozzles.length > 1 ? ' · active' : ''), tempValue(n))).join('') || row('Nozzle', dash)}${row('Bed', tempValue(temps.bed))}${temps.chamber && temps.chamber.current != null ? row('Chamber', tempValue(temps.chamber)) : ''}</dl></section>`
    );
    const f = s.fans || {};
    panels.push(
      `<section class="live-panel"><h3>Fans</h3><dl class="live-grid live-fans">${row('Part cooling', fanValue(f.part_cooling))}${isU1(p) ? row('Chamber', fanValue(f.chamber)) : row('Auxiliary', fanValue(f.aux)) + row('Chamber', fanValue(f.chamber)) + row('Heatbreak', fanValue(f.heatbreak))}</dl></section>`
    );
    const speed = s.speed || {},
      lights = s.lights || [],
      nozzleInfo = s.nozzles || [];
    panels.push(
      `<section class="live-panel"><h3>Machine</h3><dl class="live-grid">${row('Speed', speed.name ? `<strong>${escapeHTML(speed.name[0].toUpperCase() + speed.name.slice(1))}</strong>${speed.percent ? `<small>${speed.percent}%</small>` : ''}` : speed.percent ? `<strong>${speed.percent}%</strong>` : dash)}${lights.length ? lights.map((l) => row(l.name, `<strong>${l.on ? 'On' : 'Off'}</strong>${l.mode === 'flashing' ? '<small>flashing</small>' : ''}`)).join('') : row('Lights', dash)}${isU1(p) ? '' : row('Wi-Fi signal', wifiText(s.wifi_dbm))}${nozzleInfo.length ? nozzleInfo.map((n) => row(n.label || (nozzleInfo.length > 1 ? (n.index === 0 ? 'Right nozzle' : 'Left nozzle') : 'Nozzle'), n.diameter || n.type ? `<strong>${n.diameter ? n.diameter + ' mm' : ''}</strong><small>${escapeHTML(n.type || '')}</small>` : dash)).join('') : row('Nozzle', dash)}${row('Camera', escapeHTML(s.camera === 'rtsp' ? 'Live video (RTSPS)' : pictureCameras.has(p.id) || !isU1(p) ? 'Pictures' : 'Live camera'))}</dl></section>`
    );
    const units = s.ams?.units || [],
      external = s.ams?.external;
    amsPanel = `<section class="live-panel live-ams"><h3>Filament</h3>${
      units
        .map(
          (u) =>
            `<div class="ams-unit"><div class="ams-unit-heading"><strong>${escapeHTML(u.name)}</strong><span>${[u.humidity_percent != null ? 'Humidity ' + u.humidity_percent + '%' : '', u.humidity_percent == null && u.humidity_level != null ? 'Humidity level ' + u.humidity_level + '/5 (1 is wettest)' : '', u.temperature != null ? u.temperature + '°C' : ''].filter(Boolean).map(escapeHTML).join(' · ')}</span></div><ul class="tray-list">${u.trays.map((t) => trayRow(t, (u.slot || 'Slot') + ' ' + ((t.id ?? 0) + 1))).join('')}</ul></div>`
        )
        .join('') || `<p class="hint">${isU1(p) ? 'No filament reported.' : 'No AMS reported.'}</p>`
    }${external ? `<div class="ams-unit"><div class="ams-unit-heading"><strong>External spool</strong></div><ul class="tray-list">${trayRow(external, 'Spool')}</ul></div>` : ''}</section>`;
  }
  panels.push(
    `<section class="live-panel"><h3>Connection</h3><dl class="live-grid">${row('Status', `<strong>${escapeHTML({ online: 'Online', offline: 'Offline', connecting: 'Connecting', auth_failed: isU1(p) ? 'API key needed' : 'Access code refused' }[c.state] || c.state || '')}</strong>${c.stale ? '<small>no recent data</small>' : ''}`)}${row('Last update', `<strong>${escapeHTML(liveAgo(c.updated_at))}</strong>`)}${row('Type', isU1(p) ? 'Snapmaker U1, read-only' : 'Bambu Lab LAN, read-only')}</dl></section>`
  );
  if (alertsPanel && !alertsPanel.includes('has-alerts')) panels.push(alertsPanel);
  if (amsPanel) panels.push(amsPanel);
  return heading + `<div class="live-panels">${panels.join('')}</div>`;
}
function renderPrinterPage() {
  const root = $('#printer-page-content'),
    p = livePrinters.find((x) => x.id === livePageId);
  if (!p) {
    stopLiveCamera();
    root.dataset.printer = '';
    root.innerHTML =
      pageBar() +
      (liveLoaded
        ? '<section class="empty-state"><h2>Printer not found</h2><p>It may have been removed from My printers.</p></section>'
        : '<p class="hint">Loading printer…</p>');
    return;
  }
  if (root.dataset.printer !== p.id) {
    root.dataset.printer = p.id;
    root.innerHTML =
      pageBar() +
      `<nav class="printer-switcher" aria-label="Switch printer"></nav><div class="printer-live-layout"><section class="printer-live-media" aria-label="Camera"><div class="printer-live-camera"><img id="printer-live-img" alt="Live camera of ${escapeHTML(p.name)}" hidden><video id="printer-live-video" aria-label="Live camera of ${escapeHTML(p.name)}" muted playsinline hidden></video><p id="printer-camera-message" class="camera-message" role="status">Connecting to the camera…</p></div><p class="camera-meta" id="printer-camera-meta"></p></section><div id="printer-live-stats" class="printer-live-stats"></div></div>`;
    liveCamera.id = null;
  }
  root.querySelector('.printer-switcher').innerHTML = switcher();
  root.querySelector('#printer-live-stats').innerHTML = liveStats(p);
  document.title = p.name + ' · Forma';
  paintLive(root);
  if (hasCamera(p)) {
    if (liveCamera.id !== p.id && document.visibilityState !== 'hidden') startLiveCamera(p);
  } else {
    stopLiveCamera();
    cameraMessage(
      p.connection?.state === 'not_configured'
        ? 'Connect this printer to see its camera.'
        : 'Live status is off for this printer, so the camera is off too.'
    );
  }
}
function cameraMessage(text) {
  const msg = $('#printer-camera-message'),
    img = $('#printer-live-img');
  if (!msg) return;
  msg.textContent = text;
  msg.hidden = !text;
  if (img && text && liveCamera.mode !== 'stream') img.hidden = true;
  // While connecting it stays, without a picture: phones do not start a video that is not laid out.
  if (text) $('#printer-live-video').hidden = liveCamera.mode !== 'video';
}
function cameraTimer(fn, ms) {
  liveCamera.timers.push(setTimeout(fn, ms));
}
function stopLiveCamera() {
  liveCamera.timers.forEach(clearTimeout);
  liveCamera.live?.stop();
  const img = $('#printer-live-img');
  if (img) {
    img.onload = img.onerror = null;
    // Dropping the address closes the stream, freeing its slot on the server.
    img.removeAttribute('src');
  }
  liveCamera = { id: null, mode: null, timers: [] };
}
function startLiveCamera(p) {
  stopLiveCamera();
  const img = $('#printer-live-img');
  if (!img) return;
  liveCamera.id = p.id;
  liveCamera.mode = 'stream';
  cameraMessage('Connecting to the camera…');
  if (canPlay(p.id)) playLiveCamera(p, img);
  else streamPictures(p, img);
}
function streamPictures(p, img) {
  const shown = () => {
    img.hidden = false;
    cameraMessage('');
    $('#printer-camera-meta').textContent =
      liveCamera.mode !== 'stream'
        ? 'Camera snapshot · refreshes every 2 seconds'
        : pictureCameras.has(p.id)
          ? 'Live camera · as many pictures as this printer sends'
          : 'Live camera';
  };
  img.onload = shown;
  img.onerror = () => liveCamera.id === p.id && snapshotCamera(p);
  img.src = '/api/printers/' + encodeURIComponent(p.id) + '/camera.mjpeg';
  // Some browsers never report the first frame of a stream; check for a picture instead.
  const check = () => {
    if (liveCamera.id !== p.id || liveCamera.mode !== 'stream') return;
    if (img.naturalWidth > 0) shown();
    else cameraTimer(check, 1000);
  };
  cameraTimer(check, 1000);
  // The server ends long streams; start a fresh one before that.
  cameraTimer(() => liveCamera.id === p.id && liveCamera.mode === 'stream' && startLiveCamera(p), 25 * 60 * 1000);
}
function playLiveCamera(p, img) {
  const video = $('#printer-live-video');
  liveCamera.mode = 'video';
  img.hidden = true;
  video.hidden = false;
  liveCamera.live = new LiveVideo(video, cameraAddress(p.id) + '/video', {
    onPlaying: () => {
      cameraMessage('');
      $('#printer-camera-meta').textContent = 'Live video';
    },
    onPictures: (always) => {
      if (always) pictureCameras.add(p.id);
      liveCamera.live = null;
      liveCamera.mode = 'stream';
      cameraMessage('Connecting to the camera…');
      streamPictures(p, img);
    },
    onProblem: (reason) => {
      liveCamera.live = null;
      liveCamera.mode = 'unavailable';
      cameraMessage('Camera unavailable. ' + reason + ' Trying again shortly.');
      $('#printer-camera-meta').textContent = '';
      cameraTimer(() => liveCamera.id === p.id && startLiveCamera(p), CAMERA_RETRY);
    },
  });
}
function snapshotCamera(p) {
  const img = $('#printer-live-img');
  if (!img || liveCamera.id !== p.id) return;
  liveCamera.mode = 'snapshot';
  const url = '/api/printers/' + encodeURIComponent(p.id) + '/camera.jpg';
  img.onload = () => {
    if (liveCamera.id !== p.id) return;
    img.hidden = false;
    cameraMessage('');
    $('#printer-camera-meta').textContent = 'Camera snapshot · refreshes every 2 seconds';
    cameraTimer(() => liveCamera.id === p.id && (img.src = url + '?t=' + Date.now()), 2000);
  };
  img.onerror = async () => {
    if (liveCamera.id !== p.id) return;
    liveCamera.mode = 'unavailable';
    let reason = 'The camera is not available right now.';
    try {
      await api(url + '?check=' + Date.now());
    } catch (error) {
      reason = error.message;
    }
    if (liveCamera.id !== p.id) return;
    img.hidden = true;
    cameraMessage('Camera unavailable. ' + reason + ' Trying again shortly.');
    $('#printer-camera-meta').textContent = '';
    cameraTimer(() => liveCamera.id === p.id && snapshotCamera(p), 10000);
  };
  img.src = url + '?t=' + Date.now();
}
function pauseLiveCamera() {
  if (liveMode === 'page') stopLiveCamera();
}
function resumeLiveCamera() {
  const p = liveMode === 'page' && livePrinters.find((x) => x.id === livePageId);
  if (p && hasCamera(p)) startLiveCamera(p);
}
$('#printer-page-content').addEventListener('click', (e) => {
  const open = e.target.closest('[data-printer-open]'),
    back = e.target.closest('[data-printers-back]'),
    connect = e.target.closest('[data-connect-printer]');
  if (connect) return openPrinters(connect.dataset.connectPrinter);
  if ((!open && !back) || e.metaKey || e.ctrlKey || e.shiftKey || e.button > 0) return;
  e.preventDefault();
  if (back) return openPrinterDashboard();
  if (open.dataset.printerOpen !== livePageId) openPrinterPage(open.dataset.printerOpen);
});

// The sidebar shows how many printers are busy; deep links open straight away.
loadLiveStatus().then(schedulePoll, () => {});
if (location.pathname.startsWith('/printers')) printerRoute();
