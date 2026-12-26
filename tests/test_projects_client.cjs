// Project board: columns, project groups, card details, totals and escaping.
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
let confirmed = [];
w.confirm = (message) => {
  confirmed.push(message);
  return true;
};
const RED = '#d9583b',
  BLUE = '#3d86c9';
const models = [
  {
    id: 'm1',
    title: 'Desk tray',
    creator: '',
    source_url: '',
    description: '',
    tags: [],
    collections: [],
    collection: '',
    status: 'Saved',
    favorite: false,
    cover_id: 'cover1',
    created_at: '2026-12-01',
    files: [
      { id: 'f1', name: 'tray.3mf', size: 10, kind: 'model' },
      { id: 'f2', name: 'tray-lid.stl', size: 10, kind: 'model' },
      { id: 'cover1', name: 'photo.jpg', size: 10, kind: 'image' },
    ],
  },
  {
    id: 'm2',
    title: 'Garden <b>stake</b>',
    creator: '',
    source_url: '',
    description: '',
    tags: [],
    collections: [],
    collection: '',
    status: 'Saved',
    favorite: false,
    cover_id: '',
    created_at: '2026-12-02',
    files: [{ id: 'f3', name: 'stake.stl', size: 10, kind: 'model' }],
  },
];
const printers = [
  { id: 'pr1', name: 'Bambu X1C' },
  { id: 'pr2', name: 'Prusa MK4' },
];
const plate = (id, project_id, title, stage, position, extra = {}) => ({
  id,
  project_id,
  title,
  stage,
  position,
  model_id: null,
  file_id: null,
  printer_id: null,
  printer_name: null,
  print_minutes: null,
  notes: '',
  model_title: null,
  file_name: null,
  ...extra,
});
let projects = [
  {
    id: 'p1',
    name: 'Desk set',
    color: RED,
    position: 0,
    archived: false,
    plates: [
      plate('a', 'p1', 'Plate 1 – tray', 'Queued', 0, {
        model_id: 'm1',
        model_title: 'Desk tray',
        printer_id: 'pr1',
        printer_name: 'Bambu X1C',
        print_minutes: 135,
      }),
      plate('b', 'p1', 'Plate 2 – lid', 'Queued', 1, { printer_id: 'pr2', printer_name: 'Prusa MK4', print_minutes: 45 }),
      plate('c', 'p1', 'Plate 3', 'Done', 0, { print_minutes: 60 }),
    ],
  },
  {
    id: 'p2',
    name: '<img src=x onerror=alert(1)>Garden',
    color: BLUE,
    position: 1,
    archived: false,
    plates: [
      plate('d', 'p2', '<script>bad()</script>', 'Queued', 0, {
        model_id: 'm2',
        model_title: 'Garden <b>stake</b>',
        print_minutes: 300,
      }),
      plate('e', 'p2', 'Stake 2', 'Backlog', 0),
    ],
  },
];
const requests = [];
const response = (value, status = 200) => ({ ok: status < 400, status, json: async () => value });
w.fetch = async (url, opt = {}) => {
  const method = opt.method || 'GET',
    body = typeof opt.body === 'string' ? JSON.parse(opt.body) : null;
  requests.push({ url, method, body });
  if (url === '/api/models') return response(models);
  if (url === '/api/watch') return response({ pending: 0, enabled: true, interval: 900 });
  if (url === '/api/saved-views') return response([]);
  if (url === '/api/printers') return response(printers);
  if (url === '/api/projects' || url === '/api/projects?archived=1') return response(projects);
  throw Error('Unexpected request ' + method + ' ' + url);
};
const settle = () => new Promise((resolve) => setTimeout(resolve, 20));
const column = (stage) => $(`.board-column[data-stage="${stage}"]`);
const titles = (stage) => [...column(stage).querySelectorAll('.plate-title')].map((b) => b.textContent);

(async () => {
  w.eval(
    ['app.js', 'catalog.js', 'projects.js'].map((f) => fs.readFileSync(path.join(root, 'static', f), 'utf8')).join('\n;\n')
  );
  await settle();
  // The sidebar item sits above Saved views and shows the open project count.
  const sidebar = $('#sidebar').innerHTML;
  assert.ok(sidebar.indexOf('projects-button') < sidebar.indexOf('Saved views'));
  assert.equal($('#projects-count').textContent, '2');
  assert.equal($('#board').hidden, true);

  $('#projects-button').click();
  await settle();
  assert.equal($('#board').hidden, false);
  assert.ok(w.document.body.classList.contains('viewing-board'));
  assert.deepEqual(
    $$('.board-column h3').map((h) => h.textContent),
    ['Backlog', 'Ready', 'Queued', 'Printing', 'Done', 'Failed']
  );
  // Column totals: plate count and summed print time of the visible plates.
  assert.equal(column('Queued').querySelector('.column-total').textContent, '3 plates · 8h');
  assert.equal(column('Done').querySelector('.column-total').textContent, '1 plate · 1h');
  assert.equal(column('Backlog').querySelector('.column-total').textContent, '1 plate');
  assert.equal(column('Ready').querySelector('.column-total').textContent, '0 plates');
  assert.match(column('Ready').textContent, /No plates/);
  // Inside a column, plates are grouped under their project in project order.
  const groups = [...column('Queued').querySelectorAll('.project-group')];
  assert.deepEqual(
    groups.map((g) => g.dataset.groupProject),
    ['p1', 'p2']
  );
  assert.deepEqual(titles('Queued'), ['Plate 1 – tray', 'Plate 2 – lid', '<script>bad()</script>']);
  assert.equal(groups[0].querySelectorAll('.plate-card').length, 2);
  // Project color drives the group dot and the card's left border.
  assert.equal(groups[0].style.getPropertyValue('--project-color'), RED);
  assert.equal(groups[1].querySelector('.plate-card').style.getPropertyValue('--project-color'), BLUE);
  // Card details: printer · time, the linked model and its thumbnail.
  const first = $('[data-plate="a"]');
  assert.equal(first.querySelector('.plate-meta').textContent, 'Bambu X1C · 2h 15m');
  assert.equal(first.querySelector('.plate-model').textContent, 'Desk tray');
  assert.equal(first.querySelector('.plate-thumb').getAttribute('src'), '/api/files/cover1');
  assert.equal($('[data-plate="d"] .plate-meta').textContent, '5h');
  assert.equal($('[data-plate="b"] .plate-meta').textContent, 'Prusa MK4 · 45m');
  assert.equal($('[data-plate="e"] .plate-meta'), null);
  // User text is always escaped.
  assert.equal($('#board script'), null);
  assert.equal($('#board img[src="x"]'), null);
  assert.equal($('#board .plate-model b'), null);
  assert.match(groups[1].querySelector('.group-name').textContent, /<img src=x/);
  // Leaving for a library view hides the board again.
  $('[data-view="all"]').click();
  await settle();
  assert.equal($('#board').hidden, true);
  assert.ok(!w.document.body.classList.contains('viewing-board'));

  // Empty state.
  const saved = projects;
  projects = [];
  $('#projects-button').click();
  await settle();
  assert.equal($('#board-empty').hidden, false);
  assert.equal($('#board-columns').hidden, true);
  assert.match($('#board-empty').textContent, /Create your first project/);
  projects = saved;
  $('#projects-button').click();
  await settle();
  assert.equal($('#board-empty').hidden, true);

  assert.deepEqual(errors, []);
  console.log('PASS: project board columns, grouping by project, card details, column totals, escaping and empty state.');
  dom.window.close();
})().catch((e) => {
  console.error(e);
  dom.window.close();
  process.exitCode = 1;
});
