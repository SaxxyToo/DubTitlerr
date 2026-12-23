import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

const SRC = readFileSync(new URL('../src/pages/Glossary.svelte', import.meta.url), 'utf8');

function loadDetailBody() {
  const start = SRC.indexOf('async function loadDetail');
  const end = SRC.indexOf('async function enableUnanchored', start);
  assert.ok(start >= 0 && end > start, 'loadDetail must exist as its own function');
  return SRC.slice(start, end);
}

test('Glossary loadDetail guards against a stale response (same pattern as Runs and Settings)', () => {
  const body = loadDetailBody();
  assert.match(body, /const seq = \+\+loadSeq;/, 'a per-request sequence number must be recorded at entry');
  assert.match(body, /if \(seq !== loadSeq\) return;/, 'a late response must be dropped before it binds state');
  assert.match(body, /const requested = show;/, 'the request must address the show it was made for');
});
