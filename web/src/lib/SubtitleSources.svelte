<script module lang="ts">
  /** One embedded track, as /api/episode/subtitles reports it (#479). */
  export type EmbeddedTrack = {
    index: number;
    title: string;
    language: string;
    codec: string;
    role: string;
    overlap: number | null;
    lines: number;
    status: 'used' | 'not used' | 'signs';
    why: string;
  };
  export type BazarrSubtitle = {
    language: string;
    code: string;
    forced: boolean;
    hi: boolean;
    file: string | null;
    status: 'not used' | null;
    why: string;
  };
  export type SubtitleSourcesPayload = {
    stem: string;
    error?: string;
    embedded?: EmbeddedTrack[];
    embedded_error?: string | null;
    bazarr?: {
      configured: boolean;
      found?: boolean;
      why?: string;
      error?: string;
      subtitles?: BazarrSubtitle[];
      missing?: string[];
    };
  };

  /** Badge tone per status: used is good news, dub captions and external files are simply not used. */
  export function toneFor(status: string | null): string {
    if (status === 'used') return 'ok';
    if (status === 'signs') return 'info';
    return 'muted';
  }
</script>

<script lang="ts">
  import { Captions } from '@lucide/svelte';

  let {
    stem,
    load,
  }: {
    stem: string;
    /** Fetches the payload; App passes its api() so a lapsed session is handled in one place. */
    load: (stem: string) => Promise<SubtitleSourcesPayload>;
  } = $props();

  let open = $state(false);
  let busy = $state(false);
  let data = $state<SubtitleSourcesPayload | null>(null);
  let problem = $state('');
  let loadedFor = '';

  // A different episode clears the panel; it only loads when someone opens it (probing a video takes a moment).
  $effect(() => {
    if (stem !== loadedFor) {
      data = null;
      problem = '';
      if (open) void fetchNow();
    }
  });

  async function fetchNow() {
    const want = stem;
    loadedFor = want;
    busy = true;
    problem = '';
    try {
      const got = await load(want);
      if (want === stem) data = got;
    } catch (exc) {
      if (want === stem) problem = exc instanceof Error ? exc.message : String(exc);
    } finally {
      busy = false;
    }
  }

  function toggled(event: Event) {
    open = (event.currentTarget as HTMLDetailsElement).open;
    if (open && !data && !busy) void fetchNow();
  }
</script>

<details class="subtitle-sources" ontoggle={toggled} data-testid="subtitle-sources">
  <summary><Captions size={14} /> Subtitle sources</summary>
  {#if busy}
    <p class="muted">Reading the episode's subtitle tracks…</p>
  {:else if problem}
    <p class="inline-error" role="alert">{problem}</p>
  {:else if data?.error}
    <p class="muted">{data.error}</p>
  {:else if data}
    <h3>In the video</h3>
    {#if data.embedded_error}<p class="muted">{data.embedded_error}</p>{/if}
    {#if data.embedded?.length}
      <table>
        <thead><tr><th>Track</th><th>Title</th><th>Lines</th><th>Pipeline</th><th>Why</th></tr></thead>
        <tbody>
          {#each data.embedded as t (t.index)}
            <tr>
              <td>#{t.index} {t.language}</td>
              <td>{t.title || '(untitled)'}</td>
              <td>{t.lines}</td>
              <td><span class="badge" data-tone={toneFor(t.status)}>{t.status}</span></td>
              <td>{t.why}</td>
            </tr>
          {/each}
        </tbody>
      </table>
    {:else if !data.embedded_error}
      <p class="muted">No English text subtitle tracks in the video.</p>
    {/if}
    <h3>Bazarr</h3>
    {#if !data.bazarr?.configured}
      <p class="muted">Not set up. Add a Bazarr URL and API key in Settings to list its subtitles here.</p>
    {:else if data.bazarr.error}
      <p class="muted">{data.bazarr.error}</p>
    {:else if !data.bazarr.found}
      <p class="muted">{data.bazarr.why}</p>
    {:else}
      {#if data.bazarr.subtitles?.length}
        <table>
          <thead><tr><th>Language</th><th>File</th><th>Pipeline</th><th>Why</th></tr></thead>
          <tbody>
            {#each data.bazarr.subtitles as s, i (i)}
              <tr>
                <td>{s.language}{s.forced ? ' (forced)' : ''}{s.hi ? ' (SDH)' : ''}</td>
                <td>{s.file ?? 'embedded'}</td>
                <td
                  >{#if s.status}<span class="badge" data-tone={toneFor(s.status)}>{s.status}</span>{/if}</td
                >
                <td>{s.why}</td>
              </tr>
            {/each}
          </tbody>
        </table>
      {:else}
        <p class="muted">Bazarr lists no subtitles for this episode.</p>
      {/if}
      {#if data.bazarr.missing?.length}<p class="muted">
          Bazarr still reports missing: {data.bazarr.missing.join(', ')}
        </p>{/if}
    {/if}
  {/if}
</details>

<style>
  .subtitle-sources {
    margin: 0.5rem 0 0.75rem;
  }
  .subtitle-sources summary {
    cursor: pointer;
    display: inline-flex;
    align-items: center;
    gap: 0.35rem;
  }
  .subtitle-sources h3 {
    font-size: 0.9rem;
    margin: 0.75rem 0 0.25rem;
  }
  .subtitle-sources table {
    width: 100%;
    border-collapse: collapse;
    font-size: 0.85rem;
  }
  .subtitle-sources th,
  .subtitle-sources td {
    text-align: left;
    padding: 0.2rem 0.4rem;
    vertical-align: top;
  }
</style>
