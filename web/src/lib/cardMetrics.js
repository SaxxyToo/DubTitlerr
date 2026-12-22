// The line's own budget, measured where the operator can see it.
//
// The publish gate already refuses a card over its limits, but the operator judging a line never
// sees the numbers that will decide the file: reading speed, card duration, line length, line
// count. They live here as one pure function so the review card and the tests agree about what a
// fault is, using the gate's own limits (publish_gate.MAX_LINE / MAX_DUR / MAX_CHARS, and
// reflow.MAX_CPS for the reading speed) rather than an invented scale.

/** @type {number} characters per line -- publish_gate.MAX_LINE */
export const MAX_LINE = 46;
/** @type {number} characters per card across all lines -- publish_gate.MAX_CHARS */
export const MAX_CHARS = 88;
/** @type {number} seconds per card -- publish_gate.MAX_DUR */
export const MAX_DUR = 7.5;
/** @type {number} characters per second -- reflow.MAX_CPS */
export const MAX_CPS = 17;
/** @type {number} a card's own budget */
export const MAX_LINES = 2;

/**
 * Reading speed in characters per second, or null when the span is unmeasurable.
 * @param {string} text
 * @param {number} start
 * @param {number} end
 * @returns {number | null}
 */
export function cps(text, start, end) {
  const chars = String(text ?? '')
    .replace(/\s+/g, ' ')
    .trim().length;
  const dur = Number(end) - Number(start);
  if (!(dur > 0) || !chars) return null;
  return chars / dur;
}

/**
 * The card's measurements and the gate faults they imply.
 *
 * A null span (no derived timing) yields null measures rather than a guess: a made-up reading
 * speed on a line the operator is judging would be worse than an empty chip.
 * @param {string} text
 * @param {{start: number, end: number} | null | undefined} span
 */
export function cardMetrics(text, span) {
  const body = String(text ?? '');
  const lines = body.split('\n');
  const longest = lines.reduce((n, line) => Math.max(n, line.trim().length), 0);
  const chars = body.replace(/\n/g, '').replace(/\s+/g, ' ').trim().length;
  const start = span ? Number(span.start) : NaN;
  const end = span ? Number(span.end) : NaN;
  const dur = end > start ? end - start : null;
  const speed = dur && chars ? chars / dur : null;
  /** @type {string[]} */
  const faults = [];
  if (speed !== null && speed > MAX_CPS) faults.push('cps');
  if (dur !== null && dur > MAX_DUR) faults.push('duration');
  if (longest > MAX_LINE) faults.push('line');
  if (lines.length > MAX_LINES) faults.push('lines');
  if (chars > MAX_CHARS) faults.push('chars');
  return { cps: speed, dur, lines: lines.length, longest, chars, faults };
}

/** What each fault means, in the operator's words.
 *  @type {Record<string, string>} */
const REASONS = {
  cps: MAX_CPS + ' cps reading-speed limit',
  duration: MAX_DUR + 's card limit',
  line: MAX_LINE + ' characters per line',
  lines: MAX_LINES + ' lines per card',
  chars: MAX_CHARS + ' characters per card',
};

/**
 * A chip label and tone for one card: 'ok', 'warn' when it breaks the gate, 'muted' when the
 * span is missing.
 * @param {{cps: number | null, faults: string[]}} metrics
 */
export function cpsChip(metrics) {
  if (metrics.cps === null) return { label: '— CPS', tone: 'muted', title: 'No timing for this card' };
  const label = metrics.cps.toFixed(1) + ' CPS';
  if (!metrics.faults.length) return { label, tone: 'ok', title: 'Within the reading-speed budget' };
  const why = metrics.faults.map((f) => REASONS[f] ?? f).join('; ');
  return { label, tone: 'warn', title: why };
}

/**
 * The (start, end) of one occurrence of an entry's line, or null.
 *
 * The API carries spans as tuples because JSON has no pair type; the component wants named
 * fields. This is the one place that conversion happens.
 * @param {{spans?: [number, number][] | null} | null | undefined} entry
 * @param {number} occurrence
 * @returns {{start: number, end: number} | null}
 */
export function spanOf(entry, occurrence) {
  const span = (entry?.spans ?? [])[occurrence];
  if (!span || span.length < 2) return null;
  return { start: span[0], end: span[1] };
}
