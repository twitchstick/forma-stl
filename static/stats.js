'use strict';
// Stats: what your printers did over time, at /stats. The server sends one row per print; the
// adding up happens here, so days and months begin at the owner's midnight.
const statsOpen = () => document.body.classList.contains('viewing-stats');
let statsData = { prints: [], currency: 'USD', recorded: false },
  statsLoad = 0,
  statsLoaded = null, // the period on screen
  statsMeasure = 'grams';
const DAY_LABEL = { month: 'short', day: 'numeric' };

// ---------- Opening and leaving ----------
function openStats({ push = true } = {}) {
  if (modelPageId) leaveModelPage({ replace: true });
  closeBoard();
  closePrinters();
  closeHistory();
  closeFilament();
  document.body.classList.add('viewing-stats');
  $('#stats').hidden = false;
  $('#stats-nav').classList.add('active');
  $$('.nav-item[data-view]').forEach((b) => b.classList.remove('active'));
  if (push && location.pathname !== '/stats') history.pushState({ stats: true }, '', '/stats');
  document.title = 'Stats · Forma';
  window.scrollTo(0, 0);
  return loadStats();
}
function closeStats() {
  if (!statsOpen()) return;
  statsLoad++;
  document.body.classList.remove('viewing-stats');
  $('#stats').hidden = true;
  $('#stats-nav').classList.remove('active');
  libraryTitle();
}
function statsRoute() {
  if (/^\/stats\/?$/.test(location.pathname)) openStats({ push: false });
  else closeStats();
}
$('#stats-nav').onclick = () => openStats();
$('#stats-printers').onclick = () => openPrinterDashboard();
window.addEventListener('popstate', statsRoute);
document.addEventListener(
  'click',
  (e) => {
    if (!statsOpen() || !e.target.closest('[data-view], [data-collection], [data-saved-view]')) return;
    closeStats();
    if (location.pathname.startsWith('/stats')) history.pushState({}, '', '/');
  },
  true
);

// ---------- Periods ----------
const daysBefore = (now, n) => new Date(now.getFullYear(), now.getMonth(), now.getDate() - n);
/** The spans of time a chart shows, oldest first: [{ from, to, label, title }]. `to` is not included. */
function statsPeriods(period, prints, now = new Date()) {
  const spans = [],
    add = (from, to, label, title) => spans.push({ from, to, label, title });
  const day = (date, options) => date.toLocaleDateString([], options);
  const days = (count) => {
    for (let n = count - 1; n >= 0; n--) {
      const from = daysBefore(now, n);
      add(from, daysBefore(now, n - 1), day(from, DAY_LABEL), day(from, { weekday: 'long', ...DAY_LABEL }));
    }
  };
  const weeks = (count) => {
    // Seven-day blocks that end today, so the last one is never half a week.
    for (let n = count - 1; n >= 0; n--) {
      const from = daysBefore(now, n * 7 + 6);
      add(
        from,
        daysBefore(now, n * 7 - 1),
        day(from, DAY_LABEL),
        `${day(from, DAY_LABEL)} – ${day(daysBefore(now, n * 7), DAY_LABEL)}`
      );
    }
  };
  const months = (count) => {
    for (let n = count - 1; n >= 0; n--) {
      const from = new Date(now.getFullYear(), now.getMonth() - n, 1);
      add(
        from,
        new Date(now.getFullYear(), now.getMonth() - n + 1, 1),
        day(from, { month: 'short' }),
        day(from, { month: 'long', year: 'numeric' })
      );
    }
  };
  if (period === 'days') days(30);
  else if (period === 'weeks') weeks(13);
  else if (period === 'months') months(12);
  else {
    // All time: the smallest step that keeps the chart readable.
    const first = prints.length ? new Date(prints[0].started_at) : now,
      age =
        Math.round((daysBefore(now, 0) - new Date(first.getFullYear(), first.getMonth(), first.getDate())) / 86400000) +
        1,
      monthCount = (now.getFullYear() - first.getFullYear()) * 12 + now.getMonth() - first.getMonth() + 1;
    if (age <= 31) days(Math.max(age, 7));
    else if (age <= 91) weeks(Math.ceil(age / 7));
    else if (monthCount <= 24) months(monthCount);
    else
      for (let y = first.getFullYear(); y <= now.getFullYear(); y++)
        add(new Date(y, 0, 1), new Date(y + 1, 0, 1), String(y), String(y));
  }
  return spans;
}

// ---------- Adding up ----------
/** Totals of some prints. `priced` counts those where every filament has a price, `pricedCost` what they cost. */
function addUp(prints) {
  const t = {
    prints: prints.length,
    success: 0,
    failed: 0,
    cancelled: 0,
    minutes: 0,
    grams: 0,
    cost: null, // filament and electricity together, as far as known
    filamentCost: null,
    kwh: null,
    powerCost: null,
    powered: 0,
    weighed: 0,
    priced: 0,
    pricedCost: 0,
    lost: 0,
  };
  for (const p of prints) {
    t[p.state === 'success' || p.state === 'failed' ? p.state : 'cancelled']++;
    t.minutes += p.minutes;
    const grams = p.usage.reduce((sum, u) => sum + u.grams, 0);
    t.grams += grams;
    if (p.usage.length) t.weighed++;
    if (p.state === 'failed') t.lost += grams;
    const known = p.usage.filter((u) => u.cost != null),
      cost = known.reduce((sum, u) => sum + u.cost, 0);
    if (known.length) t.filamentCost = (t.filamentCost || 0) + cost;
    if (p.kwh != null) t.kwh = (t.kwh || 0) + p.kwh;
    if (p.energy_cost != null) {
      t.powerCost = (t.powerCost || 0) + p.energy_cost;
      t.powered++;
    }
    if (known.length && known.length === p.usage.length) {
      t.priced++;
      t.pricedCost += cost;
    }
  }
  if (t.filamentCost != null || t.powerCost != null) t.cost = (t.filamentCost || 0) + (t.powerCost || 0);
  const judged = t.success + t.failed;
  t.rate = judged ? Math.round((100 * t.success) / judged) : null;
  return t;
}
function groupPrints(prints, key) {
  const groups = new Map();
  for (const p of prints) {
    const k = key(p);
    if (!groups.has(k)) groups.set(k, []);
    groups.get(k).push(p);
  }
  return [...groups.values()];
}
const statsMoney = (n) => (n == null ? '—' : showMoney(n, statsData.currency));
const statsGrams = (n) => (n ? showGrams(n) : '—');
const statsPower = (n) => (n == null ? '—' : showEnergy(n));
const statsRate = (t) => (t.rate == null ? '—' : t.rate + '%');
const statsTime = (minutes) =>
  minutes >= 6000 ? Math.round(minutes / 60).toLocaleString() + 'h' : liveDuration(minutes);

// ---------- Loading ----------
async function loadStats() {
  const load = ++statsLoad,
    period = $('#stats-period').value,
    // The first span does not depend on the prints, except for all time, which has no start.
    since = period === 'all' ? '' : statsPeriods(period, [])[0].from.toISOString();
  $('#stats-body').classList.add('is-loading');
  try {
    const result = await api('/api/stats' + (since ? '?since=' + encodeURIComponent(since) : ''));
    if (load !== statsLoad || !statsOpen()) return;
    statsData = result;
    statsLoaded = period;
    $('#stats-message').hidden = true;
    fillStatsPrinters();
    renderStats();
  } catch (error) {
    if (load !== statsLoad) return;
    $('#stats-message').textContent = 'Could not load your stats. ' + error.message;
    $('#stats-message').hidden = false;
  } finally {
    if (load === statsLoad) $('#stats-body').classList.remove('is-loading');
  }
}
// A printer removed from Forma keeps its prints under the name it had.
const printerKey = (p) => p.printer_id || 'name:' + p.printer;
function fillStatsPrinters() {
  const select = $('#stats-printer'),
    chosen = select.value,
    names = new Map(statsData.prints.map((p) => [printerKey(p), p.printer]));
  select.innerHTML =
    '<option value="">All printers</option>' +
    [...names]
      .sort((a, b) => a[1].localeCompare(b[1]))
      .map(([key, name]) => `<option value="${escapeHTML(key)}">${escapeHTML(name)}</option>`)
      .join('');
  select.value = names.has(chosen) ? chosen : '';
}
const shownPrints = () => {
  const printer = $('#stats-printer').value;
  return printer ? statsData.prints.filter((p) => printerKey(p) === printer) : statsData.prints;
};

// ---------- Charts ----------
/** Round numbers for an axis from 0 to at least `max`. */
function axisTicks(max, whole) {
  const rough = max / 4,
    power = 10 ** Math.floor(Math.log10(rough || 1));
  let step = [1, 2, 2.5, 5, 10].map((n) => n * power).find((n) => n >= rough) || 1;
  if (whole) step = Math.max(1, Math.ceil(step));
  const ticks = [0];
  while (ticks[ticks.length - 1] < max || ticks.length < 2) ticks.push(Number((ticks.length * step).toPrecision(12)));
  return ticks;
}
/** Columns over time. series: [{ key, name }]; values: one { key: number } per span; rows: the readout of one span. */
function drawColumns(chart, { spans, series, values, whole, tick, rows, label }) {
  const totals = values.map((v) => series.reduce((sum, s) => sum + (v[s.key] || 0), 0)),
    ticks = axisTicks(Math.max(...totals, 0), whole),
    top = ticks[ticks.length - 1],
    // Fewer dates than columns, so they never run into each other on a phone.
    every = spans.length > 12 ? Math.ceil(spans.length / 5) : spans.length > 6 ? 2 : 1;
  chart.setAttribute('aria-label', label);
  chart.innerHTML =
    `<div class="chart-axis" aria-hidden="true">${ticks.map((t) => `<span data-at="${t / top}">${escapeHTML(tick(t))}</span>`).join('')}</div>` +
    `<div class="chart-plot">${ticks.map((t) => `<i class="chart-line" data-at="${t / top}"></i>`).join('')}<div class="chart-columns">${spans
      .map(
        (span, n) =>
          `<div class="chart-column" data-column="${n}"><div class="chart-stack" data-height="${totals[n] / top}">${[
            ...series,
          ]
            .reverse()
            .filter((s) => values[n][s.key])
            .map((s) => `<span class="fill-${s.key}" data-grow="${(100 * values[n][s.key]) / totals[n]}"></span>`)
            .join('')}</div>${(spans.length - 1 - n) % every ? '' : `<small>${escapeHTML(span.label)}</small>`}</div>`
      )
      .join('')}</div></div><div class="chart-tip" role="status" hidden></div>`;
  // The page's security policy allows no inline styles in HTML, so sizes are set here.
  chart.querySelector('.chart-axis').style.minWidth = Math.max(...ticks.map((t) => tick(t).length)) + 'ch';
  chart.querySelectorAll('[data-at]').forEach((el) => (el.style.bottom = el.dataset.at * 100 + '%'));
  chart.querySelectorAll('[data-height]').forEach((el) => (el.style.height = el.dataset.height * 100 + '%'));
  // Shares of 100, because shares that add up to less than 1 would not fill the column.
  chart.querySelectorAll('[data-grow]').forEach((el) => (el.style.flexGrow = el.dataset.grow));

  const columns = [...chart.querySelectorAll('.chart-column')],
    tip = chart.querySelector('.chart-tip');
  let current = -1;
  const show = (n) => {
    columns[current]?.classList.remove('is-current');
    current = n;
    tip.hidden = n < 0;
    if (n < 0) return;
    columns[n].classList.add('is-current');
    const title = document.createElement('strong');
    title.textContent = spans[n].title;
    const facts = rows(n),
      keyed = facts.some(([, , key]) => key);
    tip.replaceChildren(
      title,
      ...facts.map(([value, name, key]) => {
        const row = document.createElement('span'),
          mark = document.createElement('i'),
          strong = document.createElement('b');
        if (key) mark.className = 'fill-' + key;
        strong.textContent = value;
        row.append(...(keyed ? [mark] : []), strong, ' ' + name);
        return row;
      })
    );
    const box = chart.getBoundingClientRect(),
      column = columns[n].getBoundingClientRect(),
      half = tip.offsetWidth / 2,
      middle = column.left - box.left + column.width / 2;
    tip.style.left = Math.max(half, Math.min(box.width - half, middle)) + 'px';
  };
  chart.onpointermove = chart.onpointerdown = (e) => {
    const column = e.target.closest('.chart-column');
    if (column) show(Number(column.dataset.column));
  };
  chart.onpointerleave = (e) => e.pointerType === 'mouse' && show(-1);
  chart.onfocus = () => chart.matches(':focus-visible') && current < 0 && show(columns.length - 1);
  chart.onblur = () => show(-1);
  chart.onkeydown = (e) => {
    const next = { ArrowLeft: current - 1, ArrowRight: current + 1, Home: 0, End: columns.length - 1 }[e.key];
    if (e.key === 'Escape') show(-1);
    if (next == null) return;
    e.preventDefault();
    show(Math.max(0, Math.min(columns.length - 1, next)));
  };
}

const RESULT_SERIES = [
  { key: 'success', name: 'Finished' },
  { key: 'failed', name: 'Failed' },
  { key: 'cancelled', name: 'Cancelled or unknown' },
];
function drawResults(spans, sums) {
  drawColumns($('#stats-results'), {
    spans,
    series: RESULT_SERIES,
    values: sums,
    whole: true,
    tick: (n) => n.toLocaleString(),
    label: 'Prints over time by result. Use the arrow keys to read each column.',
    rows: (n) => [
      ...RESULT_SERIES.filter((s) => s.key === 'success' || sums[n][s.key]).map((s) => [
        String(sums[n][s.key]),
        s.name,
        s.key,
      ]),
      ...(sums[n].rate == null ? [] : [[statsRate(sums[n]), 'success rate']]),
      ...(sums[n].minutes ? [[statsTime(sums[n].minutes), 'printing']] : []),
    ],
  });
}
function drawUse(spans, sums, total) {
  // Only offer what there is something to show of.
  const has = { grams: Boolean(total.grams), kwh: total.kwh != null, cost: total.cost != null },
    measure = has[statsMeasure] ? statsMeasure : Object.keys(has).find((k) => has[k]),
    both = measure === 'cost' && total.filamentCost != null && total.powerCost != null;
  $$('#stats-measure button').forEach((b) => {
    b.hidden = !has[b.dataset.measure];
    b.setAttribute('aria-pressed', String(b.dataset.measure === measure));
  });
  $('#stats-measure').hidden = Object.values(has).filter(Boolean).length < 2;
  $('#stats-cost-legend').hidden = !both;
  const title = { kwh: 'Electricity used', cost: 'Cost' }[measure] || 'Filament used';
  $('#stats-filament-title').textContent = title;
  $('#stats-filament-empty').hidden = Boolean(measure);
  $('#stats-filament').hidden = !measure;
  if (!measure) return;
  const most = Math.max(...sums.map((s) => s[measure] || 0)),
    whole = new Intl.NumberFormat([], {
      style: 'currency',
      currency: statsData.currency,
      minimumFractionDigits: 0,
      maximumFractionDigits: 2,
    });
  drawColumns($('#stats-filament'), {
    spans,
    series: [
      { key: 'filament', name: 'Filament' },
      { key: 'power', name: 'Electricity' },
    ],
    values: sums.map((s) =>
      measure === 'cost'
        ? { filament: s.filamentCost, power: s.powerCost }
        : measure === 'kwh'
          ? { power: s.kwh }
          : { filament: s.grams }
    ),
    // One unit for the whole axis.
    tick: (n) =>
      measure === 'cost'
        ? whole.format(n)
        : !n
          ? '0'
          : measure === 'kwh'
            ? n + ' kWh'
            : most >= 1000
              ? Number((n / 1000).toFixed(2)) + ' kg'
              : n + ' g',
    label: title + ' over time. Use the arrow keys to read each column.',
    rows: (n) => {
      const s = sums[n];
      if (measure === 'cost')
        return [
          ...(both
            ? [
                [statsMoney(s.filamentCost), 'filament', 'filament'],
                [statsMoney(s.powerCost), 'electricity', 'power'],
              ]
            : []),
          [statsMoney(s.cost), both ? 'together' : 'cost'],
        ];
      const used = measure === 'kwh' ? statsPower(s.kwh || 0) : s.grams ? showGrams(s.grams) : '0 g',
        cost = measure === 'kwh' ? s.powerCost : s.filamentCost;
      return [
        [used, measure === 'kwh' ? 'electricity' : 'filament'],
        ...(cost == null ? [] : [[statsMoney(cost), 'cost']]),
      ];
    },
  });
}

// ---------- Drawing ----------
function drawTiles(total) {
  const tiles = [
    ['Prints', total.prints.toLocaleString()],
    ['Success rate', statsRate(total)],
    ['Print time', statsTime(total.minutes)],
    ['Filament', statsGrams(total.grams)],
  ];
  if (total.filamentCost != null) tiles.push(['Filament cost', statsMoney(total.filamentCost)]);
  if (total.kwh != null)
    tiles.push(
      total.powerCost == null
        ? ['Electricity', statsPower(total.kwh)]
        : [`Electricity · ${statsPower(total.kwh)}`, statsMoney(total.powerCost)]
    );
  // Few prints may have both numbers, so each average comes from the prints that have it.
  const filament = total.priced ? total.pricedCost / total.priced : null,
    power = total.powered ? total.powerCost / total.powered : null;
  if (filament != null || power != null) tiles.push(['Cost per print', statsMoney((filament || 0) + (power || 0))]);
  if (total.lost) tiles.push(['Lost to failed prints', showGrams(total.lost)]);
  $('#stats-tiles').innerHTML = tiles
    .map(([k, v]) => `<div><dt>${escapeHTML(k)}</dt><dd>${escapeHTML(v)}</dd></div>`)
    .join('');
  // Say what the money is based on, or a missing price looks like a cheap print.
  const missing = total.prints - total.priced;
  $('#stats-note').hidden = !total.prints || (!missing && power == null);
  $('#stats-note').innerHTML =
    (power != null && filament != null
      ? `Cost per print is ${statsMoney(filament)} of filament (known for ${total.priced} of ${total.prints} prints) plus ${statsMoney(power)} of electricity (known for ${total.powered}).`
      : total.priced
        ? `The full cost is known for ${total.priced} of ${total.prints} prints. The rest are missing a filament weight or a spool price.`
        : 'To see what filament costs, add a price to your spools.') +
    (missing ? ' <button class="text-button" id="stats-to-filament">Go to Filament</button>' : '');
  if (missing) $('#stats-to-filament').onclick = () => openFilament();
}
function drawPrinterTable(prints) {
  const rows = groupPrints(prints, printerKey)
      .map((list) => ({ name: list[0].printer, ...addUp(list) }))
      .sort((a, b) => b.minutes - a.minutes || a.name.localeCompare(b.name)),
    most = Math.max(...rows.map((r) => r.minutes), 1);
  // On a phone each printer is a small card, and the labels take over from the table's headings.
  const cell = (label, value) => `<td data-label="${label}">${value}</td>`;
  $('#stats-printer-rows').innerHTML = rows
    .map(
      (r) =>
        `<tr><th scope="row">${escapeHTML(r.name)}</th><td class="bar-cell" data-label="Print time"><span class="stat-bar"><i data-progress="${(100 * r.minutes) / most}"></i></span>${statsTime(r.minutes)}</td>` +
        cell('Prints', r.prints.toLocaleString()) +
        cell('Success', statsRate(r)) +
        cell('Filament', statsGrams(r.grams)) +
        '<td class="power-cell" data-label="Electricity">' +
        statsPower(r.kwh) +
        '</td>' +
        cell('Cost', statsMoney(r.cost)) +
        '</tr>'
    )
    .join('');
}
function drawTopFilament(prints) {
  const groups = new Map();
  for (const u of prints.flatMap((p) => p.usage)) {
    const key = u.name + '|' + u.color,
      g = groups.get(key) || { name: u.name || 'Unknown filament', color: u.color, grams: 0 };
    g.grams += u.grams;
    groups.set(key, g);
  }
  const all = [...groups.values()].sort((a, b) => b.grams - a.grams),
    shown = all.slice(0, 6),
    others = all.slice(6);
  if (others.length)
    shown.push({
      name: `${others.length} other${others.length === 1 ? '' : 's'}`,
      color: '',
      grams: others.reduce((sum, g) => sum + g.grams, 0),
    });
  const most = Math.max(...shown.map((g) => g.grams), 1);
  $('#stats-top-filament').hidden = !all.length;
  $('#stats-filament-list').innerHTML = shown
    .map(
      (g) =>
        `<li><span class="job-filament"><i${g.color ? ` data-swatch="${escapeHTML(g.color)}"` : ''}></i>${escapeHTML(g.name)}</span><span class="stat-bar"><i data-progress="${(100 * g.grams) / most}"></i></span><b>${showGrams(g.grams)}</b></li>`
    )
    .join('');
}
function drawTopModels(prints) {
  const rows = groupPrints(
    prints.filter((p) => p.state === 'success'),
    (p) => p.model_id || 'name:' + p.name
  )
    .map((list) => ({ id: list[0].model_id, name: list[0].model || list[0].name, ...addUp(list) }))
    .sort((a, b) => b.prints - a.prints || b.minutes - a.minutes)
    .slice(0, 6);
  $('#stats-top-models').hidden = !rows.length;
  $('#stats-model-list').innerHTML = rows
    .map((r) => {
      const facts = [statsTime(r.minutes), r.grams && showGrams(r.grams), r.cost != null && statsMoney(r.cost)].filter(
          Boolean
        ),
        name = escapeHTML(r.name);
      return `<li><div>${r.id ? `<a href="/models/${escapeHTML(r.id)}" data-open="${escapeHTML(r.id)}">${name}</a>` : `<span>${name}</span>`}<small>${escapeHTML(facts.join(' · '))}</small></div><b>${r.prints}×</b></li>`;
    })
    .join('');
}
function renderStats() {
  const prints = shownPrints(),
    total = addUp(prints);
  $('#stats-energy-problem').hidden = !statsData.energy_problem;
  $('#stats-energy-problem').textContent = `Electricity isn’t updating. ${statsData.energy_problem || ''}`;
  $('#stats-empty').hidden = statsData.recorded;
  $('#stats-none').hidden = !statsData.recorded || Boolean(prints.length);
  $('#stats-body').hidden = !prints.length;
  $('#stats-export').disabled = !prints.length;
  if (!prints.length) return;
  const spans = statsPeriods(statsLoaded, statsData.prints),
    sums = spans.map((span) =>
      addUp(
        prints.filter((p) => {
          const at = new Date(p.started_at);
          return at >= span.from && at < span.to;
        })
      )
    );
  drawTiles(total);
  drawResults(spans, sums);
  $('#stats').classList.toggle('has-power', total.kwh != null);
  drawUse(spans, sums, total);
  drawPrinterTable(prints);
  drawTopFilament(prints);
  drawTopModels(prints);
  $('#stats-period-rows').innerHTML = spans
    .map((span, n) => [span, sums[n]])
    .filter(([, s]) => s.prints)
    .reverse()
    .map(
      ([span, s]) =>
        `<tr><th scope="row">${escapeHTML(span.title)}</th><td>${s.success}</td><td>${s.failed}</td><td>${s.cancelled}</td><td>${statsRate(s)}</td><td>${statsTime(s.minutes)}</td><td>${statsGrams(s.grams)}</td><td class="power-cell">${statsPower(s.kwh)}</td><td>${statsMoney(s.cost)}</td></tr>`
    )
    .join('');
  paintLive($('#stats-body'));
}
$('#stats-period').onchange = loadStats;
$('#stats-printer').onchange = renderStats;
$('#stats-measure').onclick = (e) => {
  const button = e.target.closest('[data-measure]');
  if (!button) return;
  statsMeasure = button.dataset.measure;
  renderStats();
};

// ---------- Spreadsheet ----------
function csvCell(value) {
  let text = String(value ?? '');
  // A name that starts like a formula must stay text when a spreadsheet opens the file.
  if (typeof value === 'string' && /^[=+\-@\t\r]/.test(text)) text = "'" + text;
  return /[",\r\n]/.test(text) ? '"' + text.replace(/"/g, '""') + '"' : text;
}
function statsSheet(prints) {
  const two = (n) => String(n).padStart(2, '0'),
    stamp = (iso) => {
      const d = new Date(iso);
      return `${d.getFullYear()}-${two(d.getMonth() + 1)}-${two(d.getDate())} ${two(d.getHours())}:${two(d.getMinutes())}`;
    },
    round = (n, places) => Number(n.toFixed(places));
  const lines = [
    [
      'Started',
      'Ended',
      'Minutes',
      'Printer',
      'Print',
      'Model',
      'Project',
      'Result',
      'Filament',
      'Grams',
      'Filament cost',
      'kWh',
      'Electricity cost',
      'Currency',
      'Estimated',
      'Error',
      'Notes',
    ],
  ];
  for (const p of prints) {
    const t = addUp([p]);
    lines.push([
      stamp(p.started_at),
      stamp(p.ended_at),
      p.minutes,
      p.printer,
      p.name,
      p.model,
      p.project,
      (JOB_STATES[p.state] || JOB_STATES.unknown)[1],
      p.usage.map((u) => `${u.name || 'Unknown filament'} ${round(u.grams, 1)} g`).join('; '),
      t.weighed ? round(t.grams, 1) : '',
      // Part of a cost would look like all of it.
      t.priced ? round(t.filamentCost, 2) : '',
      p.kwh == null ? '' : round(p.kwh, 3),
      p.energy_cost == null ? '' : round(p.energy_cost, 3),
      t.priced || t.powered ? statsData.currency : '',
      p.approx || p.energy_approx || p.usage.some((u) => u.approx) ? 'yes' : '',
      p.error,
      p.notes,
    ]);
  }
  return lines.map((line) => line.map(csvCell).join(',')).join('\r\n') + '\r\n';
}
$('#stats-export').onclick = () => {
  // The mark at the start tells Excel the file is UTF-8.
  const url = URL.createObjectURL(new Blob(['\ufeff' + statsSheet(shownPrints())], { type: 'text/csv' })),
    link = document.createElement('a'),
    now = new Date();
  link.href = url;
  link.download = `forma-prints-${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, '0')}-${String(now.getDate()).padStart(2, '0')}.csv`;
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 10000);
};

if (location.pathname.startsWith('/stats')) statsRoute();
