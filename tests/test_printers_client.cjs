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
  w.eval(['app.js', 'catalog.js'].map((f) => fs.readFileSync(path.join(root, 'static', f), 'utf8')).join('\n;\n'));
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

  assert.deepEqual(errors, []);
  console.log('PASS: printer connection settings (write-only access code, test connection, save payload).');
  dom.window.close();
})().catch((e) => {
  console.error(e);
  dom.window.close();
  process.exitCode = 1;
});
