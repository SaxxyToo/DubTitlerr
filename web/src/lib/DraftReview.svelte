<script lang="ts">
  // The glossary drafted from the show's wiki (#537): one entry per character, place, group or term.
  // The pipeline uses it as it is, and every answer from the next run on.
  import { onMount } from 'svelte';
  import { ApiError } from './api.js';
  import { fold, heardKey, KIND_LABELS, mishearings, pageUrl, UNDECIDED, usage } from './draft.js';
  import { describeError, wikiSite } from './glossary.js';

  type Misheard = { heard: string; means: string; times: number; confirmed: number };
  type Entry = {
    name: string;
    kind: string;
    wiki_page?: string;
    used: number;
    episodes: number;
    short_names?: string[];
    also_called?: string[];
    misheard_as?: Misheard[];
  };
  type Draft = {
    draft: boolean;
    version: string;
    wiki: string | null;
    better_wiki?: string | null;
    heard_only?: boolean;
    episodes: number;
    entries: Entry[];
    decisions: Record<string, 'keep' | 'drop'>;
    corrections: Record<string, string>;
    left: { names: number; misheard: number };
  };

  let {
    api,
    show,
    dirty = $bindable(false),
  }: {
    api: (path: string, body?: object) => Promise<any>;
    show: string;
    dirty?: boolean;
  } = $props();

  let draft = $state<Draft | null>(null);
  let saving = $state(false);
  let errorMsg = $state('');
  let query = $state('');
  let newName = $state('');
  let newKind = $state('character');
  let loaded = $state(false);
  let heardText = $state('');
  let meansText = $state('');
  $effect(() => {
    dirty = [newName, heardText, meansText].some((t) => t.trim() !== '');
  });

  const matches = (...texts: (string | undefined)[]) =>
    !query.trim() || texts.some((t) => t && fold(t).includes(fold(query.trim())));
  const undecided = $derived((draft?.entries ?? []).filter((e) => e.kind === UNDECIDED && matches(e.name)));
  const heard = $derived(
    mishearings(draft?.entries ?? []).filter((m: Misheard) => matches(m.heard, m.means)) as Misheard[],
  );
  const listed = $derived(
    KIND_LABELS.map(([kind, label]) => ({
      kind,
      label,
      rows: (draft?.entries ?? []).filter(
        (e) => e.kind === kind && matches(e.name, ...(e.short_names ?? []), ...(e.also_called ?? [])),
      ),
    })).filter((group) => group.rows.length > 0),
  );
  const corrections = $derived(
    Object.entries(draft?.corrections ?? {})
      .filter(([heard, means]) => matches(heard, means))
      .sort(([a], [b]) => a.localeCompare(b)),
  );
  const total = $derived((draft?.entries ?? []).filter((e) => e.kind !== UNDECIDED).length);
  const waiting = $derived(draft ? draft.left.names + draft.left.misheard : 0);

  function fail(exc: unknown, fallback: string) {
    errorMsg =
      exc instanceof ApiError ? describeError(exc.status, exc.payload as { error?: string }) : fallback;
  }

  async function load() {
    try {
      const data = (await api('/api/glossary/draft?show=' + encodeURIComponent(show))) as Draft;
      draft = data.draft ? data : null;
    } catch (exc) {
      draft = null;
      fail(exc, 'Could not load this glossary.');
    }
    loaded = true;
  }

  async function send(change: object) {
    if (saving || !draft) return;
    saving = true;
    errorMsg = '';
    try {
      draft = (await api('/api/glossary/draft', {
        show,
        expected_version: draft.version,
        ...change,
      })) as Draft;
    } catch (exc) {
      if (exc instanceof ApiError && exc.status === 409) await load();
      fail(exc, 'Request failed. Please try again.');
    } finally {
      saving = false;
    }
  }

  const decide = (keys: string[], keep: boolean | null) => void send({ decide: keys, keep });
  async function addCorrection(event: SubmitEvent) {
    event.preventDefault();
    if (!heardText.trim() || !meansText.trim()) return;
    await send({ heard: heardText.trim(), means: meansText.trim() });
    if (!errorMsg) heardText = meansText = '';
  }
  async function addName(event: SubmitEvent) {
    event.preventDefault();
    const name = newName.trim();
    if (!name) return;
    await send({ add: name, kind: newKind });
    if (!errorMsg) newName = '';
  }
  const open_ = (keys: string[]) => keys.filter((k) => !draft?.decisions[k]);

  onMount(() => void load());
</script>

{#snippet choice(key: string, what: string)}
  {@const now = draft?.decisions[key]}
  <div class="choice" role="group" aria-label={what}>
    <button
      type="button"
      class="secondary"
      aria-pressed={now === 'keep'}
      disabled={saving}
      onclick={() => decide([key], now === 'keep' ? null : true)}>Keep</button
    >
    <button
      type="button"
      class="secondary"
      aria-pressed={now === 'drop'}
      disabled={saving}
      onclick={() => decide([key], now === 'drop' ? null : false)}>Drop</button
    >
  </div>
{/snippet}

{#if draft}
  <section class="draft" aria-label="Entries">
    <p class="page-sub">
      {total}
      {total === 1 ? 'entry' : 'entries'}, built from {#if draft.wiki}<a
          href={wikiSite(draft.wiki)}
          target="_blank"
          rel="noreferrer noopener">{wikiSite(draft.wiki).replace('https://', '')}</a
        >{:else}AniList's cast (no wiki was found){/if}
      and the {draft.heard_only ? 'transcripts' : 'subtitles'} of {draft.episodes}
      {draft.episodes === 1 ? 'episode' : 'episodes'}. {draft.heard_only
        ? 'This show has no subtitles to compare with, so check the mishearings with more care.'
        : ''}
      Your answers count from the next run on.
      {waiting ? `${waiting} not answered.` : 'Everything is answered.'}
    </p>

    {#if errorMsg}<p class="notice failure" role="alert">{errorMsg}</p>{/if}
    {#if draft.better_wiki !== undefined}
      <p class="notice failure" role="alert">
        Most names in the subtitles are not on this wiki, so it is probably the wrong one.
        {#if draft.better_wiki}A better match is {wikiSite(draft.better_wiki)}.{/if}
        Use Find wikis above to change it. The next sweep then builds this again.
      </p>
    {/if}

    <form class="add" onsubmit={addName}>
      <input bind:value={newName} aria-label="Name to add" placeholder="Add a name…" autocomplete="off" />
      <select bind:value={newKind} aria-label="What it is">
        <option value="character">Character</option>
        <option value="place">Place</option>
        <option value="group">Group</option>
        <option value="term">Term</option>
      </select>
      <button class="secondary" type="submit" disabled={saving || !newName.trim()}>Add</button>
    </form>

    <label class="search-field"
      ><input bind:value={query} placeholder="Filter…" aria-label="Filter the entries" /></label
    >

    {#if undecided.length}
      <h3>{draft.wiki ? 'Names the wiki does not list' : 'Names to check'} ({undecided.length})</h3>
      <p class="page-sub">
        The subtitles use these as names. Keep the real ones. Until you answer, a word is left as it is.
      </p>
      <ul>
        {#each undecided as entry (entry.name)}
          <li>
            <div><strong>{entry.name}</strong><span class="page-sub">{usage(entry)}</span></div>
            {@render choice(fold(entry.name), entry.name)}
          </li>
        {/each}
      </ul>
    {/if}

    {#if heard.length}
      {@const rest = open_(heard.map(heardKey))}
      <h3>Suggested mishearings ({heard.length})</h3>
      <p class="page-sub">
        The transcript has the first word where the subtitles have the name. Drop one that could be somebody
        else.
        {#if rest.length > 1}<button
            class="secondary"
            type="button"
            disabled={saving}
            onclick={() => decide(rest, true)}>Keep the other {rest.length}</button
          >{/if}
      </p>
      <ul>
        {#each heard as m (heardKey(m))}
          <li>
            <div>
              <strong>{m.heard} → {m.means}</strong><span class="page-sub"
                >heard {m.times === 1 ? 'once' : `${m.times} times`}</span
              >
            </div>
            {@render choice(heardKey(m), `${m.heard} to ${m.means}`)}
          </li>
        {/each}
      </ul>
    {/if}

    <h3>Your corrections ({corrections.length})</h3>
    <p class="page-sub">The first text is always changed to the second, in every episode made from now on.</p>
    <form class="add" onsubmit={addCorrection}>
      <input bind:value={heardText} aria-label="Heard as" placeholder="Heard as…" autocomplete="off" />
      <input bind:value={meansText} aria-label="Should be" placeholder="Should be…" autocomplete="off" />
      <button class="secondary" type="submit" disabled={saving || !heardText.trim() || !meansText.trim()}
        >Correct</button
      >
    </form>
    {#if corrections.length}
      <ul>
        {#each corrections as [heard, means] (heard)}
          <li>
            <div><strong>{heard} → {means}</strong></div>
            <button
              class="secondary"
              type="button"
              disabled={saving}
              aria-label="Remove {heard} to {means}"
              onclick={() => void send({ heard, means: null })}>Remove</button
            >
          </li>
        {/each}
      </ul>
    {/if}

    {#each listed as group (group.kind)}
      <details open={group.kind === 'character' || query.trim() !== ''}>
        <summary>{group.label} ({group.rows.length})</summary>
        <ul>
          {#each group.rows as entry (entry.name)}
            {@const dropped = draft.decisions[fold(entry.name)] === 'drop'}
            <li class:dropped>
              <div>
                {#if draft.wiki && entry.wiki_page}
                  <a href={pageUrl(draft.wiki, entry.wiki_page)} target="_blank" rel="noreferrer noopener"
                    >{entry.name}</a
                  >
                {:else}
                  <strong>{entry.name}</strong>
                {/if}
                {#if entry.short_names || entry.also_called}<span class="page-sub"
                    >{[...(entry.short_names ?? []), ...(entry.also_called ?? [])].join(', ')}</span
                  >{/if}
                <span class="page-sub">{usage(entry)}</span>
              </div>
              <button
                class="secondary"
                type="button"
                disabled={saving}
                aria-label="{dropped ? 'Put back' : 'Drop'} {entry.name}"
                onclick={() => decide([fold(entry.name)], dropped ? null : false)}
                >{dropped ? 'Put back' : 'Drop'}</button
              >
            </li>
          {/each}
        </ul>
      </details>
    {/each}
    {#if query.trim() && !undecided.length && !heard.length && !listed.length && !corrections.length}
      <p class="page-sub" role="status">Nothing matches.</p>
    {/if}
  </section>
{:else if errorMsg}
  <p class="notice failure" role="alert">{errorMsg}</p>
{:else if loaded}
  <p class="page-sub" role="status">
    This show has no entries yet. The next sweep builds them from its wiki and its episodes.
  </p>
{/if}

<style>
  .add {
    display: flex;
    flex-wrap: wrap;
    gap: 0.5rem;
    margin: 0 0 1rem;
  }
  .add input {
    flex: 1 1 14rem;
    min-width: 0;
  }
  .draft {
    max-width: 56rem;
  }
  h3 {
    margin-top: var(--space-6);
    font-size: var(--text-lg);
  }
  a {
    color: var(--text);
    text-decoration: underline;
  }
  summary {
    margin-top: var(--space-6);
    font-size: var(--text-lg);
    font-weight: 600;
    cursor: pointer;
  }
  ul {
    margin: var(--space-3) 0 0;
    padding: 0;
    list-style: none;
  }
  li {
    display: flex;
    gap: var(--space-3);
    align-items: center;
    justify-content: space-between;
    padding: var(--space-3) 0;
    border-top: 1px solid var(--border);
  }
  li > div:first-child {
    min-width: 0;
    overflow-wrap: anywhere;
  }
  li .page-sub {
    display: block;
    margin: 0;
  }
  .dropped a {
    color: var(--muted);
    text-decoration: line-through;
  }
  .choice {
    display: flex;
    flex: none;
    gap: var(--space-1);
  }
  .choice button[aria-pressed='true'] {
    border-color: var(--accent);
    background: var(--accent-tint);
  }
</style>
