'use strict';
let savedViews = [],
  printerProfiles = [],
  editingViewId = null,
  editingPrinterId = null,
  logModelId = null,
  detailsGeneration = 0;
function captureViewRules() {
  return {
    search: $('#search').value,
    tag: activeTag,
    source: $('#source-filter').value,
    status: $('#status-filter').value,
    view,
    collection: activeCollection,
    sort: $('#sort').value,
    list_mode: listMode,
  };
}
async function loadSavedViews() {
  savedViews = await api('/api/saved-views');
  renderSavedViews();
}
function renderSavedViews() {
  const rows =
    savedViews
      .map(
        (v) =>
          `<div class="saved-view-row"><button class="collection-item" data-saved-view="${v.id}">${escapeHTML(v.name)}</button><button class="text-button" data-rename-view="${v.id}" aria-label="Rename ${escapeHTML(v.name)}">✎</button><button class="text-button" data-delete-view="${v.id}" aria-label="Delete ${escapeHTML(v.name)}">×</button></div>`
      )
      .join('') || '<p class="collection-empty">Save filters you use often</p>';
  $('#saved-views').innerHTML = rows;
  $('#saved-views-manager').innerHTML = rows;
}
function openSaveView(id = null) {
  editingViewId = id;
  const form = $('#saved-view-form');
  form.reset();
  form.elements.name.value = savedViews.find((v) => v.id === id)?.name || '';
  $('#saved-view-heading').textContent = id ? 'Rename saved view' : 'Save current filters';
  $('#saved-view-message').textContent = '';
  $('#saved-view-dialog').showModal();
}
$('#save-view').onclick = $('#save-view-mobile').onclick = () => openSaveView();
$('#saved-view-form').onsubmit = async (e) => {
  e.preventDefault();
  const b = e.submitter;
  b.disabled = true;
  try {
    const name = e.currentTarget.elements.name.value;
    await api('/api/saved-views' + (editingViewId ? '/' + editingViewId : ''), {
      method: editingViewId ? 'PATCH' : 'POST',
      body: JSON.stringify({ name, rules: captureViewRules() }),
    });
    await loadSavedViews();
    $('#saved-view-dialog').close();
    notify('Saved view ready.');
  } catch (error) {
    $('#saved-view-message').textContent = error.message;
  } finally {
    b.disabled = false;
  }
};
document.addEventListener('click', async (e) => {
  const apply = e.target.closest('[data-saved-view]'),
    rename = e.target.closest('[data-rename-view]'),
    remove = e.target.closest('[data-delete-view]');
  if (apply) {
    const saved = savedViews.find((v) => v.id === apply.dataset.savedView);
    if (!saved) return;
    const r = saved.rules;
    view = r.view;
    activeCollection = r.collection;
    activeTag = r.tag;
    $('#search').value = r.search;
    $('#status-filter').value = r.status;
    $('#sort').value = r.sort;
    listMode = r.list_mode;
    if (![...$('#source-filter').options].some((o) => o.value === r.source))
      $('#source-filter').add(new Option(r.source, r.source));
    $('#source-filter').value = r.source;
    $('#grid-view').classList.toggle('selected', !listMode);
    $('#list-view').classList.toggle('selected', listMode);
    $$('.nav-item[data-view]').forEach((b) => b.classList.toggle('active', b.dataset.view === view));
    render();
    if ($('#saved-views-dialog').open) $('#saved-views-dialog').close();
    notify('Viewing ' + saved.name);
  }
  if (rename) openSaveView(rename.dataset.renameView);
  if (remove) {
    try {
      await api('/api/saved-views/' + remove.dataset.deleteView, { method: 'DELETE' });
      await loadSavedViews();
      notify('Saved view removed.');
    } catch (error) {
      notify(error.message);
    }
  }
});
function clearPrinterForm() {
  editingPrinterId = null;
  $('#printer-form').reset();
  $('#printer-form-heading').textContent = 'Add a printer';
  $('#printer-message').textContent = '';
  showConnectionFields(null);
}
// Live status connection. The access code is write-only: the server only says whether one is saved.
function showConnectionFields(p) {
  const form = $('#printer-form'),
    // A saved code belongs to the kind of printer it was entered for.
    saved = Boolean(p?.has_access_code && p.conn_kind === form.elements.conn_kind.value);
  const kind = form.elements.conn_kind.value,
    u1 = kind === 'moonraker';
  $('#printer-conn-fields').hidden = !kind;
  $$('#printer-conn-fields [data-conn-only]').forEach((el) => (el.hidden = el.dataset.connOnly !== kind));
  $('#printer-code-label').textContent = u1 ? 'API key (optional)' : 'Access code';
  $('#printer-clear-code-label').textContent = u1 ? 'Forget the saved API key' : 'Forget the saved access code';
  $('#printer-code-saved').hidden = !saved;
  $('#printer-clear-code-row').hidden = !saved;
  form.elements.access_code.placeholder = saved ? '•••••••• saved' : u1 ? 'Only if you set one up' : 'From the printer’s screen';
  $('#printer-test-result').textContent = '';
  $('#printer-test-result').dataset.result = '';
}
$('#printer-conn-kind').onchange = () => {
  showConnectionFields(printerProfiles.find((p) => p.id === editingPrinterId));
  if ($('#printer-conn-kind').value && !editingPrinterId) $('#printer-form').elements.conn_enabled.checked = true;
};
function connectionText(p) {
  if (!p.conn_kind) return '';
  return 'Live status: ' + (p.conn_kind === 'moonraker' ? 'Snapmaker U1' : 'Bambu Lab LAN') + (p.host ? ' · ' + p.host : '') + (p.conn_enabled ? '' : ' · off');
}
function editPrinterProfile(p) {
  editingPrinterId = p.id;
  const form = $('#printer-form');
  form.reset();
  for (const k of ['name', 'width', 'depth', 'height', 'nozzle', 'notes', 'slicer', 'preset', 'conn_kind', 'host', 'serial'])
    if (form.elements[k]) form.elements[k].value = p[k] ?? '';
  form.elements.conn_enabled.checked = Boolean(p.conn_enabled);
  form.elements.access_code.value = '';
  showConnectionFields(p);
  $('#printer-form-heading').textContent = 'Edit ' + p.name;
  $('#printer-message').textContent = '';
}
async function openPrinters(editId = null) {
  try {
    printerProfiles = await api('/api/printers');
    renderPrinters();
    clearPrinterForm();
    if (typeof loadPrinterPresetPicker === 'function') await loadPrinterPresetPicker();
    $('#printers-dialog').showModal();
    const p = editId && printerProfiles.find((x) => x.id === editId);
    if (p) {
      editPrinterProfile(p);
      if (!p.conn_kind) {
        $('#printer-conn-kind').value = p.preset === 'u1' || /snapmaker|\bu1\b/i.test(p.name) ? 'moonraker' : 'bambu';
        $('#printer-conn-kind').onchange();
        $('#printer-form').elements.conn_enabled.checked = true;
      }
      $('#printer-form').scrollIntoView({ behavior: 'smooth' });
    }
  } catch (e) {
    notify(e.message);
  }
}
$('#printer-test').onclick = async () => {
  const form = $('#printer-form'),
    button = $('#printer-test'),
    out = $('#printer-test-result');
  button.disabled = true;
  out.dataset.result = 'testing';
  out.textContent = 'Testing… this takes up to 10 seconds.';
  try {
    const result = await api('/api/printers/test', {
      method: 'POST',
      body: JSON.stringify({
        id: editingPrinterId || undefined,
        conn_kind: form.elements.conn_kind.value,
        host: form.elements.host.value,
        serial: form.elements.serial.value,
        access_code: form.elements.access_code.value,
      }),
    });
    out.dataset.result = result.result;
    out.textContent =
      ({ online: 'Online · ', auth_failed: form.elements.conn_kind.value === 'moonraker' ? 'API key needed · ' : 'Access code refused · ', unreachable: 'Unreachable · ', no_data: 'No status · ' }[
        result.result
      ] || '') + result.message;
  } catch (error) {
    out.dataset.result = 'error';
    out.textContent = error.message;
  } finally {
    button.disabled = false;
  }
};
function renderPrinters() {
  $('#printers-list').innerHTML =
    printerProfiles
      .map(
        (p) =>
          `<div class="settings-card"><div class="printer-title"><h3>${escapeHTML(p.name)}</h3><div><button class="text-button" data-edit-printer="${p.id}">Edit</button><button class="danger-button" data-delete-printer="${p.id}">Remove</button></div></div><p>${p.width} × ${p.depth} × ${p.height} mm${p.nozzle ? ' · ' + p.nozzle + ' mm nozzle' : ''}</p>${p.slicer ? `<small>Preferred slicer: ${escapeHTML(p.slicer === 'bambu' ? 'Bambu Studio' : 'Snapmaker Orca')}</small>` : ''}${connectionText(p) ? `<small class="printer-connection-summary">${escapeHTML(connectionText(p))}</small>` : ''}${p.notes ? `<p class="hint">${escapeHTML(p.notes)}</p>` : ''}</div>`
      )
      .join('') ||
    '<p class="hint">No printers yet. Enter the usable dimensions from your printer’s specifications.</p>';
  $$('[data-edit-printer]').forEach(
    (b) =>
      (b.onclick = () => {
        editPrinterProfile(printerProfiles.find((p) => p.id === b.dataset.editPrinter));
        $('#printer-form').scrollIntoView({ behavior: 'smooth' });
      })
  );
  $$('[data-delete-printer]').forEach(
    (b) =>
      (b.onclick = async () => {
        if (!confirm('Remove this printer profile? Existing print logs will keep its recorded name.')) return;
        try {
          await api('/api/printers/' + b.dataset.deletePrinter, { method: 'DELETE' });
          printerProfiles = await api('/api/printers');
          renderPrinters();
          clearPrinterForm();
          document.dispatchEvent(new Event('forma:printers-changed'));
        } catch (e) {
          $('#printer-message').textContent = e.message;
        }
      })
  );
}
$('#printers-button').onclick = openPrinters;
$('#printer-cancel').onclick = clearPrinterForm;
$('#printer-form').onsubmit = async (e) => {
  e.preventDefault();
  const form = e.currentTarget,
    p = Object.fromEntries(new FormData(form)),
    b = e.submitter;
  // Checkboxes are sent as true/false; a blank access code keeps the saved one.
  p.conn_enabled = form.elements.conn_enabled.checked;
  p.clear_access_code = form.elements.clear_access_code.checked;
  if (!p.access_code) delete p.access_code;
  b.disabled = true;
  try {
    await api('/api/printers' + (editingPrinterId ? '/' + editingPrinterId : ''), {
      method: editingPrinterId ? 'PATCH' : 'POST',
      body: JSON.stringify(p),
    });
    printerProfiles = await api('/api/printers');
    renderPrinters();
    clearPrinterForm();
    document.dispatchEvent(new Event('forma:printers-changed'));
    notify('Printer saved.');
  } catch (error) {
    $('#printer-message').textContent = error.message;
  } finally {
    b.disabled = false;
  }
};
function sizeText(d) {
  return d.map((n) => Number(n.toFixed(2))).join(' × ') + ' mm';
}
function fitText(dim, p) {
  if (!dim || !p) return '';
  const [x, y, z] = dim,
    xy = x <= p.width && y <= p.depth,
    rotated = y <= p.width && x <= p.depth;
  if (z <= p.height && (xy || rotated))
    return xy ? 'Within build volume' : 'Within build volume after a 90° turn on the plate';
  return 'Exceeds the entered build volume in this orientation';
}
async function loadCatalogDetails(id) {
  const generation = ++detailsGeneration,
    m = models.find((m) => m.id === id);
  if (!m) return;
  const body = $('#detail-content .detail-body');
  let mount = document.createElement('section');
  mount.id = 'catalog-model-details';
  mount.innerHTML = '<h3>Print details</h3><p class="hint">Reading model measurements…</p>';
  body.insertBefore(mount, body.querySelector('.file-heading'));
  let logMount = document.createElement('section');
  logMount.id = 'catalog-print-history';
  logMount.innerHTML = '<h3>Print history</h3><p class="hint">Loading print history…</p>';
  body.insertBefore(logMount, body.querySelector('.detail-end'));
  // Print history remains usable while a large mesh is being analyzed.
  loadPrintHistory(id, logMount, generation);
  try {
    const [details, printers] = await Promise.all([api('/api/models/' + id + '/details'), api('/api/printers')]);
    if (generation !== detailsGeneration || !mount.isConnected) return;
    printerProfiles = printers;
    mount.innerHTML = `<h3>Print details</h3>${printers.length ? `<label>Check build volume<select id="fit-printer"><option value="">Choose a printer</option>${printers.map((p) => `<option value="${p.id}">${escapeHTML(p.name)} · ${p.width} × ${p.depth} × ${p.height} mm</option>`).join('')}</select></label>` : '<p class="hint">Add a printer in Settings › My printers to check whether this fits.</p>'}<p id="fit-printer-notes" class="hint"></p>${
      details.files
        .map(
          (f) =>
            `<div class="file-inspection"><div class="printer-title"><strong>${escapeHTML(f.variant_label || f.name)}</strong><small>${bytes(f.size)}</small></div><small>${escapeHTML(f.name)}</small><form data-variant-file="${f.id}" class="variant-form"><input aria-label="Variant label for ${escapeHTML(f.name)}" name="label" maxlength="150" placeholder="Variant label, e.g. 0.4 mm nozzle · lid" value="${escapeHTML(f.variant_label)}"><button class="button secondary" type="submit">Save label</button></form>${f.error ? `<p class="hint">${escapeHTML(f.error)}</p>` : ''}${f.entries
              .map(
                (entry, i) =>
                  `<div class="measurement"><strong>${escapeHTML(entry.name)}</strong>${entry.dimensions_mm ? `<p>${sizeText(entry.dimensions_mm)}</p><p class="fit-result" data-fit-file="${f.id}" data-fit-entry="${i}"></p>` : ''}${entry.note ? `<small>${escapeHTML(entry.note)}</small>` : ''}${entry.error ? `<p class="hint">${escapeHTML(entry.error)}</p>` : ''}${
                    Object.keys(entry.settings).length
                      ? `<details><summary>Embedded print settings · ${Object.keys(entry.settings).length}</summary><dl class="print-settings">${Object.entries(
                          entry.settings
                        )
                          .map(([k, v]) => `<dt>${escapeHTML(k.replaceAll('_', ' '))}</dt><dd>${escapeHTML(v)}</dd>`)
                          .join('')}</dl></details>`
                      : ''
                  }</div>`
              )
              .join('')}</div>`
        )
        .join('') || '<p class="hint">Attach model files to see dimensions, variants, and embedded print settings.</p>'
    }`;
    const fit = $('#fit-printer');
    if (fit)
      fit.onchange = () => {
        const p = printerProfiles.find((p) => p.id === fit.value);
        $('#fit-printer-notes').textContent = p?.notes || '';
        mount.querySelectorAll('[data-fit-file]').forEach((el) => {
          const file = details.files.find((f) => f.id === el.dataset.fitFile);
          el.textContent = fitText(file.entries[Number(el.dataset.fitEntry)].dimensions_mm, p);
        });
      };
    mount.querySelectorAll('[data-variant-file]').forEach(
      (form) =>
        (form.onsubmit = async (e) => {
          e.preventDefault();
          const b = e.submitter;
          b.disabled = true;
          try {
            await api('/api/files/' + form.dataset.variantFile + '/label', {
              method: 'PATCH',
              body: JSON.stringify({ label: form.elements.label.value }),
            });
            form.closest('.file-inspection').querySelector('.printer-title strong').textContent =
              form.elements.label.value.trim() || details.files.find((f) => f.id === form.dataset.variantFile).name;
            notify('Variant label saved.');
          } catch (error) {
            notify(error.message);
          } finally {
            b.disabled = false;
          }
        })
    );
  } catch (error) {
    if (generation === detailsGeneration && mount.isConnected)
      mount.innerHTML = '<h3>Print details</h3><p class="hint">' + escapeHTML(error.message) + '</p>';
  }
}
async function loadPrintHistory(id, mount, generation) {
  try {
    const logs = await api('/api/models/' + id + '/prints');
    if (generation !== detailsGeneration || !mount.isConnected) return;
    mount.innerHTML = `<div class="printer-title"><h3>Print history · ${logs.length}</h3><button class="button secondary" id="record-print">Record a print</button></div>${logs.map((log) => `<article class="print-log-entry">${log.photo_id ? `<img src="/api/files/${log.photo_id}" alt="Finished print" loading="lazy">` : log.job_photo ? `<img src="/api/print-jobs/${log.job_id}/photo" alt="Last camera picture of this print" loading="lazy">` : ''}<div><strong>${escapeHTML(log.result)} · ${escapeHTML(log.printed_on)}</strong><small>${escapeHTML([log.printer_name, log.filament].filter(Boolean).join(' · '))}</small>${log.settings ? `<p>${escapeHTML(log.settings)}</p>` : ''}${log.notes ? `<p>${escapeHTML(log.notes)}</p>` : ''}<button class="danger-button" data-delete-log="${log.id}">Remove entry</button></div></article>`).join('') || '<p class="hint">Keep a record of filament, settings, results, and your finished-print photos. Each attempt stays separate.</p>'}`;
    $('#record-print').onclick = () => openPrintLog(id);
    mount.querySelectorAll('[data-delete-log]').forEach(
      (b) =>
        (b.onclick = async () => {
          if (!confirm('Remove this print history entry? Model files and photos will be kept.')) return;
          try {
            await api('/api/models/' + id + '/prints/' + b.dataset.deleteLog, { method: 'DELETE' });
            loadPrintHistory(id, mount, generation);
          } catch (e) {
            notify(e.message);
          }
        })
    );
  } catch (error) {
    if (mount.isConnected) mount.innerHTML = '<p class="hint">' + escapeHTML(error.message) + '</p>';
  }
}
async function openPrintLog(id) {
  try {
    printerProfiles = await api('/api/printers');
    const m = models.find((m) => m.id === id);
    if (!m) return;
    logModelId = id;
    $('#print-log-form').reset();
    const date = new Date();
    $('#print-log-form').elements.printed_on.value = [
      date.getFullYear(),
      String(date.getMonth() + 1).padStart(2, '0'),
      String(date.getDate()).padStart(2, '0'),
    ].join('-');
    $('#log-printer').innerHTML =
      '<option value="">Not recorded</option>' +
      printerProfiles.map((p) => `<option value="${p.id}">${escapeHTML(p.name)}</option>`).join('');
    $('#log-photo').innerHTML =
      '<option value="">No photo</option>' +
      m.files
        .filter((f) => f.kind === 'image')
        .map((f) => `<option value="${f.id}">${escapeHTML(f.name)}</option>`)
        .join('');
    $('#print-log-message').textContent = '';
    $('#print-log-dialog').showModal();
  } catch (e) {
    notify(e.message);
  }
}
$('#print-log-form').onsubmit = async (e) => {
  e.preventDefault();
  const b = e.submitter;
  b.disabled = true;
  try {
    await api('/api/models/' + logModelId + '/prints', {
      method: 'POST',
      body: JSON.stringify(Object.fromEntries(new FormData(e.currentTarget))),
    });
    $('#print-log-dialog').close();
    const mount = $('#catalog-print-history');
    if (mount) await loadPrintHistory(logModelId, mount, detailsGeneration);
    notify('Print recorded.');
  } catch (error) {
    $('#print-log-message').textContent = error.message;
  } finally {
    b.disabled = false;
  }
};
loadSavedViews().catch((e) => notify('Saved views: ' + e.message));
