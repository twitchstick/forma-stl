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
// quiet: a refresh nobody asked for, which leaves the page alone when nothing changed.
async function loadBoard({ quiet = false } = {}) {
  const load = ++boardLoad;
  try {
    const [projects, printers] = await Promise.all([
      api('/api/projects' + (boardArchived ? '?archived=1' : '')),
      api('/api/printers'),
    ]);
    if (load !== boardLoad) return;
    const same = JSON.stringify([projects, printers]) === JSON.stringify([boardProjects, boardPrinters]);
    boardProjects = projects;
    boardPrinters = printers;
    $('#board-message').hidden = true;
    if (quiet && same) return;
    renderBoard();
  } catch (error) {
    $('#board-message').textContent = 'Could not load your projects. ' + error.message;
    $('#board-message').hidden = false;
  }
}
function openBoard({ push = true } = {}) {
  if (typeof modelPageId !== 'undefined' && modelPageId) leaveModelPage({ replace: true });
  if (typeof closePrinters === 'function') closePrinters();
  if (typeof closeHistory === 'function') closeHistory();
  if (typeof closeFilament === 'function') closeFilament();
  if (typeof closeStats === 'function') closeStats();
  if (push && location.pathname !== '/projects') history.pushState({ projects: true }, '', '/projects');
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
  libraryTitle();
}
// The plate's own picture from its 3MF, or the model's cover when there is none.
function plateThumb(plate) {
  if (plate.file_plate && plate.file_id)
    return `<img class="plate-thumb" src="/api/files/${escapeHTML(plate.file_id)}/plates/${Number(plate.file_plate)}/picture" alt="" loading="lazy">`;
  const m = plate.model_id && models.find((x) => x.id === plate.model_id);
  if (!m) return '';
  if (m.cover_id) return `<img class="plate-thumb" src="/api/files/${m.cover_id}" alt="" loading="lazy">`;
  if (canPreview(m)) return `<img class="plate-thumb" data-thumbnail="/api/models/${m.id}/thumbnail" alt="">`;
  return '';
}
// Copies of a plate: how many are printed, and the time every remaining one takes.
const plateDone = (pl) => pl.stage === 'Done';
const copiesPrinted = (pl) => (plateDone(pl) ? pl.copies : pl.copies_done);
const copiesLeft = (pl) => pl.copies - copiesPrinted(pl);
const eachTime = (pl) => pl.print_minutes && formatMinutes(pl.print_minutes) + (pl.copies > 1 ? ' each' : '');
const sum = (items, value) => items.reduce((n, item) => n + value(item), 0);
function plateCard(plate, project) {
  const meta = [plate.copies > 1 && `${copiesPrinted(plate)} of ${plate.copies} printed`, plate.printer_name, eachTime(plate)]
    .filter(Boolean)
    .join(' · ');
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

// ---------- Checklist: every plate of every project, printed or not ----------
let boardView = 'checklist';
try {
  if (localStorage.getItem('forma-projects-view') === 'board') boardView = 'board';
} catch {}
function plateState(pl) {
  const several = pl.copies > 1;
  if (plateDone(pl)) {
    if (!pl.printed) return ['done', several ? 'All printed' : 'Printed'];
    const day = new Date(pl.printed.at).toLocaleDateString([], { month: 'short', day: 'numeric' });
    return ['done', `${several ? 'All printed' : 'Printed'} ${day} · ${pl.printed.printer}`];
  }
  if (pl.stage === 'Printing') return ['printing', pl.live_percent == null ? 'Printing' : `Printing · ${pl.live_percent}%`];
  if (pl.stage === 'Failed') return ['failed', several ? 'Last one failed · print again' : 'Failed · print again'];
  if (pl.stage === 'Queued') return ['todo', 'Queued'];
  return ['todo', pl.copies_done ? `${copiesLeft(pl)} left to print` : 'Not printed'];
}
function plateTile(pl) {
  const [key, label] = plateState(pl),
    done = key === 'done',
    title = escapeHTML(pl.title),
    id = escapeHTML(pl.id);
  const extra = done ? '' : [eachTime(pl), pl.printer_name].filter(Boolean).join(' · '),
    printed = copiesPrinted(pl),
    all = pl.copies > 1 ? 'all copies printed' : 'printed';
  const counter =
    pl.copies > 1
      ? `<div class="copy-count" role="group" aria-label="Copies of ${title} printed"><button data-count="-1" data-count-plate="${id}" aria-label="One fewer printed" ${printed ? '' : 'disabled'}>−</button><span>${printed} of ${Number(pl.copies)}</span><button data-count="1" data-count-plate="${id}" aria-label="One more printed" ${done ? 'disabled' : ''}>+</button></div>`
      : '';
  return (
    `<li class="plate-tile is-${key}" data-tile="${id}"><button class="plate-check" role="checkbox" aria-checked="${done}" data-check-plate="${id}" aria-label="${title}: ${all}" title="${done ? 'Mark as not printed' : 'Mark as ' + all}"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="m5 12.5 4.5 4.5L19 7.5"/></svg></button>` +
    `<div class="tile-picture">${plateThumb(pl)}</div><div class="tile-main"><button class="plate-title" data-edit-plate="${id}">${title}</button><small class="tile-state">${escapeHTML(label)}</small>${extra ? `<small class="plate-meta">${escapeHTML(extra)}</small>` : ''}` +
    counter +
    (pl.file_plates > 1
      ? `<button class="tile-split" data-split-plate="${id}">This file has ${Number(pl.file_plates)} plates. Track each one</button>`
      : '') +
    '</div></li>'
  );
}
function projectList(project) {
  const plates = project.plates.filter(visiblePlate),
    total = sum(plates, (pl) => pl.copies),
    done = sum(plates, copiesPrinted),
    left = total - done,
    minutes = sum(plates, (pl) => copiesLeft(pl) * (pl.print_minutes || 0)),
    id = escapeHTML(project.id);
  // Plates stay in the order the slicer shows them, under their model; printing one never moves it.
  const groups = new Map();
  for (const pl of [...plates].sort((a, b) => a.created_at.localeCompare(b.created_at))) {
    const key = pl.model_id || '';
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(pl);
  }
  const lists = [...groups].map(([model, items]) => {
    const files = [...new Set(items.map((pl) => pl.file_id || ''))];
    items.sort((a, b) => files.indexOf(a.file_id || '') - files.indexOf(b.file_id || '') || (a.file_plate || 0) - (b.file_plate || 0));
    const heading = model
      ? `<a href="/models/${escapeHTML(model)}" data-open="${escapeHTML(model)}">${escapeHTML(items[0].model_title || 'Model')}</a>`
      : groups.size > 1
        ? 'Other plates'
        : '';
    const count = groups.size > 1 ? `<span>${sum(items, copiesPrinted)} of ${sum(items, (pl) => pl.copies)}</span>` : '';
    return (heading ? `<h4 class="tile-heading">${heading}${count}</h4>` : '') + `<ul class="plate-tiles">${items.map(plateTile).join('')}</ul>`;
  });
  let summary = 'No plates yet';
  if (plates.length)
    summary = left
      ? `${done} of ${total} printed` + (minutes ? ` · ${formatMinutes(minutes)} to go` : '')
      : total === 1
        ? 'Printed'
        : `All ${total} plates printed`;
  return (
    `<section class="project-list${plates.length && !left ? ' is-complete' : ''}" data-project-list="${id}" data-color="${escapeHTML(project.color)}">` +
    `<header><button class="project-name" data-edit-project="${id}" title="Edit project"><i class="project-dot"></i>${escapeHTML(project.name)}</button><span class="project-count">${escapeHTML(summary)}</span><button class="button secondary" data-add-plate="${id}" data-stage="Ready" aria-label="Add plates to ${escapeHTML(project.name)}">Add plates</button></header>` +
    (plates.length
      ? `<div class="project-progress" role="progressbar" aria-label="Plates printed in ${escapeHTML(project.name)}" aria-valuemin="0" aria-valuemax="${total}" aria-valuenow="${done}"><span data-done="${(100 * done) / total}"></span></div>`
      : '') +
    lists.join('') +
    '</section>'
  );
}
function finishBoard(root) {
  // A plate without a picture in its file simply shows none.
  root.querySelectorAll('.plate-thumb[src*="/plates/"]').forEach((img) => (img.onerror = () => img.remove()));
  paintColors($('#board'));
  loadThumbnails(root);
}
function renderChecklist(shown) {
  const root = $('#project-lists');
  root.innerHTML = shown.map(projectList).join('');
  root.querySelectorAll('[data-done]').forEach((el) => (el.style.width = el.dataset.done + '%'));
  finishBoard(root);
}
async function togglePlate(id) {
  const plate = findPlate(id);
  if (!plate) return;
  await movePlate(id, plateDone(plate) ? 'Ready' : 'Done');
  $$('[data-check-plate]')
    .find((b) => b.dataset.checkPlate === id)
    ?.focus();
}
// One copy more or fewer. The server counts, so a print finishing meanwhile is not lost.
async function countCopy(id, count) {
  try {
    await api('/api/plates/' + id, { method: 'PATCH', body: JSON.stringify({ count }) });
  } catch (error) {
    notify(error.message);
  }
  await loadBoard();
  const buttons = $$('[data-count-plate]').filter((b) => b.dataset.countPlate === id && !b.disabled);
  (buttons.find((b) => Number(b.dataset.count) === count) || buttons[0])?.focus();
}
async function splitPlate(id) {
  const plate = findPlate(id);
  if (!plate) return;
  try {
    const result = await api('/api/projects/' + plate.project_id + '/file-plates', {
      method: 'POST',
      body: JSON.stringify({ file_id: plate.source_file_id, replace: plate.id }),
    });
    await loadBoard();
    notify(`${plural(result.added, 'plate')} added. Tick the ones you’ve already printed.`);
  } catch (error) {
    notify(error.message);
  }
}
$('.view-toggle').addEventListener('click', (e) => {
  const button = e.target.closest('[data-board-view]');
  if (!button) return;
  boardView = button.dataset.boardView;
  try {
    localStorage.setItem('forma-projects-view', boardView);
  } catch {}
  renderBoard();
});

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
  const checklist = boardView === 'checklist';
  $$('[data-board-view]').forEach((b) => b.setAttribute('aria-pressed', String(b.dataset.boardView === boardView)));
  $('#board-columns').hidden = empty || checklist;
  $('#project-lists').hidden = empty || !checklist;
  $('.board-filters').hidden = empty;
  if (empty) {
    $('#board-columns').innerHTML = $('#project-lists').innerHTML = '';
    return;
  }
  const shown = boardProjects.filter((p) => !boardProject || p.id === boardProject);
  // Only the view on screen is drawn, so pictures are not loaded twice.
  if (checklist) {
    $('#board-columns').innerHTML = '';
    renderChecklist(shown);
    return;
  }
  $('#project-lists').innerHTML = '';
  $('#board-columns').innerHTML = PLATE_STAGES.map((stage) => {
    let count = 0,
      minutes = 0;
    const groups = shown
      .map((project) => {
        const plates = project.plates.filter((pl) => pl.stage === stage && visiblePlate(pl));
        if (!plates.length) return '';
        count += plates.length;
        minutes += sum(plates, (pl) => (plateDone(pl) ? pl.copies : copiesLeft(pl)) * (pl.print_minutes || 0));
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
  finishBoard($('#board-columns'));
}
$('#projects-button').onclick = () => openBoard();
function boardRoute() {
  if (/^\/projects\/?$/.test(location.pathname)) openBoard({ push: false });
  else closeBoard();
}
window.addEventListener('popstate', boardRoute);
// Plates move by themselves while printers work, so look again now and then, but never
// under the owner's hands: not mid-drag, with a dialog open or a menu in use.
setInterval(() => {
  if (!boardOpen() || document.visibilityState === 'hidden' || draggedPlate) return;
  if ($$('dialog').some((d) => d.open) || document.activeElement?.closest('#board select')) return;
  loadBoard({ quiet: true });
}, 20000);
// Library views, collections and saved views all leave the board.
document.addEventListener(
  'click',
  (e) => {
    if (!boardOpen() || !e.target.closest('[data-view], [data-collection], [data-saved-view], .brand')) return;
    closeBoard();
    if (location.pathname.startsWith('/projects')) history.pushState({}, '', '/');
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

// ---------- Project and plate dialogs ----------
let editingProjectId = null,
  editingPlateId = null,
  afterProjectSave = null,
  printTimeRequest = 0,
  slicedPlates = [],
  filePlates = [];
$('#project-swatches').insertAdjacentHTML(
  'beforeend',
  PROJECT_COLORS.map(
    ([color, name]) =>
      `<label class="swatch" title="${name}"><input type="radio" name="color" value="${color}" aria-label="${name}" required><span data-color="${color}"></span></label>`
  ).join('')
);
paintColors($('#project-swatches'));
function openProjectDialog(id = null, then = null) {
  const project = boardProjects.find((p) => p.id === id),
    form = $('#project-form');
  editingProjectId = project ? project.id : null;
  afterProjectSave = then;
  form.reset();
  form.elements.name.value = project ? project.name : '';
  // New projects take the next unused color so groups stay easy to tell apart.
  const used = new Set(boardProjects.map((p) => p.color));
  const color = project ? project.color : (PROJECT_COLORS.find(([c]) => !used.has(c)) || PROJECT_COLORS[0])[0];
  form.querySelectorAll('input[name=color]').forEach((input) => (input.checked = input.value === color));
  form.elements.archived.checked = Boolean(project?.archived);
  $('#project-archive-row').hidden = !project;
  $('#delete-project').hidden = !project;
  $('#project-heading').textContent = project ? 'Edit project' : 'New project';
  $('#save-project').textContent = project ? 'Save project' : 'Create project';
  $('#project-message').textContent = '';
  $('#project-dialog').showModal();
}
$('#project-form').onsubmit = async (e) => {
  e.preventDefault();
  const form = e.currentTarget,
    button = $('#save-project');
  const payload = { name: form.elements.name.value, color: form.querySelector('input[name=color]:checked')?.value };
  if (editingProjectId) payload.archived = form.elements.archived.checked;
  button.disabled = true;
  try {
    const result = await api('/api/projects' + (editingProjectId ? '/' + editingProjectId : ''), {
      method: editingProjectId ? 'PATCH' : 'POST',
      body: JSON.stringify(payload),
    });
    $('#project-dialog').close();
    await loadBoard();
    const then = afterProjectSave;
    afterProjectSave = null;
    notify(editingProjectId ? 'Project saved.' : 'Project created.');
    if (then) then(result.id || editingProjectId);
  } catch (error) {
    $('#project-message').textContent = error.message;
  } finally {
    button.disabled = false;
  }
};
$('#delete-project').onclick = async () => {
  const project = boardProjects.find((p) => p.id === editingProjectId);
  if (!project) return;
  const count = project.plates.length;
  if (!confirm(`Delete “${project.name}” and its ${plural(count, 'plate')}? This can’t be undone.`)) return;
  try {
    await api('/api/projects/' + project.id, { method: 'DELETE' });
    $('#project-dialog').close();
    await loadBoard();
    notify('Project deleted.');
  } catch (error) {
    $('#project-message').textContent = error.message;
  }
};
function fillModelOptions(selected = '') {
  const query = $('#plate-model-search').value.toLocaleLowerCase().trim();
  const matches = models.filter((m) => !query || m.title.toLocaleLowerCase().includes(query)).slice(0, 100);
  const current = selected && models.find((m) => m.id === selected);
  if (current && !matches.includes(current)) matches.unshift(current);
  $('#plate-model').innerHTML =
    '<option value="">No model</option>' +
    matches.map((m) => `<option value="${escapeHTML(m.id)}">${escapeHTML(m.title)}</option>`).join('');
  $('#plate-model').value = current ? selected : '';
}
function fillFileOptions(modelId, selected = '') {
  const m = models.find((x) => x.id === modelId);
  const files = m ? m.files.filter((f) => f.kind === 'model') : [];
  $('#plate-file').innerHTML =
    `<option value="">${files.length ? 'Any file' : 'No file'}</option>` +
    files.map((f) => `<option value="${escapeHTML(f.id)}">${escapeHTML(f.name)}</option>`).join('');
  $('#plate-file').value = files.some((f) => f.id === selected) ? selected : '';
  $('#plate-file').disabled = !files.length;
}
function setTime(minutes) {
  $('#plate-hours').value = Math.floor((minutes || 0) / 60) || '';
  $('#plate-minutes').value = (minutes || 0) % 60 || '';
}
function showSlicedPlates(selected) {
  $('#plate-slice-row').hidden = slicedPlates.length < 2;
  $('#plate-slice').innerHTML = slicedPlates
    .map((p) => `<option value="${p.index}">Plate ${p.index} · ${formatMinutes(p.minutes)}</option>`)
    .join('');
  if (selected) $('#plate-slice').value = String(selected);
}
// A 3MF with several plates: choose which to add, each as its own card.
const addingSeparately = () => !editingPlateId && filePlates.length > 1 && $('#plate-separate').checked;
function showFilePlates() {
  const several = !editingPlateId && filePlates.length > 1,
    separate = addingSeparately(),
    fileId = $('#plate-file').value;
  const have = new Set(
    (boardProjects.find((p) => p.id === $('#plate-project').value)?.plates || [])
      .filter((pl) => pl.file_id === fileId && pl.file_plate)
      .map((pl) => pl.file_plate)
  );
  $('#plate-pick').hidden = !several;
  $('#plate-pick-heading').textContent = `This file has ${filePlates.length} plates`;
  $('#plate-pick-list').hidden = !separate;
  $('#plate-pick-list').innerHTML = separate
    ? filePlates
        .map((p) => {
          const already = have.has(p.index);
          return `<div class="pick-row"><label class="pick-plate"><input type="checkbox" value="${Number(p.index)}" ${already ? 'disabled' : 'checked'}>${p.picture ? `<img src="/api/files/${escapeHTML(fileId)}/plates/${Number(p.index)}/picture" alt="" loading="lazy">` : '<i></i>'}<span>${escapeHTML(p.title)}<small>${already ? 'Already in this project' : formatMinutes(p.minutes)}</small></span></label>${already ? '' : `<label class="pick-copies">Copies<input type="number" data-copies="${Number(p.index)}" value="1" min="1" max="999" step="1" required inputmode="numeric" aria-label="Copies of ${escapeHTML(p.title)}"></label>`}</div>`;
        })
        .join('')
    : '';
  // Title and time come from the file, plate by plate.
  $('#plate-title-row').hidden = $('#plate-time-row').hidden = $('#plate-copies-row').hidden = separate;
  $('#plate-copies').disabled = separate;
  $('#plate-form').elements.title.required = !separate;
  $('#plate-slice-row').hidden = separate || slicedPlates.length < 2;
  if (!editingPlateId) $('#save-plate').textContent = separate ? 'Add plates' : 'Add plate';
}
// A sliced Bambu Studio or Orca 3MF already knows its print time.
async function prefillPrintTime() {
  const fileId = $('#plate-file').value,
    request = ++printTimeRequest;
  slicedPlates = [];
  filePlates = [];
  showSlicedPlates();
  showFilePlates();
  $('#plate-file-hint').textContent = '';
  if (!fileId) return;
  const name = models.flatMap((m) => m.files).find((f) => f.id === fileId)?.name || '';
  try {
    const [result, inside] = await Promise.all([
      api('/api/files/' + fileId + '/print-time'),
      /\.3mf$/i.test(name) && !editingPlateId ? api('/api/files/' + fileId + '/plates') : { plates: [] },
    ]);
    if (request !== printTimeRequest) return;
    slicedPlates = result.plates || [];
    filePlates = inside.plates;
    showSlicedPlates(result.plate);
    showFilePlates();
    if (result.minutes) {
      setTime(result.minutes);
      $('#plate-file-hint').textContent = 'Print time filled in from the sliced file.';
    }
  } catch {}
}
function openPlateDialog({ plate = null, projectId = '', stage = 'Backlog', modelId = '' } = {}) {
  if (!boardProjects.length) {
    // A plate needs a project; create one first, then carry on.
    openProjectDialog(null, (id) => openPlateDialog({ projectId: id, stage, modelId }));
    return;
  }
  const form = $('#plate-form');
  editingPlateId = plate ? plate.id : null;
  form.reset();
  printTimeRequest++;
  slicedPlates = [];
  filePlates = [];
  showSlicedPlates();
  showFilePlates();
  $('#plate-file-hint').textContent = '';
  $('#plate-project').innerHTML = boardProjects
    .map((p) => `<option value="${escapeHTML(p.id)}">${escapeHTML(p.name)}${p.archived ? ' (archived)' : ''}</option>`)
    .join('');
  $('#plate-project').value = plate ? plate.project_id : projectId || boardProject || boardProjects[0].id;
  $('#plate-stage').innerHTML = PLATE_STAGES.map((s) => `<option>${s}</option>`).join('');
  $('#plate-stage').value = plate ? plate.stage : stage;
  $('#plate-printer').innerHTML =
    '<option value="">No printer</option>' +
    boardPrinters.map((p) => `<option value="${escapeHTML(p.id)}">${escapeHTML(p.name)}</option>`).join('');
  $('#plate-printer').value = plate?.printer_id || '';
  const model = plate ? plate.model_id || '' : modelId;
  $('#plate-model-search').value = '';
  fillModelOptions(model);
  fillFileOptions(model, plate?.file_id || '');
  form.elements.title.value = plate ? plate.title : '';
  if (!plate && modelId) form.elements.title.value = models.find((m) => m.id === modelId)?.title.slice(0, 200) || '';
  setTime(plate?.print_minutes);
  $('#plate-copies').value = plate?.copies || 1;
  form.elements.notes.value = plate?.notes || '';
  $('#plate-heading').textContent = plate ? 'Edit plate' : 'Add plates';
  $('#save-plate').textContent = plate ? 'Save plate' : 'Add plate';
  $('#delete-plate').hidden = !plate;
  $('#plate-message').textContent = '';
  $('#plate-dialog').showModal();
  if (!plate && modelId && pickOnlyFile()) prefillPrintTime();
}
// With one file, or one 3MF among others, there is nothing to choose.
function pickOnlyFile() {
  const options = [...$('#plate-file').options].slice(1),
    projects = options.filter((o) => /\.3mf$/i.test(o.textContent)),
    only = options.length === 1 ? options[0] : projects.length === 1 ? projects[0] : null;
  if (only) $('#plate-file').value = only.value;
  return Boolean(only);
}
$('#plate-separate').onchange = $('#plate-project').onchange = showFilePlates;
$('#plate-model-search').oninput = () => fillModelOptions($('#plate-model').value);
$('#plate-model').onchange = () => {
  fillFileOptions($('#plate-model').value);
  pickOnlyFile();
  prefillPrintTime();
};
$('#plate-file').onchange = prefillPrintTime;
$('#plate-slice').onchange = () => {
  const picked = slicedPlates.find((p) => String(p.index) === $('#plate-slice').value);
  if (picked) setTime(picked.minutes);
};
$('#plate-form').onsubmit = async (e) => {
  e.preventDefault();
  const form = e.currentTarget,
    button = $('#save-plate');
  const hours = Number(form.elements.hours.value || 0),
    mins = Number(form.elements.minutes.value || 0);
  if (!Number.isInteger(hours) || !Number.isInteger(mins) || hours < 0 || mins < 0 || mins > 59) {
    $('#plate-message').textContent = 'Use whole hours and 0–59 minutes.';
    return;
  }
  const payload = {
    title: form.elements.title.value,
    model_id: $('#plate-model').value || null,
    file_id: $('#plate-model').value ? $('#plate-file').value || null : null,
    printer_id: $('#plate-printer').value || null,
    print_minutes: hours * 60 + mins || null,
    copies: Number($('#plate-copies').value),
    stage: $('#plate-stage').value,
    notes: form.elements.notes.value,
  };
  const projectId = $('#plate-project').value,
    separate = addingSeparately(),
    picked = $$('#plate-pick-list input[type=checkbox]:checked').map((input) => Number(input.value));
  if (editingPlateId) payload.project_id = projectId;
  if (separate && !picked.length) {
    $('#plate-message').textContent = 'Choose at least one plate.';
    return;
  }
  button.disabled = true;
  try {
    if (separate) {
      const { added } = await api('/api/projects/' + projectId + '/file-plates', {
        method: 'POST',
        body: JSON.stringify({
          file_id: payload.file_id,
          plates: picked,
          copies: Object.fromEntries(picked.map((n) => [n, Number($(`[data-copies="${n}"]`).value)])),
          printer_id: payload.printer_id,
          stage: payload.stage,
          notes: payload.notes,
        }),
      });
      $('#plate-dialog').close();
      await loadBoard();
      notify(`${plural(added, 'plate')} added to ${boardProjects.find((p) => p.id === projectId)?.name || 'project'}.`);
      return;
    }
    await api(editingPlateId ? '/api/plates/' + editingPlateId : '/api/projects/' + projectId + '/plates', {
      method: editingPlateId ? 'PATCH' : 'POST',
      body: JSON.stringify(payload),
    });
    $('#plate-dialog').close();
    await loadBoard();
    notify(editingPlateId ? 'Plate saved.' : 'Plate added to ' + (boardProjects.find((p) => p.id === projectId)?.name || 'project') + '.');
  } catch (error) {
    $('#plate-message').textContent = error.message;
  } finally {
    button.disabled = false;
  }
};
$('#delete-plate').onclick = async () => {
  if (!editingPlateId || !confirm('Remove this plate from the board? The model and its files are kept.')) return;
  try {
    await api('/api/plates/' + editingPlateId, { method: 'DELETE' });
    $('#plate-dialog').close();
    await loadBoard();
    notify('Plate removed.');
  } catch (error) {
    $('#plate-message').textContent = error.message;
  }
};
const findPlate = (id) => boardProjects.flatMap((p) => p.plates).find((pl) => pl.id === id);
$('#board-new-project').onclick = $('#board-empty-new').onclick = () => openProjectDialog();
$('#board-new-plate').onclick = () => openPlateDialog({ stage: 'Ready' });
function boardClick(e) {
  const check = e.target.closest('[data-check-plate]'),
    split = e.target.closest('[data-split-plate]');
  if (check) return togglePlate(check.dataset.checkPlate);
  const count = e.target.closest('[data-count-plate]');
  if (count) return countCopy(count.dataset.countPlate, Number(count.dataset.count));
  if (split) return splitPlate(split.dataset.splitPlate);
  const editPlate = e.target.closest('[data-edit-plate]'),
    editProject = e.target.closest('[data-edit-project]'),
    add = e.target.closest('[data-add-plate]');
  if (editPlate) openPlateDialog({ plate: findPlate(editPlate.dataset.editPlate) });
  if (editProject) openProjectDialog(editProject.dataset.editProject);
  if (add) openPlateDialog({ projectId: add.dataset.addPlate, stage: add.dataset.stage });
}
$('#board-columns').addEventListener('click', boardClick);
$('#project-lists').addEventListener('click', boardClick);
// From a model page: a new plate already linked to the model.
function addToProjectButton(m) {
  const actions = $('#detail-content .detail-actions');
  if (!actions || $('#add-to-project')) return;
  const button = document.createElement('button');
  button.className = 'button secondary';
  button.id = 'add-to-project';
  button.textContent = 'Add to project';
  button.onclick = async () => {
    // Fresh projects and printers, so the dialog never offers a deleted one.
    await loadBoard();
    openPlateDialog({ modelId: m.id });
  };
  actions.insertBefore(button, $('#edit-model'));
}

// ---------- Moving cards and filters ----------
async function movePlate(id, stage, position) {
  const body = { stage };
  if (position !== undefined) body.position = position;
  try {
    await api('/api/plates/' + id, { method: 'PATCH', body: JSON.stringify(body) });
  } catch (error) {
    notify(error.message);
  }
  await loadBoard();
}
// Works everywhere, including phones where drag and drop is unavailable.
$('#board-columns').addEventListener('change', (e) => {
  const select = e.target.closest('[data-move-plate]');
  if (select && select.value) movePlate(select.dataset.movePlate, select.value);
});
let draggedPlate = null;
$('#board-columns').addEventListener('dragstart', (e) => {
  const card = e.target.closest?.('.plate-card');
  if (!card) return;
  draggedPlate = card.dataset.plate;
  card.classList.add('dragging');
  if (e.dataTransfer) {
    e.dataTransfer.effectAllowed = 'move';
    e.dataTransfer.setData('text/plain', draggedPlate);
  }
});
$('#board-columns').addEventListener('dragend', () => {
  draggedPlate = null;
  $$('#board-columns .dragging').forEach((el) => el.classList.remove('dragging'));
  $$('#board-columns .drop-target').forEach((el) => el.classList.remove('drop-target'));
});
$('#board-columns').addEventListener('dragover', (e) => {
  const body = e.target.closest?.('[data-drop-stage]');
  if (!body || !draggedPlate) return;
  e.preventDefault();
  if (e.dataTransfer) e.dataTransfer.dropEffect = 'move';
  $$('#board-columns .drop-target').forEach((el) => el !== body && el.classList.remove('drop-target'));
  body.classList.add('drop-target');
});
$('#board-columns').addEventListener('dragleave', (e) => {
  const body = e.target.closest?.('[data-drop-stage]');
  if (body && !body.contains(e.relatedTarget)) body.classList.remove('drop-target');
});
$('#board-columns').addEventListener('drop', (e) => {
  const body = e.target.closest?.('[data-drop-stage]');
  const plate = draggedPlate && findPlate(draggedPlate);
  draggedPlate = null;
  if (!body || !plate) return;
  e.preventDefault();
  body.classList.remove('drop-target');
  const stage = body.dataset.dropStage,
    target = findPlate(e.target.closest('.plate-card')?.dataset.plate);
  // Dropped on a card of the same project: take its place. Otherwise go to the end.
  if (target && target.id !== plate.id && target.project_id === plate.project_id) {
    const order = boardProjects
      .find((p) => p.id === plate.project_id)
      .plates.filter((pl) => pl.stage === stage && pl.id !== plate.id)
      .sort((a, b) => a.position - b.position);
    return movePlate(plate.id, stage, order.indexOf(target));
  }
  if (stage !== plate.stage) movePlate(plate.id, stage);
});
$('#board-chips').addEventListener('click', (e) => {
  const chip = e.target.closest('[data-board-project]');
  if (!chip) return;
  boardProject = chip.dataset.boardProject;
  renderBoard();
});
$('#board-printer').onchange = (e) => {
  boardPrinter = e.target.value;
  renderBoard();
};

// A bookmarked or refreshed board opens straight away.
if (location.pathname.startsWith('/projects')) queueMicrotask(boardRoute);
