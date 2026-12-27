'use strict';
// Filament: every spool, what is loaded in which printer, and what each print used, at /filament.
let filament = { spools: [], printers: [], attention: [], notes: [], settings: {}, recent: {} },
  filamentLoad = 0,
  editingSpool = null, // the spool in the form, or null while adding
  usageJob = null,
  spoolImport = null; // the file being looked through, and what the server found in it
const openGroups = new Set(); // the groups of identical spools the owner opened
const filamentOpen = () => document.body.classList.contains('viewing-filament');

// ---------- Opening and leaving ----------
function openFilament({ push = true } = {}) {
  if (modelPageId) leaveModelPage({ replace: true });
  closeBoard();
  closePrinters();
  closeHistory();
  if (typeof closeStats === 'function') closeStats();
  document.body.classList.add('viewing-filament');
  $('#filament').hidden = false;
  $('#labels').hidden = true;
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
  $('#filament').hidden = $('#labels').hidden = true;
  $('#filament-nav').classList.remove('active');
  libraryTitle();
}
function filamentRoute() {
  if (/^\/filament\/?$/.test(location.pathname)) openFilament({ push: false });
  else if (location.pathname === '/filament/labels') openLabels();
  else if (/^\/s\/[0-9a-f]{8}$/.test(location.pathname)) openScanned(location.pathname.slice(3));
  else closeFilament();
}
$('#filament-nav').onclick = () => openFilament();
window.addEventListener('popstate', filamentRoute);
document.addEventListener(
  'click',
  (e) => {
    if (!filamentOpen() || !e.target.closest('[data-view], [data-collection], [data-saved-view]')) return;
    closeFilament();
    if (/^\/(filament|s\/)/.test(location.pathname)) history.pushState({}, '', '/');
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
// A spool seen from the side: the winding shrinks as filament is used.
function spoolPicture(color, share) {
  const hub = 15,
    edge = hub + 28 * Math.max(0, Math.min(1, share || 0)),
    turns = edge > hub + 4 ? [0.25, 0.5, 0.75].map((k) => hub + (edge - hub) * k) : [],
    fill = /^#[0-9a-f]{6}$/i.test(color || '') ? color : 'none';
  return (
    `<svg class="spool-picture" viewBox="0 0 100 100" aria-hidden="true"><circle class="spool-side" cx="50" cy="50" r="48"/>` +
    `<circle class="spool-winding" cx="50" cy="50" r="${edge.toFixed(1)}" fill="${fill}"/>` +
    turns.map((r) => `<circle class="spool-turns" cx="50" cy="50" r="${r.toFixed(1)}"/>`).join('') +
    `<circle class="spool-hub" cx="50" cy="50" r="${hub}"/></svg>`
  );
}
const anotherButton = (s) =>
  `<button class="spool-another" data-another="${escapeHTML(s.id)}" title="Add another one" aria-label="${escapeHTML('Add another ' + s.label)}">+1</button>`;
function spoolCard(s) {
  const id = escapeHTML(s.id),
    details = [
      s.finished_at ? 'Used up' : whereIs(s),
      s.price != null && showMoney(s.price, filament.settings.currency),
    ];
  return (
    `<article class="spool-card${s.finished_at ? ' is-finished' : ''}"><div class="spool-top">${spoolPicture(s.color, s.left_grams / s.net_grams)}${s.low ? '<span class="spool-low">Low</span>' : ''}${anotherButton(s)}</div>` +
    `<div class="spool-title"><button data-spool="${id}">${escapeHTML(s.label)}</button></div><p class="spool-left"><strong>${showGrams(s.left_grams)}</strong> of ${showGrams(s.net_grams)}</p>` +
    `<p class="job-meta">${escapeHTML(details.filter(Boolean).join(' · '))}</p></article>`
  );
}
// Identical spools share one card: [[spool, …], …] in the order given.
const groupKey = (s) => [s.label, s.color, s.net_grams].join('|');
function groupSpools(spools) {
  const groups = new Map();
  for (const s of spools) groups.set(groupKey(s), [...(groups.get(groupKey(s)) || []), s]);
  return [...groups.values()];
}
const sumGrams = (spools) => spools.reduce((sum, s) => sum + s.left_grams, 0);
function groupCard(spools) {
  if (spools.length === 1) return spoolCard(spools[0]);
  const [first] = spools,
    key = groupKey(first),
    isOpen = openGroups.has(key),
    loaded = spools.filter((s) => s.printer_id).length,
    left = sumGrams(spools),
    rows = spools.map(
      (s) =>
        `<li><button data-spool="${escapeHTML(s.id)}">${showGrams(s.left_grams)}</button><small>${escapeHTML(s.finished_at ? 'Used up' : whereIs(s))}</small>${s.low ? '<span class="spool-low">Low</span>' : ''}</li>`
    );
  return (
    `<article class="spool-card${first.finished_at ? ' is-finished' : ''}${isOpen ? ' is-open' : ''}"><div class="spool-top">${spoolPicture(first.color, left / (first.net_grams * spools.length))}${spools.every((s) => s.low) ? '<span class="spool-low">Low</span>' : ''}<span class="spool-count">×${spools.length}</span>${anotherButton(first)}</div>` +
    `<div class="spool-title"><button data-group="${escapeHTML(key)}" aria-expanded="${isOpen}">${escapeHTML(first.label)}</button></div><p class="spool-left"><strong>${showGrams(left)}</strong> in ${spools.length} spools</p>` +
    `<p class="job-meta">${loaded ? `${loaded} in a printer` : first.finished_at ? 'Used up' : 'On the shelf'}</p>` +
    `${isOpen ? `<ul class="spool-group">${rows.join('')}</ul>` : ''}</article>`
  );
}
// Spools that cannot be told apart need only one line in a menu.
function spoolChoices(spools, chosen) {
  const seen = new Map();
  for (const s of spools) {
    const key = s.printer_id || s.finished_at || s.id === chosen ? s.id : `${groupKey(s)}|${s.left_grams}`;
    if (seen.has(key)) seen.get(key).count++;
    else seen.set(key, { spool: s, count: 1 });
  }
  return [...seen.values()];
}
const rgb = (color) => [1, 3, 5].map((n) => parseInt((color || '').slice(n, n + 2), 16));
function colorGap(a, b) {
  const [x, y] = [rgb(a), rgb(b)],
    gap = Math.hypot(...x.map((v, i) => v - y[i]));
  return Number.isNaN(gap) ? 999 : gap;
}
// The likeliest spools for what a printer reports: its material, then its color, opened rolls before full ones.
function likely(slot, spools = plainSpools()) {
  const named = (slot.name || '').toLowerCase().split(/\s+/).filter(Boolean),
    score = (s) => {
      const gap = slot.color ? colorGap(s.color, slot.color) : 0,
        label = s.label.toLowerCase();
      return (
        (s.material.toLowerCase().startsWith((slot.material || '').toLowerCase()) ? 0 : 10000) +
        (gap < 90 ? 0 : 1000) +
        (s.left_grams < s.net_grams ? 0 : 60) +
        (named.length && named.every((word) => label.includes(word)) ? 0 : 200) +
        gap
      );
    };
  return spools
    .map((s) => [score(s), s])
    .sort(([a, x], [b, y]) => a - b || x.label.localeCompare(y.label))
    .map(([points, s]) => ({ spool: s, near: points < 1000 }));
}
const choiceText = ({ spool: s, count }) =>
  `${s.label} · ${showGrams(s.left_grams)}${count > 1 ? ` · ${count} of these` : ''}`;
function slotOptions(slot, loaded) {
  return spoolChoices(
    likely(slot).map((x) => x.spool),
    loaded?.id
  )
    .map((choice) => {
      const s = choice.spool;
      return `<option value="${escapeHTML(s.id)}"${s === loaded ? ' selected' : ''}>${escapeHTML(choiceText(choice))}${s.printer_id && s !== loaded ? ' · in ' + escapeHTML(whereIs(s)) : ''}</option>`;
    })
    .join('');
}
const spoolAt = (printerId, slot) => plainSpools().find((s) => s.printer_id === printerId && s.slot === slot);
function slotRow(printer, slot) {
  const loaded = spoolAt(printer.id, slot.slot);
  const reported = slot.empty
    ? 'Empty'
    : [slot.name || slot.material, slot.remaining != null && slot.remaining + '% left'].filter(Boolean).join(' · ');
  const select = `<select data-slot="${escapeHTML(slot.slot)}" data-slot-printer="${escapeHTML(printer.id)}" aria-label="${escapeHTML('Spool in ' + printer.name + ', ' + slot.label)}"><option value="">${loaded ? 'No spool' : 'Which spool?'}</option><option value="new">Add as a new spool…</option>${slotOptions(slot, loaded)}</select>`;
  return `<li class="slot-row">${spoolDot(slot.empty ? '' : slot.color)}<div class="slot-text"><strong>${escapeHTML(slot.label)}</strong><small>${escapeHTML(reported)}</small></div>${select}</li>`;
}
// A slot Forma asks about, or something it worked out by itself.
function noteRow(note) {
  const place = `${note.printer_name} · ${note.label}`,
    spool = filament.spools.find((s) => s.id === note.spool_id),
    where = `data-note-printer="${escapeHTML(note.printer_id)}" data-note-slot="${escapeHTML(note.slot)}"`,
    button = (attributes, words, look = 'secondary') =>
      `<button class="button ${look}" ${attributes}>${escapeHTML(words)}</button>`,
    asking = note.kind === 'which' || note.kind === 'same';
  let title, detail, actions;
  if (asking) {
    const same = note.kind === 'same' && spool,
      others = plainSpools().filter((s) => !s.printer_id && s !== same),
      near = likely(note, others)
        .filter((x) => x.near)
        .map((x) => x.spool);
    title = same ? `Same spool as before in ${place}?` : `Which spool is in ${place}?`;
    detail = same
      ? `It was ${choiceText({ spool: same })}.`
      : `The printer reports ${note.name || note.material || 'a new roll'}.`;
    actions =
      (same ? button('data-note="ok"', 'Yes, the same', 'primary') : '') +
      spoolChoices(near)
        .slice(0, same ? 2 : 3)
        .map((choice) => button(`data-note-spool="${escapeHTML(choice.spool.id)}"`, choiceText(choice)))
        .join('') +
      `<select data-note-other aria-label="${escapeHTML('Another spool in ' + place)}"><option value="">Another spool…</option><option value="new">Add as a new spool…</option>${slotOptions(note)}</select>` +
      (same ? '' : button('data-note="ok"', 'Not now'));
  } else {
    title = `${spool?.label || 'A spool'} is in ${place}`;
    detail =
      (note.kind === 'added' ? 'New to Forma, so it was added to your spools.' : 'Recognized by its Bambu Lab tag.') +
      (note.measured == null ? '' : ` Set to ${showGrams(note.measured)}, as the printer measures it.`);
    actions = button('data-note="ok"', 'OK') + button('data-note="undo"', 'Undo');
  }
  return `<li class="note-row" ${where}>${spoolDot(note.color)}<div class="slot-text"><strong>${escapeHTML(title)}</strong><small>${escapeHTML(detail)}</small></div><div class="note-actions">${actions}</div></li>`;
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
      ['Filament left', showGrams(sumGrams(spools))],
      ['Running low', spools.filter((s) => s.low).length],
      [`Used, ${recent.days} days`, showGrams(recent.grams)],
      ...(recent.cost == null ? [] : [[`Cost, ${recent.days} days`, showMoney(recent.cost, settings.currency)]]),
    ];
  $('#filament-summary').innerHTML = tiles
    .map(([k, v]) => `<div><dt>${k}</dt><dd>${escapeHTML(String(v))}</dd></div>`)
    .join('');
  $('#filament-summary').hidden = !filament.spools.length;
  $('#filament-notes').hidden = !filament.notes.length;
  $('#filament-notes-list').innerHTML = filament.notes.map(noteRow).join('');
  $('#label-loaded').hidden = !spools.some((s) => s.printer_id && !s.tagged);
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
    show = $('#spool-show').value,
    matches = (s) =>
      (!material || s.material === material) &&
      words.every((w) => `${s.label} ${s.material} ${s.notes}`.toLowerCase().includes(w));
  const shown = filament.spools
    .filter((s) => (show === 'finished' ? s.finished_at : !s.finished_at) && (show !== 'low' || s.low))
    .filter(matches)
    .sort((a, b) => a.label.localeCompare(b.label) || a.left_grams - b.left_grams);
  $('#spool-grid').innerHTML = groupSpools(shown).map(groupCard).join('');
  $('#spool-shelf').hidden = !filament.spools.length;
  $('#filament-empty').hidden = Boolean(filament.spools.length);
  $('#spool-none').hidden = Boolean(shown.length);
  // A filament that ran out is easily bought again, so say when only used-up spools match.
  const usedUp = !shown.length && !show && filament.spools.filter((s) => s.finished_at && matches(s)).length;
  $('#spool-none').textContent =
    'No spools match.' + (usedUp ? ` ${usedUp} used up ${usedUp === 1 ? 'does' : 'do'}.` : '');
  if (usedUp)
    $('#spool-none').insertAdjacentHTML('beforeend', ' <button class="text-button" id="show-used">Show</button>');
  paintLive($('#spool-grid'));
}
$('#spool-none').onclick = (e) => {
  if (e.target.id !== 'show-used') return;
  $('#spool-show').value = 'finished';
  renderShelf();
};
$('#spool-search').oninput = $('#spool-material').onchange = $('#spool-show').onchange = renderShelf;
$('#spool-grid').addEventListener('click', (e) => {
  const button = e.target.closest('[data-spool]'),
    another = e.target.closest('[data-another]'),
    group = e.target.closest('[data-group]')?.dataset.group;
  if (group) {
    if (!openGroups.delete(group)) openGroups.add(group);
    renderShelf();
    $$('#spool-grid [data-group]')
      .find((b) => b.dataset.group === group)
      ?.focus();
  }
  if (button) openSpool(filament.spools.find((s) => s.id === button.dataset.spool));
  if (another) addAnother(filament.spools.find((s) => s.id === another.dataset.another));
});
async function addAnother(spool) {
  try {
    const { id } = await api(`/api/spools/${spool.id}/another`, { method: 'POST' });
    await loadFilament();
    const count = plainSpools().filter((s) => groupKey(s) === groupKey(spool)).length;
    notify(`${spool.label} added. You have ${count} now.`, async () => {
      try {
        await api('/api/spools/' + id, { method: 'DELETE' });
      } catch (error) {
        notify(error.message);
      }
      await loadFilament();
    });
  } catch (error) {
    notify(error.message);
  }
}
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
async function putInSlot(id, printerId, slot, more = {}) {
  await api('/api/spools/' + id, {
    method: 'PATCH',
    body: JSON.stringify({ ...more, printer_id: printerId, slot }),
  });
}
const noteOf = (el) => {
  const { notePrinter, noteSlot } = el.closest('.note-row').dataset;
  return filament.notes.find((n) => n.printer_id === notePrinter && n.slot === noteSlot);
};
async function answerNote(note, action, spoolId) {
  try {
    if (spoolId) await putInSlot(spoolId, note.printer_id, note.slot);
    else {
      const body = { action, printer_id: note.printer_id, slot: note.slot };
      await api('/api/filament/notes', { method: 'POST', body: JSON.stringify(body) });
    }
  } catch (error) {
    notify(error.message);
  }
  await loadFilament();
}
$('#filament-notes-list').addEventListener('click', (e) => {
  const button = e.target.closest('button');
  if (button) answerNote(noteOf(button), button.dataset.note, button.dataset.noteSpool);
});
$('#filament-notes-list').addEventListener('change', (e) => {
  const select = e.target.closest('[data-note-other]');
  if (!select?.value) return;
  const note = noteOf(select);
  if (select.value !== 'new') return answerNote(note, '', select.value);
  select.value = '';
  openSpool(null, { printer: { id: note.printer_id }, slot: note });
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
  for (const id of ['#delete-spool', '#finish-spool', '#copy-spool', '#label-spool', '#spool-usage'])
    $(id).hidden = !spool;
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
$('#label-spool').onclick = () => {
  $('#spool-dialog').close();
  openLabels([editingSpool.id]);
};
$('#add-spool').onclick = $('#filament-first').onclick = () => openSpool(null);

// ---------- What one print used ----------
function usageRow(row = {}) {
  const spools = spoolChoices(
      filament.spools
        .filter((s) => !s.finished_at || s.id === row.spool_id)
        // The ones in a printer are the likeliest.
        .sort((a, b) => Boolean(b.printer_id) - Boolean(a.printer_id) || a.label.localeCompare(b.label)),
      row.spool_id
    ),
    none = row.name && !row.spool_id ? row.name + ' (choose the spool)' : 'Choose the spool…';
  return `<div class="usage-row" data-row="${escapeHTML(row.id || '')}"><select aria-label="Spool"><option value="">${escapeHTML(none)}</option>${spools.map(({ spool: s, count }) => `<option value="${escapeHTML(s.id)}"${s.id === row.spool_id ? ' selected' : ''}>${escapeHTML(s.label)} · ${showGrams(s.left_grams)} left${count > 1 ? ` · ${count} of these` : ''}</option>`).join('')}</select><label class="usage-grams"><input type="number" min="0" max="20000" step="any" inputmode="decimal" aria-label="Grams used" value="${row.grams ?? ''}"> g</label><button type="button" class="close" data-remove-row aria-label="Remove this spool">×</button></div>`;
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

// ---------- Importing a spool list ----------
function openSpoolImport() {
  spoolImport = null;
  $('#spool-import-form').reset();
  $('#spool-import-found').hidden = true;
  $('#spool-import-message').textContent = '';
  $('#spool-import-save').disabled = true;
  $('#spool-import-save').textContent = 'Import';
  $('#spool-import-dialog').showModal();
}
const manySpools = (n, kind = '') => `${n} ${kind}spool${n === 1 ? '' : 's'}`;
function renderSpoolImport() {
  const { items, already, problems } = spoolImport.found,
    usedUp = items.filter((s) => s.used_up).length,
    chosen = items.filter((s) => $('#spool-import-used').checked || !s.used_up);
  $('#spool-import-facts').textContent = [
    chosen.length ? `${manySpools(chosen.length)}, ${showGrams(sumGrams(chosen))} in all.` : 'Nothing new to add.',
    already && `${already} already in Forma, left as ${already === 1 ? 'it is' : 'they are'}.`,
  ]
    .filter(Boolean)
    .join(' ');
  $('#spool-import-used-row').hidden = !usedUp;
  $('#spool-import-used-text').textContent = `Also add ${manySpools(usedUp, 'used-up ')}`;
  $('#spool-import-problems').innerHTML = problems
    .map((p) => `<li>Line ${p.line} is left out. ${escapeHTML(p.message)}</li>`)
    .join('');
  $('#spool-import-list').innerHTML = groupSpools([...chosen].sort((a, b) => a.label.localeCompare(b.label)))
    .map(
      (g) =>
        `<li>${spoolDot(g[0].color)}<span>${escapeHTML(g[0].label)}${g.length > 1 ? ` ×${g.length}` : ''}</span><small>${showGrams(sumGrams(g))}</small></li>`
    )
    .join('');
  $('#spool-import-list').hidden = !chosen.length;
  $('#spool-import-found').hidden = false;
  $('#spool-import-save').disabled = !chosen.length;
  $('#spool-import-save').textContent = chosen.length ? `Add ${manySpools(chosen.length)}` : 'Import';
  paintLive($('#spool-import-list'));
}
$('#import-spools').onclick = $('#filament-first-import').onclick = openSpoolImport;
$('#spool-import-used').onchange = () => spoolImport && renderSpoolImport();
$('#spool-import-file').onchange = async (e) => {
  const [file] = e.target.files;
  spoolImport = null;
  $('#spool-import-found').hidden = true;
  $('#spool-import-save').disabled = true;
  $('#spool-import-message').textContent = '';
  if (!file) return;
  try {
    const csv = await file.text(),
      found = await api('/api/spools/import', { method: 'POST', body: JSON.stringify({ csv }) });
    if (e.target.files[0] !== file) return;
    spoolImport = { csv, found };
    renderSpoolImport();
  } catch (error) {
    $('#spool-import-message').textContent = error.message;
  }
};
$('#spool-import-form').onsubmit = async (e) => {
  e.preventDefault();
  if (!spoolImport) return;
  const body = { csv: spoolImport.csv, save: true, used_up: $('#spool-import-used').checked };
  $('#spool-import-save').disabled = true;
  try {
    const { added } = await api('/api/spools/import', { method: 'POST', body: JSON.stringify(body) });
    $('#spool-import-dialog').close();
    notify(`${manySpools(added)} added`);
    await loadFilament();
  } catch (error) {
    $('#spool-import-message').textContent = error.message;
    $('#spool-import-save').disabled = false;
  }
};

// ---------- QR labels ----------
let labelled = []; // ids of the spools to print labels for
async function openLabels(ids) {
  if (ids) history.pushState({ labels: true }, '', '/filament/labels?spools=' + ids.join(','));
  labelled = (new URLSearchParams(location.search).get('spools') || '').split(',').filter(Boolean);
  await openFilament({ push: false });
  if (location.pathname !== '/filament/labels') return;
  $('#filament').hidden = true;
  $('#labels').hidden = false;
  document.title = 'Labels · Forma';
  $('#labels-address').value = filament.settings.address || location.origin;
  renderLabels();
}
function renderLabels() {
  const address = $('#labels-address').value.trim().replace(/\/+$/, ''),
    size = $('#labels-size').value,
    // A label only helps on this network when the phone can reach the address.
    local = /^https?:\/\/(localhost|127\.|\[::1\])/i.test(address);
  $('#labels-warning').textContent = local
    ? 'Your phone can’t open this address. Use your server’s, such as http://192.168.1.20:8080.'
    : '';
  $('#labels-sheet').className = 'labels-sheet is-' + size;
  $('#labels-sheet').innerHTML =
    labelled
      .map((id) => filament.spools.find((s) => s.id === id))
      .filter(Boolean)
      .map(
        (s) =>
          `<div class="spool-label"><img src="/api/spools/${encodeURIComponent(s.id)}/qr.svg?address=${encodeURIComponent(address)}" alt="QR code"><div><strong>${escapeHTML(s.label)}</strong><small>${escapeHTML(s.id.slice(0, 4).toUpperCase())}</small></div></div>`
      )
      .join('') || '<p class="hint">These spools are no longer in Forma.</p>';
}
$('#labels-address').onchange = $('#labels-size').onchange = renderLabels;
$('#labels-back').onclick = () => openFilament();
$('#label-loaded').onclick = () =>
  openLabels(
    plainSpools()
      .filter((s) => s.printer_id && !s.tagged)
      .map((s) => s.id)
  );
$('#labels-print').onclick = async () => {
  try {
    const body = JSON.stringify({ address: $('#labels-address').value });
    await api('/api/filament/settings', { method: 'PATCH', body });
    window.print();
  } catch (error) {
    $('#labels-warning').textContent = error.message;
  }
};

// ---------- A scanned label ----------
let scanned = null;
async function openScanned(code) {
  await openFilament({ push: false });
  history.replaceState({ filament: true }, '', '/filament');
  scanned = filament.spools.find((s) => s.id.startsWith(code));
  if (!scanned) return notify('The spool on this label is no longer in Forma.');
  const s = scanned;
  $('#scan-spool-heading').textContent = s.label;
  $('#scan-spool-facts').innerHTML =
    `<div class="scan-facts">${spoolPicture(s.color, s.left_grams / s.net_grams)}<p class="spool-left"><strong>${showGrams(s.left_grams)}</strong> of ${showGrams(s.net_grams)}<br>${escapeHTML(s.finished_at ? 'Used up' : whereIs(s))}</p></div>`;
  const choice = (p, slot, words) => {
    const loaded = spoolAt(p.id, slot.slot),
      now = loaded ? loaded.label : slot.empty ? 'Empty' : slot.name || slot.material;
    return `<button type="button" class="scan-slot" data-scan-printer="${escapeHTML(p.id)}" data-scan-slot="${escapeHTML(slot.slot)}"${loaded === s ? ' aria-current="true"' : ''}>${spoolDot(slot.empty ? '' : slot.color)}<span><strong>${escapeHTML(words)}</strong><small>${escapeHTML(loaded === s ? 'It is here now' : now)}</small></span></button>`;
  };
  // Where a roll was just put in is the likeliest place, so those slots come first.
  const waiting = filament.printers.flatMap((p) =>
    p.slots
      .filter((x) =>
        filament.notes.some((n) => ['which', 'same'].includes(n.kind) && n.printer_id === p.id && n.slot === x.slot)
      )
      .map((x) => choice(p, x, `${p.name} · ${x.label}`))
  );
  $('#scan-spool-slots').innerHTML =
    (waiting.length ? `<h3>Just changed</h3><div class="scan-slots">${waiting.join('')}</div>` : '') +
    filament.printers
      .map(
        (p) =>
          `<h3>${escapeHTML(p.name)}</h3><div class="scan-slots">${p.slots.map((x) => choice(p, x, x.label)).join('')}</div>`
      )
      .join('');
  $('#scan-spool-ask').hidden = !filament.printers.length;
  $('#scan-spool-shelf').hidden = !s.printer_id;
  $('#scan-spool-finish').hidden = Boolean(s.finished_at);
  paintLive($('#scan-spool-dialog'));
  $('#scan-spool-dialog').showModal();
}
async function scannedTo(body, words) {
  try {
    await api('/api/spools/' + scanned.id, { method: 'PATCH', body: JSON.stringify(body) });
    $('#scan-spool-dialog').close();
    notify(words);
  } catch (error) {
    notify(error.message);
  }
  await loadFilament();
}
$('#scan-spool-slots').addEventListener('click', (e) => {
  const button = e.target.closest('[data-scan-slot]');
  if (!button) return;
  const printer = filament.printers.find((p) => p.id === button.dataset.scanPrinter),
    slot = printer.slots.find((s) => s.slot === button.dataset.scanSlot),
    body = { printer_id: printer.id, slot: slot.slot, ...(scanned.finished_at ? { finished: false } : {}) };
  scannedTo(body, `${scanned.label} is in ${printer.name} · ${slot.label}`);
});
$('#scan-spool-shelf').onclick = () =>
  scannedTo({ printer_id: null, slot: '' }, `${scanned.label} is back on the shelf`);
$('#scan-spool-finish').onclick = () => scannedTo({ finished: true }, `${scanned.label} is used up`);
$('#scan-spool-details').onclick = () => {
  $('#scan-spool-dialog').close();
  openSpool(scanned);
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

if (/^\/(filament|s\/)/.test(location.pathname)) filamentRoute();
