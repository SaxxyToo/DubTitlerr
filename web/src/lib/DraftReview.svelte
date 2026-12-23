<script lang="ts">
  // The glossary drafted from the show's wiki (#537): one entry per character, place, group or term. Once
  // approved, the pipeline uses it as it was at that moment; later answers count when it is approved again.
  import { onMount } from 'svelte';
  import { ApiError } from './api.js';
  import { about, fold, heardKey, KIND_LABELS, mishearings, pageUrl, UNDECIDED, usage } from './draft.js';
  import { describeError, wikiSite } from './glossary.js';
  import { isAdmin } from './roles.js';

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
    role?: string;
    gender?: string;
    who?: string;
  };
  type Draft = {
    draft: boolean;
    version: string;
    wiki: string;
    better_wiki?: string | null;
    heard_only?: boolean;
    episodes: number;
    entries: Entry[];
    decisions: Record<string, 'keep' | 'drop'>;
    left: { names: number; misheard: number };
    approved?: { at: string; by: string };
    in_use?: boolean;
    changed?: boolean;
  };

  let {
    api,
    show,
    role = 'user',
    open = $bindable(false),
  }: {
    api: (path: string, body?: object) => Promise<any>;
    show: string;
    role?: string;
    open?: boolean;
  } = $props();

  let draft = $state<Draft | null>(null);
  let saving = $state(false);
  let errorMsg = $state('');
  let query = $state('');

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
  const total = $derived((draft?.entries ?? []).filter((e) => e.kind !== UNDECIDED).length);
  const settled = $derived(!!draft?.in_use && !draft.changed);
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
      if (open) fail(exc, 'Could not load the new glossary.');
    }
    if (!draft) open = false;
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

{#if draft && !open}
  <div class="notice info-notice draft-offer" role="status">
    <span>
      <strong
        >{draft.in_use
          ? 'This show uses its new glossary, built from the wiki.'
          : 'A new glossary built from the wiki is ready to look at.'}</strong
      >
      {total}
      {total === 1 ? 'entry' : 'entries'}{waiting
        ? `, and ${waiting} ${waiting === 1 ? 'question' : 'questions'} for you`
        : ''}. {draft.in_use
        ? draft.changed
          ? 'It has changes to approve. The one below is not used.'
          : 'The one below is not used.'
        : 'The one below stays in use until you approve the new one.'}
    </span>
    <button class="primary" type="button" onclick={() => (open = true)}>Open new glossary</button>
  </div>
{:else if draft}
  <section class="draft" aria-label="New glossary">
    <header>
      <div>
        <h2>New glossary</h2>
        <p class="page-sub">
          Built from <a href={wikiSite(draft.wiki)} target="_blank" rel="noreferrer noopener"
            >{wikiSite(draft.wiki).replace('https://', '')}</a
          >
          and the {draft.heard_only ? 'transcripts' : 'subtitles'} of {draft.episodes}
          {draft.episodes === 1 ? 'episode' : 'episodes'}. {draft.heard_only
            ? 'This show has no subtitles to compare with, so check the mishearings with more care.'
            : ''}
          {draft.in_use ? 'It is in use.' : 'It is not in use yet.'}
        </p>
      </div>
      <button class="secondary" type="button" onclick={() => (open = false)}
        >{draft.in_use ? 'Back to the old glossary' : 'Back to the glossary in use'}</button
      >
    </header>

    {#if errorMsg}<p class="notice failure" role="alert">{errorMsg}</p>{/if}
    {#if draft.better_wiki !== undefined}
      <p class="notice failure" role="alert">
        Most names in the subtitles are not on this wiki, so it is probably the wrong one.
        {#if draft.better_wiki}A better match is {wikiSite(draft.better_wiki)}.{/if}
        Go back and use Find wikis to change it. The next sweep then builds this again.
      </p>
    {/if}

    {#if draft.approved}
      <p class="page-sub">
        Approved by {draft.approved.by} on {draft.approved.at.slice(0, 10)}.
        {#if isAdmin(role)}<button
            class="secondary"
            type="button"
            disabled={saving}
            onclick={() => void send({ approve: false })}>Withdraw approval</button
          >{/if}
      </p>
    {/if}
    {#if !settled && isAdmin(role)}
      {#if draft.in_use}
        <p class="page-sub">There are changes since then. They are used once you approve again.</p>
      {/if}
      <p class="approve">
        <button class="primary" type="button" disabled={saving} onclick={() => void send({ approve: true })}
          >{draft.in_use ? 'Approve changes' : 'Approve new glossary'}</button
        >
        <span class="page-sub"
          >{waiting
            ? `${waiting} not answered. You can approve anyway: those words are left alone, and those mishearings are not corrected.`
            : 'Everything is answered.'}</span
        >
      </p>
    {/if}

    <label class="search-field"
      ><input bind:value={query} placeholder="Filter…" aria-label="Filter the new glossary" /></label
    >

    {#if undecided.length}
      <h3>Names the wiki does not list ({undecided.length})</h3>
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

    {#each listed as group (group.kind)}
      <details open={group.kind === 'character' || query.trim() !== ''}>
        <summary>{group.label} ({group.rows.length})</summary>
        <ul>
          {#each group.rows as entry (entry.name)}
            {@const dropped = draft.decisions[fold(entry.name)] === 'drop'}
            <li class:dropped>
              <div>
                {#if entry.wiki_page}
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
                {#if about(entry)}<p class="page-sub about">{about(entry)}</p>{/if}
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
    {#if query.trim() && !undecided.length && !heard.length && !listed.length}
      <p class="page-sub" role="status">Nothing matches.</p>
    {/if}
  </section>
{/if}

<style>
  .about {
    margin: 0;
  }
  .draft {
    max-width: 56rem;
  }
  .draft header,
  .draft-offer,
  .approve {
    display: flex;
    flex-wrap: wrap;
    gap: var(--space-3);
    align-items: center;
    justify-content: space-between;
  }
  .approve {
    justify-content: flex-start;
    margin: var(--space-5) 0;
  }
  .draft header > div,
  .draft-offer > span {
    flex: 1 1 18rem;
  }
  h2,
  h3 {
    margin: 0;
    font-size: var(--text-xl);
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
