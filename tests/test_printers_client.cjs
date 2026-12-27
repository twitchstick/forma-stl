// Live printers: connection settings in My printers, the Printers dashboard and the live printer page.
const fs = require('node:fs'),
  path = require('node:path'),
  assert = require('node:assert/strict'),
  { JSDOM, VirtualConsole } = require('jsdom');
const root = path.resolve(__dirname, '..'),
  errors = [],
  vc = new VirtualConsole();
vc.on('jsdomError', (e) => errors.push(e.message));
const dom = new JSDOM(fs.readFileSync(path.join(root, 'static/index.html'), 'utf8'), {
    url: 'http://forma.test/',
    runScripts: 'outside-only',
    virtualConsole: vc,
  }),
  w = dom.window,
  $ = (s) => w.document.querySelector(s),
  $$ = (s) => [...w.document.querySelectorAll(s)];
w.matchMedia = () => ({ matches: false, addEventListener() {} });
w.scrollTo = () => {};
w.Element.prototype.scrollIntoView = function () {};
w.HTMLDialogElement.prototype.showModal = function () {
  this.open = true;
};
w.HTMLDialogElement.prototype.close = function () {
  this.open = false;
};
const SECRET = 'NeverShown1';
const statusFixture = JSON.parse(fs.readFileSync(path.join(root, 'tests/fixtures/printer_status.json'), 'utf8'));
let status = structuredClone(statusFixture);
let printers = [
  {
    id: 'p1s',
    name: 'Bambu Lab P1S',
    width: 256,
    depth: 256,
    height: 250,
    nozzle: 0.4,
    notes: '',
    slicer: 'bambu',
    preset: 'p1s',
    conn_kind: 'bambu',
    host: '192.0.2.57',
    serial: '01P00A123456789',
    conn_enabled: true,
    has_access_code: true,
  },
  {
    id: 'u1',
    name: 'Snapmaker <U1>',
    width: 270,
    depth: 270,
    height: 270,
    nozzle: 0.4,
    notes: '',
    slicer: 'snapmaker',
    preset: 'u1',
    conn_kind: '',
    host: '',
    serial: '',
    conn_enabled: false,
    has_access_code: false,
  },
];
const requests = [];
const response = (value, status = 200) => ({ ok: status < 400, status, json: async () => value });
w.fetch = async (url, opt = {}) => {
  const method = opt.method || 'GET',
    body = typeof opt.body === 'string' ? JSON.parse(opt.body) : null;
  requests.push({ url, method, body });
  if (url === '/api/models') return response([]);
  if (url === '/api/watch') return response({ pending: 0, enabled: true, interval: 900 });
  if (url === '/api/saved-views') return response([]);
  if (url === '/api/printers' && method === 'GET') return response(printers);
  if (url === '/api/printer-presets') return response({ presets: [] });
  if (url === '/api/printers/p1s' && method === 'PATCH') return response({ ok: true });
  if (url === '/api/printers' && method === 'POST') return response({ id: 'new' }, 201);
  if (url === '/api/printers/status') return response(status);
  if (url === '/api/projects') return response([]);
  if (/^\/api\/printers\/\w+\/camera\.jpg\?check=\d+$/.test(url))
    return response({ error: 'Can’t reach the camera on port 6000 (ConnectionRefusedError).' }, 503);
  if (url === '/api/printers/test')
    return response({ result: 'auth_failed', message: 'The printer refused the access code.' });
  throw Error('Unexpected request ' + method + ' ' + url);
};
const submit = (form) =>
  form.dispatchEvent(
    new w.SubmitEvent('submit', { bubbles: true, cancelable: true, submitter: form.querySelector('[type=submit]') })
  );
const change = (el, value) => {
  el.value = value;
  el.dispatchEvent(new w.Event('change', { bubbles: true }));
};
const last = (method, pattern) => requests.filter((r) => r.method === method && pattern.test(r.url)).pop();
const settle = () => new Promise((resolve) => setTimeout(resolve, 20));

(async () => {
  w.eval(
    ['app.js', 'catalog.js', 'projects.js', 'printers.js']
      .map((f) => fs.readFileSync(path.join(root, 'static', f), 'utf8'))
      .join('\n;\n')
  );
  await settle();

  // ---------- Connection settings in My printers ----------
  $('#printers-button').click();
  await settle();
  const form = $('#printer-form');
  assert.equal($('#printer-conn-fields').hidden, true);
  assert.match($('#printers-list').textContent, /Live status: Bambu Lab LAN · 192\.0\.2\.57/);
  assert.equal($('#printers-list img'), null);
  $('[data-edit-printer="p1s"]').click();
  assert.equal(form.elements.conn_kind.value, 'bambu');
  assert.equal($('#printer-conn-fields').hidden, false);
  assert.equal(form.elements.host.value, '192.0.2.57');
  assert.equal(form.elements.serial.value, '01P00A123456789');
  assert.equal(form.elements.access_code.type, 'password');
  assert.equal(form.elements.access_code.value, '');
  assert.equal($('#printer-code-saved').hidden, false);
  assert.equal($('#printer-clear-code-row').hidden, false);
  assert.equal(form.elements.conn_enabled.checked, true);
  assert.match($('#printer-conn-fields').textContent, /Settings → Network/);
  assert.match($('#printer-conn-fields').textContent, /Settings → Device/);
  // Test connection: typed values, the saved code is used on the server (blank here).
  form.elements.host.value = '192.0.2.58';
  $('#printer-test').click();
  await settle();
  assert.deepEqual(last('POST', /^\/api\/printers\/test$/).body, {
    id: 'p1s',
    conn_kind: 'bambu',
    host: '192.0.2.58',
    serial: '01P00A123456789',
    access_code: '',
  });
  assert.equal($('#printer-test-result').dataset.result, 'auth_failed');
  assert.match($('#printer-test-result').textContent, /Access code refused/);
  // Saving: switches as booleans, a blank code is left out so the saved one is kept.
  form.elements.conn_enabled.checked = false;
  submit(form);
  await settle();
  const saved = last('PATCH', /^\/api\/printers\/p1s$/).body;
  assert.equal(saved.conn_enabled, false);
  assert.equal(saved.clear_access_code, false);
  assert.equal('access_code' in saved, false);
  assert.equal(saved.host, '192.0.2.58');
  // A new code is sent once, then the form clears it.
  $('[data-edit-printer="p1s"]').click();
  form.elements.access_code.value = 'Fresh123';
  submit(form);
  await settle();
  assert.equal(last('PATCH', /^\/api\/printers\/p1s$/).body.access_code, 'Fresh123');
  assert.equal(form.elements.access_code.value, '');
  // A new printer: choosing Bambu Lab LAN shows the fields and turns live status on.
  change($('#printer-conn-kind'), 'bambu');
  assert.equal($('#printer-conn-fields').hidden, false);
  assert.equal(form.elements.conn_enabled.checked, true);
  assert.equal($('#printer-code-saved').hidden, true);
  // A Snapmaker U1 needs an address only; a Bambu printer's saved code does not carry over.
  const shownFor = (kind) => $$(`#printer-conn-fields [data-conn-only="${kind}"]`).map((el) => !el.hidden);
  assert.deepEqual([shownFor('bambu'), shownFor('moonraker')], [[true, true], [false]]);
  $('[data-edit-printer="p1s"]').click();
  assert.equal($('#printer-code-saved').hidden, false);
  change($('#printer-conn-kind'), 'moonraker');
  assert.deepEqual([shownFor('bambu'), shownFor('moonraker')], [[false, false], [true]]);
  assert.equal($('#printer-code-label').textContent, 'API key (optional)');
  assert.equal($('#printer-code-saved').hidden, true);
  $('#printer-test').click();
  await settle();
  assert.equal(last('POST', /^\/api\/printers\/test$/).body.conn_kind, 'moonraker');
  assert.match($('#printer-test-result').textContent, /API key needed/);
  change($('#printer-conn-kind'), '');
  assert.equal($('#printer-conn-fields').hidden, true);
  $('#printers-dialog').close();
  assert.ok(!JSON.stringify(requests).includes(SECRET));


  // ---------- Printers dashboard ----------
  const sidebar = $('#sidebar').innerHTML;
  assert.ok(sidebar.indexOf('projects-button') < sidebar.indexOf('printers-nav'));
  assert.ok(sidebar.indexOf('printers-nav') < sidebar.indexOf('Saved views'));
  assert.equal($('#printers-nav-count').textContent, '3'); // H2D and U1 printing, P1S paused
  assert.equal($('#printer-dashboard').hidden, true);
  $('#printers-nav').click();
  await settle();
  assert.equal(w.location.pathname, '/printers');
  assert.ok(w.document.body.classList.contains('viewing-printers'));
  assert.equal($('#printer-dashboard').hidden, false);
  assert.equal($('#printers-nav').classList.contains('active'), true);
  assert.equal(w.document.title, 'Printers · Forma');
  assert.deepEqual(
    $$('.printer-card').map((c) => c.dataset.printerCard),
    ['h2d', 'p1s', 'h2s', 'u1', 'u1-live']
  );
  const h2d = $('[data-printer-card="h2d"]');
  assert.match(h2d.querySelector('.printer-badge').textContent, /^Printing$/);
  assert.equal(h2d.querySelector('.printer-job').textContent, 'Two-colour gear set');
  assert.equal(h2d.querySelector('.printer-progress span').style.width, '68%');
  assert.equal(h2d.querySelector('.printer-progress').getAttribute('aria-valuenow'), '68');
  assert.match(h2d.querySelector('.printer-times').textContent, /^68% · 2h 32m left · ETA .+Layer 410 \/ 602$/);
  assert.deepEqual(
    [...h2d.querySelectorAll('.printer-temps div')].map((d) => d.textContent),
    ['Right250° / 250°', 'Left158° / 220°', 'Bed85° / 90°', 'Chamber38°']
  );
  const swatches = [...h2d.querySelectorAll('.ams-swatch')];
  assert.equal(swatches.length, 8);
  assert.equal(swatches[0].style.getPropertyValue('--swatch'), '#E09A2C');
  assert.equal(swatches[0].textContent, '90%');
  assert.deepEqual(
    swatches.map((x) => x.classList.contains('is-active')),
    [false, true, false, false, false, false, true, false]
  );
  assert.ok(swatches[5].classList.contains('is-empty'));
  assert.match(h2d.querySelector('.printer-alert').textContent, /1 alert · 0C00_0300_0003_0008/);
  const snap = h2d.querySelector('img.printer-snapshot');
  assert.equal(snap.dataset.snapshot, '/api/printers/h2d/camera.jpg');
  assert.match(snap.getAttribute('src'), /^\/api\/printers\/h2d\/camera\.jpg\?t=\d+$/);
  const p1s = $('[data-printer-card="p1s"]');
  assert.equal(p1s.querySelector('.printer-badge').textContent, 'Paused · no recent data');
  assert.match(p1s.querySelector('.printer-times').textContent, /^42% · 1h 24m left/);
  assert.match(p1s.querySelector('.printer-alert').textContent, /2 alerts · 0700_8011/);
  assert.equal(p1s.querySelector('.printer-temps').textContent.includes('Nozzle220° / 220°'), true);
  const h2s = $('[data-printer-card="h2s"]');
  assert.equal(h2s.querySelector('.printer-badge').textContent, 'Access code refused');
  assert.match(h2s.querySelector('.printer-error').textContent, /refused the access code/);
  assert.equal(h2s.querySelector('.camera-placeholder').textContent, 'Camera unavailable');
  const u1 = $('[data-printer-card="u1"]');
  assert.equal(u1.querySelector('h3').textContent, 'Snapmaker <U1>');
  assert.equal($('#printer-grid u1'), null);
  assert.equal(u1.querySelector('img'), null);
  assert.equal(u1.querySelector('.camera-placeholder').textContent, 'No camera connected');
  // Nothing on the dashboard controls a printer: the only buttons open settings.
  assert.deepEqual(
    $$('#printer-dashboard button').map((b) => b.textContent),
    ['Connection settings', 'Add a printer', 'Connect this printer']
  );
  // "Connect this printer" opens its settings with the likely connection chosen.
  u1.querySelector('[data-connect-printer]').click();
  await settle();
  assert.equal($('#printers-dialog').open, true);
  assert.equal($('#printer-form-heading').textContent, 'Edit Snapmaker <U1>');
  assert.equal($('#printer-form').elements.conn_kind.value, 'moonraker'); // It is a Snapmaker.
  assert.equal($('#printer-conn-fields').hidden, false);
  $('#printers-dialog').close();
  // Leaving for the library returns to /, and Back brings the dashboard back.
  $('[data-view="all"]').click();
  await settle();
  assert.equal(w.location.pathname, '/');
  assert.equal($('#printer-dashboard').hidden, true);
  assert.ok(!w.document.body.classList.contains('viewing-printers'));
  w.history.back();
  await settle();
  assert.equal(w.location.pathname, '/printers');
  assert.equal($('#printer-dashboard').hidden, false);
  // The project board also leaves the printers.
  $('#projects-button').click();
  await settle();
  assert.equal($('#printer-dashboard').hidden, true);
  assert.equal($('#board').hidden, false);
  $('#printers-nav').click();
  await settle();
  assert.equal($('#board').hidden, true);
  assert.equal($('#printer-dashboard').hidden, false);
  // Without printers: an empty state.
  status = { printers: [], now: statusFixture.now, poll_seconds: 3 };
  w.document.dispatchEvent(new w.Event('forma:printers-changed'));
  await settle();
  assert.equal($('#printer-dashboard-empty').hidden, false);
  status = structuredClone(statusFixture);
  w.document.dispatchEvent(new w.Event('forma:printers-changed'));
  await settle();
  assert.equal($('#printer-dashboard-empty').hidden, true);

  // ---------- Live printer page ----------
  $('[data-printer-card="h2d"] .printer-camera').click();
  await settle();
  assert.equal(w.location.pathname, '/printers/h2d');
  assert.equal($('#printer-dashboard').hidden, true);
  assert.equal($('#printer-page').hidden, false);
  assert.equal(w.document.title, 'Bambu Lab H2D · Forma');
  const page = $('#printer-page');
  // Absolutely no controls on a connected printer's page.
  assert.equal(page.querySelectorAll('button, input, select, form').length, 0);
  assert.match(page.querySelector('.readonly-chip').textContent, /Read-only/);
  assert.deepEqual(
    $$('.switch-printer span').map((x) => x.textContent),
    ['Bambu Lab H2D', 'Bambu Lab P1S', 'Bambu Lab H2S', 'Snapmaker <U1>', 'Snapmaker U1 live']
  );
  assert.equal($('.switch-printer.is-current').getAttribute('aria-current'), 'page');
  const cam = $('#printer-live-img');
  assert.equal(cam.getAttribute('src'), '/api/printers/h2d/camera.mjpeg');
  assert.equal($('#printer-camera-message').textContent, 'Connecting to the camera…');
  const rows = (title) => {
    const panel = $$('.live-panel').find((x) => x.querySelector('h3').textContent.startsWith(title));
    return [...panel.querySelectorAll('.live-row')].map((r) => [r.querySelector('dt').textContent, r.querySelector('dd').textContent]);
  };
  assert.equal($('.printer-live-heading h2').textContent, 'Bambu Lab H2D');
  assert.equal($('.printer-stage').textContent, 'Printing');
  assert.equal($('.live-job-name').textContent, 'Two-colour gear set');
  assert.equal($('.live-job .printer-progress span').style.width, '68%');
  const job = Object.fromEntries(rows('Print job'));
  assert.equal(job.Progress, '68%');
  assert.equal(job.Remaining, '2h 32m');
  assert.ok(job.Finishes.length > 3);
  assert.equal(job.Layer, '410of 602');
  assert.equal(job.File, 'gears.gcode.3mf');
  assert.deepEqual(rows('Temperatures'), [
    ['Right nozzle', '250°Ctarget 250°C'],
    ['Left nozzle · active', '158°Ctarget 220°C'],
    ['Bed', '85°Ctarget 90°C'],
    ['Chamber', '38°Coff'],
  ]);
  assert.deepEqual(rows('Fans'), [
    ['Part cooling', '80%'],
    ['Auxiliary', '53%'],
    ['Chamber', '33%'],
    ['Heatbreak', '100%'],
  ]);
  assert.equal($$('.live-fans .fan-meter span')[0].style.width, '80%');
  assert.deepEqual(rows('Machine'), [
    ['Speed', 'Sport124%'],
    ['Chamber light', 'On'],
    ['Work light', 'Off'],
    ['Wi-Fi signal', '-61 dBmfair'],
    ['Right nozzle', '0.4 mmHardened steel'],
    ['Left nozzle', '0.6 mmHardened steel, high flow'],
    ['Camera', 'Live video (RTSPS)'],
  ]);
  assert.deepEqual(
    $$('.ams-unit-heading').map((x) => x.textContent),
    ['AMS AHumidity 18% · 27.4°C', 'AMS BHumidity 41% · 25°C', 'External spool']
  );
  const trays = $$('.tray-row');
  assert.equal(trays.length, 9);
  assert.equal(trays[1].querySelector('strong').textContent, 'Slot 2 · PLA');
  assert.ok(trays[1].classList.contains('is-active'));
  assert.equal(trays[1].querySelector('.ams-swatch').style.getPropertyValue('--swatch'), '#2F9E94');
  assert.equal(trays[1].querySelector('.tray-remaining small').textContent, '55%');
  assert.equal(trays[5].querySelector('strong').textContent, 'Slot 2 · Empty');
  assert.equal(trays[8].querySelector('strong').textContent, 'Spool · Empty');
  const link = $('.alert-item a');
  assert.equal(link.href, 'https://wiki.bambulab.com/en/x1/troubleshooting/hmscode/0C00_0300_0003_0008');
  assert.equal(link.target, '_blank');
  assert.equal(link.rel, 'noopener noreferrer');
  assert.match(rows('Connection')[0][1], /^Online/);
  // A failed stream falls back to snapshots, then explains why the camera is unavailable.
  cam.dispatchEvent(new w.Event('error'));
  assert.match(cam.getAttribute('src'), /^\/api\/printers\/h2d\/camera\.jpg\?t=\d+$/);
  cam.dispatchEvent(new w.Event('error'));
  await settle();
  assert.equal(cam.hidden, true);
  assert.equal(
    $('#printer-camera-message').textContent,
    'Camera unavailable. Can’t reach the camera on port 6000 (ConnectionRefusedError). Trying again shortly.'
  );
  // Polling refreshes the numbers but keeps the camera element.
  status.printers[0].status.job.percent = 70;
  w.document.dispatchEvent(new w.Event('forma:printers-changed'));
  await settle();
  assert.equal($('#printer-live-img'), cam);
  assert.equal(Object.fromEntries(rows('Print job')).Progress, '70%');
  // Switch printers without reloading.
  $('.switch-printer[data-printer-open="p1s"]').click();
  await settle();
  assert.equal(w.location.pathname, '/printers/p1s');
  assert.equal(w.document.title, 'Bambu Lab P1S · Forma');
  assert.equal(cam.isConnected, false);
  assert.equal($('#printer-live-img').getAttribute('src'), '/api/printers/p1s/camera.mjpeg');
  assert.equal($('.printer-live-heading .printer-badge').textContent, 'Paused · no recent data');
  assert.equal($('.printer-stage').textContent, 'Paused: filament ran out');
  assert.deepEqual(rows('Temperatures'), [
    ['Nozzle', '220°Ctarget 220°C'],
    ['Bed', '60°Ctarget 60°C'],
  ]);
  assert.match($$('.live-panel h3').map((h) => h.textContent).join('|'), /Alerts · 2/);
  assert.match($('.alert-list').textContent, /Print error 0700_8011/);
  assert.equal($$('.ams-unit').length, 2);
  assert.equal($$('.tray-row')[4].querySelector('strong').textContent, 'Spool · TPU');
  // Back and forward work like any page.
  w.history.back();
  await settle();
  assert.equal(w.location.pathname, '/printers/h2d');
  assert.equal($('.printer-live-heading h2').textContent, 'Bambu Lab H2D');
  // A printer that refused its code, and one with no connection.
  $('.switch-printer[data-printer-open="h2s"]').click();
  await settle();
  assert.match($('.live-problem').textContent, /Access code refused.*refused the access code/);
  assert.deepEqual(
    $$('#printer-page button').map((b) => b.textContent),
    ['Check connection settings']
  );
  $('.switch-printer[data-printer-open="u1"]').click();
  await settle();
  assert.equal($('.printer-live-heading h2').textContent, 'Snapmaker <U1>');
  assert.equal($('#printer-page h2 u1'), null);
  assert.equal($('#printer-camera-message').textContent, 'Connect this printer to see its camera.');
  assert.equal($('#printer-live-img').getAttribute('src'), null);
  assert.deepEqual(
    $$('#printer-page button').map((b) => b.textContent),
    ['Connect this printer']
  );
  // A connected Snapmaker U1: four toolheads, no AMS or Bambu wording, nothing to press.
  $('.switch-printer[data-printer-open="u1-live"]').click();
  await settle();
  const u1Page = $('#printer-page').textContent;
  for (const text of ['Toolhead 3 · active220°C', 'Chamber34°C', 'Toolhead 4 · Empty', 'Nozzle 4', 'Speed100%', 'Snapmaker U1, read-only', 'Toolhead maintenance is recommended'])
    assert.ok(u1Page.includes(text), text);
  assert.doesNotMatch(u1Page, /AMS|Heatbreak|Wi-Fi|Unknown|HMS|Bambu Lab LAN/);
  assert.equal($$('#printer-live-stats button').length, 0);
  assert.match($('#printer-live-img').getAttribute('src'), /u1-live\/camera\.mjpeg/);
  // An unknown printer.
  w.history.pushState({}, '', '/printers/gone');
  w.dispatchEvent(new w.PopStateEvent('popstate'));
  await settle();
  assert.match($('#printer-page').textContent, /Printer not found/);
  // Back to the dashboard; the live camera is closed.
  $('[data-printers-back]').click();
  await settle();
  assert.equal(w.location.pathname, '/printers');
  assert.equal($('#printer-page').hidden, true);
  assert.equal($('#printer-dashboard').hidden, false);
  assert.equal($$('img[src*="camera.mjpeg"]').length, 0);

  // The Library shows what is printing now; a card opens that printer.
  const strip = $('#now-printing');
  assert.equal(strip.hidden, false);
  assert.ok($$('.now-card').length >= 1);
  const h2dCard = $('.now-card[data-now-printer="h2d"]');
  assert.equal(h2dCard.querySelector('strong').textContent, 'Two-colour gear set');
  assert.equal(h2dCard.querySelector('small').textContent, 'Bambu Lab H2D, 2h 32m left');
  assert.equal(h2dCard.querySelector('.progress-ring text').textContent, '70%');
  h2dCard.dispatchEvent(new w.MouseEvent('click', { bubbles: true, cancelable: true }));
  await settle();
  assert.equal(w.location.pathname, '/printers/h2d');
  // With nothing printing the strip goes away.
  const busy = status;
  status = { ...busy, printers: [] };
  w.document.dispatchEvent(new w.Event('visibilitychange'));
  await settle();
  assert.equal(strip.hidden, true);
  assert.equal($$('.now-card').length, 0);
  status = busy;

  assert.deepEqual(errors, []);
  console.log(
    'PASS: printer connection settings (write-only access code, test connection, save payload), Printers dashboard (cards, temperatures, AMS, alerts, snapshots, connect prompt, routing), live printer page (all stats, camera fallback, switching, no controls).'
  );
  dom.window.close();
})().catch((e) => {
  console.error(e);
  dom.window.close();
  process.exitCode = 1;
});
