'use strict';
// Project board: one card per plate, grouped under its project, in one column per stage.
const PLATE_STAGES = ['Backlog', 'Ready', 'Queued', 'Printing', 'Done', 'Failed'];
// Must match PROJECT_COLORS in projects.py. Labels only, chosen to read in light and dark themes.
const PROJECT_COLORS = [
  ['#d9583b', 'Red'],
  ['#e09a2c', 'Amber'],
  ['#b4a22a', 'Olive'],
  ['#4f9d5d', 'Green'],
  ['#2f9e94', 'Teal'],
  ['#3d86c9', 'Blue'],
  ['#6a6fd1', 'Indigo'],
  ['#9c62c4', 'Purple'],
  ['#cf5a94', 'Pink'],
  ['#8a7d70', 'Stone'],
];
let boardProjects = [],
  boardPrinters = [],
  boardProject = '',
  boardPrinter = '',
  boardArchived = false,
  boardLoad = 0;
const boardOpen = () => document.body.classList.contains('viewing-board');
function formatMinutes(total) {
  if (!total) return '';
  const h = Math.floor(total / 60),
    m = total % 60;
  return h ? (m ? `${h}h ${m}m` : `${h}h`) : `${m}m`;
}
const plural = (n, word) => n + ' ' + word + (n === 1 ? '' : 's');
// Inline style attributes are blocked by the page's security policy; set colors through the DOM.
function paintColors(root) {
  root.querySelectorAll('[data-color]').forEach((el) => el.style.setProperty('--project-color', el.dataset.color));
}
async function loadBoard() {
  const load = ++boardLoad;
  try {
    const [projects, printers] = await Promise.all([
      api('/api/projects' + (boardArchived ? '?archived=1' : '')),
      api('/api/printers'),
    ]);
    if (load !== boardLoad) return;
    boardProjects = projects;
    boardPrinters = printers;
    $('#board-message').hidden = true;
    renderBoard();
  } catch (error) {
    $('#board-message').textContent = 'Could not load your projects. ' + error.message;
    $('#board-message').hidden = false;
  }
}
function openBoard() {
  if (typeof modelPageId !== 'undefined' && modelPageId) leaveModelPage({ replace: true });
  document.body.classList.add('viewing-board');
  $('#board').hidden = false;
  $('#projects-button').classList.add('active');
  $$('.nav-item[data-view]').forEach((b) => b.classList.remove('active'));
  document.title = 'Projects · Forma';
  window.scrollTo(0, 0);
  return loadBoard();
}
function closeBoard() {
  if (!boardOpen()) return;
  document.body.classList.remove('viewing-board');
  $('#board').hidden = true;
  $('#projects-button').classList.remove('active');
}
function plateThumb(plate) {
  const m = plate.model_id && models.find((x) => x.id === plate.model_id);
  if (!m) return '';
  if (m.cover_id) return `<img class="plate-thumb" src="/api/files/${m.cover_id}" alt="" loading="lazy">`;
  if (canPreview(m)) return `<img class="plate-thumb" data-thumbnail="/api/models/${m.id}/thumbnail" alt="">`;
  return '';
}
function plateCard(plate, project) {
  const meta = [plate.printer_name, formatMinutes(plate.print_minutes)].filter(Boolean).join(' · ');
  const moves = PLATE_STAGES.filter((s) => s !== plate.stage)
    .map((s) => `<option value="${s}">${s}</option>`)
    .join('');
  return (
    `<article class="plate-card" draggable="true" data-plate="${escapeHTML(plate.id)}" data-color="${escapeHTML(project.color)}">` +
    plateThumb(plate) +
    `<div class="plate-main"><button class="plate-title" data-edit-plate="${escapeHTML(plate.id)}">${escapeHTML(plate.title)}</button>` +
    (meta ? `<small class="plate-meta">${escapeHTML(meta)}</small>` : '') +
    (plate.model_id && plate.model_title
      ? `<a class="plate-model" href="/models/${escapeHTML(plate.model_id)}" data-open="${escapeHTML(plate.model_id)}">${escapeHTML(plate.model_title)}</a>`
      : '') +
    `<select class="move-select" data-move-plate="${escapeHTML(plate.id)}" aria-label="Move ${escapeHTML(plate.title)} to another column"><option value="">Move to…</option>${moves}</select>` +
    `</div></article>`
  );
}
function visiblePlate(plate) {
  if (!boardPrinter) return true;
  return boardPrinter === 'none' ? !plate.printer_id : plate.printer_id === boardPrinter;
}
function renderBoard() {
  const active = boardProjects.filter((p) => !p.archived);
  $('#projects-count').textContent = active.length || '';
  if (boardProject && !boardProjects.some((p) => p.id === boardProject)) boardProject = '';
  if (boardPrinter && boardPrinter !== 'none' && !boardPrinters.some((p) => p.id === boardPrinter)) boardPrinter = '';
  $('#board-chips').innerHTML =
    `<button class="tag-filter ${boardProject ? '' : 'active'}" data-board-project="">All projects</button>` +
    boardProjects
      .map(
        (p) =>
          `<button class="tag-filter project-chip ${boardProject === p.id ? 'active' : ''} ${p.archived ? 'is-archived' : ''}" data-board-project="${escapeHTML(p.id)}" data-color="${escapeHTML(p.color)}" aria-pressed="${boardProject === p.id}"><i class="project-dot"></i>${escapeHTML(p.name)}</button>`
      )
      .join('');
  $('#board-printer').innerHTML =
    '<option value="">All printers</option><option value="none">No printer</option>' +
    boardPrinters.map((p) => `<option value="${escapeHTML(p.id)}">${escapeHTML(p.name)}</option>`).join('');
  $('#board-printer').value = boardPrinter;
  const empty = !boardProjects.length;
  $('#board-empty').hidden = !empty;
  $('#board-columns').hidden = empty;
  $('.board-filters').hidden = empty;
  if (empty) {
    $('#board-columns').innerHTML = '';
    return;
  }
  const shown = boardProjects.filter((p) => !boardProject || p.id === boardProject);
  $('#board-columns').innerHTML = PLATE_STAGES.map((stage) => {
    let count = 0,
      minutes = 0;
    const groups = shown
      .map((project) => {
        const plates = project.plates.filter((pl) => pl.stage === stage && visiblePlate(pl));
        if (!plates.length) return '';
        count += plates.length;
        minutes += plates.reduce((n, pl) => n + (pl.print_minutes || 0), 0);
        return (
          `<div class="project-group" data-group-project="${escapeHTML(project.id)}" data-color="${escapeHTML(project.color)}"><div class="group-heading"><button class="group-name" data-edit-project="${escapeHTML(project.id)}" title="Edit project"><i class="project-dot"></i>${escapeHTML(project.name)}</button><button class="group-add" data-add-plate="${escapeHTML(project.id)}" data-stage="${stage}" aria-label="Add a plate to ${escapeHTML(project.name)} in ${stage}">+</button></div>` +
          plates.map((pl) => plateCard(pl, project)).join('') +
          '</div>'
        );
      })
      .join('');
    const total = [plural(count, 'plate'), formatMinutes(minutes)].filter(Boolean).join(' · ');
    return `<section class="board-column" data-stage="${stage}"><header class="column-heading"><h3>${stage}</h3><span class="column-total">${total}</span></header><div class="column-body" data-drop-stage="${stage}">${groups || '<p class="column-empty">No plates</p>'}</div></section>`;
  }).join('');
  paintColors($('#board'));
  loadThumbnails($('#board-columns'));
}
$('#projects-button').onclick = openBoard;
// Library views, collections and saved views all leave the board.
document.addEventListener(
  'click',
  (e) => {
    if (e.target.closest('[data-view], [data-collection], [data-saved-view], .brand')) closeBoard();
  },
  true
);
$('#board-archived').onchange = (e) => {
  boardArchived = e.target.checked;
  loadBoard();
};
// The sidebar shows how many projects are open.
api('/api/projects')
  .then((projects) => {
    if (!boardLoad) $('#projects-count').textContent = projects.length || '';
  })
  .catch(() => {});
