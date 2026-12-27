// The Filament page: loaded slots, spools, prints to fill in, and correcting a print from its history.
const fs = require('node:fs'),
  path = require('node:path'),
  assert = require('node:assert/strict'),
  { JSDOM, VirtualConsole } = require('jsdom');
const root = path.resolve(__dirname, '..');
const response = (value, status = 200) => ({ ok: status < 400, status, json: async () => value });
const settle = () => new Promise((resolve) => setTimeout(resolve, 20));
const spool = (id, more) => ({
  id,
  material: 'PLA',
  brand: 'Bambu <Lab>',
  name: 'Ash',
  color: '#161616',
  net_grams: 1000,
  left_grams: 640.25,
  price: null,
  low_grams: null,
  notes: '',
  printer_id: null,
  slot: '',
  finished_at: null,
  label: 'Bambu <Lab> PLA ' + id,
  low: false,
  ...more,
});
const slot = (key, label, more) => ({
  slot: key,
  label,
  material: 'PLA',
  name: 'PLA Matte',
  color: '#161616',
  remaining: 35,
  empty: false,
  net_grams: 1000,
  ...more,
});
const job = {
  id: 'j1',
  name: 'Lamp <b>',
  printer_name: 'P1S',
  state: 'success',
  percent: 100,
  ended_at: '2026-12-27T10:00:00+00:00',
  filaments: [{ name: 'PLA Matte', color: '#161616' }],
  usage: [],
};

async function open(address, data) {
  const errors = [],
    requests = [],
    vc = new VirtualConsole();
  vc.on('jsdomError', (e) => errors.push(e.message));
  const dom = new JSDOM(fs.readFileSync(path.join(root, 'static/index.html'), 'utf8'), {
    url: 'http://forma.test' + address,
    runScripts: 'outside-only',
    virtualConsole: vc,
  });
  const w = dom.window;
  w.matchMedia = () => ({ matches: false, addEventListener() {} });
  w.scrollTo = () => {};
  w.confirm = () => true;
  w.print = () => (w.printed = (w.printed || 0) + 1);
  w.HTMLDialogElement.prototype.showModal = function () {
    this.open = true;
  };
  w.HTMLDialogElement.prototype.close = function () {
    this.open = false;
  };
  w.fetch = async (url, opt = {}) => {
    const method = opt.method || 'GET',
      body = typeof opt.body === 'string' ? JSON.parse(opt.body) : null;
    requests.push({ url, method, body });
    if (url === '/api/spools/import') {
      if (!body.csv.includes('short_code')) return response({ error: 'Not a spool list.' }, 400);
      const items = [spool('a'), spool('a'), spool('b', { left_grams: 0 })];
      return response({
        items: items.map((s) => ({ ...s, used_up: !s.left_grams })),
        already: 4,
        problems: [{ line: 7, message: 'It has <no> code.' }],
        added: body.save ? (body.used_up ? 3 : 2) : 0,
      });
    }
    if (/another$/.test(url)) return response({ id: 'fresh' }, 201);
    if (method !== 'GET') {
      if (body?.material === 'bad') return response({ error: 'Enter the material.' }, 400);
      return response({ ok: true });
    }
    if (url === '/api/filament') return response(data);
    if (/^\/api\/spools\/.*\/usage$/.test(url))
      return response({
        usage: [
          { grams: 42.5, cost: 0.85, approx: true, source: 'file', created_at: job.ended_at, print_name: 'Vase <i>' },
          { grams: -60, cost: null, approx: false, source: 'adjust', created_at: job.ended_at, print_name: null },
        ],
      });
    if (url === '/api/watch') return response({ pending: 0, enabled: true, interval: 900 });
    if (url === '/api/printers/status') return response({ printers: [], poll_seconds: 3 });
    if (url.startsWith('/api/print-jobs?'))
      return response({
        jobs: [{ ...job, started_at: job.ended_at, minutes: 5 }],
        more: false,
        summary: {
          prints: 1,
          success: 1,
          failed: 0,
          minutes: 5,
          success_rate: 100,
          grams: 1240,
          cost: 12.5,
          currency: 'EUR',
        },
      });
    return response([]);
  };
  w.eval(
    ['app.js', 'catalog.js', 'projects.js', 'printers.js', 'history.js', 'filament.js']
      .map((f) => fs.readFileSync(path.join(root, 'static', f), 'utf8'))
      .join('\n;\n')
  );
  await settle();
  return {
    w,
    errors,
    $: (s) => w.document.querySelector(s),
    $$: (s) => [...w.document.querySelectorAll(s)],
    last: (method, pattern) => requests.filter((r) => r.method === method && pattern.test(r.url)).pop(),
    submit: async (s) => {
      const form = w.document.querySelector(s);
      form.dispatchEvent(new w.SubmitEvent('submit', { bubbles: true, cancelable: true }));
      await settle();
    },
    change: async (el, value) => {
      el.value = value;
      el.dispatchEvent(new w.Event('change', { bubbles: true }));
      await settle();
    },
  };
}
const base = {
  notes: [],
  settings: { low_grams: 150, currency: 'USD', currencies: ['USD', 'EUR'] },
  recent: { days: 30, grams: 480, cost: 9.6 },
};

(async () => {
  const page = await open('/filament', {
    ...base,
    spools: [
      spool('one', { printer_id: 'p1', slot: '0:1' }),
      spool('two', { material: 'PETG', left_grams: 90, low: true, price: 25 }),
      spool('gone', { finished_at: job.ended_at, left_grams: 0 }),
    ],
    printers: [
      {
        id: 'p1',
        name: 'P1S',
        slots: [
          slot('0:0', 'AMS A · Slot 1', { material: 'PETG', name: 'PETG <HF>', remaining: null }),
          slot('0:1', 'AMS A · Slot 2'),
          slot('0:2', 'AMS A · Slot 3', { empty: true, material: '', name: '', color: '', remaining: null }),
        ],
      },
    ],
    attention: [job],
  });
  const { $, $$, w } = page;

  // ---------- The page ----------
  assert.equal($('#filament').hidden, false);
  assert.equal(w.document.title, 'Filament · Forma');
  assert.match(
    $('#filament-summary').textContent,
    /Spools2Filament left730 gRunning low1Used, 30 days480 gCost, 30 days\$9\.60/
  );
  assert.equal($$('.spool-card').length, 2);
  assert.match($('#spool-grid').textContent, /\+1Bambu <Lab> PLA one640 g of 1 kgP1S · AMS A · Slot 2/);
  assert.match($('#spool-grid').textContent, /Low\+1Bambu <Lab> PLA two90 g of 1 kgOn the shelf · \$25\.00/);
  assert.equal($('#filament b, #filament lab, #filament hf'), null);
  await page.change($('#spool-show'), 'finished');
  assert.match($('#spool-grid').textContent, /PLA gone.*Used up/);
  await page.change($('#spool-show'), '');
  $('#spool-search').value = 'petg';
  $('#spool-search').dispatchEvent(new w.Event('input'));
  assert.equal($$('.spool-card').length, 1);
  $('#spool-search').value = '';

  // ---------- What is loaded ----------
  const selects = $$('[data-slot]');
  assert.deepEqual(
    selects.map((s) => s.value),
    ['', 'one']
  ); // An empty slot has nothing to choose.
  assert.match(selects[0].options[2].textContent, /two/); // Same material first.
  await page.change(selects[0], 'two');
  assert.deepEqual(page.last('PATCH', /spools\/two$/).body, { printer_id: 'p1', slot: '0:0' });
  await page.change($$('[data-slot]')[1], '');
  assert.deepEqual(page.last('PATCH', /spools\/one$/).body, { printer_id: null, slot: '' });
  await page.change($$('[data-slot]')[1], 'new');
  const f = $('#spool-form').elements;
  assert.equal($('#spool-dialog').open, true);
  assert.deepEqual(
    [f.material.value, f.name.value, f.color.value, f.left_grams.value, f.place.value],
    ['PLA', 'PLA Matte', '#161616', '350', 'p1|0:1']
  );
  f.price.value = '19.99';
  await page.submit('#spool-form');
  const added = page.last('POST', /spools$/).body;
  assert.deepEqual(
    [added.left_grams, added.price, added.slot, added.copies, added.low_grams],
    [350, 19.99, '0:1', 1, null]
  );

  // ---------- One spool ----------
  $('[data-spool="one"]').click();
  await settle();
  assert.equal($('#spool-heading').textContent, 'Bambu <Lab> PLA one');
  assert.match($('#spool-usage-list').textContent, /Vase <i>.*about 43 g · \$0\.85Weight corrected.*\+60 g/);
  f.notes.value = 'Dry box';
  await page.submit('#spool-form');
  assert.equal('left_grams' in page.last('PATCH', /spools\/one$/).body, false); // Not weighed, so not corrected.
  $('[data-spool="one"]').click();
  f.left_grams.value = '600';
  f.material.value = 'bad';
  await page.submit('#spool-form');
  assert.equal($('#spool-form-message').textContent, 'Enter the material.');
  assert.equal(page.last('PATCH', /spools\/one$/).body.left_grams, 600);
  $('#finish-spool').click();
  await settle();
  assert.deepEqual(page.last('PATCH', /spools\/one$/).body, { finished: true });

  // ---------- Prints to fill in ----------
  assert.match($('#filament-attention').textContent, /Lamp <b>P1S · Finished · PLA MatteAmount not known/);
  $('[data-usage="j1"]').click();
  await settle();
  assert.equal($$('.usage-row').length, 1);
  $('.usage-row select').value = 'one';
  await page.submit('#usage-form');
  assert.equal($('#usage-message').textContent, 'Enter the grams for each spool.');
  $('.usage-row input').value = '12.5';
  $('#usage-add').click(); // An empty extra row is ignored.
  await page.submit('#usage-form');
  assert.deepEqual(page.last('PUT', /print-jobs\/j1\/filament$/).body, {
    items: [{ id: null, spool_id: 'one', grams: 12.5 }],
  });
  assert.equal($('#usage-dialog').open, false);
  $('[data-skip="j1"]').click();
  await settle();
  assert.deepEqual(page.last('PUT', /filament$/).body, { skip: true });

  $('#filament-settings').click();
  $('#filament-settings-form').elements.currency.value = 'EUR';
  await page.submit('#filament-settings-form');
  assert.deepEqual(page.last('PATCH', /filament\/settings$/).body, { low_grams: 150, currency: 'EUR' });

  // ---------- From the history ----------
  $('#history-nav').click();
  await settle();
  assert.equal($('#filament').hidden, true);
  assert.equal(w.location.pathname, '/history');
  assert.match($('#history-summary').textContent, /Filament1\.24 kgFilament cost€12\.50/);
  $('[data-job="j1"]').click();
  $('#job-usage').click();
  await settle();
  assert.deepEqual([$('#job-dialog').open, $('#usage-dialog').open], [false, true]);
  $('#usage-dialog').close();
  $('#filament-nav').click();
  await settle();
  $('#projects-button').click();
  await settle();
  assert.equal($('#filament').hidden, true);
  assert.deepEqual(page.errors, []);
  w.close();

  const empty = await open('/filament', { ...base, spools: [], printers: [], attention: [] });
  assert.equal(empty.$('#filament-empty').hidden, false);
  assert.equal(empty.$('#spool-shelf').hidden && empty.$('#filament-loaded').hidden, true);
  empty.$('#filament-first').click();
  assert.equal(empty.$('#spool-place-row').hidden, true);
  assert.deepEqual(empty.errors, []);
  empty.w.close();
  // ---------- Many identical spools ----------
  const like = (id, more) => spool(id, { label: 'Bambu <Lab> PLA Black', color: '#000000', left_grams: 1000, ...more });
  const many = await open('/filament', {
    ...base,
    spools: [
      like('k1'),
      like('k2'),
      like('k3', { left_grams: 300, printer_id: 'p1', slot: '0:1' }),
      spool('w', { label: 'A PLA White', color: '#FFFFFF' }),
      spool('g', { label: 'A PETG Black', color: '#000000', material: 'PETG' }),
      spool('p', { label: 'Z PLA+ Gray', color: '#101010', material: 'PLA+/Pro' }),
    ],
    printers: [{ id: 'p1', name: 'P1S', slots: [slot('0:0', 'Slot 1', { color: '#0A0A0A' }), slot('0:1', 'Slot 2')] }],
    attention: [job],
  });
  assert.equal(many.$$('.spool-card').length, 4);
  assert.match(many.$('#spool-grid').textContent, /×3\+1Bambu <Lab> PLA Black2\.3 kg in 3 spools1 in a printer/);
  assert.equal(many.$('.spool-group'), null);
  many.$('[data-group]').click();
  assert.equal(many.$('[data-group]').getAttribute('aria-expanded'), 'true');
  assert.deepEqual(
    many.$$('.spool-group li').map((li) => li.textContent),
    ['300 gP1S · Slot 2', '1 kgOn the shelf', '1 kgOn the shelf']
  );
  many.$('.spool-group [data-spool]').click();
  await settle();
  assert.equal(many.$('#spool-dialog').open, true);
  many.$('#spool-dialog').close();
  // One menu line for the two full ones; nearest color of the material first, PLA+ counts as PLA.
  const [first, second] = many.$$('[data-slot]').map((s) => [...s.options].slice(2).map((o) => o.textContent));
  assert.equal(first.length, 5);
  assert.match(first[0], /^Z PLA\+ Gray/);
  assert.match(
    first.find((t) => /2 of these/.test(t)),
    /PLA Black · 1 kg · 2 of these$/
  );
  assert.match(first[4], /PETG/);
  assert.equal(second.length, 5);
  assert.equal(many.$$('[data-slot]')[1].value, 'k3');
  many.$('[data-usage]').click();
  await settle();
  assert.match(many.$('.usage-row select').options[1].textContent, /PLA Black · 300 g left$/);
  many.$('#usage-dialog').close();

  // ---------- Importing a list ----------
  const choose = async (text) => {
    const input = many.$('#spool-import-file');
    Object.defineProperty(input, 'files', { configurable: true, value: [{ text: async () => text }] });
    input.dispatchEvent(new many.w.Event('change'));
    await settle();
  };
  many.$('#import-spools').click();
  assert.equal(many.$('#spool-import-save').disabled, true);
  await choose('something else');
  assert.equal(many.$('#spool-import-message').textContent, 'Not a spool list.');
  assert.equal(many.$('#spool-import-save').disabled, true);
  await choose('short_code,…');
  assert.equal(many.$('#spool-import-message').textContent, '');
  assert.match(many.$('#spool-import-facts').textContent, /^2 spools, 1\.28 kg in all\. 4 already in Forma/);
  assert.match(many.$('#spool-import-problems').textContent, /Line 7 is left out\. It has <no> code\./);
  assert.match(many.$('#spool-import-list').textContent, /PLA a ×2/);
  assert.equal(many.$('#spool-import-save').textContent, 'Add 2 spools');
  many.$('#spool-import-used').checked = true;
  many.$('#spool-import-used').dispatchEvent(new many.w.Event('change'));
  assert.equal(many.$('#spool-import-save').textContent, 'Add 3 spools');
  await many.submit('#spool-import-form');
  const sent = many.last('POST', /import$/).body;
  assert.deepEqual([sent.save, sent.used_up], [true, true]);
  assert.equal(many.$('#spool-import-dialog').open, false);
  assert.match(many.$('#toast').textContent, /3 spools added/);
  assert.deepEqual(many.errors, []);
  many.w.close();

  // ---------- New rolls ----------
  const note = (key, kind, more) => ({
    printer_id: 'p1',
    printer_name: 'P1S <b>',
    slot: key,
    kind,
    spool_id: null,
    label: 'Slot ' + key,
    material: 'PLA',
    name: 'PLA',
    color: '#000000',
    created_at: job.ended_at,
    ...more,
  });
  const rolls = await open('/filament', {
    ...base,
    spools: [
      like('k1'),
      like('k2'),
      like('k3', { left_grams: 300 }),
      spool('w', { label: 'A PLA White', color: '#FFFFFF' }),
      spool('m', { label: 'Matte', printer_id: 'p1', slot: '0:3', tagged: true }),
      spool('u', { label: 'A PLA Teal', color: '#00AAAA', finished_at: job.ended_at, left_grams: 0 }),
    ],
    printers: [{ id: 'p1', name: 'P1S', slots: [slot('0:0', 'Slot 1'), slot('0:3', 'Slot 4')] }],
    attention: [],
    notes: [
      note('0:0', 'which'),
      note('0:1', 'same', { spool_id: 'k3' }),
      note('0:3', 'matched', { spool_id: 'm', measured: 400 }),
    ],
  });
  const [which, same, matched] = rolls.$$('.note-row');
  assert.match(which.textContent, /Which spool is in P1S <b> · Slot 0:0\?The printer reports PLA\./);
  assert.deepEqual(
    [...which.querySelectorAll('[data-note-spool]')].map((b) => b.textContent),
    // An opened roll before a full one, and nothing of another color.
    ['Bambu <Lab> PLA Black · 300 g', 'Bambu <Lab> PLA Black · 1 kg · 2 of these']
  );
  which.querySelector('[data-note-spool]').click();
  await settle();
  assert.deepEqual(rolls.last('PATCH', /spools\/k3$/).body, { printer_id: 'p1', slot: '0:0' });
  assert.match(same.textContent, /Same spool as before in .*\?It was Bambu <Lab> PLA Black · 300 g\.Yes, the same/);
  assert.equal(same.querySelectorAll('[data-note-spool]').length, 1);
  rolls.$$('.note-row')[1].querySelector('[data-note="ok"]').click();
  await settle();
  assert.deepEqual(rolls.last('POST', /notes$/).body, { action: 'ok', printer_id: 'p1', slot: '0:1' });
  assert.match(matched.textContent, /Matte is in .*Recognized by its Bambu Lab tag\. Set to 400 g/);
  rolls.$$('.note-row')[2].querySelector('[data-note="undo"]').click();
  await settle();
  assert.equal(rolls.last('POST', /notes$/).body.action, 'undo');
  await rolls.change(rolls.$('[data-note-other]'), 'w');
  assert.deepEqual(rolls.last('PATCH', /spools\/w$/).body, { printer_id: 'p1', slot: '0:0' });
  await rolls.change(rolls.$('[data-note-other]'), 'new');
  assert.equal(rolls.$('#spool-dialog').open, true);
  assert.equal(rolls.$('#spool-form').elements.place.value, 'p1|0:0');
  rolls.$('#spool-dialog').close();

  // ---------- One more of the same ----------
  rolls
    .$$('[data-another]')
    .find((b) => /PLA Black/.test(b.getAttribute('aria-label')))
    .click();
  await settle();
  assert.ok(rolls.last('POST', /k\d\/another$/));
  assert.match(rolls.$('#toast').textContent, /PLA Black added\. You have 3 now\.Undo/);
  rolls.$('#toast button').click();
  await settle();
  assert.ok(rolls.last('DELETE', /spools\/fresh$/));
  rolls.$('#spool-search').value = 'teal';
  rolls.$('#spool-search').dispatchEvent(new rolls.w.Event('input'));
  assert.match(rolls.$('#spool-none').textContent, /No spools match\. 1 used up does\. Show/);
  rolls.$('#show-used').click();
  assert.equal(rolls.$$('.spool-card').length, 1);

  // ---------- Labels ----------
  assert.equal(rolls.$('#label-loaded').hidden, true); // The one that is loaded has a tag.
  rolls.$('[data-spool="u"]').click();
  await settle();
  rolls.$('#label-spool').click();
  await settle();
  assert.equal(rolls.w.location.pathname + rolls.w.location.search, '/filament/labels?spools=u');
  assert.deepEqual([rolls.$('#labels').hidden, rolls.$('#filament').hidden], [false, true]);
  assert.equal(rolls.$('.spool-label img').getAttribute('src'), '/api/spools/u/qr.svg?address=http%3A%2F%2Fforma.test');
  await rolls.change(rolls.$('#labels-address'), 'http://localhost:8080/');
  assert.match(rolls.$('#labels-warning').textContent, /can’t open this address/);
  rolls.$('#labels-print').click();
  await settle();
  assert.equal(rolls.w.printed, 1);
  assert.deepEqual(rolls.last('PATCH', /settings$/).body, { address: 'http://localhost:8080/' });
  rolls.$('#labels-back').click();
  await settle();
  assert.deepEqual([rolls.$('#labels').hidden, rolls.$('#filament').hidden], [true, false]);
  assert.deepEqual(rolls.errors, []);
  rolls.w.close();

  // ---------- Scanning ----------
  const shelf = {
    ...base,
    spools: [spool('abcdef12-3', { label: 'SUNLU <Red>', finished_at: job.ended_at }), spool('two')],
    printers: [
      { id: 'p1', name: 'P1S', slots: [slot('0:0', 'Slot 1'), slot('0:2', 'Slot 3', { empty: true, color: '' })] },
    ],
    attention: [],
    notes: [note('0:0', 'which')],
  };
  const scan = await open('/s/abcdef12', shelf);
  assert.equal(scan.w.location.pathname, '/filament');
  assert.equal(scan.$('#scan-spool-dialog').open, true);
  assert.equal(scan.$('#scan-spool-heading').textContent, 'SUNLU <Red>');
  assert.match(
    scan.$('#scan-spool-slots').textContent,
    /^Just changedP1S · Slot 1PLA MatteP1SSlot 1PLA MatteSlot 3Empty$/
  );
  scan.$$('[data-scan-slot]')[2].click();
  await settle();
  assert.deepEqual(scan.last('PATCH', /abcdef12-3$/).body, { printer_id: 'p1', slot: '0:2', finished: false });
  assert.equal(scan.$('#scan-spool-dialog').open, false);
  assert.match(scan.$('#toast').textContent, /SUNLU <Red> is in P1S · Slot 3/);
  assert.deepEqual(scan.errors, []);
  scan.w.close();
  const lost = await open('/s/00000000', shelf);
  assert.equal(lost.$('#scan-spool-dialog').open, false);
  assert.match(lost.$('#toast').textContent, /no longer in Forma/);
  lost.w.close();
  console.log('Filament client tests passed');
})().catch((error) => {
  console.error(error);
  process.exit(1);
});
