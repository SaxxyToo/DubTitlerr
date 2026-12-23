import test from 'node:test';
import assert from 'node:assert/strict';
import { fold, heardKey, mishearings, pageUrl, usage } from '../src/lib/draft.js';

test('fold gives the key the server stores a decision under', () => {
  assert.equal(fold('Übbel'), 'ubbel');
  assert.equal(fold('To’ma STRAßE'), "to'ma strasse");
  assert.equal(heardKey({ heard: 'Koren', means: 'Korrin', times: 1, confirmed: 2 }), 'koren > korrin');
});

test('pageUrl opens the entry on its wiki', () => {
  assert.equal(pageUrl('https://a.fandom.com/api.php', 'Misa Amara?'), 'https://a.fandom.com/wiki/Misa_Amara%3F');
  assert.equal(pageUrl('https://w.org/w/api.php', 'X'), 'https://w.org/wiki/X');
});

test('mishearings lists the most frequent first, and usage reads as words', () => {
  const row = (heard, times) => ({ heard, means: 'K', times, confirmed: 2 });
  const entries = [{ name: 'A', misheard_as: [row('B', 1), row('A', 1)] }, { name: 'C' }, { name: 'D', misheard_as: [row('Z', 5)] }];
  assert.deepEqual(mishearings(entries).map((m) => m.heard), ['Z', 'A', 'B']);
  assert.equal(usage({ used: 1, episodes: 1 }), 'once in 1 episode');
  assert.equal(usage({ used: 0, episodes: 0 }), 'not said so far');
  assert.equal(usage({ used: 1204, episodes: 26 }), '1,204 times in 26 episodes');
});
