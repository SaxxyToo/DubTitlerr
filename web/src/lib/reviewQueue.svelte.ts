// The review queue: the episodes to work, the lines inside the open one, the staged verdicts, and
// the filters and sorts that decide what is on screen.
//
// Extracted from App.svelte, where these fifteen `$state` fields and their twelve `$derived` views
// sat beside the frame's own concerns. The rules worth stating, because a future component must not
// lose them:
//
//   * a draft is keyed by entry id, so a verdict staged on one line cannot migrate to another when
//     a filter changes what is visible (`staged`, `remaining` and the save path all rely on it);
//   * the default episode list is the WORK -- episodes with at least one settle-only row -- and the
//     refusal toggle adds audit-only episodes back; a shipped repair never lists an episode alone;
//   * the default line order is risk order, the order the server ranks the queue in;
//   * a filter can change which question is active without anyone pressing Next, so `current` falls
//     back to the first visible row instead of holding a stale id.
//
// The instance is exported through `$state` so a component can `bind:value={review.order}`: a plain
// class instance is not a bindable reference. That is also why `viewOf` is a public field and not
// `#view` -- a private field is unreachable through the Proxy `$state` installs, so the getter would
// silently keep answering with its default.
import { sortEpisodes, EPISODE_SORTS, LINE_SORTS, readSortPref, writeSortPref } from './episodeSort.js';
import type { View } from './nav.js';
import type { Draft, Entry, Episode, Shared } from '../types';

const EPISODE_SORT_KEY = 'dubtitlerr_episode_sort';
const LINE_SORT_KEY = 'dubtitlerr_line_sort';

const storage = () => (typeof localStorage === 'undefined' ? undefined : localStorage);

export class ReviewQueue {
  episodes = $state<Episode[]>([]);
  selected = $state<Episode | null>(null);
  entries = $state<Entry[]>([]);
  shared = $state<Shared[]>([]);
  drafts = $state<Record<string, Draft>>({});
  activeId = $state('');

  // Filters: `show` and `query` are the episode list's, the rest filter the open episode's lines.
  query = $state('');
  lineQuery = $state('');
  show = $state('all');
  showRefused = $state(false);
  risk = $state('all');
  // R5: which reference role the reviewer wants to look at. 'all' is the default because the
  // existing backlog is almost entirely unclassified, and hiding it behind a filter on first open
  // would read as work lost.
  refFilter = $state('all');

  /** Line order and episode order, both remembered per browser. */
  order = $state<string>(readSortPref(storage(), LINE_SORT_KEY, LINE_SORTS, 'risk'));
  episodeOrder = $state<string>(readSortPref(storage(), EPISODE_SORT_KEY, EPISODE_SORTS, 'default'));

  /** Which list is on screen; the shared view shows pairs, the inbox shows one episode's lines. */
  viewOf: () => View = () => 'audit';

  useView(fn: () => View): void {
    this.viewOf = fn;
  }

  /** Re-read the stored line order (what the view switch does when it picks a default). */
  restoreOrder(): void {
    this.order = readSortPref(storage(), LINE_SORT_KEY, LINE_SORTS, 'risk');
  }

  rememberOrder(): void {
    writeSortPref(storage(), LINE_SORT_KEY, this.order);
  }

  rememberEpisodeOrder(): void {
    writeSortPref(storage(), EPISODE_SORT_KEY, this.episodeOrder);
  }

  // ---- counts and lists ---------------------------------------------------------------------

  staged = $derived(Object.keys(this.drafts).length);
  pendingTotal = $derived(this.episodes.reduce((n, ep) => n + ep.pending, 0));
  refused = $derived(this.episodes.reduce((n, ep) => n + ep.refused, 0));
  shows = $derived([...new Set(this.episodes.map((ep) => ep.show))].sort());
  // Episodes with at least one line only a person can settle: the number the sidebar badge and the
  // inbox agree on.
  toReview = $derived(this.episodes.filter((ep) => ep.pending > 0).length);

  filteredEpisodes = $derived(
    sortEpisodes(
      this.episodes.filter(
        (ep) =>
          // The default list is the work: episodes with settle-only rows. The toggle adds the
          // refusal-only audit episodes back; a shipped repair never lists an episode on its own.
          (ep.pending > 0 || (this.showRefused && ep.admitted === 0 && ep.refused > 0)) &&
          (this.show === 'all' || ep.show === this.show) &&
          `${ep.show} ${ep.name} ${ep.season}`.toLowerCase().includes(this.query.toLowerCase()),
      ),
      this.episodeOrder,
    ),
  );

  visible = $derived.by(() => {
    const rows: (Entry | Shared)[] = this.viewOf() === 'shared' ? this.shared : this.entries;
    return rows
      .filter(
        (e) =>
          (this.risk === 'all' || e.risk === this.risk) &&
          // A shared pair whose episodes disagree carries no class; it belongs to "All anchors"
          // only, where it is honestly shown without a chip.
          (this.refFilter === 'all' || e.ref_class === this.refFilter) &&
          `${e.original_text} ${e.proposed_text}`.toLowerCase().includes(this.lineQuery.toLowerCase()),
      )
      .slice()
      .sort((a, b) => {
        if (this.order === 'time' && 'starts' in a && 'starts' in b)
          return (a.starts[0] ?? Infinity) - (b.starts[0] ?? Infinity);
        if (this.order === 'repeated' && 'episodes' in a && 'episodes' in b) return b.episodes - a.episodes;
        const stage = (e: Entry | Shared) => ('stage' in e && e.stage !== 'repair_applied' ? 1 : 0);
        const ranks = { words: 0, substitution: 1, punctuation: 2 };
        return stage(a) - stage(b) || ranks[a.risk] - ranks[b.risk];
      });
  });

  current = $derived(this.visible.find((e) => e.id === this.activeId) ?? this.visible[0]);
  activeIndex = $derived(this.current ? this.visible.findIndex((e) => e.id === this.current!.id) : -1);
  draft = $derived(this.current ? this.drafts[this.current.id] : undefined);
  remaining = $derived(this.visible.filter((e) => !this.drafts[e.id]).length);
}

export const review = $state(new ReviewQueue());
