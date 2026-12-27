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
  $('#printers-dialog').close();
  assert.ok(!JSON.stringify(requests).includes(SECRET));


  // ---------- Printers dashboard ----------
  const sidebar = $('#sidebar').innerHTML;
  assert.ok(sidebar.indexOf('projects-button') < sidebar.indexOf('printers-nav'));
  assert.ok(sidebar.indexOf('printers-nav') < sidebar.indexOf('Saved views'));
  assert.equal($('#printers-nav-count').textContent, '2'); // H2D printing, P1S paused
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
    ['h2d', 'p1s', 'h2s', 'u1']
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
  // "Connect this printer" opens its settings with Bambu Lab LAN chosen.
  u1.querySelector('[data-connect-printer]').click();
  await settle();
  assert.equal($('#printers-dialog').open, true);
  assert.equal($('#printer-form-heading').textContent, 'Edit Snapmaker <U1>');
  assert.equal($('#printer-form').elements.conn_kind.value, 'bambu');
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

  assert.deepEqual(errors, []);
  console.log(
    'PASS: printer connection settings (write-only access code, test connection, save payload), Printers dashboard (cards, temperatures, AMS, alerts, snapshots, connect prompt, routing).'
  );
  dom.window.close();
})().catch((e) => {
  console.error(e);
  dom.window.close();
  process.exitCode = 1;
});
