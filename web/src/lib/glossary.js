/** Pure helpers for the Glossary page. */

/**
 * One plain sentence for a glossary error response.
 * @param {number} status
 * @param {{ error?: unknown, version?: unknown } | null | undefined} payload
 * @returns {string}
 */
export function describeError(status, payload) {
  const raw = typeof payload?.error === 'string' ? payload.error.trim() : '';
  const detail = raw.replace(/\.+$/, '');
  if (status === 503) return 'Glossary busy; try again.';
  if (status === 409) return 'Version conflict — reloaded the latest version. Review and try again.';
  if (status === 404) return detail ? `Unknown show: ${detail}.` : 'Unknown show: no such glossary.';
  if (status === 400)
    return detail ? `Invalid request: ${detail}.` : 'Invalid request. Check the term and try again.';
  return detail ? `${detail}.` : `Request failed (${status}).`;
}

/**
 * The address to save for a wiki: its site, or the full api path when that is not at the host root.
 * @param {string} api
 * @returns {string}
 */
export function wikiSite(api) {
  return /^https?:\/\/[^/]+\/api\.php$/.test(api) ? api.slice(0, -'/api.php'.length) : api;
}

/**
 * One line about a found wiki: its size, and who vouches for it.
 * @param {{ articles: number | null, linked?: boolean }} choice
 * @returns {string}
 */
export function wikiNote(choice) {
  const n = choice.articles;
  const size =
    n === null ? 'Size unknown' : `${n.toLocaleString('en-US')} ${n === 1 ? 'article' : 'articles'}`;
  return choice.linked ? `${size}. Listed for this show on Wikidata.` : `${size}.`;
}
