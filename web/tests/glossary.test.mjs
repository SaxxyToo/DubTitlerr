import test from 'node:test';
import assert from 'node:assert/strict';
import { describeError, wikiNote, wikiSite } from '../src/lib/glossary.js';
import { ApiError } from '../src/lib/api.js';

test('describeError says busy, conflict, unknown show, and invalid in plain sentences', () => {
  assert.equal(describeError(503, {}), 'Glossary busy; try again.');
  assert.match(describeError(409, { version: 'abc' }), /conflict/i);
  assert.match(describeError(404, { error: 'no such glossary' }), /no such glossary/);
  assert.match(describeError(400, { error: 'too long' }), /too long/);
  assert.equal(typeof describeError(500, {}), 'string');
});

test('an ApiError keeps its HTTP status and payload so describeError can use them', () => {
  const cases = [
    [503, { error: 'glossary busy' }, /busy/],
    [409, { error: 'version conflict', version: 'abc' }, /conflict/i],
    [404, { error: 'no such glossary' }, /no such glossary/],
    [400, { error: 'term already exists' }, /already exists/],
  ];
  for (const [status, payload, expected] of cases) {
    const exc = new ApiError(payload.error, status, payload);
    assert.ok(exc instanceof Error);
    assert.equal(exc.status, status);
    assert.deepEqual(exc.payload, payload);
    assert.match(describeError(exc.status, exc.payload), expected);
  }
});

test('wikiSite saves the site address, and keeps an api path that is not at the root', () => {
  assert.equal(wikiSite('https://a.fandom.com/api.php'), 'https://a.fandom.com');
  assert.equal(wikiSite('https://en.wikipedia.org/w/api.php'), 'https://en.wikipedia.org/w/api.php');
});

test('wikiNote gives the size and says when Wikidata lists the wiki', () => {
  assert.equal(wikiNote({ articles: 4418 }), '4,418 articles.');
  assert.equal(wikiNote({ articles: 1, linked: true }), '1 article. Listed for this show on Wikidata.');
  assert.equal(wikiNote({ articles: null }), 'Size unknown.');
});
