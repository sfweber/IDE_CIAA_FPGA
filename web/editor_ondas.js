// Editor de formas de onda del IDE CIAA FPGA.
// La pagina solo dibuja y guarda lo dibujado: los puertos, el testbench y la
// simulacion los resuelve el programa (src/editor_ondas.py) con GHDL.
(function () {
  'use strict';

  // ------------------------------------------------------------------ logica (sin pantalla)

  var UNITS = { fs: 1, ps: 1e3, ns: 1e6, us: 1e9, ms: 1e12 };

  function timeToFs(text) {
    var m = /^\s*(\d+(?:\.\d+)?)\s*(fs|ps|ns|us|ms)\s*$/.exec(text || '');
    if (!m) return null;
    var fs = Math.round(parseFloat(m[1]) * UNITS[m[2]]);
    return fs > 0 ? fs : null;
  }

  function fsToTime(fs) {
    if (!fs) return '0';
    var order = ['ms', 'us', 'ns', 'ps'];
    for (var i = 0; i < order.length; i++) {
      if (fs % UNITS[order[i]] === 0) return (fs / UNITS[order[i]]) + ' ' + order[i];
    }
    return fs + ' fs';
  }

  // Texto escrito por el usuario -> binario del ancho del puerto, o null si no es valido.
  // Sin prefijo vale la base elegida; 0b, 0x y 0d la fuerzan.
  function parseValue(text, width, radix) {
    var t = String(text == null ? '' : text).trim().toLowerCase().replace(/_/g, '');
    var m = /^0([bxd])(.+)$/.exec(t);
    if (m) { radix = { b: 'bin', x: 'hex', d: 'dec' }[m[1]]; t = m[2]; }
    var value;
    try {
      if (radix === 'bin') { if (!/^[01]+$/.test(t)) return null; value = BigInt('0b' + t); }
      else if (radix === 'hex') { if (!/^[0-9a-f]+$/.test(t)) return null; value = BigInt('0x' + t); }
      else { if (!/^\d+$/.test(t)) return null; value = BigInt(t); }
    } catch (e) { return null; }
    if (value >= (BigInt(1) << BigInt(width))) return null;
    var bits = value.toString(2);
    while (bits.length < width) bits = '0' + bits;
    return bits;
  }

  function formatValue(bits, radix) {
    if (!/^[01]+$/.test(bits)) {
      // U, X, Z...: si todos los bits coinciden se muestra una sola letra.
      return /^(.)\1*$/.test(bits) ? bits.charAt(0) : bits;
    }
    if (radix === 'bin' || bits.length === 1) return bits;
    var value = BigInt('0b' + bits);
    if (radix === 'dec') return value.toString(10);
    var hex = value.toString(16).toUpperCase();
    var digits = Math.ceil(bits.length / 4);
    while (hex.length < digits) hex = '0' + hex;
    return hex;
  }

  function zeros(width) { return new Array(width + 1).join('0'); }

  // Ajusta una fila a la cantidad de ciclos: al alargar repite el ultimo valor.
  function resizeCells(cells, cycles, width) {
    var out = (cells || []).slice(0, cycles);
    var last = out.length ? out[out.length - 1] : zeros(width);
    while (out.length < cycles) out.push(last);
    return out;
  }

  // Cambia el valor desde el ciclo k hasta el proximo cambio que ya estaba dibujado.
  function fillRun(cells, k, value) {
    var old = cells[k];
    for (var i = k; i < cells.length && cells[i] === old; i++) cells[i] = value;
  }

  // Tramos de valor constante de una entrada dibujada: [{t0, t1, value}] en fs.
  function cellSegments(cells, periodFs) {
    var segs = [];
    for (var k = 0; k < cells.length; k++) {
      var last = segs[segs.length - 1];
      if (last && last.value === cells[k]) last.t1 = (k + 1) * periodFs;
      else segs.push({ t0: k * periodFs, t1: (k + 1) * periodFs, value: cells[k] });
    }
    return segs;
  }

  function clockSegments(cycles, periodFs) {
    var segs = [];
    for (var k = 0; k < cycles; k++) {
      segs.push({ t0: k * periodFs, t1: (k + 0.5) * periodFs, value: '0' });
      segs.push({ t0: (k + 0.5) * periodFs, t1: (k + 1) * periodFs, value: '1' });
    }
    return segs;
  }

  // Cambios de una simulacion [[fs, valor], ...] -> tramos hasta endFs.
  function changeSegments(changes, endFs) {
    var segs = [];
    for (var i = 0; i < (changes || []).length; i++) {
      var t0 = changes[i][0];
      if (t0 >= endFs) break;
      var t1 = i + 1 < changes.length ? Math.min(changes[i + 1][0], endFs) : endFs;
      if (t1 > t0) segs.push({ t0: t0, t1: t1, value: String(changes[i][1]) });
    }
    return segs;
  }

  // Lo que se le manda al programa para guardar o simular.
  function buildStimulus(model) {
    var inputs = {};
    model.ports.forEach(function (port) {
      if (port.direction !== 'in' || !port.supported || port.name === model.clock) return;
      inputs[port.name] = resizeCells(model.inputs[port.name], model.cycles, port.width);
    });
    return { clock: model.clock || null, period: model.period.replace(/\s+/g, ''), cycles: model.cycles, inputs: inputs };
  }

  var Logic = {
    timeToFs: timeToFs, fsToTime: fsToTime, parseValue: parseValue, formatValue: formatValue,
    resizeCells: resizeCells, fillRun: fillRun, cellSegments: cellSegments, clockSegments: clockSegments,
    changeSegments: changeSegments, buildStimulus: buildStimulus
  };
  if (typeof module !== 'undefined' && module.exports) { module.exports = Logic; return; }

  // ------------------------------------------------------------------ pantalla

  var ROW = 46, RULER = 28, PAD = 9, MAX_CYCLES = 1024;
  var COLORS = {
    grid: '#e4e7ec', edge: '#f1dfb5', ruler: '#5b6472', rowLine: '#eef0f3',
    input: '#1f5fbf', inputFill: 'rgba(31,95,191,0.10)',
    clock: '#6b7280', clockFill: 'rgba(107,114,128,0.08)',
    output: '#b3261e', outputFill: 'rgba(179,38,30,0.10)',
    unknown: '#d97706', unknownFill: 'rgba(217,119,6,0.18)', hover: 'rgba(31,95,191,0.08)', text: '#1f2937'
  };

  var token = new URLSearchParams(location.search).get('token') || '';
  var el = function (id) { return document.getElementById(id); };
  var model = { top: '', ports: [], clock: null, period: '20ns', cycles: 16, inputs: {} };
  var view = { cell: 48, radix: 'bin', rows: [], hover: null, drag: null };
  var sim = { waves: null, endFs: 0, stale: true, busy: false, again: false, timer: null, testbench: '' };
  // exists: el archivo de estimulos ya esta en disco. unsaved: hay cambios que todavia no se guardaron.
  var file = { exists: false, unsaved: false };

  function api(path, body) {
    var options = { method: body === undefined ? 'GET' : 'POST', headers: { 'X-Token': token } };
    if (body !== undefined) { options.headers['Content-Type'] = 'application/json'; options.body = JSON.stringify(body); }
    return fetch(path, options).then(function (response) { return response.json(); });
  }

  function periodFs() { return timeToFs(model.period); }

  function setStatus(text, kind) {
    el('status').textContent = text;
    el('status').className = 'status ' + (kind || '');
  }

  function showProblem(title, detail) {
    el('problem').hidden = !title;
    el('problemTitle').textContent = title || '';
    el('problemLog').textContent = detail || '';
    el('problemLog').hidden = !detail;
  }

  // Del registro de las herramientas, las lineas que dicen que paso.
  function relevantLog(log) {
    var lines = String(log || '').split(/\r?\n/).filter(function (line) {
      return /error|warning|aviso|assert/i.test(line) && !/^\$ /.test(line);
    });
    return lines.join('\n');
  }

  // ---- filas

  function buildRows() {
    var rows = [];
    var port = function (name) { return model.ports.filter(function (p) { return p.name === name; })[0]; };
    if (model.clock && port(model.clock)) rows.push({ kind: 'clock', port: port(model.clock) });
    model.ports.forEach(function (p) {
      if (p.direction === 'in' && p.name !== model.clock) rows.push({ kind: p.supported ? 'in' : 'bad', port: p });
    });
    model.ports.forEach(function (p) {
      if (p.direction !== 'in') rows.push({ kind: p.supported ? 'out' : 'bad', port: p });
    });
    view.rows = rows;
    var labels = el('labels');
    labels.innerHTML = '';
    rows.forEach(function (row) {
      var item = document.createElement('div');
      item.className = 'label ' + row.kind;
      var name = document.createElement('span');
      name.className = 'name';
      name.textContent = row.port.name;
      var note = document.createElement('span');
      note.className = 'note';
      var what = { clock: 'reloj', 'in': 'entrada', out: 'salida', bad: 'tipo no admitido' }[row.kind];
      note.textContent = what + (row.port.width > 1 ? ' · ' + row.port.width + ' bits' : '');
      item.appendChild(name);
      item.appendChild(note);
      labels.appendChild(item);
    });
  }

  function fillClockSelect() {
    var select = el('clock');
    select.innerHTML = '';
    var none = document.createElement('option');
    none.value = '';
    none.textContent = 'sin reloj (combinacional)';
    select.appendChild(none);
    model.ports.forEach(function (p) {
      if (p.direction !== 'in' || p.width !== 1 || !p.supported) return;
      var option = document.createElement('option');
      option.value = p.name;
      option.textContent = p.name;
      select.appendChild(option);
    });
    select.value = model.clock || '';
  }

  // ---- dibujo

  function draw() {
    var canvas = el('waves');
    var ratio = window.devicePixelRatio || 1;
    var width = model.cycles * view.cell + 1;
    var height = RULER + view.rows.length * ROW + 1;
    canvas.style.width = width + 'px';
    canvas.style.height = height + 'px';
    canvas.width = Math.round(width * ratio);
    canvas.height = Math.round(height * ratio);
    var ctx = canvas.getContext('2d');
    ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
    ctx.fillStyle = '#ffffff';
    ctx.fillRect(0, 0, width, height);
    var period = periodFs() || 1;
    var xOf = function (fs) { return fs / period * view.cell; };

    // regla y grilla
    ctx.font = '11px "Segoe UI", system-ui, sans-serif';
    ctx.textBaseline = 'middle';
    var every = view.cell >= 34 ? 1 : view.cell >= 17 ? 2 : view.cell >= 9 ? 5 : 10;
    for (var k = 0; k <= model.cycles; k++) {
      var x = k * view.cell + 0.5;
      ctx.strokeStyle = COLORS.grid;
      ctx.beginPath(); ctx.moveTo(x, RULER - 6); ctx.lineTo(x, height); ctx.stroke();
      if (model.clock && k < model.cycles) {
        ctx.strokeStyle = COLORS.edge;
        ctx.setLineDash([3, 3]);
        ctx.beginPath(); ctx.moveTo(x + view.cell / 2, RULER); ctx.lineTo(x + view.cell / 2, height); ctx.stroke();
        ctx.setLineDash([]);
      }
      if (k < model.cycles && k % every === 0) {
        ctx.fillStyle = COLORS.ruler;
        ctx.textAlign = 'left';
        var label = view.cell * every >= 78 ? fsToTime(k * period) : String(k);
        ctx.fillText(label, x + 4, RULER / 2 - 1);
      }
    }

    view.rows.forEach(function (row, index) {
      var y0 = RULER + index * ROW;
      ctx.strokeStyle = COLORS.rowLine;
      ctx.beginPath(); ctx.moveTo(0, y0 + ROW + 0.5); ctx.lineTo(width, y0 + ROW + 0.5); ctx.stroke();
      if (view.hover && view.hover.row === index && row.kind === 'in') {
        ctx.fillStyle = COLORS.hover;
        ctx.fillRect(view.hover.k * view.cell + 1, y0 + 1, view.cell - 1, ROW - 1);
      }
      var segs = null, color = COLORS.input, fill = COLORS.inputFill, alpha = 1;
      if (row.kind === 'clock') { segs = clockSegments(model.cycles, period); color = COLORS.clock; fill = COLORS.clockFill; }
      else if (row.kind === 'in') { segs = cellSegments(resizeCells(model.inputs[row.port.name], model.cycles, row.port.width), period); }
      else if (row.kind === 'out') {
        color = COLORS.output; fill = COLORS.outputFill;
        var changes = sim.waves && sim.waves[row.port.name.toLowerCase()];
        if (changes) { segs = changeSegments(changes, model.cycles * period); alpha = sim.stale ? 0.3 : 1; }
      }
      if (!segs) {
        ctx.fillStyle = '#9aa3af';
        ctx.textAlign = 'left';
        ctx.fillText(row.kind === 'bad' ? 'tipo de puerto no admitido para dibujar' : 'sin simular', 8, y0 + ROW / 2);
        return;
      }
      ctx.globalAlpha = alpha;
      if (row.port.width === 1) drawBit(ctx, segs, xOf, y0, color, fill);
      else drawBus(ctx, segs, xOf, y0, color, fill);
      ctx.globalAlpha = 1;
    });
  }

  function drawBit(ctx, segs, xOf, y0, color, fill) {
    var hi = y0 + PAD, lo = y0 + ROW - PAD, previous = null;
    ctx.lineWidth = 1.6;
    segs.forEach(function (seg) {
      var x0 = xOf(seg.t0), x1 = xOf(seg.t1);
      if (seg.value !== '0' && seg.value !== '1') {
        ctx.fillStyle = COLORS.unknownFill;
        ctx.fillRect(x0, hi, x1 - x0, lo - hi);
        ctx.strokeStyle = COLORS.unknown;
        ctx.strokeRect(x0 + 0.5, hi + 0.5, x1 - x0 - 1, lo - hi - 1);
        if (x1 - x0 > 12) { ctx.fillStyle = COLORS.unknown; ctx.textAlign = 'center'; ctx.fillText(seg.value, (x0 + x1) / 2, (hi + lo) / 2); }
        previous = null;
        return;
      }
      var y = seg.value === '1' ? hi : lo;
      if (seg.value === '1') { ctx.fillStyle = fill; ctx.fillRect(x0, hi, x1 - x0, lo - hi); }
      ctx.strokeStyle = color;
      ctx.beginPath();
      if (previous !== null && previous !== y) { ctx.moveTo(x0, previous); ctx.lineTo(x0, y); } else { ctx.moveTo(x0, y); }
      ctx.lineTo(x1, y);
      ctx.stroke();
      previous = y;
    });
    ctx.lineWidth = 1;
  }

  function drawBus(ctx, segs, xOf, y0, color, fill) {
    var hi = y0 + PAD, lo = y0 + ROW - PAD, mid = (hi + lo) / 2;
    segs.forEach(function (seg) {
      var x0 = xOf(seg.t0), x1 = xOf(seg.t1), slant = Math.min(4, (x1 - x0) / 2);
      var known = /^[01]+$/.test(seg.value);
      ctx.beginPath();
      ctx.moveTo(x0, mid); ctx.lineTo(x0 + slant, hi); ctx.lineTo(x1 - slant, hi); ctx.lineTo(x1, mid);
      ctx.lineTo(x1 - slant, lo); ctx.lineTo(x0 + slant, lo); ctx.closePath();
      ctx.fillStyle = known ? fill : COLORS.unknownFill;
      ctx.fill();
      ctx.strokeStyle = known ? color : COLORS.unknown;
      ctx.lineWidth = 1.4;
      ctx.stroke();
      ctx.lineWidth = 1;
      var text = formatValue(seg.value, view.radix);
      if (ctx.measureText(text).width < x1 - x0 - 8) {
        ctx.fillStyle = known ? COLORS.text : COLORS.unknown;
        ctx.textAlign = 'center';
        ctx.fillText(text, (x0 + x1) / 2, mid);
      }
    });
  }

  // ---- edicion

  function locate(event) {
    var box = el('waves').getBoundingClientRect();
    var row = Math.floor((event.clientY - box.top - RULER) / ROW);
    var k = Math.floor((event.clientX - box.left) / view.cell);
    if (row < 0 || row >= view.rows.length || k < 0 || k >= model.cycles) return null;
    return { row: row, k: k };
  }

  function cellsOf(port) {
    model.inputs[port.name] = resizeCells(model.inputs[port.name], model.cycles, port.width);
    return model.inputs[port.name];
  }

  function onPointerDown(event) {
    var at = locate(event);
    if (!at) return;
    var row = view.rows[at.row];
    if (row.kind !== 'in') return;
    var cells = cellsOf(row.port);
    if (row.port.width === 1) {
      var value = cells[at.k] === '1' ? '0' : '1';
      cells[at.k] = value;
      view.drag = { row: at.row, value: value, last: at.k };
      el('waves').setPointerCapture(event.pointerId);
      edited(false);
    } else {
      askBusValue(row.port, cells, at.k);
    }
  }

  function onPointerMove(event) {
    var at = locate(event);
    if (view.drag) {
      if (!at) return;
      var cells = cellsOf(view.rows[view.drag.row].port);
      var from = Math.min(view.drag.last, at.k), to = Math.max(view.drag.last, at.k);
      for (var k = from; k <= to; k++) cells[k] = view.drag.value;
      view.drag.last = at.k;
      edited(false);
      return;
    }
    var changed = JSON.stringify(at) !== JSON.stringify(view.hover);
    view.hover = at;
    if (changed) draw();
  }

  function onPointerUp() {
    if (!view.drag) return;
    view.drag = null;
    edited(true);
  }

  function askBusValue(port, cells, k) {
    var names = { bin: 'binario', hex: 'hexadecimal', dec: 'decimal' };
    var current = formatValue(cells[k], view.radix);
    var answer = window.prompt(
      'Valor de ' + port.name + ' desde el ciclo ' + k + ' (' + port.width + ' bits, en ' + names[view.radix] +
      ').\nTambién se puede escribir con prefijo: 0b1010, 0xA o 0d10.', current);
    if (answer === null) return;
    var bits = parseValue(answer, port.width, view.radix);
    if (bits === null) {
      setStatus('«' + answer + '» no es un valor ' + names[view.radix] + ' de ' + port.width + ' bits.', 'error');
      return;
    }
    fillRun(cells, k, bits);
    edited(true);
  }

  // Algo cambio en lo dibujado: la simulacion queda vieja y, si corresponde, se repite.
  function edited(finished) {
    sim.stale = true;
    file.unsaved = true;
    draw();
    if (!finished) return;
    if (el('auto').checked) scheduleSimulation();
    else setStatus('Hay cambios sin simular.', '');
  }

  function scheduleSimulation() {
    clearTimeout(sim.timer);
    sim.timer = setTimeout(simulate, 350);
  }

  function inputsValid() {
    var ok = periodFs() !== null && !(model.clock && periodFs() % 2);
    el('period').classList.toggle('invalid', !ok);
    if (!ok) setStatus('El período no es válido. Ejemplos: 20ns, 1us, 500ps.', 'error');
    return ok;
  }

  function simulate() {
    clearTimeout(sim.timer);
    if (!inputsValid()) return;
    if (sim.busy) { sim.again = true; return; }
    sim.busy = true;
    setStatus('Simulando…', 'busy');
    // Un dibujo nuevo que nadie toco no se guarda: abrir y cerrar no crea el archivo.
    var persist = file.exists || file.unsaved;
    api('/api/simulate', { stimulus: buildStimulus(model), persist: persist }).then(function (result) {
      if (persist && (result.ok || result.log !== undefined)) { file.exists = true; file.unsaved = sim.again; }
      if (result.ok) {
        sim.waves = result.waves;
        sim.endFs = result.end_fs;
        sim.testbench = result.testbench || '';
        sim.stale = sim.again;
        el('testbench').textContent = sim.testbench;
        showProblem('', '');
        setStatus('Simulado: ' + fsToTime(result.end_fs) + (persist ? '. Estímulos guardados.' : '.'), 'ok');
      } else {
        showProblem(result.error || 'La simulación falló.', relevantLog(result.log));
        setStatus('La simulación falló.', 'error');
      }
    }).catch(function () {
      setStatus('No hay respuesta del programa. ¿Se cerró la consola?', 'error');
    }).then(function () {
      sim.busy = false;
      draw();
      if (sim.again) { sim.again = false; simulate(); }
    });
  }

  // ---- carga inicial

  function load() {
    setStatus('Leyendo el diseño…', 'busy');
    api('/api/state').then(function (state) {
      el('top').textContent = state.top || '';
      if (!state.ok) {
        el('editor').hidden = true;
        showProblem(state.error || 'No se pudo leer el diseño.', relevantLog(state.log));
        setStatus('Corrija el VHDL y pulse «Volver a leer el diseño».', 'error');
        return;
      }
      el('editor').hidden = false;
      showProblem('', '');
      model.top = state.top;
      model.ports = state.ports;
      model.clock = state.stimulus.clock;
      model.period = state.stimulus.period;
      model.cycles = state.stimulus.cycles;
      model.inputs = {};
      Object.keys(state.stimulus.inputs).forEach(function (name) { model.inputs[name] = state.stimulus.inputs[name].slice(); });
      el('period').value = model.period;
      el('cycles').value = model.cycles;
      el('file').textContent = state.stimulus_file;
      fillClockSelect();
      buildRows();
      sim.waves = null;
      sim.stale = true;
      file.exists = !!state.stimulus_exists;
      file.unsaved = false;
      draw();
      var notes = (state.warnings || []).slice();
      var bad = state.ports.filter(function (p) { return !p.supported; }).map(function (p) { return p.name + ' (' + p.type + ')'; });
      if (bad.length) notes.push('Puertos de un tipo que no se puede dibujar: ' + bad.join(', ') + '. Se admiten std_logic, std_logic_vector, unsigned y signed.');
      el('notes').textContent = notes.join(' ');
      el('notes').hidden = !notes.length;
      if (bad.length) setStatus('El diseño tiene puertos que no se pueden dibujar.', 'error');
      else simulate();
    }).catch(function () {
      setStatus('No hay respuesta del programa. ¿Se cerró la consola?', 'error');
    });
  }

  function start() {
    var canvas = el('waves');
    canvas.addEventListener('pointerdown', onPointerDown);
    canvas.addEventListener('pointermove', onPointerMove);
    canvas.addEventListener('pointerup', onPointerUp);
    canvas.addEventListener('pointercancel', onPointerUp);
    canvas.addEventListener('pointerleave', function () { if (!view.drag && view.hover) { view.hover = null; draw(); } });

    el('clock').addEventListener('change', function () {
      model.clock = el('clock').value || null;
      buildRows();
      edited(true);
    });
    el('period').addEventListener('change', function () {
      model.period = el('period').value.trim();
      if (inputsValid()) edited(true); else draw();
    });
    el('cycles').addEventListener('change', function () {
      var n = Math.round(Number(el('cycles').value));
      if (!(n >= 1)) n = 1;
      if (n > MAX_CYCLES) n = MAX_CYCLES;
      el('cycles').value = n;
      model.cycles = n;
      edited(true);
    });
    el('radix').addEventListener('change', function () { view.radix = el('radix').value; draw(); });
    el('zoom').addEventListener('input', function () { view.cell = Number(el('zoom').value); draw(); });
    el('simulate').addEventListener('click', simulate);
    el('reload').addEventListener('click', load);
    el('reload2').addEventListener('click', load);
    el('viewer').addEventListener('click', function () {
      api('/api/view', {}).then(function (result) {
        setStatus(result.ok ? 'Se abrió el visor externo con las señales internas.' : result.error, result.ok ? 'ok' : 'error');
      });
    });
    el('close').addEventListener('click', function () {
      var finish = function () {
        api('/api/close', {}).then(function () {
          document.body.innerHTML = '<p class="bye">Estímulos guardados. Ya puede cerrar esta pestaña y volver al asistente.</p>';
          window.close();
        });
      };
      if (!inputsValid()) return;
      api('/api/save', { stimulus: buildStimulus(model) }).then(function (result) {
        if (result.ok) { file.unsaved = false; finish(); } else setStatus(result.error || 'No se pudo guardar.', 'error');
      });
    });

    setInterval(function () { api('/api/ping', {}).catch(function () {}); }, 5000);
    // Cerrar o recargar la pestaña con cambios sin guardar pide confirmacion.
    window.addEventListener('beforeunload', function (event) {
      if (!file.unsaved) return;
      event.preventDefault();
      event.returnValue = '';
    });
    window.addEventListener('pagehide', function () {
      if (navigator.sendBeacon) navigator.sendBeacon('/api/bye?token=' + encodeURIComponent(token));
    });
    load();
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start);
  else start();
})();
