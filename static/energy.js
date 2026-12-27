'use strict';
// Electricity: connect Home Assistant, choose each printer's smart plug and set the price of a kWh.
let energySettings = { printers: [] },
  energyMeters = [],
  energyLoad = 0;
const showEnergy = (kwh) =>
  (kwh < 0.1 ? Number(kwh.toFixed(3)) : Number(kwh.toFixed(kwh < 10 ? 2 : 1))).toLocaleString() + ' kWh';

function energyMessage(text = '') {
  $('#energy-message').textContent = text;
}
/** The rows for each printer. `keep` holds on to choices that are not saved yet. */
function drawEnergyPrinters(keep = {}) {
  const { printers, connected } = energySettings;
  $('#energy-printers').innerHTML = printers
    .map((p) => {
      const entity = keep[p.id]?.entity ?? p.entity,
        watts = keep[p.id]?.watts ?? p.watts ?? '',
        listed = energyMeters.some((m) => m.id === entity),
        options = energyMeters.map(
          (m) =>
            `<option value="${escapeHTML(m.id)}">${escapeHTML(m.name)}${m.value == null ? ' (offline)' : ` (${m.value.toLocaleString()} ${escapeHTML(m.unit)})`}</option>`
        );
      // A plug that is not in the list right now stays chosen.
      if (entity && !listed)
        options.unshift(`<option value="${escapeHTML(entity)}">${escapeHTML(p.entity_name || entity)}</option>`);
      return `<div class="energy-printer" data-printer="${escapeHTML(p.id)}" data-entity="${escapeHTML(entity)}"><b>${escapeHTML(p.name)}</b><label>Smart plug<select ${connected ? '' : 'disabled'}><option value="">${connected ? 'No plug' : 'Connect Home Assistant first'}</option>${options.join('')}</select></label><label>Usual watts<input type="number" min="1" max="5000" step="any" inputmode="decimal" placeholder="Optional" value="${escapeHTML(String(watts))}"></label></div>`;
    })
    .join('');
  $$('#energy-printers .energy-printer').forEach((row) => (row.querySelector('select').value = row.dataset.entity));
}
const energyChoices = () =>
  Object.fromEntries(
    $$('#energy-printers .energy-printer').map((row) => [
      row.dataset.printer,
      { entity: row.querySelector('select').value, watts: row.querySelector('input').valueAsNumber || null },
    ])
  );
function showEnergySettings(s, { keep } = {}) {
  const f = $('#energy-form').elements;
  energySettings = s;
  $('#energy-setup').hidden = s.connected;
  $('#energy-connected').hidden = !s.connected;
  $('#energy-address').textContent = s.address;
  if (!s.connected) f.address.value = s.address;
  f.token.value = '';
  $('#energy-currency').textContent = s.currency;
  $('#energy-recent-row').hidden = !s.connected;
  $('#energy-reprice-row').hidden = s.price == null;
  $('#energy-no-printers').hidden = Boolean(s.printers.length);
  drawEnergyPrinters(keep);
}
async function loadEnergyMeters() {
  const load = ++energyLoad;
  try {
    const { meters } = await api('/api/energy/meters');
    if (load !== energyLoad) return;
    energyMeters = meters;
    drawEnergyPrinters(energyChoices());
    if (!meters.length) energyMessage(NO_METERS);
  } catch (error) {
    if (load === energyLoad) energyMessage(error.message);
  }
}
const NO_METERS =
  'Home Assistant is connected, but it has no energy sensors in kWh. Check that your plugs are added there and show energy, not only watts.';
async function openEnergy() {
  try {
    const s = await api('/api/energy');
    $('#energy-form').reset();
    energyMeters = [];
    showEnergySettings(s);
    $('#energy-form').elements.price.value = s.price ?? '';
    energyMessage(s.problem && `The last reading didn’t work. ${s.problem}`);
    $('#energy-dialog').showModal();
    if (s.connected) await loadEnergyMeters();
  } catch (error) {
    notify(error.message);
  }
}
$('#energy-button').onclick = $('#stats-energy').onclick = openEnergy;
$('#energy-connect').onclick = async (e) => {
  const button = e.currentTarget,
    f = $('#energy-form').elements,
    body = { address: f.address.value.trim(), token: f.token.value.trim() };
  button.disabled = true;
  energyMessage('Connecting…');
  try {
    const { meters, ...s } = await api('/api/energy/connection', { method: 'POST', body: JSON.stringify(body) });
    energyLoad++;
    energyMeters = meters;
    showEnergySettings(s, { keep: energyChoices() });
    energyMessage(meters.length ? 'Connected. Now choose the plug for each printer and save.' : NO_METERS);
  } catch (error) {
    energyMessage(error.message);
  } finally {
    button.disabled = false;
  }
};
$('#energy-disconnect').onclick = async () => {
  if (
    !confirm(
      'Disconnect Home Assistant? Forma forgets the access token and your plug choices. Electricity already recorded stays.'
    )
  )
    return;
  try {
    energyLoad++;
    energyMeters = [];
    showEnergySettings(await api('/api/energy/connection', { method: 'DELETE' }));
    energyMessage('Disconnected. You can also delete the token in Home Assistant.');
  } catch (error) {
    energyMessage(error.message);
  }
};
$('#energy-form').onsubmit = async (e) => {
  e.preventDefault();
  const f = e.currentTarget.elements,
    // Someone who typed a token but pressed Save instead of Connect expects it to be used.
    waiting = !energySettings.connected && f.token.value.trim();
  if (waiting) return $('#energy-connect').click();
  try {
    await api('/api/energy', {
      method: 'PATCH',
      body: JSON.stringify({
        price: f.price.value.trim() ? f.price.valueAsNumber : null,
        reprice: f.reprice.checked,
        recent: f.recent.checked,
        printers: energyChoices(),
      }),
    });
    energyLoad++;
    $('#energy-dialog').close();
    notify('Electricity settings saved.');
    if (statsOpen()) loadStats();
  } catch (error) {
    energyMessage(error.message);
  }
};
