<script lang="ts">
  import { onMount } from 'svelte';
  import { ApiError } from '../lib/api.js';
  import { describeError, wikiNote, wikiSite } from '../lib/glossary.js';
  import DraftReview from '../lib/DraftReview.svelte';
  import { isAdmin } from '../lib/roles.js';
  import Loading from '../lib/Loading.svelte';

  // The same authenticated fetch wrapper App.svelte uses: GET when body is absent, POST otherwise.
  // `dirty` is bound by App.svelte so leaving this view with unsaved text can ask first.
  let {
    api,
    dirty = $bindable(false),
    role = 'user',
  }: { api: (path: string, body?: object) => Promise<any>; dirty?: boolean; role?: string } = $props();

  let shows = $state<string[]>([]);
  let show = $state('');
  let version = $state('');
  let wiki = $state('');
  let wikiDraft = $state('');
  let wikiResult = $state<{ ok: boolean; text: string } | null>(null);
  let wikiBusy = $state(false);
  type WikiChoice = {
    api: string;
    site: string;
    sitename: string;
    articles: number | null;
    match: '' | 'exact' | 'part';
    linked: boolean;
  };
  type WikiSearch = {
    show: string;
    saved: boolean;
    in_use: string | null;
    unreachable: string | null;
    candidates: WikiChoice[];
  };
  // Shown only while its own show is open, so a search cannot leak onto another show.
  let wikiSearch = $state<WikiSearch | null>(null);
  let wikiFinding = $state(false);
  let status = $state('');
  let errorMsg = $state('');
  let unanchored = $state<{ episodes?: number; targets?: number; last_episode?: string; last_at?: string }>(
    {},
  );
  let unanchoredRepair = $state(false);
  let loading = $state(false);
  let saving = $state(false);
  let unsaved = $state(false);
  $effect(() => {
    dirty = unsaved || (isAdmin(role) && wikiDraft.trim() !== wiki);
  });

  // `quiet` reads again without swapping the page out for "Loading…" (a save is in progress and the operator is still
  // looking at it); `clearForm: false` keeps the typed text, which a refused save must not throw away.
  let loadSeq = 0;
  async function loadDetail({ quiet = false, clearForm = true } = {}) {
    if (!show) return;
    const seq = ++loadSeq;
    const requested = show;
    if (!quiet) {
      loading = true;
      errorMsg = '';
    }
    try {
      const data = (await api('/api/glossary?show=' + encodeURIComponent(requested))) as {
        version: string;
        wiki?: string;
        unanchored?: { episodes?: number; targets?: number; last_episode?: string; last_at?: string };
        unanchored_repair?: boolean;
      };
      if (seq !== loadSeq) return;
      version = data.version;
      unanchored = data.unanchored ?? {};
      unanchoredRepair = data.unanchored_repair ?? false;
      wiki = data.wiki ?? '';
      if (clearForm) {
        wikiDraft = wiki;
        wikiResult = null;
      }
    } catch (exc) {
      if (seq !== loadSeq) return;
      errorMsg = exc instanceof Error ? exc.message : 'Could not load this glossary.';
    } finally {
      if (seq === loadSeq && !quiet) loading = false;
    }
  }

  // The repair stage records a show whose episodes had no English reference; this is the
  // one-click remedy. It is the same file and version chain as the wiki, so a
  // concurrent save still 409s instead of being overwritten.
  async function enableUnanchored() {
    if (saving) return;
    errorMsg = '';
    status = '';
    saving = true;
    try {
      await api('/api/glossary', {
        show,
        unanchored_repair: true,
        expected_version: version,
      });
      await loadDetail({ quiet: true });
      status =
        'Unanchored repair is on. It applies to episodes repaired from now on; re-run repair on the affected episodes to improve them.';
    } catch (exc) {
      if (exc instanceof ApiError) {
        // 409: someone else saved first. Reload their version, then say so as an error, not a success.
        if (exc.status === 409) await loadDetail({ quiet: true, clearForm: false });
        errorMsg = describeError(exc.status, exc.payload as { error?: string });
      } else {
        errorMsg = exc instanceof Error ? exc.message : 'Request failed. Please try again.';
      }
    } finally {
      saving = false;
    }
  }

  async function testWiki() {
    if (wikiBusy) return;
    wikiBusy = true;
    wikiResult = null;
    try {
      const res = (await api('/api/glossary/wiki-test', { url: wikiDraft.trim() })) as {
        ok: boolean;
        sitename?: string;
        api?: string;
        error?: string;
      };
      wikiResult = res.ok
        ? { ok: true, text: `Reachable: ${res.sitename} (${res.api})` }
        : { ok: false, text: `Not reachable: ${res.error} (${res.api})` };
    } catch (exc) {
      const msg =
        exc instanceof ApiError
          ? describeError(exc.status, exc.payload as { error?: string })
          : exc instanceof Error
            ? exc.message
            : 'Request failed. Please try again.';
      wikiResult = { ok: false, text: msg };
    } finally {
      wikiBusy = false;
    }
  }

  async function findWikis() {
    if (wikiFinding) return;
    const requested = show;
    wikiFinding = true;
    wikiSearch = null;
    wikiResult = null;
    try {
      wikiSearch = (await api('/api/glossary/wiki-find', { show: requested })) as WikiSearch;
    } catch (exc) {
      const text =
        exc instanceof ApiError
          ? describeError(exc.status, exc.payload as { error?: string })
          : 'The search failed. Please try again.';
      if (show === requested) wikiResult = { ok: false, text };
    } finally {
      wikiFinding = false;
    }
  }

  async function useWiki(choice: WikiChoice) {
    wikiDraft = wikiSite(choice.api);
    await saveWiki();
    if (!errorMsg && wikiSearch)
      wikiSearch = { ...wikiSearch, saved: true, in_use: choice.api, unreachable: null };
  }

  async function saveWiki() {
    if (saving || wikiBusy) return;
    errorMsg = '';
    status = '';
    saving = true;
    try {
      await api('/api/glossary', { show, expected_version: version, wiki: wikiDraft.trim() });
      await loadDetail({ quiet: true, clearForm: false });
      status = 'Saved. The next sweep builds the glossary from it.';
    } catch (exc) {
      if (exc instanceof ApiError) {
        if (exc.status === 409) await loadDetail({ quiet: true, clearForm: false });
        errorMsg = describeError(exc.status, exc.payload as { error?: string });
      } else {
        errorMsg = exc instanceof Error ? exc.message : 'Request failed. Please try again.';
      }
    } finally {
      saving = false;
    }
  }

  onMount(() => {
    void (async () => {
      loading = true;
      try {
        const data = (await api('/api/glossary')) as { shows: string[] };
        shows = [...data.shows].sort((a, b) => a.localeCompare(b));
        if (shows.length > 0) {
          show = shows[0];
          await loadDetail();
        }
      } catch (exc) {
        errorMsg = exc instanceof Error ? exc.message : 'Could not load glossaries.';
      } finally {
        loading = false;
      }
    })();
  });
</script>

<section aria-label="Glossary editor">
  <header class="page-header">
    <h1 tabindex="-1">Glossary</h1>
  </header>
  <p class="page-sub">
    {#if show}{show}{:else}The names, places and terms of each show.{/if}
  </p>

  {#if errorMsg}<p class="notice failure" role="alert">{errorMsg}</p>{/if}
  {#if status}<p class="notice success" role="status">{status}</p>{/if}

  {#if !shows.length && !loading}
    <p class="page-sub">No show has a glossary yet. The next sweep builds them.</p>
  {:else}
    <div class="glossary-controls">
      <label for="glossary-show">Show</label>
      <select
        id="glossary-show"
        bind:value={show}
        onchange={() => void loadDetail()}
        disabled={loading || saving}
      >
        {#each shows as name (name)}<option value={name}>{name}</option>{/each}
      </select>
    </div>

    {#if show && !loading && unanchored.episodes && !unanchoredRepair}
      <div class="notice info-notice" role="status">
        <span>
          <strong>{unanchored.episodes}</strong>
          {unanchored.episodes === 1 ? 'episode has' : 'episodes have'}
          no English subtitle to anchor repair, so names can stay misheard. Enable unanchored repair for this show?
          It repairs from the glossary alone — wider guesses, fewer missed names.
        </span>
        <button class="primary" type="button" disabled={saving} onclick={() => void enableUnanchored()}>
          Enable unanchored repair
        </button>
      </div>
    {:else if show && !loading && unanchoredRepair && unanchored.episodes}
      <p class="page-sub">Unanchored repair is on for this show.</p>
    {/if}

    {#if loading}
      <Loading label="Loading glossary…" />
    {:else if show}
      <div class="glossary-wiki">
        {#if isAdmin(role)}
          <form
            onsubmit={(e) => {
              e.preventDefault();
              void saveWiki();
            }}
          >
            <label for="glossary-wiki">Wiki</label>
            <input
              id="glossary-wiki"
              bind:value={wikiDraft}
              maxlength={300}
              placeholder="https://yugioh.fandom.com"
              autocomplete="off"
              spellcheck="false"
              aria-describedby="glossary-wiki-help"
            />
            <button
              class="secondary"
              type="button"
              disabled={wikiBusy || saving || !wikiDraft.trim()}
              onclick={() => void testWiki()}>Test wiki</button
            >
            <button
              class="secondary"
              type="button"
              disabled={wikiFinding || saving}
              onclick={() => void findWikis()}>{wikiFinding ? 'Searching…' : 'Find wikis'}</button
            >
            <button class="primary" type="submit" disabled={saving || wikiBusy || wikiDraft.trim() === wiki}
              >Save wiki</button
            >
          </form>
        {:else}
          <p><span class="wiki-label">Wiki</span> {wiki || 'auto-detect'}</p>
        {/if}
        <p id="glossary-wiki-help" class="page-sub">
          Fandom or MediaWiki site URL, e.g. https://yugioh.fandom.com. Empty = auto-detect.
        </p>
        {#if wikiResult}<p
            class="notice {wikiResult.ok ? 'success' : 'failure'}"
            role={wikiResult.ok ? 'status' : 'alert'}
          >
            {wikiResult.text}
          </p>{/if}
        {#if wikiSearch && wikiSearch.show === show}
          <section class="wiki-choices" aria-label="Wikis found">
            {#if wikiSearch.unreachable}
              <p class="notice failure" role="alert">
                The {wikiSearch.saved ? 'saved ' : ''}wiki does not answer: {wikiSite(wikiSearch.unreachable)}
              </p>
            {/if}
            {#if wikiSearch.candidates.length === 0}
              <p class="page-sub" role="status">
                No wiki found for this show. If you know one, paste its address above.
              </p>
            {:else}
              <ul>
                {#each wikiSearch.candidates as choice (choice.api)}
                  {@const current = choice.api === wikiSearch.in_use}
                  <li class:current>
                    <div>
                      <a href={choice.site} target="_blank" rel="noreferrer noopener">{choice.sitename}</a>
                      <span class="page-sub">{wikiNote(choice)}</span>
                    </div>
                    {#if current}
                      <span class="wiki-current"
                        >{wikiSearch.saved ? 'In use (saved)' : 'In use (found automatically)'}</span
                      >
                    {:else}
                      <button
                        class="secondary"
                        type="button"
                        disabled={saving}
                        aria-label="Use {choice.sitename}"
                        onclick={() => void useWiki(choice)}>Use this wiki</button
                      >
                    {/if}
                    {#if !choice.match}
                      <p class="wiki-warning">
                        This wiki's name does not match the show. Open it to check it is the right one.
                      </p>
                    {/if}
                  </li>
                {/each}
              </ul>
            {/if}
          </section>
        {/if}
      </div>
      {#key show}
        <DraftReview {api} {show} bind:dirty={unsaved} />
      {/key}
    {/if}
  {/if}
</section>

<style>
  .glossary-controls {
    display: grid;
    grid-template-columns: max-content minmax(0, 16rem) 1fr;
    align-items: center;
    gap: 10px 12px;
    margin-bottom: 16px;
  }
  .glossary-controls > label {
    color: var(--muted);
  }
  .glossary-wiki {
    margin-bottom: 16px;
  }
  .glossary-wiki form {
    display: flex;
    gap: 8px;
    align-items: center;
    flex-wrap: wrap;
  }
  .glossary-wiki label,
  .wiki-label {
    color: var(--muted);
  }
  .glossary-wiki input {
    flex: 1 1 20rem;
    max-width: 32rem;
  }
  .wiki-choices ul {
    display: grid;
    gap: 8px;
    margin: 8px 0 0;
    padding: 0;
    list-style: none;
    max-width: 48rem;
  }
  .wiki-choices li {
    display: flex;
    flex-wrap: wrap;
    gap: 6px 12px;
    align-items: center;
    justify-content: space-between;
    padding: 8px 12px;
    border: 1px solid var(--border);
    border-radius: 6px;
  }
  .wiki-choices li.current {
    border-color: var(--accent);
  }
  .wiki-choices li .page-sub {
    display: block;
    margin: 0;
  }
  .wiki-choices a {
    color: var(--text);
    text-decoration: underline;
  }
  .wiki-current {
    color: var(--muted);
  }
  .wiki-warning {
    flex-basis: 100%;
    margin: 0;
  }
</style>
