import test from 'node:test';
import assert from 'node:assert/strict';
import {
  auditSummary,
  decisionLabel,
  decisionReason,
  decisionTitle,
  decisionTone,
  isUndoable,
  queueHeadline,
} from '../src/lib/audit.js';

test('decisionLabel and decisionTone cover every decision the server emits', () => {
  assert.equal(decisionLabel('dismiss'), 'Dismissed');
  assert.equal(decisionLabel('apply'), 'Applied');
  assert.equal(decisionLabel('expire'), 'Expired');
  assert.equal(decisionLabel('queue-bound'), 'Capped');
  assert.equal(decisionLabel('restore'), 'Restored');
  // an unknown decision must never read as success
  assert.equal(decisionTone('mystery'), 'muted');
  assert.equal(decisionTone('apply'), 'ok');
});

test('auditSummary counts what happened, omitting zeros', () => {
  assert.equal(auditSummary({ dismiss: 12, apply: 3, expire: 0 }), '3 applied · 12 dismissed');
  assert.equal(auditSummary({}), 'No automatic decisions recorded yet');
  assert.equal(auditSummary({ apply: 1, 'custom-class': 2 }), '1 applied · 2 custom-class');
});

test('a row says what it decided and why', () => {
  const applied = {
    decision: 'apply',
    detail: { applied: 'hard_fix' },
    term: 'Frieren',
    reason: 'respelling-needs-review',
  };
  assert.equal(decisionTitle(applied), 'Frieren');
  assert.equal(decisionReason(applied), 'Wrote hard_fix');
  const expired = {
    decision: 'expire',
    detail: {},
    guard: 'queue-expiry',
    term: '',
    reason: 'unseen-needs-evidence',
  };
  assert.equal(decisionReason(expired), 'Guard: queue-expiry');
  assert.equal(decisionTitle(expired), 'unseen-needs-evidence');
  const queue = {
    decision: 'expiry',
    detail: {},
    original_text: 'the long line',
    reason: 'repair/decision_unfittable',
  };
  assert.equal(decisionReason(queue), 'the long line');
});

test('only a reversible row offers undo', () => {
  assert.equal(isUndoable({ undoable: true }), true);
  assert.equal(isUndoable({ undoable: false }), false);
  assert.equal(isUndoable({}), false);
});

test('queueHeadline counts the open glossary questions and says what waits', () => {
  assert.equal(queueHeadline({ glossary: { files: 3, queued: 7, errors: [] } }).queued, 7);
  assert.match(queueHeadline({ glossary: { queued: 7 } }).note, /Glossary page/);
  assert.match(queueHeadline(null).note, /Nothing is queued/);
});
