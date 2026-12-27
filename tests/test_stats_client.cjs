// Stats page: periods, totals, charts, the spreadsheet, and moving between pages.
process.env.TZ = 'America/New_York';
const fs = require('node:fs'),
  path = require('node:path'),
  assert = require('node:assert/strict'),
  { JSDOM } = require('jsdom');
const root = path.resolve(__dirname, '..');
const response = (value, status = 200) => ({ ok: status < 400, status, json: async () => value });
const settle = () => new Promise((resolve) => setTimeout(resolve, 20));
const EVIL = '<img src=x class=evil>';
const daysAgo = (n, hour = 12) => {
  const d = new Date();
  return new Date(d.getFullYear(), d.getMonth(), d.getDate() - n, hour).toISOString();
};
const use = (name, grams, cost) => ({ name, color: '#112233', grams, cost, approx: false });
const print = (id, more) => ({
  id,
  name: 'Print ' + id,
  printer_id: 'p1',
  printer: 'P1S ' + EVIL,
  model_id: null,
  model: null,
  project: null,
  state: 'success',
  started_at: daysAgo(1),
  ended_at: daysAgo(1, 14),
  approx: false,
  minutes: 120,
  error: '',
  notes: '',
  usage: [],
  ...more,
});

(async () => {
  const dom = new JSDOM(fs.readFileSync(path.join(root, 'static/index.html'), 'utf8'), {
    url: 'http://forma.test/stats',
    runScripts: 'outside-only',
  });
  const w = dom.window,
    $ = (s) => w.document.querySelector(s),
    $$ = (s) => [...w.document.querySelectorAll(s)],
    requests = [];
  let data = { prints: [], currency: 'USD', recorded: false },
    fail = false;
  w.matchMedia = () => ({ matches: false, addEventListener() {} });
  w.scrollTo = () => {};
  w.fetch = async (url) => {
    requests.push(url);
    if (url.startsWith('/api/stats')) return fail ? response({ error: 'Nope.' }, 500) : response(data);
    if (url === '/api/watch') return response({ pending: 0, enabled: true, interval: 900 });
    if (url === '/api/printers/status') return response({ printers: [], poll_seconds: 3 });
    if (url === '/api/filament')
      return response({ spools: [], printers: [], attention: [], notes: [], settings: {}, recent: {} });
    if (url.startsWith('/api/print-jobs')) return response({ jobs: [], more: false, summary: { prints: 0 } });
    return response([]);
  };
  w.eval(
    ['app', 'catalog', 'projects', 'printers', 'history', 'filament', 'energy', 'stats']
      .map((f) => fs.readFileSync(path.join(root, 'static', f + '.js'), 'utf8'))
      .join('\n;\n') + '\n;window.stats = { statsPeriods, addUp, axisTicks, csvCell, statsSheet };'
  );
  await settle();
  const load = async (prints, recorded = true) => {
    data = { prints, currency: 'USD', recorded };
    $('#stats-period').onchange();
    await settle();
  };
  const tiles = () =>
    Object.fromEntries($$('#stats-tiles div').map((d) => [d.children[0].textContent, d.children[1].textContent]));

  // ---------- Nothing to show ----------
  assert.equal(w.document.title, 'Stats · Forma');
  assert.equal($('#stats').hidden, false);
  assert.equal($('#stats-empty').hidden, false);
  assert.equal($('#stats-body').hidden, true);
  assert.equal($('#stats-export').disabled, true);
  await load([]);
  assert.equal($('#stats-empty').hidden, true);
  assert.equal($('#stats-none').hidden, false);

  // ---------- Periods ----------
  const at = (y, m, d) => new Date(y, m - 1, d, 15),
    { statsPeriods } = w.stats,
    joined = (spans) => spans.every((s, n) => !n || +s.from === +spans[n - 1].to);
  for (const [period, count] of [
    ['days', 30],
    ['weeks', 13],
    ['months', 12],
  ])
    // Across both clock changes, the turn of the year and the end of February.
    for (const now of [at(2026, 3, 9), at(2026, 11, 2), at(2026, 1, 3), at(2026, 3, 31)]) {
      const spans = statsPeriods(period, [], now);
      assert.equal(spans.length, count);
      assert.ok(joined(spans));
      assert.ok(spans.every((s) => s.from.getHours() === 0));
      assert.ok(spans[count - 1].from <= now && now < spans[count - 1].to);
    }
  const since = (y, m, d) => statsPeriods('all', [{ started_at: at(y, m, d).toISOString() }], at(2026, 12, 27));
  assert.equal(since(2026, 12, 26).length, 7);
  assert.equal(since(2026, 12, 1).length, 27);
  assert.equal(since(2026, 11, 1).length, 9);
  assert.equal(since(2026, 1, 31).length, 12);
  assert.equal(since(2022, 5, 1).length, 5);
  for (const spans of [since(2026, 12, 1), since(2026, 11, 1), since(2026, 1, 31), since(2022, 5, 1)])
    assert.ok(joined(spans));
  assert.ok(+since(2026, 11, 1)[0].from <= +at(2026, 11, 1));

  // ---------- Axis ----------
  const plain = (v) => JSON.parse(JSON.stringify(v));
  assert.deepEqual(plain(w.stats.axisTicks(4, true)), [0, 1, 2, 3, 4]);
  assert.deepEqual(plain(w.stats.axisTicks(1, true)), [0, 1]);
  assert.deepEqual(plain(w.stats.axisTicks(0, true)), [0, 1]);
  assert.deepEqual(plain(w.stats.axisTicks(480)), [0, 200, 400, 600]);
  assert.deepEqual(plain(w.stats.axisTicks(0.3)), [0, 0.1, 0.2, 0.3]);
  for (const max of [0.07, 3, 11, 99, 1234, 56789]) {
    const ticks = w.stats.axisTicks(max);
    assert.ok(ticks.at(-1) >= max && ticks.length <= 6, String(max));
  }

  // ---------- Totals ----------
  const prints = [
    print('a', { model_id: 'm1', model: 'Lamp ' + EVIL, usage: [use('PLA ' + EVIL, 100, 2)] }),
    print('b', { model_id: 'm1', model: 'Lamp', usage: [use('PETG', 50, 1), use('ABS', 25, null)] }),
    print('c', { state: 'failed', minutes: 30, printer_id: null, printer: 'Gone', usage: [use('PETG', 40, 0.8)] }),
    print('d', { state: 'cancelled', started_at: daysAgo(3) }),
    print('e', { state: 'unknown', started_at: daysAgo(3) }),
  ];
  await load(prints);
  assert.deepEqual(tiles(), {
    Prints: '5',
    'Success rate': '67%',
    'Print time': '8h 30m',
    Filament: '215 g',
    'Filament cost': '$3.80', // everything known, as on the History page
    'Cost per print': '$1.40', // only a and c, whose cost is complete
    'Lost to failed prints': '40 g',
  });
  assert.match($('#stats-note').textContent, /known for 2 of 5 prints/);
  assert.equal($$('.evil').length, 0);

  // ---------- Charts ----------
  const columns = $$('#stats-results .chart-column');
  assert.equal(columns.length, 30);
  assert.deepEqual(
    [...columns[28].querySelectorAll('span')].map((s) => [s.className, Math.round(s.style.flexGrow)]),
    [
      ['fill-failed', 33],
      ['fill-success', 67],
    ]
  );
  assert.equal(columns[28].querySelector('.chart-stack').style.height, '100%');
  assert.equal(columns[27].querySelectorAll('span').length, 0);
  const chart = $('#stats-results'),
    press = (key) => chart.dispatchEvent(new w.KeyboardEvent('keydown', { key, bubbles: true, cancelable: true })),
    tip = () => $('#stats-results .chart-tip');
  press('End');
  press('ArrowLeft');
  assert.match(tip().textContent, /2 Finished1 Failed67% success rate4h 30m printing/);
  press('Escape');
  assert.equal(tip().hidden, true);
  $('#stats-measure [data-measure=cost]').click();
  assert.equal($('#stats-filament-title').textContent, 'Cost');
  assert.equal($('#stats-cost-legend').hidden, true); // no electricity, so nothing to tell apart
  assert.equal($('#stats-measure [data-measure=kwh]').hidden, true);
  assert.equal($('#stats-filament .chart-axis span').textContent, '$0');
  $('#stats-measure [data-measure=grams]').click();
  assert.equal($('#stats-filament-title').textContent, 'Filament used');

  // ---------- Lists ----------
  assert.equal($$('#stats-printer-rows tr').length, 2);
  assert.match($$('#stats-printer-rows tr')[1].textContent, /^Gone30m10%40 g—\$0\.80$/);
  assert.match($('#stats-model-list li').textContent, /Lamp.*4h · 175 g · \$3\.002×/);
  assert.equal($('#stats-model-list a').getAttribute('href'), '/models/m1');
  assert.equal($$('#stats-filament-list li').length, 3);
  assert.equal($$('#stats-period-rows tr').length, 2);

  // ---------- One printer ----------
  const before = requests.length;
  $('#stats-printer').value = 'name:Gone';
  $('#stats-printer').onchange();
  assert.equal(tiles().Prints, '1');
  assert.equal($('#stats-note').hidden, true);
  assert.equal(requests.length, before);
  $('#stats-printer').value = '';
  $('#stats-printer').onchange();

  // ---------- Electricity ----------
  const power = (kwh, energy_cost, more) => ({ kwh, energy_cost, energy_approx: false, ...more });
  assert.equal($('#stats').classList.contains('has-power'), false);
  await load([
    print('a', { ...power(0.5, 0.1), usage: [use('PLA', 100, 2)] }),
    print('b', power(1.5, 0.3)),
    print('c', { ...power(null, null), usage: [use('PLA', 100, 4)] }),
  ]);
  assert.equal(tiles()['Electricity · 2 kWh'], '$0.40');
  assert.equal(tiles()['Filament cost'], '$6.00');
  assert.equal(tiles()['Cost per print'], '$3.20'); // $3.00 of filament and $0.20 of electricity on average
  assert.match(
    $('#stats-note').textContent,
    /\$3\.00 of filament \(known for 2 of 3.*\$0\.20 of electricity \(known for 2\)/
  );
  assert.equal($('#stats').classList.contains('has-power'), true);
  assert.match($('#stats-printer-rows tr').textContent, /200 g2 kWh\$6\.40$/);
  $('#stats-measure [data-measure=cost]').click();
  assert.equal($('#stats-cost-legend').hidden, false);
  assert.deepEqual(
    [...$$('#stats-filament .chart-column')[28].querySelectorAll('span')].map((x) => x.className),
    ['fill-power', 'fill-filament']
  );
  for (const key of ['End', 'ArrowLeft']) $('#stats-filament').dispatchEvent(new w.KeyboardEvent('keydown', { key }));
  assert.match($('#stats-filament .chart-tip').textContent, /\$6\.00 filament\$0\.40 electricity\$6\.40 together/);
  $('#stats-measure [data-measure=kwh]').click();
  // A day of less than 1 kWh still stands on the baseline.
  await load([print('a', power(0.02, 0.01))]);
  assert.equal($$('#stats-filament .chart-column')[28].querySelector('span').style.flexGrow, '100');
  assert.equal($('#stats-filament-title').textContent, 'Electricity used');
  await load([print('a', power(0.02, null))]);
  assert.equal(tiles().Electricity, '0.02 kWh');
  assert.equal('Cost per print' in tiles(), false);
  data = { ...data, energy_problem: 'Can’t reach it.' };
  $('#stats-period').onchange();
  await settle();
  assert.match($('#stats-energy-problem').textContent, /isn’t updating. Can’t reach it/);
  await load(prints);
  assert.equal($('#stats-energy-problem').hidden, true);
  $('#stats-measure [data-measure=grams]').click();

  // ---------- Requests ----------
  $('#stats-period').value = 'months';
  await load(prints);
  const from = new Date(new URL('http://x' + requests.at(-1)).searchParams.get('since'));
  assert.equal(from.getDate() + ':' + from.getHours(), '1:0');
  $('#stats-period').value = 'all';
  await load(prints);
  assert.equal(requests.at(-1), '/api/stats');
  fail = true;
  await load(prints);
  assert.match($('#stats-message').textContent, /Nope/);
  assert.equal($('#stats-body').classList.contains('is-loading'), false);
  fail = false;
  await load(prints);
  assert.equal($('#stats-message').hidden, true);

  // ---------- Spreadsheet ----------
  const { csvCell, statsSheet } = w.stats;
  assert.equal(csvCell('=HYPERLINK("x")'), `"'=HYPERLINK(""x"")"`);
  for (const text of ['+1', '-1', '@a']) assert.equal(csvCell(text), "'" + text);
  assert.equal(csvCell(-1), '-1');
  assert.equal(csvCell(null), '');
  assert.equal(csvCell('a, b\nc'), '"a, b\nc"');
  const lines = statsSheet([
    print('=1+1', {
      name: '=1+1',
      started_at: '2026-07-01T03:30:00Z',
      ended_at: '2026-07-01T05:30:00Z',
      printer: 'P1S',
      usage: [use('PLA', 12.34, 0.255)],
      kwh: 0.1234,
      energy_cost: 0.021,
      energy_approx: true,
    }),
    print('b', { usage: [use('PETG', 50, 1), use('ABS', 25, null)] }),
  ]).split('\r\n');
  assert.equal(lines.length, 4);
  assert.equal(
    lines[1],
    "2026-06-30 23:30,2026-07-01 01:30,120,P1S,'=1+1,,,Finished,PLA 12.3 g,12.3,0.26,0.123,0.021,USD,yes,,"
  );
  assert.match(lines[2], /,75,,,,,,,$/); // the weight is known, the whole cost is not

  // ---------- Moving between pages ----------
  const pages = [
    ['#history-nav', '/history', '#history'],
    ['#filament-nav', '/filament', '#filament'],
    ['#printers-nav', '/printers', '#printer-dashboard'],
    ['#projects-button', '/projects', '#board'],
    ['#library-nav', '/', '#model-grid'],
  ];
  for (const [button, address, section] of pages) {
    $('#stats-nav').click();
    await settle();
    assert.equal(w.location.pathname, '/stats');
    assert.equal($('#stats').hidden, false);
    if (section !== '#model-grid') assert.equal($(section).hidden, true, section);
    $(button).click();
    await settle();
    assert.equal(w.location.pathname, address);
    assert.equal($('#stats').hidden, true, 'stats stay open on ' + address);
    assert.equal(w.document.body.classList.contains('viewing-stats'), false);
  }
  console.log('PASS: stats periods, totals, charts, spreadsheet and navigation.');
  w.close();
})().catch((e) => {
  console.error(e);
  process.exit(1);
});
