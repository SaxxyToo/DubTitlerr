// The Audio Deck's playback state: the clipped dub audio for one line, and the wave that seeks it.
//
// Extracted from App.svelte, where it was ~200 lines of sample-fetching, object-URL lifetime,
// pointer scrubbing and a per-frame playhead loop mixed into the review workspace's own state.
// The rules it enforces are the ones a future component must not lose:
//
//   * the clip is a blob, fetched on first use (not when a card opens), so opening a queue costs
//     no audio traffic;
//   * one object URL per clip, revoked when the clip is replaced or the session ends -- a leaked
//     URL pins the whole blob;
//   * a request that is superseded by a later one must not publish its blob (the request counter),
//     or a fast click-through between lines plays the wrong line's audio;
//   * `timeupdate` fires ~4x/s and reads as a stuttering playhead, so a playing clip is followed
//     per animation frame instead;
//   * the playhead and a click on the wave share ONE coordinate system (`fraction`), whose
//     geometry lib/waveform.js owns.
import { tick } from 'svelte';
import { waveFractionAt } from './waveform.js';

/** What the deck needs from its host: how to fetch a clip, and where a failure belongs. */
export interface ClipSource {
  /** The clip for the line on screen, or null when there is nothing to hear. */
  fetchClip: () => Promise<Blob | null>;
  /** The host's error reporter (the workspace's notice bar). */
  report: (exc: unknown) => void;
}

export class Preview {
  /** 0..1 through the clip: the playhead and a click on the wave share this. */
  fraction = $state(0);
  elapsed = $state('0:00');
  scrubbing = $state(false);
  /** The clip's object URL, '' until something asks to hear it. */
  url = $state('');
  loading = $state(false);
  error = $state('');
  /** The elements, bound by the markup: the wave the pointer scrubs and the audio that plays. */
  band = $state<HTMLElement>();
  player = $state<HTMLAudioElement>();

  #seek: number | null = null;
  #frame = 0;
  #request = 0;
  #source: ClipSource | null = null;

  use(source: ClipSource): void {
    this.#source = source;
  }

  static clock(seconds: number): string {
    const s = Math.max(0, Math.floor(seconds));
    return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`;
  }

  clock(seconds: number): string {
    return Preview.clock(seconds);
  }

  onTime(): void {
    const el = this.player;
    if (!el || !el.duration || !Number.isFinite(el.duration)) return;
    this.fraction = el.currentTime / el.duration;
    this.elapsed = Preview.clock(el.currentTime);
  }

  follow(): void {
    if (this.#frame) return;
    this.#frame = requestAnimationFrame(() => {
      this.#frame = 0;
      const el = this.player;
      if (!el) return;
      this.onTime();
      if (!el.paused && !el.ended) this.follow();
    });
  }

  stopFollowing(): void {
    if (this.#frame) cancelAnimationFrame(this.#frame);
    this.#frame = 0;
  }

  fractionAt(clientX: number): number {
    const rect = this.band?.getBoundingClientRect();
    if (!rect || !rect.width) return 0;
    return waveFractionAt(clientX, rect.left, rect.width);
  }

  seekTo(fraction: number): void {
    this.fraction = fraction;
    const el = this.player;
    if (el && el.duration && Number.isFinite(el.duration)) {
      el.currentTime = fraction * el.duration;
      this.elapsed = Preview.clock(el.currentTime);
      return;
    }
    // The clip is a blob and is not fetched until someone asks to hear it. Remember where the click
    // landed, pull it, and land the seek as soon as the element reports its duration.
    this.#seek = fraction;
    this.elapsed = Preview.clock(0);
    void this.load().then((loaded) => {
      // A failed fetch must not leave the playhead parked where there is no audio.
      if (loaded || this.url || this.loading) return;
      if (this.#seek === fraction) this.#seek = null;
      this.fraction = 0;
      this.elapsed = Preview.clock(0);
    });
  }

  startScrub(e: PointerEvent): void {
    if (e.button !== 0 || !(e.currentTarget instanceof HTMLElement)) return;
    e.preventDefault(); // no text selection while dragging
    this.scrubbing = true;
    e.currentTarget.setPointerCapture(e.pointerId);
    this.seekTo(this.fractionAt(e.clientX));
  }

  moveScrub(e: PointerEvent): void {
    if (this.scrubbing) this.seekTo(this.fractionAt(e.clientX));
  }

  endScrub(e: PointerEvent): void {
    if (!this.scrubbing) return;
    this.scrubbing = false;
    if (e.currentTarget instanceof HTMLElement && e.currentTarget.hasPointerCapture(e.pointerId))
      e.currentTarget.releasePointerCapture(e.pointerId);
  }

  onMetadata(): void {
    const el = this.player;
    if (!el) return;
    if (this.#seek !== null && el.duration && Number.isFinite(el.duration)) {
      const fraction = this.#seek;
      this.#seek = null;
      el.currentTime = fraction * el.duration;
      this.fraction = fraction;
      this.elapsed = Preview.clock(el.currentTime);
      return;
    }
    this.onTime();
  }

  /** Drop the clip: revoke its URL, stop the frame loop, reset the playhead. */
  stop(): void {
    this.#request++;
    this.stopFollowing();
    this.scrubbing = false;
    this.#seek = null;
    this.player?.pause();
    if (this.url) URL.revokeObjectURL(this.url);
    this.url = '';
    this.error = '';
    this.loading = false;
    this.fraction = 0;
    this.elapsed = '0:00';
  }

  /** True when the clip is ready to play (fetching it if this is the first ask). */
  async load(): Promise<boolean> {
    if (this.url) return true;
    const source = this.#source;
    if (this.loading || !source) return false;
    this.loading = true;
    this.error = '';
    const requestId = ++this.#request;
    try {
      const blob = await source.fetchClip();
      if (!blob) return false;
      if (requestId !== this.#request) return false;
      this.url = URL.createObjectURL(blob);
      await tick();
      return true;
    } catch (exc) {
      if (requestId === this.#request) this.error = exc instanceof Error ? exc.message : 'Audio unavailable';
      return false;
    } finally {
      if (requestId === this.#request) this.loading = false;
    }
  }

  async play(): Promise<void> {
    const el = this.player;
    if (this.url && el) {
      if (el.paused) {
        // A resume keeps the position the operator scrubbed to; only a finished clip rewinds.
        if (el.ended) el.currentTime = 0;
        void el.play().catch((exc) => this.#source?.report(exc));
      } else el.pause();
      return;
    }
    if (!(await this.load())) return;
    await this.player?.play().catch((exc) => this.#source?.report(exc));
  }
}

export const preview = new Preview();
