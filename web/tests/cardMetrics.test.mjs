// The reading-speed chip: thresholds come from the gate, and a missing span is never a guess.

import assert from 'node:assert/strict';
import test from 'node:test';

import { MAX_CPS, MAX_DUR, cardMetrics, cps, cpsChip } from '../src/lib/cardMetrics.js';

test('cps is characters over duration, and null when either side is unusable', () => {
  assert.equal(cps('abcd', 0, 2), 2);
  assert.equal(cps('', 0, 2), null);
  assert.equal(cps('abcd', 2, 2), null);
  assert.equal(cps('abcd', 3, 1), null);
});

test('the gate budget is the threshold, not an invented one', () => {
  const at = cardMetrics('a'.repeat(17), { start: 0, end: 1 });
  assert.equal(at.cps, 17);
  assert.deepEqual(at.faults, [], 'exactly at MAX_CPS passes');

  const over = cardMetrics('a'.repeat(18), { start: 0, end: 1 });
  assert.ok(over.faults.includes('cps'));
});

test('a card over the duration budget is flagged even when its speed is fine', () => {
  const m = cardMetrics('short', { start: 0, end: MAX_DUR + 0.1 });
  assert.ok(m.faults.includes('duration'));
  assert.equal(m.dur, MAX_DUR + 0.1);
});

test('line length, line count and total characters each have their own fault', () => {
  assert.ok(cardMetrics('x'.repeat(50)).faults.includes('line'));
  assert.ok(cardMetrics('a\nb\nc').faults.includes('lines'));
  assert.ok(cardMetrics('y'.repeat(89)).faults.includes('chars'));
  assert.deepEqual(cardMetrics('short line').faults, []);
});

test('a missing span reports no speed rather than a guessed one', () => {
  const m = cardMetrics('some text', null);
  assert.equal(m.cps, null);
  assert.equal(m.dur, null);
  assert.equal(cpsChip(m).tone, 'muted');
});

test('the chip is green inside the budget and amber outside it', () => {
  assert.equal(cpsChip(cardMetrics('a'.repeat(10), { start: 0, end: 1 })).tone, 'ok');
  const over = cpsChip(cardMetrics('a'.repeat(30), { start: 0, end: 1 }));
  assert.equal(over.tone, 'warn');
  assert.equal(over.label, (30).toFixed(1) + ' CPS');
  assert.match(over.title, new RegExp(String(MAX_CPS)));
});
