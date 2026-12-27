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
  file_plate: null,
  copies: 1,
  copies_done: 0,
  live_percent: null,
  printed: null,
  created_at: '2026-12-0' + (1 + (position % 9)),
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
  if ((url === '/api/projects' || url === '/api/projects?archived=1') && method === 'GET') return response(projects);
  if (url === '/api/projects' && method === 'POST') {
    if (!body.name.trim()) return response({ error: 'Name your project.' }, 400);
    projects.push({ id: 'p3', position: 2, archived: false, plates: [], ...body });
    return response({ id: 'p3' }, 201);
  }
  let match = url.match(/^\/api\/projects\/(p\d)$/);
  if (match && method === 'PATCH') {
    Object.assign(
      projects.find((p) => p.id === match[1]),
      body
    );
    return response({ ok: true });
  }
  if (match && method === 'DELETE') {
    projects = projects.filter((p) => p.id !== match[1]);
    return response({ ok: true });
  }
  match = url.match(/^\/api\/projects\/(p\d)\/plates$/);
  if (match && method === 'POST') {
    const project = projects.find((p) => p.id === match[1]);
    project.plates.push(plate('new' + project.plates.length, project.id, body.title, body.stage, 99, body));
    return response({ id: 'new' }, 201);
  }
  match = url.match(/^\/api\/plates\/(\w+)$/);
  if (match && method === 'PATCH') {
    const from = projects.find((p) => p.plates.some((pl) => pl.id === match[1]));
    const found = from.plates.find((pl) => pl.id === match[1]);
    Object.assign(found, body);
    if (body.project_id && body.project_id !== from.id) {
      from.plates = from.plates.filter((pl) => pl !== found);
      projects.find((p) => p.id === body.project_id).plates.push(found);
    }
    return response({ ok: true });
  }
  match = url.match(/^\/api\/projects\/(p\d)\/file-plates$/);
  if (match) return response({ added: (body.plates || [1, 2, 3]).length, skipped: 0 }, 201);
  if (url === '/api/files/f1/plates')
    return response({
      plates: [
        { index: 1, title: 'Plate 1 – <b>tray</b>', minutes: 136, picture: true },
        { index: 2, title: 'Plate 2', minutes: 10, picture: false },
        { index: 3, title: 'Plate 3', minutes: null, picture: false },
      ],
    });
  if (url === '/api/files/f1/print-time')
    return response({
      minutes: 136,
      plate: 1,
      plates: [
        { index: 1, minutes: 136 },
        { index: 2, minutes: 10 },
      ],
    });
  if (/^\/api\/files\/f\d\/print-time$/.test(url)) return response({ minutes: null, plate: null, plates: [] });
  if (url === '/api/models/m1/details') return response({ files: [] });
  if (url === '/api/models/m1/prints') return response([]);
  if (url === '/api/models/m1/source-import') return response({});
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
  // The checklist comes first; the columns are one click away and remembered.
  assert.equal($('#project-lists').hidden, false);
  assert.equal($('#board-columns').hidden, true);
  $('[data-board-view="board"]').click();
  assert.equal($('#board-columns').hidden, false);
  assert.equal($('#project-lists').innerHTML, '');
  assert.equal(w.localStorage.getItem('forma-projects-view'), 'board');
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

  // ---------- Dialogs ----------
  // New project: name plus a swatch; the next unused color is preselected.
  $('#board-new-project').click();
  assert.equal($('#project-dialog').open, true);
  assert.equal($$('#project-swatches input[name=color]').length, 10);
  assert.equal($('#project-swatches input:checked').value, '#e09a2c');
  assert.equal($('#project-swatches [data-color="#2f9e94"]').style.getPropertyValue('--project-color'), '#2f9e94');
  $('#project-form').elements.name.value = 'Shelf';
  $('#project-swatches input[value="#2f9e94"]').checked = true;
  submit($('#project-form'));
  await settle();
  assert.deepEqual(last('POST', /^\/api\/projects$/).body, { name: 'Shelf', color: '#2f9e94' });
  assert.equal($('#project-dialog').open, false);
  assert.match($('#board-chips').textContent, /Shelf/);
  // Edit project: rename, recolor and archive.
  $('[data-edit-project="p1"]').click();
  assert.equal($('#project-form').elements.name.value, 'Desk set');
  assert.equal($('#project-swatches input:checked').value, RED);
  assert.equal($('#delete-project').hidden, false);
  $('#project-form').elements.name.value = 'Desk set v2';
  $('#project-swatches input[value="#6a6fd1"]').checked = true;
  submit($('#project-form'));
  await settle();
  assert.deepEqual(last('PATCH', /^\/api\/projects\/p1$/).body, { name: 'Desk set v2', color: '#6a6fd1', archived: false });
  // Deleting a project asks first and names its plate count.
  $('[data-edit-project="p1"]').click();
  w.confirm = (message) => {
    confirmed.push(message);
    return false;
  };
  $('#delete-project').click();
  await settle();
  assert.match(confirmed.pop(), /Delete “Desk set v2” and its 3 plates/);
  assert.equal(last('DELETE', /projects/), undefined);
  w.confirm = (message) => {
    confirmed.push(message);
    return true;
  };
  $('#project-dialog').close();

  // New plate: picking a sliced 3MF pre-fills the print time.
  $('[data-add-plate="p2"][data-stage="Queued"]').click();
  assert.equal($('#plate-dialog').open, true);
  assert.equal($('#plate-project').value, 'p2');
  assert.equal($('#plate-stage').value, 'Queued');
  change($('#plate-stage'), 'Ready');
  assert.deepEqual(
    [...$('#plate-printer').options].map((o) => o.textContent),
    ['No printer', 'Bambu X1C', 'Prusa MK4']
  );
  $('#plate-form').elements.title.value = 'Plate 3 – drawer';
  $('#plate-model-search').value = 'desk';
  $('#plate-model-search').dispatchEvent(new w.Event('input'));
  assert.deepEqual(
    [...$('#plate-model').options].map((o) => o.textContent),
    ['No model', 'Desk tray']
  );
  change($('#plate-model'), 'm1');
  // Only that model's model files, never its photos.
  assert.deepEqual(
    [...$('#plate-file').options].map((o) => o.textContent),
    ['Any file', 'tray.3mf', 'tray-lid.stl']
  );
  change($('#plate-file'), 'f1');
  await settle();
  assert.equal($('#plate-hours').value, '2');
  assert.equal($('#plate-minutes').value, '16');
  assert.match($('#plate-file-hint').textContent, /sliced file/);
  // A multi-plate 3MF offers every plate; one card for just one of them is still possible.
  assert.equal($('#plate-pick').hidden, false);
  assert.equal($('#plate-title-row').hidden, true);
  $('#plate-separate').click();
  assert.equal($('#plate-pick-list').hidden, true);
  assert.equal($('#plate-title-row').hidden, false);
  assert.equal($('#plate-slice-row').hidden, false);
  change($('#plate-slice'), '2');
  assert.equal($('#plate-hours').value, '');
  assert.equal($('#plate-minutes').value, '10');
  change($('#plate-printer'), 'pr2');
  $('#plate-hours').value = '1';
  $('#plate-form').elements.notes.value = 'Matte PLA';
  submit($('#plate-form'));
  await settle();
  assert.deepEqual(last('POST', /^\/api\/projects\/p2\/plates$/).body, {
    title: 'Plate 3 – drawer',
    model_id: 'm1',
    file_id: 'f1',
    printer_id: 'pr2',
    print_minutes: 70,
    copies: 1,
    stage: 'Ready',
    notes: 'Matte PLA',
  });
  assert.equal($('#plate-dialog').open, false);
  assert.deepEqual(titles('Ready'), ['Plate 3 – drawer']);
  // An STL has no estimate: the time stays as typed.
  $('[data-edit-plate="b"]').click();
  assert.equal($('#plate-hours').value, '');
  assert.equal($('#plate-minutes').value, '45');
  assert.equal($('#delete-plate').hidden, false);
  change($('#plate-model'), 'm2');
  await settle();
  assert.equal($('#plate-file').value, 'f3');
  assert.equal($('#plate-minutes').value, '45');
  assert.equal($('#plate-slice-row').hidden, true);
  change($('#plate-project'), 'p2');
  submit($('#plate-form'));
  await settle();
  assert.deepEqual(last('PATCH', /^\/api\/plates\/b$/).body, {
    title: 'Plate 2 – lid',
    model_id: 'm2',
    file_id: 'f3',
    printer_id: 'pr2',
    print_minutes: 45,
    copies: 1,
    stage: 'Queued',
    notes: '',
    project_id: 'p2',
  });
  // Bad minutes never reach the server.
  $('[data-edit-plate="b"]').click();
  $('#plate-minutes').value = '75';
  const before = requests.length;
  submit($('#plate-form'));
  await settle();
  assert.equal(requests.length, before);
  assert.match($('#plate-message').textContent, /0–59 minutes/);
  $('#plate-dialog').close();

  // From a model page, "Add to project" opens a plate linked to that model.
  $('[data-view="all"]').click();
  await settle();
  $('[data-open="m2"]').click();
  await settle();
  assert.equal($('#add-to-project').textContent, 'Add to project');
  $('#add-to-project').click();
  await settle();
  assert.equal($('#plate-dialog').open, true);
  assert.equal($('#plate-model').value, 'm2');
  assert.equal($('#plate-file').value, 'f3');
  assert.equal($('#plate-form').elements.title.value, 'Garden <b>stake</b>');
  change($('#plate-project'), 'p3');
  submit($('#plate-form'));
  await settle();
  const added = last('POST', /^\/api\/projects\/p3\/plates$/).body;
  assert.equal(added.model_id, 'm2');
  assert.equal(added.file_id, 'f3');
  assert.equal(added.stage, 'Backlog');
  assert.equal(added.print_minutes, null);

  // ---------- Moving and filters ----------
  $('#projects-button').click();
  await settle();
  // The Move to… menu offers the other columns and PATCHes the chosen stage.
  const menu = $('[data-move-plate="a"]');
  assert.deepEqual(
    [...menu.options].map((o) => o.value),
    ['', 'Backlog', 'Ready', 'Printing', 'Done', 'Failed']
  );
  change(menu, 'Printing');
  await settle();
  assert.deepEqual(last('PATCH', /^\/api\/plates\/a$/).body, { stage: 'Printing' });
  assert.deepEqual(titles('Printing'), ['Plate 1 – tray']);
  // Drag and drop: onto an empty column appends; onto a card of the same project takes its place.
  const drag = (card, onto) => {
    const data = new Map(),
      dataTransfer = { setData: (k, v) => data.set(k, v), getData: (k) => data.get(k), effectAllowed: '', dropEffect: '' };
    const fire = (el, type) => {
      const event = new w.Event(type, { bubbles: true, cancelable: true });
      event.dataTransfer = dataTransfer;
      el.dispatchEvent(event);
      return event;
    };
    fire(card, 'dragstart');
    assert.ok(card.classList.contains('dragging'));
    assert.equal(fire(onto, 'dragover').defaultPrevented, true);
    fire(onto, 'drop');
    fire(card, 'dragend');
  };
  drag($('[data-plate="e"]'), column('Failed').querySelector('.column-body'));
  await settle();
  assert.deepEqual(last('PATCH', /^\/api\/plates\/e$/).body, { stage: 'Failed' });
  // Queued in p2 is now: d (0), b (1). Drop b onto d to put it first.
  projects.find((p) => p.id === 'p2').plates.find((pl) => pl.id === 'b').position = 1;
  $('#projects-button').click();
  await settle();
  drag($('[data-plate="b"]'), $('[data-plate="d"] .plate-title'));
  await settle();
  assert.deepEqual(last('PATCH', /^\/api\/plates\/b$/).body, { stage: 'Queued', position: 0 });
  // Filters: a project chip shows one project; the printer filter hides the rest.
  const visible = () => $$('#board-columns .plate-card').map((c) => c.dataset.plate).sort();
  assert.deepEqual(visible(), ['a', 'b', 'c', 'd', 'e', 'new0', 'new2']);
  $('[data-board-project="p2"]').click();
  assert.deepEqual(visible(), ['b', 'd', 'e', 'new2']);
  assert.equal($('[data-board-project="p2"]').getAttribute('aria-pressed'), 'true');
  assert.equal($$('#board-columns .project-group:not([data-group-project="p2"])').length, 0);
  change($('#board-printer'), 'pr2');
  assert.deepEqual(visible(), ['b', 'new2']);
  assert.equal(column('Queued').querySelector('.column-total').textContent, '1 plate · 45m');
  $('[data-board-project=""]').click();
  assert.deepEqual(visible(), ['b', 'new2']);
  change($('#board-printer'), 'none');
  assert.deepEqual(visible(), ['c', 'd', 'e', 'new0']);
  change($('#board-printer'), '');
  assert.deepEqual(visible(), ['a', 'b', 'c', 'd', 'e', 'new0', 'new2']);

  // ---------- Checklist ----------
  projects = [
    {
      id: 'p1',
      name: 'Lamp <i>set</i>',
      color: RED,
      position: 0,
      archived: false,
      plates: [
        // Out of order on purpose: columns order plates by stage, the checklist by plate number.
        plate('k3', 'p1', 'Plate 3', 'Ready', 0, { model_id: 'm1', model_title: 'Desk tray', file_id: 'f1', file_plate: 3, print_minutes: 90 }),
        plate('k1', 'p1', 'Plate 1 – base', 'Done', 0, {
          model_id: 'm1',
          model_title: 'Desk tray',
          file_id: 'f1',
          file_plate: 1,
          print_minutes: 60,
          printed: { at: '2026-12-26T12:00:00+00:00', printer: 'H2D <x>' },
        }),
        plate('k2', 'p1', 'Plate 2', 'Printing', 0, { model_id: 'm1', model_title: 'Desk tray', file_id: 'f1', file_plate: 2, print_minutes: 30, live_percent: 42 }),
        plate('k4', 'p1', 'Plate 4', 'Failed', 0, { model_id: 'm1', model_title: 'Desk tray', file_id: 'f1', file_plate: 4 }),
      ],
    },
    {
      id: 'p2',
      name: 'Garden',
      color: BLUE,
      position: 1,
      archived: false,
      plates: [plate('w', 'p2', 'Whole file', 'Done', 0, { model_id: 'm1', model_title: 'Desk tray', file_plates: 3, source_file_id: 'f1' })],
    },
    { id: 'p3', name: 'Empty', color: BLUE, position: 2, archived: false, plates: [] },
  ];
  $('#projects-button').click();
  await settle();
  $('[data-board-view="checklist"]').click();
  const list = (id) => $(`[data-project-list="${id}"]`),
    tile = (id) => $(`[data-tile="${id}"]`);
  assert.equal($('#board-columns').innerHTML, '');
  assert.equal(list('p1').querySelector('.project-count').textContent, '1 of 4 printed · 2h to go');
  assert.equal(list('p1').querySelector('[data-done]').style.width, '25%');
  assert.deepEqual(
    [...list('p1').querySelectorAll('.plate-title')].map((b) => b.textContent),
    ['Plate 1 – base', 'Plate 2', 'Plate 3', 'Plate 4']
  );
  assert.match(tile('k1').querySelector('.tile-state').textContent, /^Printed Dec 26 · H2D <x>$/);
  assert.equal(tile('k2').querySelector('.tile-state').textContent, 'Printing · 42%');
  assert.equal(tile('k3').querySelector('.tile-state').textContent, 'Not printed');
  assert.equal(tile('k4').querySelector('.tile-state').textContent, 'Failed · print again');
  assert.equal(tile('k3').querySelector('img').getAttribute('src'), '/api/files/f1/plates/3/picture');
  assert.equal($('#project-lists i:not(.project-dot)'), null);
  assert.equal(list('p2').querySelector('.project-count').textContent, 'Printed');
  assert.ok(list('p2').classList.contains('is-complete'));
  assert.equal(list('p3').querySelector('.project-count').textContent, 'No plates yet');
  assert.equal($('#board-chips [data-board-project="p1"]').style.getPropertyValue('--project-color'), RED);
  // Ticking and unticking.
  const box = (id) => $(`[data-check-plate="${id}"]`);
  assert.equal(box('k3').getAttribute('aria-checked'), 'false');
  box('k3').click();
  await settle();
  assert.deepEqual(last('PATCH', /plates\/k3$/).body, { stage: 'Done' });
  assert.equal(box('k3').getAttribute('aria-checked'), 'true');
  assert.equal(list('p1').querySelector('.project-count').textContent, '2 of 4 printed · 30m to go');
  box('k1').click();
  await settle();
  assert.deepEqual(last('PATCH', /plates\/k1$/).body, { stage: 'Ready' });
  // Several copies: a count with − and +, and totals that count every copy.
  const k2 = projects[0].plates.find((pl) => pl.id === 'k2');
  Object.assign(k2, { copies: 4, copies_done: 1, stage: 'Ready', live_percent: null });
  $('#projects-button').click();
  await settle();
  const counts = () => [...tile('k2').querySelectorAll('.copy-count button')].map((b) => b.disabled);
  assert.equal(tile('k3').querySelector('.copy-count'), null);
  assert.equal(tile('k2').querySelector('.copy-count span').textContent, '1 of 4');
  assert.equal(tile('k2').querySelector('.tile-state').textContent, '3 left to print');
  assert.equal(tile('k2').querySelector('.plate-meta').textContent, '30m each');
  assert.equal(list('p1').querySelector('.project-count').textContent, '2 of 7 printed · 2h 30m to go');
  assert.deepEqual(counts(), [false, false]);
  tile('k2').querySelector('[data-count="1"]').click();
  await settle();
  assert.deepEqual(last('PATCH', /plates\/k2$/).body, { count: 1 });
  assert.equal(w.document.activeElement.dataset.count, '1');
  Object.assign(k2, { stage: 'Done' });
  $('#projects-button').click();
  await settle();
  assert.equal(tile('k2').querySelector('.copy-count span').textContent, '4 of 4');
  assert.equal(tile('k2').querySelector('.tile-state').textContent, 'All printed');
  assert.deepEqual(counts(), [false, true]);
  $('[data-edit-plate="k2"]').click();
  assert.equal($('#plate-copies').value, '4');
  $('#plate-dialog').close();
  // A card for a whole file can be split into its plates.
  assert.match(tile('w').textContent, /This file has 3 plates/);
  $('[data-split-plate="w"]').click();
  await settle();
  assert.deepEqual(last('POST', /p2\/file-plates$/).body, { file_id: 'f1', replace: 'w' });
  // Adding a multi-plate file: each plate is offered, those already here are not added twice.
  list('p1').querySelector('[data-add-plate]').click();
  change($('#plate-model'), 'm1');
  await settle();
  assert.equal($('#plate-file').value, 'f1'); // The only 3MF among the model's files.
  assert.equal($('#plate-pick-heading').textContent, 'This file has 3 plates');
  const picks = () => $$('#plate-pick-list input[type=checkbox]').map((i) => [i.value, i.checked, i.disabled]);
  assert.deepEqual(picks(), [
    ['1', false, true],
    ['2', false, true],
    ['3', false, true],
  ]);
  submit($('#plate-form'));
  await settle();
  assert.match($('#plate-message').textContent, /at least one plate/);
  change($('#plate-project'), 'p3');
  assert.deepEqual(picks().map((x) => x[1]), [true, true, true]);
  assert.equal($('#plate-pick-list b'), null);
  $('#plate-pick-list input[type=checkbox][value="2"]').checked = false;
  $('[data-copies="3"]').value = '4';
  change($('#plate-printer'), 'pr1');
  submit($('#plate-form'));
  await settle();
  assert.deepEqual(last('POST', /p3\/file-plates$/).body, {
    file_id: 'f1',
    plates: [1, 3],
    copies: { 1: 1, 3: 4 },
    printer_id: 'pr1',
    stage: 'Ready',
    notes: '',
  });
  assert.equal($('#plate-dialog').open, false);
  // Editing one plate never offers the picker.
  $('[data-edit-plate="k2"]').click();
  await settle();
  assert.equal($('#plate-pick').hidden, true);
  assert.equal($('#plate-title-row').hidden, false);
  $('#plate-dialog').close();

  assert.deepEqual(errors, []);
  console.log(
    'PASS: project board columns, grouping by project, card details, column totals, escaping, empty state, project and plate dialogs, print-time prefill, Add to project, Move to menu, drag and drop, project and printer filters.'
  );
  dom.window.close();
})().catch((e) => {
  console.error(e);
  dom.window.close();
  process.exitCode = 1;
});
