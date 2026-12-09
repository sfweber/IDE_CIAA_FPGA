// Pruebas de la logica de la grilla (web/editor_ondas.js), sin navegador.
// Correr desde la raiz del repositorio:  node tests/test_grilla.js
'use strict';
var assert = require('assert');
var L = require('../web/editor_ondas.js');

// tiempos
assert.strictEqual(L.timeToFs('20ns'), 20e6);
assert.strictEqual(L.timeToFs('4.1ns'), 4100000);
assert.strictEqual(L.timeToFs('12.5 ns'), 12500000);
assert.strictEqual(L.timeToFs('0ns'), null);
assert.strictEqual(L.timeToFs('veinte'), null);
assert.strictEqual(L.fsToTime(20e6), '20 ns');
assert.strictEqual(L.fsToTime(12500000), '12500 ps');
assert.strictEqual(L.fsToTime(0), '0');

// valores de vectores
assert.strictEqual(L.parseValue('10', 4, 'dec'), '1010');
assert.strictEqual(L.parseValue('a', 4, 'hex'), '1010');
assert.strictEqual(L.parseValue('0xA', 4, 'bin'), '1010');
assert.strictEqual(L.parseValue('0b11', 4, 'dec'), '0011');
assert.strictEqual(L.parseValue('16', 4, 'dec'), null);
assert.strictEqual(L.parseValue('12', 4, 'bin'), null);
assert.strictEqual(L.parseValue('', 4, 'dec'), null);
assert.strictEqual(L.formatValue('1010', 'hex'), 'A');
assert.strictEqual(L.formatValue('1010', 'dec'), '10');
assert.strictEqual(L.formatValue('UUUU', 'hex'), 'U');
assert.strictEqual(L.formatValue('1X0Z', 'hex'), '1X0Z');

// filas
assert.deepStrictEqual(L.resizeCells(['1', '0'], 4, 1), ['1', '0', '0', '0']);
assert.deepStrictEqual(L.resizeCells(['1', '0', '1'], 2, 1), ['1', '0']);
assert.deepStrictEqual(L.resizeCells(undefined, 2, 3), ['000', '000']);
var cells = ['00', '00', '11', '00'];
L.fillRun(cells, 0, '01');
assert.deepStrictEqual(cells, ['01', '01', '11', '00']);

// tramos
assert.deepStrictEqual(L.cellSegments(['0', '0', '1'], 10), [
  { t0: 0, t1: 20, value: '0' }, { t0: 20, t1: 30, value: '1' }
]);
assert.deepStrictEqual(L.clockSegments(1, 20), [
  { t0: 0, t1: 10, value: '0' }, { t0: 10, t1: 20, value: '1' }
]);
assert.deepStrictEqual(L.changeSegments([[0, 'U'], [10, '1'], [50, '0']], 40), [
  { t0: 0, t1: 10, value: 'U' }, { t0: 10, t1: 40, value: '1' }
]);
assert.deepStrictEqual(L.changeSegments(undefined, 40), []);

// lo que se manda a guardar: sin el reloj, sin salidas, ajustado a la cantidad de ciclos
var model = {
  clock: 'clk', period: '20 ns', cycles: 3,
  ports: [
    { name: 'clk', direction: 'in', width: 1, supported: true },
    { name: 'x', direction: 'in', width: 1, supported: true },
    { name: 'raro', direction: 'in', width: 0, supported: false },
    { name: 'z', direction: 'out', width: 1, supported: true }
  ],
  inputs: { x: ['1'], clk: ['1', '1'] }
};
assert.deepStrictEqual(L.buildStimulus(model), {
  clock: 'clk', period: '20ns', cycles: 3, inputs: { x: ['1', '1', '1'] }
});

console.log('grilla: todas las comprobaciones pasaron');
