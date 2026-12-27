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
function openBoard({ push = true } = {}) {
  if (typeof modelPageId !== 'undefined' && modelPageId) leaveModelPage({ replace: true });
  if (typeof closePrinters === 'function') closePrinters();
  if (typeof closeHistory === 'function') closeHistory();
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
  if ($$('dialog').some((d) => d.open) || $('#board').contains(document.activeElement)) return;
  loadBoard();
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
  slicedPlates = [];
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
// A sliced Bambu Studio or Orca 3MF already knows its print time.
async function prefillPrintTime() {
  const fileId = $('#plate-file').value,
    request = ++printTimeRequest;
  slicedPlates = [];
  showSlicedPlates();
  $('#plate-file-hint').textContent = '';
  if (!fileId) return;
  try {
    const result = await api('/api/files/' + fileId + '/print-time');
    if (request !== printTimeRequest) return;
    slicedPlates = result.plates || [];
    showSlicedPlates(result.plate);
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
  slicedPlates = [];
  showSlicedPlates();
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
  form.elements.notes.value = plate?.notes || '';
  $('#plate-heading').textContent = plate ? 'Edit plate' : 'Add a plate';
  $('#save-plate').textContent = plate ? 'Save plate' : 'Add plate';
  $('#delete-plate').hidden = !plate;
  $('#plate-message').textContent = '';
  $('#plate-dialog').showModal();
  // A new plate for a model with one file can fill in its time straight away.
  if (!plate && modelId && $('#plate-file').options.length === 2) {
    $('#plate-file').selectedIndex = 1;
    prefillPrintTime();
  }
}
$('#plate-model-search').oninput = () => fillModelOptions($('#plate-model').value);
$('#plate-model').onchange = () => {
  fillFileOptions($('#plate-model').value);
  if ($('#plate-file').options.length === 2) $('#plate-file').selectedIndex = 1;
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
    stage: $('#plate-stage').value,
    notes: form.elements.notes.value,
  };
  const projectId = $('#plate-project').value;
  if (editingPlateId) payload.project_id = projectId;
  button.disabled = true;
  try {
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
$('#board-new-plate').onclick = () => openPlateDialog();
$('#board-columns').addEventListener('click', (e) => {
  const editPlate = e.target.closest('[data-edit-plate]'),
    editProject = e.target.closest('[data-edit-project]'),
    add = e.target.closest('[data-add-plate]');
  if (editPlate) openPlateDialog({ plate: findPlate(editPlate.dataset.editPlate) });
  if (editProject) openProjectDialog(editProject.dataset.editProject);
  if (add) openPlateDialog({ projectId: add.dataset.addPlate, stage: add.dataset.stage });
});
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
