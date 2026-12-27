// Electricity settings: connecting, choosing plugs, saving, and keeping the token off the page.
const fs = require('node:fs'),
  path = require('node:path'),
  assert = require('node:assert/strict'),
  { JSDOM } = require('jsdom');
const root = path.resolve(__dirname, '..');
const response = (value, status = 200) => ({ ok: status < 400, status, json: async () => value });
const settle = () => new Promise((resolve) => setTimeout(resolve, 20));
const EVIL = '<img src=x class=evil>';

(async () => {
  const dom = new JSDOM(fs.readFileSync(path.join(root, 'static/index.html'), 'utf8'), {
    url: 'http://forma.test/',
    runScripts: 'outside-only',
  });
  const w = dom.window,
    $ = (s) => w.document.querySelector(s),
    $$ = (s) => [...w.document.querySelectorAll(s)],
    calls = [];
  const meters = [
    { id: 'sensor.a', name: 'P1S plug ' + EVIL, unit: 'kWh', value: 12.5 },
    { id: 'sensor.b', name: 'U1 plug', unit: 'kWh', value: null },
  ];
  let settings = {
      address: '',
      connected: false,
      price: null,
      currency: 'EUR',
      problem: '',
      printers: [
        { id: 'p1', name: 'P1S ' + EVIL, entity: '', entity_name: '', watts: null },
        { id: 'p2', name: 'U1', entity: '', entity_name: '', watts: null },
      ],
    },
    refuse = '';
  w.HTMLDialogElement.prototype.showModal = function () {
    this.open = true;
  };
  w.HTMLDialogElement.prototype.close = function () {
    this.open = false;
  };
  w.matchMedia = () => ({ matches: false, addEventListener() {} });
  w.scrollTo = () => {};
  w.confirm = () => true;
  w.fetch = async (url, options = {}) => {
    const method = options.method || 'GET';
    if (url.startsWith('/api/energy')) {
      calls.push([method, url, options.body && JSON.parse(options.body)]);
      if (refuse) return response({ error: refuse }, 400);
      if (url === '/api/energy/meters') return response({ meters });
      if (method === 'POST') {
        settings = { ...settings, connected: true, address: 'http://ha:8123' };
        return response({ ...settings, meters });
      }
      if (method === 'DELETE') settings = { ...settings, connected: false, address: '' };
      return response(settings);
    }
    if (url === '/api/watch') return response({ pending: 0, enabled: true, interval: 900 });
    if (url === '/api/printers/status') return response({ printers: [], poll_seconds: 3 });
    return response([]);
  };
  w.eval(
    ['app', 'catalog', 'projects', 'printers', 'history', 'filament', 'energy', 'stats']
      .map((f) => fs.readFileSync(path.join(root, 'static', f + '.js'), 'utf8'))
      .join('\n;\n') + '\n;window.showEnergy = showEnergy;'
  );
  await settle();
  const f = $('#energy-form').elements,
    submit = async () => {
      $('#energy-form').dispatchEvent(new w.Event('submit', { cancelable: true, bubbles: true }));
      await settle();
    },
    message = () => $('#energy-message').textContent,
    row = (n) => $$('.energy-printer')[n];

  assert.deepEqual([0.0042, 0.4249, 12.345, 1234.5].map(w.showEnergy), [
    '0.004 kWh',
    '0.42 kWh',
    '12.3 kWh',
    '1,234.5 kWh',
  ]);

  // ---------- Not connected ----------
  $('#energy-button').click();
  await settle();
  assert.equal($('#energy-dialog').open, true);
  assert.equal($('#energy-setup').hidden, false);
  assert.equal($('#energy-connected').hidden, true);
  assert.equal(row(0).querySelector('select').disabled, true);
  assert.equal($('#energy-currency').textContent, 'EUR');
  assert.equal(calls.length, 1); // no plugs are asked for yet
  row(1).querySelector('input').value = '120';

  // ---------- Connecting ----------
  f.address.value = 'http://ha:8123/lovelace';
  f.token.value = 'secret-test';
  refuse = 'Home Assistant refused the access token.';
  $('#energy-connect').click();
  await settle();
  assert.match(message(), /refused/);
  assert.equal(f.token.value, 'secret-test'); // still there to correct
  assert.equal($('#energy-connect').disabled, false);
  refuse = '';
  await submit(); // Save, pressed instead of Connect, connects first
  assert.deepEqual(calls.at(-1), [
    'POST',
    '/api/energy/connection',
    { address: 'http://ha:8123/lovelace', token: 'secret-test' },
  ]);
  assert.equal(f.token.value, '');
  assert.equal($('#energy-dialog').open, true);
  assert.equal($('#energy-address').textContent, 'http://ha:8123');
  assert.match(message(), /choose the plug/);
  assert.equal(row(1).querySelector('input').value, '120'); // typed before connecting
  assert.deepEqual(
    [...row(0).querySelectorAll('option')].map((o) => o.value),
    ['', 'sensor.a', 'sensor.b']
  );
  assert.match(row(0).textContent, /\(12\.5 kWh\).*\(offline\)/);
  assert.equal($$('.evil').length, 0);

  // ---------- Saving ----------
  row(0).querySelector('select').value = 'sensor.a';
  f.price.value = '0.17';
  await submit();
  assert.deepEqual(calls.at(-1), [
    'PATCH',
    '/api/energy',
    {
      price: 0.17,
      reprice: false,
      recent: true,
      printers: { p1: { entity: 'sensor.a', watts: null }, p2: { entity: '', watts: 120 } },
    },
  ]);
  assert.equal($('#energy-dialog').open, false);

  // ---------- Opening again ----------
  settings = { ...settings, price: 0.17, problem: 'Can’t reach it.' };
  settings.printers[0] = { ...settings.printers[0], entity: 'sensor.gone', entity_name: 'Old plug' };
  $('#energy-button').click();
  await settle();
  assert.match(message(), /last reading didn’t work. Can’t reach it/);
  assert.equal(f.price.value, '0.17');
  assert.equal($('#energy-reprice-row').hidden, false);
  assert.equal(row(0).querySelector('select').value, 'sensor.gone'); // not in the list, but not lost either
  refuse = 'No.';
  await submit();
  assert.equal(message(), 'No.');
  assert.equal($('#energy-dialog').open, true);
  refuse = '';

  // ---------- Disconnecting ----------
  $('#energy-disconnect').click();
  await settle();
  assert.equal(calls.at(-1)[0], 'DELETE');
  assert.equal($('#energy-setup').hidden, false);
  assert.equal(row(0).querySelector('select').disabled, true);

  console.log('PASS: electricity settings.');
  w.close();
})().catch((e) => {
  console.error(e);
  process.exit(1);
});
