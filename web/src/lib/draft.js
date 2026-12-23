/**
 * @typedef {{ heard: string, means: string, times: number, confirmed: number }} Misheard
 * @typedef {{ name: string, kind: string, wiki_page?: string, used: number, episodes: number,
 *   short_names?: string[], also_called?: string[], misheard_as?: Misheard[],
 *   role?: string, gender?: string, who?: string, in?: string[] }} Entry
 */

export const UNDECIDED = 'undecided';
export const KIND_LABELS = /** @type {const} */ ([
  ['character', 'Characters'],
  ['place', 'Places'],
  ['group', 'Groups'],
  ['term', 'Terms'],
]);

/**
 * The key a decision is stored under: the server's fold (no accents, no case, straight apostrophes).
 * @param {string} text
 * @returns {string}
 */
export function fold(text) {
  return text
    .normalize('NFKD')
    .replace(/\p{M}/gu, '')
    .toLowerCase()
    .replaceAll('ß', 'ss')
    .replaceAll('’', "'");
}

/** @param {Misheard} m */
export const heardKey = (m) => `${fold(m.heard)} > ${fold(m.means)}`;

/**
 * The address of an entry's wiki page.
 * @param {string} api the wiki's api.php address
 * @param {string} page
 * @returns {string}
 */
export function pageUrl(api, page) {
  const site = api.replace(/\/(w\/)?api\.php$/, '');
  return `${site}/wiki/${encodeURIComponent(page.replaceAll(' ', '_'))}`;
}

/**
 * Every mishearing of the draft, most frequent first.
 * @param {Entry[]} entries
 * @returns {Misheard[]}
 */
export function mishearings(entries) {
  return entries
    .flatMap((e) => e.misheard_as ?? [])
    .sort((a, b) => b.times - a.times || a.heard.localeCompare(b.heard));
}

/**
 * How often something was used, in words.
 * @param {Entry} entry
 * @returns {string}
 */
export function usage(entry) {
  const times = entry.used === 1 ? 'once' : `${entry.used.toLocaleString('en-US')} times`;
  return `${times} in ${entry.episodes} ${entry.episodes === 1 ? 'episode' : 'episodes'}`;
}

/**
 * Who a character is, in one line; '' when nothing is known.
 * @param {Entry} entry
 * @returns {string}
 */
export function about(entry) {
  const role = { main: 'Main character', side: 'Side character' }[entry.role ?? ''];
  const facts = [role, entry.gender].filter(Boolean).join(', ');
  return [facts && `${facts}.`, entry.who].filter(Boolean).join(' ');
}
