// Print history page, Alerts settings, and page addresses and tab titles.
const fs = require('node:fs'),
  path = require('node:path'),
  assert = require('node:assert/strict'),
  { webcrypto } = require('node:crypto'),
  { JSDOM, VirtualConsole } = require('jsdom');
const root = path.resolve(__dirname, '..');
const response = (value, status = 200) => ({ ok: status < 400, status, json: async () => value });
const settle = () => new Promise((resolve) => setTimeout(resolve, 20));
const SECRET = 'https://discord.com/api/webhooks/123456789/TestOnly_abcdefghijk';
const hoursAgo = (n) => new Date(Date.now() - n * 3600000).toISOString();
const job = (id, more) => ({
  id,
  printer_id: 'p1s',
  printer_name: 'Shelf <P1S>',
  name: 'Print ' + id,
  state: 'success',
  started_at: hoursAgo(3),
  ended_at: hoursAgo(1),
  approx: false,
  percent: 100,
  remaining: null,
  filaments: [{ name: 'PLA <b>Matte</b>', color: '#161616' }],
  error: '',
  notes: '',
  plate_id: null,
  plate_title: null,
  project_name: null,
  model_id: null,
  model_title: null,
  photo: false,
  minutes: 120,
  ...more,
});

async function open(address) {
  const errors = [],
    vc = new VirtualConsole();
  vc.on('jsdomError', (e) => errors.push(e.message));
  const dom = new JSDOM(fs.readFileSync(path.join(root, 'static/index.html'), 'utf8'), {
    url: 'http://forma.test' + address,
    runScripts: 'outside-only',
    virtualConsole: vc,
  });
  const w = dom.window,
    requests = [];
  Object.defineProperty(w, 'crypto', { value: webcrypto, configurable: true });
  w.matchMedia = () => ({ matches: false, addEventListener() {} });
  w.scrollTo = () => {};
  w.confirm = () => true;
  w.HTMLDialogElement.prototype.showModal = function () {
    this.open = true;
  };
  w.HTMLDialogElement.prototype.close = function () {
    this.open = false;
  };
  const page = {
    w,
    errors,
    requests,
    $: (s) => w.document.querySelector(s),
    $$: (s) => [...w.document.querySelectorAll(s)],
    jobs: [],
    more: false,
    alerts: {
      has_discord: false,
      has_ntfy_token: false,
      ntfy_server: 'https://ntfy.sh',
      ntfy_topic: '',
      events: { finished: true, failed: true, paused: true, error: true, low: true, spool: true },
      photos: true,
      auto_board: true,
      last: {},
    },
    last: (method, pattern) => requests.filter((r) => r.method === method && pattern.test(r.url)).pop(),
    submit: (s) => {
      const form = w.document.querySelector(s);
      form.dispatchEvent(
        new w.SubmitEvent('submit', { bubbles: true, cancelable: true, submitter: form.querySelector('[type=submit]') })
      );
    },
  };
  w.fetch = async (url, opt = {}) => {
    const method = opt.method || 'GET',
      body = typeof opt.body === 'string' ? JSON.parse(opt.body) : null;
    requests.push({ url, method, body });
    if (url === '/api/models')
      return response([
        {
          id: 'm1',
          title: 'Desk <lamp>',
          creator: '',
          source_url: '',
          tags: [],
          collection: '',
          status: 'Saved',
          files: [],
          cover_id: '',
        },
      ]);
    if (url === '/api/watch') return response({ pending: 0, enabled: true, interval: 900 });
    if (url === '/api/saved-views' || url === '/api/projects') return response([]);
    if (url === '/api/printers') return response([{ id: 'p1s', name: 'Shelf <P1S>' }]);
    if (url === '/api/printers/status') return response({ printers: [], poll_seconds: 3 });
    if (url.startsWith('/api/print-jobs?')) {
      const finished = page.jobs.filter((j) => j.state === 'success').length;
      return response({
        jobs: url.includes('offset=0') ? page.jobs : [job('older', {})],
        more: page.more && url.includes('offset=0'),
        summary: {
          prints: page.jobs.length,
          success: finished,
          failed: 1,
          cancelled: 0,
          minutes: 135,
          success_rate: 67,
        },
      });
    }
    if (url.startsWith('/api/print-jobs/')) return response({ ok: true });
    if (url === '/api/alerts' && method === 'GET') return response(page.alerts);
    if (url === '/api/alerts' && method === 'PATCH') {
      if (body.ntfy_topic === 'bad topic') return response({ error: 'Use only letters.' }, 400);
      page.alerts = {
        ...page.alerts,
        ...body,
        has_discord: !body.clear_discord && Boolean(body.discord_url || page.alerts.has_discord),
      };
      delete page.alerts.discord_url;
      return response(page.alerts);
    }
    if (url === '/api/alerts/test')
      return response({ results: { ntfy: '', discord: 'Discord refused the alert (error 404).' } });
    throw Error('Unexpected request ' + method + ' ' + url);
  };
  page.start = async () => {
    w.eval(
      ['app.js', 'catalog.js', 'projects.js', 'printers.js', 'history.js']
        .map((f) => fs.readFileSync(path.join(root, 'static', f), 'utf8'))
        .join('\n;\n')
    );
    await settle();
  };
  return page;
}

(async () => {
  // ---------- The list ----------
  const page = await open('/history');
  const { w, $, $$ } = page;
  page.more = true;
  page.jobs = [
    job('now', { state: 'printing', ended_at: null, percent: 42, remaining: 84, started_at: hoursAgo(1) }),
    job('good', {
      usage: [
        { id: 'u1', spool_id: 's1', name: 'PLA <i>Ash</i>', color: '#161616', grams: 42.4, cost: 0.85, approx: false },
      ],
      model_id: 'm1',
      model_title: 'Desk <lamp>',
      photo: true,
      project_name: 'Desk',
      plate_title: 'Base',
    }),
    job('bad', {
      state: 'failed',
      percent: 20,
      approx: true,
      error: '0700_8011',
      notes: 'Lifted <i>corner</i>',
      started_at: hoursAgo(80),
    }),
  ];
  await page.start();
  assert.equal($('#history').hidden, false);
  assert.equal(w.document.title, 'Print history · Forma');
  assert.equal($$('.job-row').length, 3);
  assert.equal($$('.history-day').length >= 2, true);
  const [now, good, bad] = $$('.job-row').map((r) => r.textContent);
  assert.match(now, /Printing.*42% · 1h 24m left/);
  assert.match(good, /Finished.*Shelf <P1S> · 2h · started/);
  assert.match(good, /PLA <i>Ash<\/i> · 42 gDesk · BaseDesk <lamp>/);
  assert.match(bad, /Failed.*about 2h.*stopped at 20%.*Lifted <i>corner<\/i>/);
  assert.equal($('.job-row b, .job-notes i'), null);
  assert.equal($('.job-picture img').getAttribute('src'), '/api/print-jobs/good/photo');
  assert.match($('#history-summary').textContent, /Prints3.*Success rate67%.*Print time2h 15m/);
  $('#history-more').click();
  await settle();
  assert.equal($$('.job-row').length, 4);
  assert.match(page.last('GET', /print-jobs\?/).url, /offset=3/);
  assert.equal($('#history-more').hidden, true);
  $('#history-result').value = 'failed';
  $('#history-result').dispatchEvent(new w.Event('change'));
  await settle();
  assert.match(page.last('GET', /print-jobs\?/).url, /offset=0&days=30&result=failed$/);

  // ---------- One print ----------
  $('[data-job="bad"]').click();
  const form = $('#job-form');
  assert.equal($('#job-dialog').open, true);
  assert.equal(form.elements.state.value, 'failed');
  assert.match($('#job-facts').textContent, /Startedabout .*Error0700_8011/);
  form.elements.state.value = 'success';
  form.elements.model_id.value = 'm1';
  form.elements.notes.value = 'Fine after all';
  page.submit('#job-form');
  await settle();
  assert.deepEqual(page.last('PATCH', /print-jobs\/bad$/).body, {
    model_id: 'm1',
    notes: 'Fine after all',
    state: 'success',
  });
  assert.equal($('#job-dialog').open, false);
  // A running print can be linked and noted, but not judged or removed.
  $('[data-job="now"]').click();
  assert.equal($('#delete-job').hidden && $('#job-result-row').hidden, true);
  page.submit('#job-form');
  await settle();
  assert.deepEqual(page.last('PATCH', /print-jobs\/now$/).body, { model_id: null, notes: '' });
  $('[data-job="good"]').click();
  $('#delete-job').click();
  await settle();
  assert.ok(page.last('DELETE', /print-jobs\/good$/));

  // ---------- Alerts ----------
  $('#history-alerts').click();
  await settle();
  const alerts = $('#alerts-form');
  assert.equal($('#alerts-dialog').open, true);
  assert.equal(alerts.elements.discord_url.type, 'password');
  $('#ntfy-generate').click();
  assert.match(alerts.elements.ntfy_topic.value, /^forma-[a-z2-9]{20}$/);
  alerts.elements.discord_url.value = SECRET;
  alerts.elements.event_paused.checked = false;
  $('#alerts-test').click();
  await settle();
  const saved = page.last('PATCH', /alerts$/).body;
  assert.equal(saved.discord_url, SECRET);
  assert.deepEqual(saved.events, { finished: true, failed: true, paused: false, error: true, low: true, spool: true });
  assert.equal($('#alerts-message').textContent, 'Phone: test sent. Discord: Discord refused the alert (error 404).');
  assert.equal(alerts.elements.discord_url.value, '');
  assert.equal($('#discord-saved').hidden, false);
  // Saving again must not wipe the webhook that the page cannot see.
  page.submit('#alerts-form');
  await settle();
  assert.equal('discord_url' in page.last('PATCH', /alerts$/).body, false);
  assert.equal('clear_discord' in page.last('PATCH', /alerts$/).body, false);
  assert.equal($('#alerts-dialog').open, false);
  $('#alerts-button').click();
  await settle();
  alerts.elements.ntfy_topic.value = 'bad topic';
  page.submit('#alerts-form');
  await settle();
  assert.equal($('#alerts-dialog').open, true);
  assert.equal($('#alerts-message').textContent, 'Use only letters.');
  $('#alerts-dialog').close();

  // ---------- Addresses and titles ----------
  const at = (address, title, visible) => {
    assert.equal(w.location.pathname, address);
    assert.equal(w.document.title, title + ' · Forma');
    for (const id of ['#board', '#printer-dashboard', '#history']) assert.equal($(id).hidden, id !== visible, id);
  };
  $('#projects-button').click();
  await settle();
  at('/projects', 'Projects', '#board');
  // The library redraws in the background; the tab keeps its name.
  const redraw = () => $('#sort').dispatchEvent(new w.Event('change', { bubbles: true }));
  redraw();
  at('/projects', 'Projects', '#board');
  $('#printers-nav').click();
  await settle();
  at('/printers', 'Printers', '#printer-dashboard');
  redraw();
  at('/printers', 'Printers', '#printer-dashboard');
  $('#history-nav').click();
  await settle();
  at('/history', 'Print history', '#history');
  const back = () =>
    new Promise(
      (resolve) => (w.addEventListener('popstate', () => setTimeout(resolve, 20), { once: true }), w.history.back())
    );
  await back();
  at('/printers', 'Printers', '#printer-dashboard');
  await back();
  at('/projects', 'Projects', '#board');
  $('.nav-item[data-view="all"]').click();
  await settle();
  at('/', 'Library', null);
  assert.deepEqual(page.errors, []);
  w.close();

  // ---------- Refreshing on the board, and a first visit with no prints ----------
  const board = await open('/projects');
  await board.start();
  assert.equal(board.$('#board').hidden, false);
  assert.equal(board.w.document.title, 'Projects · Forma');
  board.$('#history-nav').click();
  await settle();
  assert.equal(board.$('#history-empty').hidden, false);
  assert.equal(board.$('#history-none').hidden, true);
  assert.deepEqual(board.errors, []);
  board.w.close();
  console.log('History client tests passed');
})().catch((error) => {
  console.error(error);
  process.exit(1);
});
