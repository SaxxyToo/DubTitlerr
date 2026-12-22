<script lang="ts">
  import { onMount, tick } from 'svelte';
  import { ApiError } from '../lib/api.js';
  import {
    buildOp,
    describeError,
    evidenceRows,
    filterReview,
    filterTerms,
    isDirty,
    isNewName,
    reviewAction,
    reviewNote,
    sortTerms,
    validateTerm,
    wikiNote,
    wikiSite,
  } from '../lib/glossary.js';
  import { isAdmin } from '../lib/roles.js';
  import Loading from '../lib/Loading.svelte';
  import { Search } from '@lucide/svelte';

  type Key = 'names' | 'phrases' | 'hard_fixes' | 'review';
  type ReviewItem = {
    term: string;
    reason?: string;
    canonical?: string;
    effect?: string;
    variant_count?: number;
    canonical_count?: number;
    bound?: number;
    score?: number;
    context?: string[];
  };

  // The same authenticated fetch wrapper App.svelte uses: GET when body is absent, POST otherwise.
  // `dirty` is bound by App.svelte so leaving this view with unsaved text can ask first.
  let {
    api,
    dirty = $bindable(false),
    role = 'user',
  }: { api: (path: string, body?: object) => Promise<any>; dirty?: boolean; role?: string } = $props();

  const TABS = ['names', 'phrases', 'hard_fixes', 'review'] as const;
  const TAB_LABELS: Record<Key, string> = {
    names: 'Names',
    phrases: 'Phrases',
    hard_fixes: 'Hard fixes',
    review: 'Flagged terms',
  };

  let shows = $state<string[]>([]);
  let show = $state('');
  let version = $state('');
  let names = $state<string[]>([]);
  let phrases = $state<string[]>([]);
  let hardFixes = $state<Record<string, string>>({});
  let reviewItems = $state<ReviewItem[]>([]);
  let flaggedTotal = $state(0);
  let wiki = $state('');
  let wikiDraft = $state('');
  let wikiResult = $state<{ ok: boolean; text: string } | null>(null);
  let wikiBusy = $state(false);
  let reviewKind = $state<'all' | 'new' | 'other'>('all');
  const newNames = $derived(reviewItems.filter(isNewName).length);
  // The kind filter shows only while there is something to tell apart; without it everything is listed.
  const mixedKinds = $derived(newNames > 0 && newNames < reviewItems.length);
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
  let tab = $state<Key>('names');
  let query = $state('');
  let status = $state('');
  let errorMsg = $state('');
  let unanchored = $state<{ episodes?: number; targets?: number; last_episode?: string; last_at?: string }>(
    {},
  );
  let unanchoredRepair = $state(false);
  // #450 show-level approval.
  type Approval = { state?: string; at?: string; by?: string } | null;
  let approvalRec = $state<Approval>(null);
  let proposals = $state(0);
  let sources = $state<{
    names?: Record<string, string>;
    phrases?: Record<string, string>;
    hard_fixes?: Record<string, string>;
  }>({});
  let showStates = $state<Record<string, string>>({});
  let loading = $state(false);
  let saving = $state(false);
  let newTerm = $state('');
  let newValue = $state('');
  let editTerm = $state<string | null>(null);
  let editDraft = $state('');
  let editValue = $state('');
  let searchEl = $state<HTMLInputElement>();
  let newTermEl = $state<HTMLInputElement>();
  $effect(() => {
    dirty =
      isDirty({ newTerm, newValue, editTerm, editDraft, editValue, saved: hardFixes }) ||
      (isAdmin(role) && wikiDraft.trim() !== wiki);
  });

  const pairRows = $derived(
    tab === 'hard_fixes'
      ? (sortTerms(filterTerms(Object.entries(hardFixes), query)) as [string, string][])
      : [],
  );
  const textRows = $derived(
    tab === 'hard_fixes'
      ? []
      : (sortTerms(filterTerms(tab === 'names' ? names : phrases, query)) as string[]),
  );
  const reviewRows = $derived(
    filterReview(reviewItems, query, mixedKinds ? reviewKind : 'all') as ReviewItem[],
  );
  const limit = $derived(tab === 'names' ? 80 : 120);

  // `quiet` re-reads the lists without swapping the form out for "Loading…" (a save is in progress and the operator is
  // still looking at it); `clearForm: false` keeps the typed text, which a refused save must not throw away.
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
        names: string[];
        phrases: string[];
        hard_fixes: Record<string, string>;
        wiki?: string;
        flagged?: ReviewItem[];
        flagged_total?: number;
        unanchored?: { episodes?: number; targets?: number; last_episode?: string; last_at?: string };
        unanchored_repair?: boolean;
        approval?: Approval;
        proposals?: number;
        sources?: typeof sources;
      };
      if (seq !== loadSeq) return;
      approvalRec = data.approval ?? null;
      proposals = data.proposals ?? 0;
      sources = data.sources ?? {};
      showStates = {
        ...showStates,
        [requested]: approvalRec?.state === 'approved' ? 'approved' : 'awaiting',
      };
      version = data.version;
      names = data.names;
      phrases = data.phrases;
      hardFixes = data.hard_fixes;
      reviewItems = data.flagged ?? [];
      flaggedTotal = data.flagged_total ?? reviewItems.length;
      unanchored = data.unanchored ?? {};
      unanchoredRepair = data.unanchored_repair ?? false;
      wiki = data.wiki ?? '';
      if (clearForm) {
        wikiDraft = wiki;
        wikiResult = null;
        editTerm = null;
        newTerm = '';
        newValue = '';
      }
    } catch (exc) {
      if (seq !== loadSeq) return;
      errorMsg = exc instanceof Error ? exc.message : 'Could not load this glossary.';
    } finally {
      if (seq === loadSeq && !quiet) loading = false;
    }
  }

  async function write(
    op: 'add' | 'update' | 'delete',
    term: string,
    value: string | null,
  ): Promise<boolean> {
    if (saving) return false; // a double click or a held Enter must not send the same edit twice
    if (tab === 'review') return false; // the queue decides through decide(), not the term editor
    errorMsg = '';
    status = '';
    const problem = validateTerm(tab, term, value);
    if (problem) {
      errorMsg = problem;
      return false;
    }
    saving = true;
    try {
      const res = (await api('/api/glossary', buildOp(show, op, tab, term, value, version))) as {
        version: string;
        reapply_hint?: boolean;
      };
      await loadDetail({ quiet: true });
      if (res.reapply_hint) status = 'Saved. Applies to episodes processed from now on.';
      else status = 'Saved.';
      return true;
    } catch (exc) {
      if (exc instanceof ApiError) {
        // 409: someone else saved first. Reload their version, then say so as an error, not a success.
        if (exc.status === 409) await loadDetail({ quiet: true, clearForm: false });
        errorMsg = describeError(exc.status, exc.payload as { error?: string });
      } else {
        errorMsg = exc instanceof Error ? exc.message : 'Request failed. Please try again.';
      }
      return false;
    } finally {
      saving = false;
      // The button that was just pressed is disabled while saving, which drops focus to <body>: put it back.
      await tick();
      (op === 'add' ? newTermEl : searchEl)?.focus();
    }
  }

  // One accept/reject on a flagged entry. The server applies it through the CLI's record_decision; the
  // canonical we saw is sent along so a proposal that changed meanwhile is refused (409) rather than
  // approved sight unseen.
  async function decide(item: ReviewItem, accept = reviewAction(item).accept) {
    if (saving) return;
    errorMsg = '';
    status = '';
    saving = true;
    try {
      await api('/api/glossary', {
        show,
        op: 'review',
        term: item.term,
        accept,
        canonical: item.canonical ?? '',
        expected_version: version,
      });
      await loadDetail({ quiet: true });
      status = accept
        ? `Accepted “${item.term}”. Applies to episodes processed from now on.`
        : `“${item.term}” will not be proposed again.`;
    } catch (exc) {
      if (exc instanceof ApiError) {
        // 409: the queue moved under us (someone saved first, or the proposal changed). Reload, then say so.
        if (exc.status === 409) await loadDetail({ quiet: true });
        errorMsg = describeError(exc.status, exc.payload as { error?: string });
      } else {
        errorMsg = exc instanceof Error ? exc.message : 'Request failed. Please try again.';
      }
    } finally {
      saving = false;
      await tick();
      searchEl?.focus(); // the card that held the button is gone; keep focus inside the editor
    }
  }

  // The repair stage records a show whose episodes had no English reference; this is the
  // one-click remedy. It is the same glossary file and version chain as a term edit, so a
  // concurrent save still 409s instead of being overwritten.
  async function enableUnanchored() {
    if (saving) return;
    errorMsg = '';
    status = '';
    saving = true;
    try {
      await api('/api/glossary', {
        show,
        op: 'set',
        key: 'unanchored_repair',
        value: true,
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

  // #450: Approve accepts every proposal still pending and records the approval; Withdraw puts the
  // show back on hold. Both are one write under the same version chain as a term edit.
  async function setApproval(op: 'approve' | 'withdraw') {
    if (saving) return;
    const ask =
      op === 'approve'
        ? `Approve the ${show} glossary?` +
          (proposals
            ? ` This also accepts the ${proposals} proposed ${proposals === 1 ? 'entry' : 'entries'} still pending.`
            : '') +
          ' Its episodes can then be transcribed.'
        : `Withdraw approval for ${show}? Its episodes will be held again until it is approved.`;
    if (!window.confirm(ask)) return;
    errorMsg = '';
    status = '';
    saving = true;
    try {
      const res = (await api('/api/glossary', { show, op, expected_version: version })) as {
        approval?: { accepted?: number; left?: number };
      };
      await loadDetail({ quiet: true });
      if (op === 'approve') {
        const a = res.approval ?? {};
        status =
          `Approved. ${a.accepted ?? 0} proposed ${a.accepted === 1 ? 'entry' : 'entries'} accepted.` +
          (a.left ? ` ${a.left} could not be accepted automatically and stay under Flagged terms.` : '');
      } else {
        status = 'Approval withdrawn. Episodes of this show are held until it is approved again.';
      }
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

  const SOURCE_LABELS: Record<string, string> = {
    wiki: 'wiki',
    person: 'you',
    acquire: 'learned',
    'no-record': 'no record',
  };
  function sourceOf(key: 'names' | 'phrases' | 'hard_fixes', term: string): string {
    const s = sources[key]?.[term];
    return s ? (SOURCE_LABELS[s] ?? s) : '';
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
      const res = (await api('/api/glossary', {
        show,
        expected_version: version,
        wiki: wikiDraft.trim(),
      })) as { reapply_hint?: boolean };
      await loadDetail({ quiet: true, clearForm: false }); // a half-typed term must survive a wiki save
      if (res.reapply_hint) status = 'Saved. Applies to episodes processed from now on.';
      else status = 'Saved.';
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

  async function add() {
    await write('add', newTerm, tab === 'hard_fixes' ? newValue : null);
  }

  function startEdit(term: string) {
    editTerm = term;
    editDraft = term;
    editValue = tab === 'hard_fixes' ? (hardFixes[term] ?? '') : '';
    errorMsg = '';
  }

  async function saveEdit() {
    if (editTerm === null) return;
    if (tab === 'hard_fixes') await write('update', editTerm, editValue);
    else await write('update', editTerm, editDraft);
  }

  async function remove(term: string) {
    if (!window.confirm(`Delete "${term}" from ${show}? This cannot be undone.`)) return;
    await write('delete', term, null); // write() puts focus back on the search field: the deleted row is gone
  }

  onMount(() => {
    void (async () => {
      loading = true;
      try {
        const data = (await api('/api/glossary')) as { shows: string[]; approval?: Record<string, string> };
        shows = [...data.shows].sort((a, b) => a.localeCompare(b));
        showStates = data.approval ?? {};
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

{#snippet source(kind: 'names' | 'phrases' | 'hard_fixes', term: string)}
  {#if sourceOf(kind, term)}<span class="source-tag">{sourceOf(kind, term)}</span>{/if}
{/snippet}

<section aria-label="Glossary editor">
  <header class="page-header">
    <h1 tabindex="-1">Glossary</h1>
  </header>
  <p class="page-sub">
    {#if show}Editing {show}{#if version}, version <span title={version}>{version.slice(0, 12)}</span
        >{/if}{:else}Names, phrases and hard fixes for each show.{/if}
  </p>

  {#if errorMsg}<p class="notice failure" role="alert">{errorMsg}</p>{/if}
  {#if status}<p class="notice success" role="status">{status}</p>{/if}

  {#if !shows.length && !loading}
    <p class="page-sub">No deployed glossaries.</p>
  {:else}
    <div class="glossary-controls">
      <label for="glossary-show">Show</label>
      <select
        id="glossary-show"
        bind:value={show}
        onchange={() => void loadDetail()}
        disabled={loading || saving}
      >
        {#each shows as name (name)}<option value={name}
            >{name}{showStates[name] === 'awaiting' ? ' — needs approval' : ''}</option
          >{/each}
      </select>
      <div class="glossary-tabs">
        {#each TABS as key (key)}<button
            type="button"
            class="secondary"
            aria-pressed={tab === key}
            disabled={loading || saving}
            onclick={() => {
              tab = key;
              editTerm = null;
            }}
            >{TAB_LABELS[key]}{#if key === 'review' && flaggedTotal > 0}<span class="count" aria-hidden="true"
                >{flaggedTotal}</span
              >{/if}</button
          >{/each}
      </div>
      <label class="search-field glossary-search"
        ><Search size={16} aria-hidden="true" /><input
          bind:this={searchEl}
          bind:value={query}
          placeholder="Filter terms…"
          aria-label="Search terms"
        /></label
      >
    </div>

    {#if show && !loading}
      {#if approvalRec?.state === 'approved'}
        <p class="page-sub approval-done">
          Approved{approvalRec.by ? ` by ${approvalRec.by}` : ''}{approvalRec.at
            ? ` on ${approvalRec.at.slice(0, 10)}`
            : ''}.
          {#if proposals}{proposals} new {proposals === 1 ? 'entry waits' : 'entries wait'} under Flagged terms.{:else}New
            names will wait under Flagged terms.{/if}
          {#if isAdmin(role)}<button
              class="secondary"
              type="button"
              disabled={saving}
              onclick={() => void setApproval('withdraw')}>Withdraw approval</button
            >{/if}
        </p>
      {:else}
        <div class="notice info-notice approval-needed" role="status">
          <span>
            <strong>This glossary needs your approval.</strong> Its episodes are not transcribed until it is
            approved. Check the names, phrases and hard fixes (each shows where it came from){proposals
              ? ` and the ${proposals} proposed ${proposals === 1 ? 'entry' : 'entries'} under Flagged terms`
              : ''}. Delete or reject anything wrong; Approve accepts the proposals still pending.
          </span>
          {#if isAdmin(role)}<button
              class="primary"
              type="button"
              disabled={saving}
              onclick={() => void setApproval('approve')}>Approve glossary</button
            >{:else}<span class="muted">An admin approves.</span>{/if}
        </div>
      {/if}
    {/if}

    {#if show && !loading && unanchored.episodes && !unanchoredRepair}
      <div class="notice info-notice approval-needed" role="status">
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
      {#if tab !== 'review'}
        <form
          class="glossary-add"
          onsubmit={(e) => {
            e.preventDefault();
            void add();
          }}
        >
          <label for="glossary-new-term">New term</label>
          <input
            id="glossary-new-term"
            bind:this={newTermEl}
            bind:value={newTerm}
            maxlength={limit}
            placeholder={tab === 'hard_fixes' ? 'Misheard text' : 'Term to add'}
            autocomplete="off"
            spellcheck="false"
          />
          {#if tab === 'hard_fixes'}
            <label for="glossary-new-value">Replacement</label>
            <input
              id="glossary-new-value"
              bind:value={newValue}
              maxlength={limit}
              placeholder="Correct text"
              autocomplete="off"
              spellcheck="false"
            />
          {/if}
          <button class="primary" type="submit" disabled={saving || !newTerm.trim()}>Add term</button>
        </form>
      {/if}

      {#if tab === 'review'}
        <section class="review-queue" aria-label="Flagged terms">
          <p class="page-sub">
            {#if flaggedTotal === 0}
              No flagged entries to review.
            {:else}
              {reviewRows.length} of {flaggedTotal} flagged {flaggedTotal === 1 ? 'entry' : 'entries'} shown. Accepting
              writes the canonical, rejecting records the spelling as known.
            {/if}
          </p>
          {#if mixedKinds}
            <div class="review-kinds" role="group" aria-label="Kind of entry">
              {#each [['all', 'All', reviewItems.length], ['new', 'New names', newNames], ['other', 'Spellings and other', reviewItems.length - newNames]] as const as [kind, label, n] (kind)}
                <button
                  type="button"
                  class="secondary"
                  aria-pressed={reviewKind === kind}
                  onclick={() => (reviewKind = kind)}>{label} ({n})</button
                >
              {/each}
            </div>
          {/if}
          <ul class="review-list">
            {#each reviewRows as item (item.term)}
              <li class="review-card">
                <div class="review-head">
                  <span class="review-term">{item.term}</span>
                  {#if isNewName(item)}
                    <span class="review-canonical muted">new name</span>
                  {:else if item.canonical}
                    <span class="review-arrow" aria-hidden="true">→</span>
                    <span class="review-canonical">{item.canonical}</span>
                  {:else}
                    <span class="review-canonical muted">(no canonical)</span>
                  {/if}
                  {#if item.reason}<span class="review-reason">{item.reason}</span>{/if}
                </div>
                <p class="review-evidence">
                  {#each evidenceRows(item) as row, i (i)}<span class="review-datum"
                      ><span class="review-datum-label">{row.label}</span> {row.value}</span
                    >{/each}
                </p>
                {#if reviewNote(item)}<p class="page-sub review-note">{reviewNote(item)}</p>{/if}
                <div class="review-actions">
                  <button class="primary" type="button" disabled={saving} onclick={() => void decide(item)}>
                    {reviewAction(item).label}
                  </button>
                  {#if item.canonical}
                    <button
                      class="secondary"
                      type="button"
                      disabled={saving}
                      onclick={() => void decide(item, false)}>Reject</button
                    >
                  {/if}
                </div>
              </li>
            {:else}
              <li class="empty-row">
                {flaggedTotal === 0 ? 'No flagged terms yet.' : 'No flagged terms match.'}
              </li>
            {/each}
          </ul>
        </section>
      {:else if tab === 'hard_fixes'}
        <table class="data-table glossary-table">
          <thead
            ><tr><th scope="col">Misheard</th><th scope="col">Replacement</th><th scope="col">Actions</th></tr
            ></thead
          >
          <tbody>
            {#each pairRows as [term, value], i (term)}
              <tr>
                {#if editTerm === term}
                  <td>{term}</td>
                  <td>
                    <label for="glossary-edit-{i}">Replacement</label>
                    <input
                      id="glossary-edit-{i}"
                      bind:value={editValue}
                      maxlength={limit}
                      autocomplete="off"
                      spellcheck="false"
                    />
                  </td>
                  <td>
                    <button class="primary" type="button" disabled={saving} onclick={() => void saveEdit()}
                      >Save</button
                    >
                    <button
                      class="secondary"
                      type="button"
                      disabled={saving}
                      onclick={() => (editTerm = null)}>Cancel</button
                    >
                  </td>
                {:else}
                  <td>{term}{@render source('hard_fixes', term)}</td>
                  <td>{value}</td>
                  <td>
                    <button class="secondary" type="button" disabled={saving} onclick={() => startEdit(term)}
                      >Edit</button
                    >
                    <button
                      class="secondary danger"
                      type="button"
                      disabled={saving}
                      onclick={() => void remove(term)}>Delete</button
                    >
                  </td>
                {/if}
              </tr>
            {:else}
              <tr><td class="empty-row" colspan="3">No terms match.</td></tr>
            {/each}
          </tbody>
        </table>
      {:else}
        <table class="data-table glossary-table">
          <thead><tr><th scope="col">Term</th><th scope="col">Actions</th></tr></thead>
          <tbody>
            {#each textRows as term, i (i + ':' + term)}
              <tr>
                {#if editTerm === term}
                  <td>
                    <label for="glossary-edit-{i}">Term</label>
                    <input
                      id="glossary-edit-{i}"
                      bind:value={editDraft}
                      maxlength={limit}
                      autocomplete="off"
                      spellcheck="false"
                    />
                  </td>
                  <td>
                    <button class="primary" type="button" disabled={saving} onclick={() => void saveEdit()}
                      >Save</button
                    >
                    <button
                      class="secondary"
                      type="button"
                      disabled={saving}
                      onclick={() => (editTerm = null)}>Cancel</button
                    >
                  </td>
                {:else}
                  <td>{term}{@render source(tab === 'phrases' ? 'phrases' : 'names', term)}</td>
                  <td>
                    <button class="secondary" type="button" disabled={saving} onclick={() => startEdit(term)}
                      >Edit</button
                    >
                    <button
                      class="secondary danger"
                      type="button"
                      disabled={saving}
                      onclick={() => void remove(term)}>Delete</button
                    >
                  </td>
                {/if}
              </tr>
            {:else}
              <tr><td class="empty-row" colspan="2">No terms match.</td></tr>
            {/each}
          </tbody>
        </table>
      {/if}
    {/if}
  {/if}
</section>

<style>
  .source-tag {
    display: block;
    width: fit-content;
    margin-top: 2px;
    white-space: nowrap;
    padding: 0 6px;
    white-space: nowrap;
    border: 1px solid var(--border);
    border-radius: 999px;
    color: var(--muted);
    font-size: 0.8em;
  }
  .approval-needed {
    display: flex;
    gap: 12px;
    align-items: center;
    flex-wrap: wrap;
  }
  /* On a phone the text takes the full width and the button goes under it. */
  .approval-needed > span:first-child {
    flex: 1 1 18rem;
  }
  /* A long name wraps instead of pushing Edit and Delete off the side of the screen. */
  .glossary-table td:first-child {
    overflow-wrap: anywhere;
  }
  .approval-done button {
    margin-left: 8px;
  }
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
  .glossary-tabs,
  .glossary-search {
    grid-column: 1 / -1;
  }
  .glossary-search {
    max-width: 24rem;
  }
  /* Tabs stay toggle buttons (aria-pressed); the pressed one reads as the selected tab. */
  .glossary-tabs {
    display: flex;
    gap: 0;
    flex-wrap: wrap;
    border-bottom: 1px solid var(--border);
  }
  .glossary-tabs button {
    background: transparent;
    border: 0;
    border-bottom: 2px solid transparent;
    border-radius: 0;
    color: var(--muted);
    margin-bottom: -1px;
  }
  .glossary-tabs button:hover:not(:disabled) {
    background: var(--surface);
    color: var(--text);
  }
  .glossary-tabs button[aria-pressed='true'] {
    color: var(--text);
    border-bottom-color: var(--accent);
  }
  .glossary-add {
    display: flex;
    gap: 8px;
    align-items: center;
    flex-wrap: wrap;
    margin-bottom: 16px;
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
  .review-kinds {
    display: flex;
    flex-wrap: wrap;
    gap: 6px;
    margin-bottom: 12px;
  }
  .review-kinds button[aria-pressed='true'] {
    border-color: var(--accent);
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
  .glossary-add > label {
    color: var(--muted);
  }
  .glossary-table td:last-child {
    white-space: nowrap;
    width: 1%;
  }
  .glossary-table td button + button {
    margin-left: 6px;
  }
  .glossary-table td input {
    width: 100%;
  }
  .glossary-tabs .count {
    margin-left: 6px;
  }
  /* A backlog number on the Flagged terms tab: visible at a glance, outside the button's accessible name. */
  .review-list {
    display: grid;
    gap: 10px;
    margin: 0;
    padding: 0;
    list-style: none;
  }
  .review-card {
    border: 1px solid var(--border);
    border-radius: 6px;
    padding: 10px 12px;
    display: grid;
    gap: 6px;
  }
  .review-head {
    display: flex;
    gap: 8px;
    align-items: baseline;
    flex-wrap: wrap;
  }
  .review-term {
    font-weight: 600;
  }
  .review-canonical.muted {
    color: var(--muted);
  }
  .review-reason {
    margin-left: auto;
    color: var(--muted);
    font-size: 0.85em;
    border: 1px solid var(--border);
    border-radius: 4px;
    padding: 0 6px;
  }
  .review-evidence {
    margin: 0;
    display: flex;
    flex-wrap: wrap;
    gap: 4px 14px;
    font-size: 0.85em;
  }
  .review-datum-label {
    color: var(--muted);
  }
  .review-note {
    margin: 0;
  }
  .review-actions {
    display: flex;
    gap: 8px;
  }
  /* The inline edit label is read by screen readers; sighted users see the field in place of the term. */
  .glossary-table td label {
    position: absolute;
    width: 1px;
    height: 1px;
    overflow: hidden;
    clip-path: inset(50%);
    white-space: nowrap;
  }
</style>
