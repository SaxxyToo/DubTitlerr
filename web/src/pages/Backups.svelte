<script lang="ts">
  // The container's own snapshots of the config folder (#560). Restoring needs the app stopped, so it is a
  // command in the install guide, not a button here.
  import { onMount } from 'svelte';
  import { formatSize, formatTime } from '../lib/format.js';
  import { request } from '../lib/session.js';

  type Backup = {
    name: string;
    at: number | null;
    version: string | null;
    reason: string | null;
    size: number;
  };
  type Backups = { backups: Backup[]; keep: number; last_error: string };

  const GUIDE =
    'https://github.com/SaxxyToo/DubTitlerr/blob/main/docs/wiki/Installation.md#automatic-backups';
  const REASONS: Record<string, string> = {
    first: 'First backup',
    daily: 'Daily',
    update: 'Before an update',
    asked: 'Made by hand',
    'before a restore': 'Before a restore',
  };

  let info = $state<Backups | null>(null);
  let busy = $state(false);
  let error = $state('');
  let done = $state('');
  const newest = $derived(info?.backups[0]);

  async function load() {
    try {
      info = (await request('/api/system/backups')) as Backups;
    } catch (exc) {
      error = exc instanceof Error ? exc.message : 'Could not load the backups.';
    }
  }

  async function backUp() {
    busy = true;
    error = done = '';
    try {
      info = (await request('/api/system/backup', { method: 'POST', body: {} })) as Backups;
      done = 'Backup made.';
    } catch (exc) {
      error = `Backup failed: ${exc instanceof Error ? exc.message : 'the server did not answer'}`;
    } finally {
      busy = false;
    }
  }

  onMount(load);
</script>

<section class="settings-section" aria-label="Backups">
  <h2>Backups</h2>
  <p>
    Your settings, glossaries, review answers and episode records are saved once a day{info
      ? `, and the newest ${info.keep} are kept`
      : ''}. They are on the same disk as the app, so copy the <code>backups</code> folder somewhere else too.
    <a href={GUIDE} target="_blank" rel="noreferrer">How to restore one</a>
  </p>
  {#if info}
    <p>
      {#if newest}
        <strong>Last backup:</strong> {formatTime(newest.at)} ({formatSize(newest.size)})
      {:else}
        No backup yet. The first one is made within an hour.
      {/if}
    </p>
    {#if info.last_error && !error}
      <p class="notice failure" role="alert">
        The last backup failed: {info.last_error}. Older backups are kept.
      </p>
    {/if}
  {/if}
  <button class="secondary" type="button" disabled={busy} onclick={() => void backUp()}
    >{busy ? 'Backing up…' : 'Back up now'}</button
  >
  {#if error}<p class="notice failure" role="alert">{error}</p>{/if}
  {#if done}<p class="notice success" role="status">{done}</p>{/if}
  {#if info && info.backups.length > 1}
    <details>
      <summary>All backups ({info.backups.length})</summary>
      <ul>
        {#each info.backups as b (b.name)}
          <li>
            {formatTime(b.at)}
            <span class="page-sub"
              >{REASONS[b.reason ?? ''] ?? 'Backup'}, version {b.version ?? 'unknown'}, {formatSize(b.size)}.
              Name:
              <code>{b.name}</code></span
            >
          </li>
        {/each}
      </ul>
    </details>
  {/if}
</section>

<style>
  p {
    margin: 0 0 var(--space-3);
    max-width: 70ch;
  }
  a {
    text-decoration: underline;
  }
  .notice {
    margin: var(--space-3) 0;
  }
  details {
    margin-top: var(--space-4);
  }
  summary {
    cursor: pointer;
  }
  ul {
    margin: var(--space-3) 0 0;
    padding: 0;
    list-style: none;
  }
  li {
    margin: 0;
    padding: var(--space-2) 0;
    border-top: 1px solid var(--border);
  }
  li .page-sub {
    display: block;
    margin: 0;
    overflow-wrap: anywhere;
  }
</style>
