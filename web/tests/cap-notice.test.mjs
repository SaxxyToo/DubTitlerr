import test from 'node:test';
import assert from 'node:assert/strict';
import { capNotice } from '../src/lib/settingsModel.js';

const say = (values) => capNotice((key) => values[key]);
const PRICED = { REPAIR_PRICE_IN_PER_MTOK: '0.1', REPAIR_PRICE_OUT_PER_MTOK: '0.7' };

test('a spending limit without repair prices is called out, and only then', () => {
  assert.equal(say({}), '');
  assert.match(say({ BUDGET_CAP_DAY: '3' }), /does not apply to language models yet/);
  assert.match(say({ BUDGET_CAP_MONTH: '3', REPAIR_PRICE_IN_PER_MTOK: '0.1' }), /does not apply/);
  assert.equal(say({ BUDGET_CAP_DAY: '3', ...PRICED }), '');
});

test('strict holds name the work that will wait', () => {
  const strict = { BUDGET_CAP_DAY: '3', BUDGET_STRICT: true };
  assert.match(say(strict), /no price for language-model calls or transcription/);
  assert.match(say({ ...strict, ...PRICED }), /no price for transcription/);
  assert.equal(say({ ...strict, ...PRICED, ASR_PRICE_PER_MINUTE: '0' }), '');
});
