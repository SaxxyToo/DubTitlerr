import test from 'node:test';
import assert from 'node:assert/strict';
import { describeProbe, describeProbeResult } from '../src/lib/settingsModel.js';

const PROFILE = {
  thinking: 'off',
  flag: 'reasoning.enabled',
  json_mode: true,
  contract: 'ok',
  requests: 4,
  probed_at: '2026-12-18T17:56:13Z',
};

test('a probe reads as one line: thinking, JSON mode, one-line replies, requests and the day', () => {
  assert.equal(
    describeProbe(PROFILE),
    'Thinking switched off (reasoning: {enabled: false}) · JSON mode: yes · One-line replies: clean · 4 requests on 2026-12-18',
  );
});

test('every thinking outcome has its own words', () => {
  assert.match(
    describeProbe({ ...PROFILE, thinking: 'not_needed', flag: null }),
    /^No thinking to switch off/,
  );
  assert.match(
    describeProbe({ ...PROFILE, thinking: 'cannot_disable', flag: null }),
    /^Thinking cannot be switched off/,
  );
  assert.match(describeProbe({ ...PROFILE, thinking: 'on_despite_flag', flag: null }), /^Thinking stays on/);
  assert.match(
    describeProbe({ ...PROFILE, flag: 'chat_template_kwargs' }),
    /^Thinking switched off \(chat_template_kwargs: \{enable_thinking: false\}\)/,
  );
  assert.match(describeProbe({ ...PROFILE, flag: 'reasoning_effort:none' }), /\(reasoning_effort: none\)/);
  assert.match(
    describeProbe({ ...PROFILE, flag: 'reasoning_effort:minimal' }),
    /\(reasoning_effort: minimal\)/,
  );
});

test('JSON mode and the contract read plainly, and an unknown JSON result is left out', () => {
  assert.match(describeProbe({ ...PROFILE, json_mode: false }), /JSON mode: no/);
  assert.doesNotMatch(describeProbe({ ...PROFILE, json_mode: null }), /JSON mode/);
  assert.match(
    describeProbe({ ...PROFILE, contract: 'wrapped' }),
    /One-line replies: wrapped, cleaned up automatically/,
  );
  assert.match(describeProbe({ ...PROFILE, contract: 'failed' }), /One-line replies: failed/);
  assert.match(describeProbe({ ...PROFILE, requests: 1 }), / 1 request on /);
});

test('an unknown value never renders raw', () => {
  const text = describeProbe({ ...PROFILE, thinking: '<img src=x>', flag: 'evil', contract: 'what' });
  assert.doesNotMatch(text, /img|evil|what/);
});

test('nothing to show for a missing probe', () => {
  assert.equal(describeProbe(null), '');
  assert.equal(describeProbe(undefined), '');
});

test('a probe result sentence', () => {
  assert.equal(describeProbeResult({ ok: true, profile: PROFILE }), `Probed. ${describeProbe(PROFILE)}`);
  assert.equal(describeProbeResult({ ok: false, error: 'HTTP 401' }), 'The probe failed: HTTP 401.');
  assert.equal(
    describeProbeResult({ ok: false, error: 'API key not configured' }),
    'The probe failed: API key not configured.',
  );
  assert.equal(describeProbeResult({ ok: false }), 'The probe failed.');
  assert.equal(describeProbeResult(undefined), 'The probe failed.');
});
