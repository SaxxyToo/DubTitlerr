// The design tokens live in one file and every colour comes from them.
//
// app.css used to open with four @font-face blocks and a 40-line `:root`, which made the token
// table a section of a 1,700-line stylesheet rather than a layer a redesign can replace. The
// tokens moved to src/design/tokens.css; these tests keep them there, so a later page cannot
// reintroduce a second `:root` or read a variable that was never defined.

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync, readdirSync, statSync } from 'node:fs';
import { join, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';

const ROOT = join(dirname(fileURLToPath(import.meta.url)), '..');
const SRC = join(ROOT, 'src');
const TOKENS = join(SRC, 'design', 'tokens.css');
const APP_CSS = join(SRC, 'app.css');

const tokens = readFileSync(TOKENS, 'utf8');
const app = readFileSync(APP_CSS, 'utf8');

const defined = new Set([...tokens.matchAll(/^\s*--([\w-]+)\s*:/gm)].map((m) => m[1]));

function walk(dir) {
  return readdirSync(dir).flatMap((name) => {
    const p = join(dir, name);
    return statSync(p).isDirectory() ? walk(p) : [p];
  });
}

test('the token file holds the whole palette and the radius', () => {
  for (const name of ['bg', 'panel', 'surface', 'border', 'text', 'muted', 'accent', 'ok', 'warn', 'bad', 'info', 'radius']) {
    assert.ok(defined.has(name), `--${name} must be defined in design/tokens.css`);
  }
  assert.match(tokens, /color-scheme:\s*dark/, 'the single theme is declared with the tokens');
});

test('app.css imports the tokens before any rule of its own', () => {
  const first = app
    .split('\n')
    .find((line) => line.trim() && !line.trim().startsWith('/*') && !line.trim().startsWith('*'));
  assert.equal(first, "@import './design/tokens.css';", 'CSS requires @import before other rules');
});

test('the token block is not duplicated back into app.css', () => {
  assert.doesNotMatch(app, /:root\s*\{/, 'a second :root would shadow the token layer');
  assert.doesNotMatch(app, /--[\w-]+\s*:\s*(#[0-9a-fA-F]{3,8}|color-mix)/, 'new colours belong in the token file');
});

test('every custom property a component reads is defined in the token layer', () => {
  const missing = new Map();
  for (const file of walk(SRC).filter((f) => f.endsWith('.css') || f.endsWith('.svelte'))) {
    for (const m of readFileSync(file, 'utf8').matchAll(/var\(--([\w-]+)/g)) {
      if (!defined.has(m[1])) missing.set(m[1], file.replace(ROOT + '/', ''));
    }
  }
  assert.deepEqual([...missing.keys()], [], `undefined custom properties: ${[...missing].map(([k, v]) => `--${k} (${v})`).join(', ')}`);
});
