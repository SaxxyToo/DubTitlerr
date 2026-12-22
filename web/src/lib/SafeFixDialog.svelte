<script lang="ts">
  // The safe-fix batch (#520), as the operator sees it: what the deterministic fixer will do to this
  // episode, the exact before/after, then one apply and one undo. Nothing here invents a fix -- the
  // server runs gate_fix, which refuses to write a partial result, and this dialog only shows it.
  import { X } from '@lucide/svelte';
  import { onMount } from 'svelte';

  type Side = { text: string } | null;
  type Change = { index: number; before: Side; after: Side };
  type Preview = {
    outcome: string;
    summary: string;
    defects: string[];
    changes: Change[];
    would_pass: boolean;
  };

  let {
    stem,
    request,
    onapplied,
    onclose,
  }: {
    stem: string;
    request: (path: string, body?: object, extra?: Record<string, string>, method?: string) => Promise<any>;
    onapplied: () => void;
    onclose: () => void;
  } = $props();

  let dialog: HTMLDialogElement | undefined = $state();
  let preview: Preview | null = $state(null);
  let notice = $state('');
  let error = $state('');
  let busy = $state(false);
  let applied = $state(false);

  $effect(() => {
    if (dialog && !dialog.open) dialog.showModal();
  });

  async function previewBatch() {
    busy = true;
    error = '';
    try {
      preview = await request('/api/safe-fix', { stem });
    } catch (exc) {
      error = String((exc as Error)?.message ?? exc);
    } finally {
      busy = false;
    }
  }

  async function applyBatch() {
    busy = true;
    error = '';
    try {
      const result = await request('/api/safe-fix', { stem, apply: true });
      if (result?.applied) {
        applied = true;
        notice = 'Fixed and queued for remux. One undo is available.';
        preview = result.preview ?? preview;
        onapplied();
      } else {
        error = String(result?.reason ?? 'The batch did not apply.');
      }
    } catch (exc) {
      error = String((exc as Error)?.message ?? exc);
    } finally {
      busy = false;
    }
  }

  async function undoBatch() {
    busy = true;
    error = '';
    try {
      const result = await request('/api/safe-fix/undo', { stem });
      if (result?.undone) {
        applied = false;
        notice = result.verified ? 'Restored, byte for byte.' : 'Restored, but the hash did not match.';
        onapplied();
        await previewBatch();
      } else {
        error = String(result?.reason ?? 'Nothing to undo.');
      }
    } catch (exc) {
      error = String((exc as Error)?.message ?? exc);
    } finally {
      busy = false;
    }
  }

  onMount(previewBatch);
</script>

<dialog
  bind:this={dialog}
  class="dialog-shell"
  aria-labelledby="safefix-title"
  onclose={onclose}
>
  <div class="panel-title">
    <h2 id="safefix-title">Fix layout defects</h2>
    <button class="icon-button" aria-label="Close" onclick={() => dialog?.close()}><X size={20} /></button>
  </div>

  {#if error}<p class="inline-error" role="alert">{error}</p>{/if}
  {#if notice}<p class="notice" role="status">{notice}</p>{/if}
  {#if busy && !preview}<p>Reading the episode…</p>{/if}

  {#if preview}
    <p>{preview.summary}</p>
    {#if !preview.would_pass}
      <p class="notice">The deterministic fixer cannot make this episode pass; nothing will be written.</p>
    {/if}

    {#if preview.defects.length}
      <h3>Gate findings</h3>
      <ul class="gate-findings">
        {#each preview.defects as defect (defect)}<li>{defect}</li>{/each}
      </ul>
    {/if}

    {#if preview.changes.length}
      <h3>What changes</h3>
      <ol class="safe-fix-changes">
        {#each preview.changes as change (change.index)}<li>
            <span class="change-index">#{change.index + 1}</span>
            <span class="change-before">{change.before?.text ?? '(no card)'}</span>
            <span class="change-arrow" aria-hidden="true">→</span>
            <span class="change-after">{change.after?.text ?? '(removed)'}</span>
          </li>{/each}
      </ol>
    {/if}

    <div class="safe-fix-actions">
      <button class="primary" disabled={busy || !preview.would_pass || applied} onclick={applyBatch}>
        Apply {preview.changes.length} change{preview.changes.length === 1 ? '' : 's'}
      </button>
      <button disabled={busy || !applied} onclick={undoBatch}>Undo</button>
      <button onclick={() => dialog?.close()}>Close</button>
    </div>
  {/if}
</dialog>

<style>
  .safe-fix-changes {
    margin: 8px 0 16px;
    padding: 0;
    list-style: none;
    max-height: 40vh;
    overflow: auto;
  }
  .safe-fix-changes li {
    display: grid;
    grid-template-columns: 3ch 1fr auto 1fr;
    gap: 8px;
    padding: 6px 0;
    border-bottom: 1px solid var(--border);
    font-size: 13px;
  }
  .change-index {
    color: var(--muted);
    font-variant-numeric: tabular-nums;
  }
  .change-before {
    color: var(--muted);
    text-decoration: line-through;
  }
  .change-arrow {
    color: var(--muted);
  }
  .safe-fix-actions {
    display: flex;
    gap: 8px;
    justify-content: flex-end;
  }
</style>
