<script lang="ts">
  import { cardMetrics, cpsChip } from './cardMetrics.js';

  /** The card under review, as the pipeline will measure it: reading speed plus the gate's own
   *  limits, stated in the operator's words on hover. A card with no derived span shows a muted
   *  dash instead of a number, because a guessed reading speed would be worse than none. */
  let {
    text = '',
    span = null,
  }: { text?: string; span?: { start: number; end: number } | null } = $props();

  const chip = $derived(cpsChip(cardMetrics(text, span)));
</script>

<span
  class="cps-chip"
  class:warn={chip.tone === 'warn'}
  class:muted={chip.tone === 'muted'}
  title={chip.title}>{chip.label}</span
>

<style>
  /* No spacing/type scale is promised by the token layer yet (tokens.css carries colour and
     --radius only), so these are the values app.css already uses for a small chip. */
  .cps-chip {
    font-variant-numeric: tabular-nums;
    font-size: 12px;
    line-height: 1.7;
    color: var(--muted);
    border: 1px solid var(--border);
    border-radius: 999px;
    padding: 0 8px;
    white-space: nowrap;
  }
  .cps-chip.warn {
    color: var(--warn);
    background: var(--warn-tint);
    border-color: color-mix(in srgb, var(--warn) 40%, var(--panel));
  }
</style>
