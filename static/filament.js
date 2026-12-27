'use strict';
// Filament: every spool, what is loaded in which printer, and what each print used, at /filament.
let filament = { spools: [], printers: [], attention: [], settings: {}, recent: {} },
  filamentLoad = 0,
  editingSpool = null, // the spool in the form, or null while adding
  usageJob = null;
const filamentOpen = () => document.body.classList.contains('viewing-filament');

// ---------- Opening and leaving ----------
function openFilament({ push = true } = {}) {
  if (modelPageId) leaveModelPage({ replace: true });
  closeBoard();
  closePrinters();
  closeHistory();
  document.body.classList.add('viewing-filament');
  $('#filament').hidden = false;
  $('#filament-nav').classList.add('active');
  $$('.nav-item[data-view]').forEach((b) => b.classList.remove('active'));
  if (push && location.pathname !== '/filament') history.pushState({ filament: true }, '', '/filament');
  document.title = 'Filament · Forma';
  window.scrollTo(0, 0);
  return loadFilament();
}
function closeFilament() {
  if (!filamentOpen()) return;
  filamentLoad++;
  document.body.classList.remove('viewing-filament');
  $('#filament').hidden = true;
  $('#filament-nav').classList.remove('active');
  libraryTitle();
}
function filamentRoute() {
  if (/^\/filament\/?$/.test(location.pathname)) openFilament({ push: false });
  else closeFilament();
}
$('#filament-nav').onclick = () => openFilament();
window.addEventListener('popstate', filamentRoute);
document.addEventListener(
  'click',
  (e) => {
    if (!filamentOpen() || !e.target.closest('[data-view], [data-collection], [data-saved-view]')) return;
    closeFilament();
    if (location.pathname.startsWith('/filament')) history.pushState({}, '', '/');
  },
  true
);

// ---------- Loading ----------
async function fetchFilament() {
  filament = await api('/api/filament');
  return filament;
}
async function loadFilament() {
  const load = ++filamentLoad;
  try {
    const result = await api('/api/filament');
    if (load !== filamentLoad || !filamentOpen()) return;
    filament = result;
    $('#filament-message').hidden = true;
    renderFilament();
  } catch (error) {
    if (load !== filamentLoad) return;
    $('#filament-message').textContent = 'Could not load your filament. ' + error.message;
    $('#filament-message').hidden = false;
  }
}
setInterval(() => {
  if (!filamentOpen() || modelPageId || document.visibilityState === 'hidden' || $$('dialog').some((d) => d.open))
    return;
  // Never under the owner's hands.
  if (!$('#filament').contains(document.activeElement)) loadFilament();
}, 15000);

// ---------- Drawing ----------
const spoolDot = (color) => `<i class="spool-dot"${color ? ` data-swatch="${escapeHTML(color)}"` : ''}></i>`;
const plainSpools = () => filament.spools.filter((s) => !s.finished_at);
const slotOf = (s) => filament.printers.find((p) => p.id === s.printer_id)?.slots.find((x) => x.slot === s.slot);
function whereIs(s) {
  if (!s.printer_id) return 'On the shelf';
  const printer = filament.printers.find((p) => p.id === s.printer_id);
  return printer ? [printer.name, slotOf(s)?.label].filter(Boolean).join(' · ') : 'In a printer';
}
function spoolBar(s) {
  const percent = Math.round((100 * s.left_grams) / s.net_grams);
  return `<div class="spool-bar${s.low ? ' is-low' : ''}"><span data-progress="${percent}"></span></div>`;
}
function spoolCard(s) {
  const id = escapeHTML(s.id),
    details = [
      s.finished_at ? 'Used up' : whereIs(s),
      s.price != null && showMoney(s.price, filament.settings.currency),
    ];
  return (
    `<article class="spool-card${s.finished_at ? ' is-finished' : ''}"><div class="spool-title">${spoolDot(s.color)}<button data-spool="${id}">${escapeHTML(s.label)}</button>${s.low ? '<span class="spool-low">Low</span>' : ''}</div>` +
    `${spoolBar(s)}<p class="spool-left"><strong>${showGrams(s.left_grams)}</strong> of ${showGrams(s.net_grams)}</p>` +
    `<p class="job-meta">${escapeHTML(details.filter(Boolean).join(' · '))}</p></article>`
  );
}
function slotRow(printer, slot) {
  const spools = plainSpools(),
    loaded = spools.find((s) => s.printer_id === printer.id && s.slot === slot.slot),
    same = (s) => s.material.toLowerCase() === slot.material.toLowerCase();
  // Spools of the reported material come first.
  const choices = [...spools].sort((a, b) => same(b) - same(a) || a.label.localeCompare(b.label));
  const reported = slot.empty
    ? 'Empty'
    : [slot.name || slot.material, slot.remaining != null && slot.remaining + '% left'].filter(Boolean).join(' · ');
  const select = `<select data-slot="${escapeHTML(slot.slot)}" data-slot-printer="${escapeHTML(printer.id)}" aria-label="${escapeHTML('Spool in ' + printer.name + ', ' + slot.label)}"><option value="">${loaded ? 'No spool' : 'Which spool?'}</option><option value="new">Add as a new spool…</option>${choices.map((s) => `<option value="${escapeHTML(s.id)}"${s === loaded ? ' selected' : ''}>${escapeHTML(s.label)} · ${showGrams(s.left_grams)}${s.printer_id && s !== loaded ? ' · in ' + escapeHTML(whereIs(s)) : ''}</option>`).join('')}</select>`;
  return `<li class="slot-row">${spoolDot(slot.empty ? '' : slot.color)}<div class="slot-text"><strong>${escapeHTML(slot.label)}</strong><small>${escapeHTML(reported)}</small></div>${select}</li>`;
}
function attentionRow(job) {
  const known = job.usage.reduce((sum, u) => sum + u.grams, 0),
    names = (job.usage.length ? job.usage : job.filaments).map((u) => u.name).filter(Boolean),
    [, state] = JOB_STATES[job.state] || JOB_STATES.unknown,
    problem = known ? `${showGrams(known)} used. Which spool?` : 'Amount not known';
  return `<li class="attention-row"><div class="slot-text"><strong>${escapeHTML(job.name)}</strong><small>${escapeHTML([job.printer_name, state, names.join(', ')].filter(Boolean).join(' · '))}</small><small>${escapeHTML(problem)}</small></div><div class="attention-actions"><button class="button secondary" data-usage="${escapeHTML(job.id)}">Fill in</button><button class="button secondary" data-skip="${escapeHTML(job.id)}">Skip</button></div></li>`;
}
function renderFilament() {
  const spools = plainSpools(),
    { settings, recent } = filament,
    tiles = [
      ['Spools', spools.length],
      ['Filament left', showGrams(spools.reduce((sum, s) => sum + s.left_grams, 0))],
      ['Running low', spools.filter((s) => s.low).length],
      [`Used, ${recent.days} days`, showGrams(recent.grams)],
      ...(recent.cost == null ? [] : [[`Cost, ${recent.days} days`, showMoney(recent.cost, settings.currency)]]),
    ];
  $('#filament-summary').innerHTML = tiles
    .map(([k, v]) => `<div><dt>${k}</dt><dd>${escapeHTML(String(v))}</dd></div>`)
    .join('');
  $('#filament-summary').hidden = !filament.spools.length;
  $('#filament-attention').hidden = !filament.attention.length;
  $('#filament-attention-list').innerHTML = filament.attention.map(attentionRow).join('');
  $('#filament-loaded').hidden = !filament.printers.length;
  $('#filament-printers').innerHTML = filament.printers
    .map(
      (p) =>
        `<div class="slot-group"><h4>${escapeHTML(p.name)}</h4><ul>${
          p.slots
            .filter((s) => !s.empty || spools.some((x) => x.printer_id === p.id && x.slot === s.slot))
            .map((s) => slotRow(p, s))
            .join('') || '<li class="slot-row"><small>Nothing is loaded.</small></li>'
        }</ul></div>`
    )
    .join('');
  const materials = [...new Set(filament.spools.map((s) => s.material))].sort((a, b) => a.localeCompare(b)),
    chosen = $('#spool-material').value;
  $('#spool-material').innerHTML =
    '<option value="">All materials</option>' +
    materials.map((m) => `<option value="${escapeHTML(m)}">${escapeHTML(m)}</option>`).join('');
  $('#spool-material').value = materials.includes(chosen) ? chosen : '';
  renderShelf();
  paintLive($('#filament'));
}
function renderShelf() {
  const words = $('#spool-search').value.toLowerCase().split(/\s+/).filter(Boolean),
    material = $('#spool-material').value,
    show = $('#spool-show').value;
  const shown = filament.spools
    .filter((s) => (show === 'finished' ? s.finished_at : !s.finished_at) && (show !== 'low' || s.low))
    .filter((s) => !material || s.material === material)
    .filter((s) => words.every((w) => `${s.label} ${s.material} ${s.notes}`.toLowerCase().includes(w)))
    .sort((a, b) => a.label.localeCompare(b.label) || a.left_grams - b.left_grams);
  $('#spool-grid').innerHTML = shown.map(spoolCard).join('');
  $('#spool-shelf').hidden = !filament.spools.length;
  $('#filament-empty').hidden = Boolean(filament.spools.length);
  $('#spool-none').hidden = Boolean(shown.length);
  paintLive($('#spool-grid'));
}
$('#spool-search').oninput = $('#spool-material').onchange = $('#spool-show').onchange = renderShelf;
$('#spool-grid').addEventListener('click', (e) => {
  const button = e.target.closest('[data-spool]');
  if (button) openSpool(filament.spools.find((s) => s.id === button.dataset.spool));
});
$('#filament-printers').addEventListener('change', async (e) => {
  const select = e.target.closest('[data-slot]');
  if (!select) return;
  const printer = filament.printers.find((p) => p.id === select.dataset.slotPrinter),
    slot = printer.slots.find((s) => s.slot === select.dataset.slot),
    loaded = plainSpools().find((s) => s.printer_id === printer.id && s.slot === slot.slot);
  if (select.value === 'new') {
    select.value = loaded?.id || '';
    return openSpool(null, { printer, slot });
  }
  const id = select.value || loaded?.id,
    place = select.value ? { printer_id: printer.id, slot: slot.slot } : { printer_id: null, slot: '' };
  try {
    if (id) await api('/api/spools/' + id, { method: 'PATCH', body: JSON.stringify(place) });
  } catch (error) {
    notify(error.message);
  }
  await loadFilament();
});
$('#filament-attention-list').addEventListener('click', async (e) => {
  const fill = e.target.closest('[data-usage]'),
    skip = e.target.closest('[data-skip]');
  if (fill) openUsage(filament.attention.find((j) => j.id === fill.dataset.usage));
  if (!skip) return;
  try {
    await api(`/api/print-jobs/${skip.dataset.skip}/filament`, { method: 'PUT', body: JSON.stringify({ skip: true }) });
  } catch (error) {
    notify(error.message);
  }
  await loadFilament();
});

// ---------- One spool ----------
function fillPlaces(printerId, slotKey) {
  const value = printerId ? printerId + '|' + slotKey : '',
    options = filament.printers.flatMap((p) =>
      p.slots.map(
        (s) => `<option value="${escapeHTML(p.id + '|' + s.slot)}">${escapeHTML(p.name + ' · ' + s.label)}</option>`
      )
    ),
    select = $('#spool-form').elements.place;
  select.innerHTML = '<option value="">On the shelf</option>' + options.join('');
  if (value && ![...select.options].some((o) => o.value === value))
    select.insertAdjacentHTML(
      'beforeend',
      `<option value="${escapeHTML(value)}">In a printer that is offline</option>`
    );
  select.value = value;
  $('#spool-place-row').hidden = select.options.length === 1;
}
function openSpool(spool, { printer, slot, like } = {}) {
  editingSpool = spool;
  const form = $('#spool-form'),
    f = form.elements,
    // A new spool starts as a copy of another one, or as what the printer reports.
    from = spool ||
      like || {
        material: slot?.material || 'PLA',
        name: slot?.name || '',
        color: slot?.color,
        net_grams: slot?.net_grams,
      };
  form.reset();
  $('#spool-heading').textContent = spool ? spool.label : 'Add a spool';
  f.material.value = from.material || '';
  f.brand.value = from.brand || '';
  f.name.value = from.name || '';
  f.color.value = /^#[0-9a-f]{6}$/i.test(from.color || '') ? from.color.toLowerCase() : '#9a948a';
  f.net_grams.value = from.net_grams || 1000;
  f.price.value = from.price ?? '';
  f.low_grams.value = from.low_grams ?? '';
  f.low_grams.placeholder = filament.settings.low_grams;
  f.notes.value = from.notes || '';
  f.left_grams.value = spool
    ? Math.round(spool.left_grams * 10) / 10
    : slot?.remaining != null
      ? Math.round((slot.remaining / 100) * f.net_grams.value)
      : '';
  f.left_grams.placeholder = spool ? '' : 'Full';
  $('#spool-currency').textContent = filament.settings.currency;
  $('#spool-brands').innerHTML = [...new Set(filament.spools.map((s) => s.brand).filter(Boolean))]
    .map((b) => `<option value="${escapeHTML(b)}">`)
    .join('');
  fillPlaces(spool ? spool.printer_id : printer?.id, spool ? spool.slot : slot?.slot);
  $('#spool-copies-row').hidden = Boolean(spool);
  for (const id of ['#delete-spool', '#finish-spool', '#copy-spool', '#spool-usage']) $(id).hidden = !spool;
  $('#finish-spool').textContent = spool?.finished_at ? 'Use again' : 'Mark as used up';
  $('#spool-usage-list').innerHTML = '';
  $('#spool-form-message').textContent = '';
  if (!$('#spool-dialog').open) $('#spool-dialog').showModal();
  if (spool) loadSpoolUsage(spool);
}
async function loadSpoolUsage(spool) {
  try {
    const { usage } = await api(`/api/spools/${spool.id}/usage`);
    if (editingSpool !== spool) return;
    $('#spool-usage-list').innerHTML =
      usage
        .map((u) => {
          const what = u.source === 'adjust' ? 'Weight corrected' : u.print_name || 'A print no longer in the history',
            grams =
              u.source === 'adjust'
                ? (u.grams > 0 ? '−' : '+') + showGrams(Math.abs(u.grams))
                : (u.approx ? 'about ' : '') + showGrams(u.grams);
          return `<li><span>${escapeHTML(what)}</span><small>${escapeHTML([jobDay(u.created_at), grams, u.cost != null && showMoney(u.cost, filament.settings.currency)].filter(Boolean).join(' · '))}</small></li>`;
        })
        .join('') || '<li><small>Not used yet.</small></li>';
  } catch (error) {
    $('#spool-usage-list').innerHTML = `<li><small>${escapeHTML(error.message)}</small></li>`;
  }
}
const optionalNumber = (input) => (input.value.trim() === '' ? null : Number(input.value));
$('#spool-form').onsubmit = async (e) => {
  e.preventDefault();
  const f = e.currentTarget.elements,
    [printer_id, slot] = f.place.value.split('|'),
    body = {
      material: f.material.value,
      brand: f.brand.value,
      name: f.name.value,
      color: f.color.value,
      net_grams: Number(f.net_grams.value),
      price: optionalNumber(f.price),
      low_grams: optionalNumber(f.low_grams),
      notes: f.notes.value,
      printer_id: printer_id || null,
      slot: slot || '',
    };
  // Saving another detail must not count as weighing the spool.
  const left = optionalNumber(f.left_grams);
  if (!editingSpool || left !== Math.round(editingSpool.left_grams * 10) / 10) body.left_grams = left;
  if (!editingSpool) body.copies = Number(f.copies.value) || 1;
  try {
    await api('/api/spools' + (editingSpool ? '/' + editingSpool.id : ''), {
      method: editingSpool ? 'PATCH' : 'POST',
      body: JSON.stringify(body),
    });
    $('#spool-dialog').close();
    await loadFilament();
  } catch (error) {
    $('#spool-form-message').textContent = error.message;
  }
};
async function changeSpool(method, body) {
  try {
    await api('/api/spools/' + editingSpool.id, { method, ...(body ? { body: JSON.stringify(body) } : {}) });
    $('#spool-dialog').close();
    await loadFilament();
  } catch (error) {
    $('#spool-form-message').textContent = error.message;
  }
}
$('#finish-spool').onclick = () => changeSpool('PATCH', { finished: !editingSpool.finished_at });
$('#delete-spool').onclick = () => {
  if (confirm('Remove this spool? Your print history keeps what it used. This can’t be undone.')) changeSpool('DELETE');
};
$('#copy-spool').onclick = () => openSpool(null, { like: editingSpool });
$('#add-spool').onclick = $('#filament-first').onclick = () => openSpool(null);

// ---------- What one print used ----------
function usageRow(row = {}) {
  const spools = filament.spools
      .filter((s) => !s.finished_at || s.id === row.spool_id)
      .sort((a, b) => a.label.localeCompare(b.label)),
    none = row.name && !row.spool_id ? row.name + ' (choose the spool)' : 'Choose the spool…';
  return `<div class="usage-row" data-row="${escapeHTML(row.id || '')}"><select aria-label="Spool"><option value="">${escapeHTML(none)}</option>${spools.map((s) => `<option value="${escapeHTML(s.id)}"${s.id === row.spool_id ? ' selected' : ''}>${escapeHTML(s.label)} · ${showGrams(s.left_grams)} left</option>`).join('')}</select><label class="usage-grams"><input type="number" min="0" max="20000" step="any" inputmode="decimal" aria-label="Grams used" value="${row.grams ?? ''}"> g</label><button type="button" class="close" data-remove-row aria-label="Remove this spool">×</button></div>`;
}
async function openUsage(job) {
  if (!job) return;
  usageJob = job;
  try {
    if (!filamentOpen()) await fetchFilament();
  } catch (error) {
    return notify(error.message);
  }
  $('#usage-heading').textContent = job.name;
  $('#usage-rows').innerHTML = (job.usage?.length ? job.usage : [{}]).map(usageRow).join('');
  $('#usage-message').textContent = filament.spools.length ? '' : 'Add your spools on the Filament page first.';
  $('#usage-dialog').showModal();
}
$('#usage-add').onclick = () => $('#usage-rows').insertAdjacentHTML('beforeend', usageRow());
$('#usage-rows').addEventListener('click', (e) =>
  e.target.closest('[data-remove-row]')?.closest('.usage-row').remove()
);
$('#usage-form').onsubmit = async (e) => {
  e.preventDefault();
  const rows = [...$('#usage-rows').children]
    .map((row) => ({
      id: row.dataset.row || null,
      spool_id: row.querySelector('select').value || null,
      grams: optionalNumber(row.querySelector('input')),
    }))
    .filter((row) => row.spool_id || row.grams);
  if (rows.some((row) => !row.grams)) return ($('#usage-message').textContent = 'Enter the grams for each spool.');
  try {
    await api(`/api/print-jobs/${usageJob.id}/filament`, { method: 'PUT', body: JSON.stringify({ items: rows }) });
    $('#usage-dialog').close();
    await (filamentOpen() ? loadFilament() : loadHistory());
  } catch (error) {
    $('#usage-message').textContent = error.message;
  }
};

// ---------- Settings ----------
$('#filament-settings').onclick = () => {
  const f = $('#filament-settings-form').elements;
  f.low_grams.value = filament.settings.low_grams;
  f.currency.innerHTML = (filament.settings.currencies || []).map((c) => `<option>${escapeHTML(c)}</option>`).join('');
  f.currency.value = filament.settings.currency;
  $('#filament-settings-message').textContent = '';
  $('#filament-settings-dialog').showModal();
};
$('#filament-settings-form').onsubmit = async (e) => {
  e.preventDefault();
  const f = e.currentTarget.elements,
    body = { low_grams: Number(f.low_grams.value), currency: f.currency.value };
  try {
    await api('/api/filament/settings', { method: 'PATCH', body: JSON.stringify(body) });
    $('#filament-settings-dialog').close();
    await loadFilament();
  } catch (error) {
    $('#filament-settings-message').textContent = error.message;
  }
};

if (location.pathname.startsWith('/filament')) filamentRoute();
