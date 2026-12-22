/** Pure helpers for the category settings pages . No DOM, no fetch. */

// --- Rows (S-9, S-13) -------------------------------------------------------------------------------------------------------

/**
 * The rows of one category page, in registry order. Advanced rows are left out entirely (not hidden) while Show Advanced is off;
 * the bootstrap values always list, in their own section, because the operator needs to see what the container fixes.
 * @param {{ settings: Array<any> } | null | undefined} schema
 * @param {string} category
 * @param {boolean} showAdvanced
 */
export function categoryRows(schema, category, showAdvanced) {
  const settings = schema?.settings ?? [];
  return {
    rows: settings.filter(
      (s) => s.category === category && s.managed_by !== 'bootstrap' && (showAdvanced || !s.advanced),
    ),
    // Every bootstrap value lists under General, whatever category the registry gives it (the provider keys are 'connections').
    bootstrap: category === 'general' ? settings.filter((s) => s.managed_by === 'bootstrap') : [],
  };
}

/**
 * Why a row cannot be edited, or '' when it can. The wording of the first-wave rule is the spec's; a
 * registry entry that wave 2 held back carries its own read-only reason.
 * @param {any} entry
 * @param {{ secretsWritable?: boolean, canEdit?: boolean } | null | undefined} ctx
 * @returns {string}
 */
export function readOnlyReason(entry, ctx) {
  if (entry.managed_by === 'bootstrap') return 'Set in the container environment';
  if (entry.managed_by === 'connections') return 'Set through a Connection';
  if (entry.managed_by === 'retired') return 'Retired: no longer read';
  if (entry.read_only_reason) return entry.read_only_reason;
  if (!entry.editable) return 'edit in a later release';
  if (ctx?.canEdit === false) return 'Only an admin can change settings';
  if (entry.secret && !ctx?.secretsWritable) return 'available after login is enabled';
  return '';
}

// --- Show Advanced (S-10) ---------------------------------------------------------------------------------------------------

const SHOW_ADVANCED_KEY = 'dubtitlerr.settings.showAdvanced';

/**
 * @param {{ getItem(key: string): string | null } | null | undefined} storage
 * @returns {boolean}
 */
export function loadShowAdvanced(storage) {
  try {
    return storage?.getItem(SHOW_ADVANCED_KEY) === '1';
  } catch {
    return false;
  }
}

/**
 * @param {{ setItem(key: string, value: string): void } | null | undefined} storage
 * @param {boolean} on
 */
export function saveShowAdvanced(storage, on) {
  try {
    storage?.setItem(SHOW_ADVANCED_KEY, on ? '1' : '0');
  } catch {
    /* storage unavailable (private mode): the toggle still works for this page view */
  }
}

// --- Editing and saving (S-11) ----------------------------------------------------------------------------------------------

/** A draft value that means "remove my stored value, go back to the container value or the default". */
export const RESET = Symbol('reset');
/** A draft value that means "clear this stored secret". */
export const CLEAR = Symbol('clear');

/**
 * The PUT /api/settings `values` for the edited rows: only rows whose draft differs from what the page loaded. A secret draft is
 * the typed string (empty means no change) or CLEAR. RESET sends null.
 * @param {Array<any>} entries schema settings
 * @param {Record<string, any>} loaded GET values
 * @param {Record<string, any>} drafts key -> draft
 * @returns {Record<string, unknown>}
 */
export function buildValues(entries, loaded, drafts) {
  /** @type {Record<string, unknown>} */
  const out = {};
  const byKey = new Map(entries.map((e) => [e.key, e]));
  for (const [key, draft] of Object.entries(drafts)) {
    const entry = byKey.get(key);
    if (!entry) continue;
    const current = loaded[key] ?? {};
    if (entry.type === 'secret') {
      if (draft === CLEAR) out[key] = { clear: true };
      else if (typeof draft === 'string' && draft !== '') out[key] = draft;
      continue;
    }
    if (draft === RESET) {
      if (current.source === 'ui') out[key] = null;
      continue;
    }
    const value = coerce(entry, draft);
    if (value !== current.value) out[key] = value;
  }
  return out;
}

/**
 * A typed draft as the JSON value the server validates. A number field that is not a number goes through as text, so the server
 * answers with its own message for that field.
 * @param {{ type: string }} entry
 * @param {unknown} draft
 */
function coerce(entry, draft) {
  if (entry.type === 'bool') return draft === true;
  if (entry.type === 'int' || entry.type === 'float') {
    if (typeof draft === 'number') return draft;
    const text = String(draft ?? '').trim();
    if (text === '') return null;
    const n = Number(text);
    return Number.isFinite(n) && (entry.type === 'float' || Number.isInteger(n)) ? n : text;
  }
  return String(draft ?? '').trim();
}

/**
 * True when anything would be sent: edited values, or connection, stage and notification changes (Task 18).
 * @param {Record<string, unknown>} values
 * @param {unknown} connections
 * @param {unknown} stages
 * @param {unknown} [notifications]
 */
export function isDirty(values, connections, stages, notifications) {
  return (
    Object.keys(values).length > 0 ||
    (connections !== null && connections !== undefined) ||
    (stages !== null && stages !== undefined) ||
    (notifications !== null && notifications !== undefined)
  );
}

/** @param {boolean} dirty */
export function saveLabel(dirty) {
  return dirty ? 'Save Changes' : 'No Changes';
}

/** @param {{ ctrlKey?: boolean, metaKey?: boolean, key?: string }} e */
export function isSaveShortcut(e) {
  return Boolean((e.ctrlKey || e.metaKey) && String(e.key ?? '').toLowerCase() === 's');
}

/**
 * Per-field messages from a 400 `{errors: {KEY: message}}` body, ready to show under the named field. Connection errors come as
 * "connections.<name>.<field>" and stage errors as "stages.<stage>".
 * @param {{ errors?: unknown } | null | undefined} payload
 * @returns {Record<string, string>}
 */
export function fieldErrors(payload) {
  const errors = payload?.errors;
  if (errors === null || typeof errors !== 'object' || Array.isArray(errors)) return {};
  return Object.fromEntries(Object.entries(errors).filter(([, v]) => typeof v === 'string'));
}

/**
 * One sentence for a refused save that is not a field error.
 * @param {number} status
 * @param {{ error?: unknown } | null | undefined} payload
 */
export function describeSaveError(status, payload) {
  const detail = typeof payload?.error === 'string' ? payload.error.replace(/\.+$/, '') : '';
  if (status === 401) return 'Session expired. Sign in again.';
  if (status === 403)
    return detail ? `${detail[0].toUpperCase()}${detail.slice(1)}.` : 'Not allowed for your role.';
  if (status === 409)
    return 'These settings changed since you opened the page. The current values are shown; review and save again.';
  if (status === 503) return 'The settings are busy. Nothing was saved; try again in a moment.';
  if (status === 507) return 'The config volume is full. Nothing was saved.';
  if (status === 400) return 'Some values are not valid. See the fields marked in red.';
  return detail ? `${detail} (HTTP ${status}).` : `Could not save (HTTP ${status}).`;
}

// --- Restart (S-12) ---------------------------------------------------------------------------------------------------------

// Exported so tests can drive the restart timeout without waiting ten minutes.
export const RESTART_TIMEOUT_MS = 10 * 60 * 1000;
export const RESTART_POLL_MS = 2000;

/**
 * The step the restart overlay is in. Only a boot_id different from the one seen before the restart ends it: the old server keeps
 * answering while the builder finishes the episode in flight, so "the server answers" proves nothing.
 * @param {{ oldBootId: string, startedAt: number, now: number, status?: { boot_id?: unknown } | null }} s
 * @returns {'waiting' | 'back' | 'timeout'}
 */
export function restartStep({ oldBootId, startedAt, now, status }) {
  const id = status?.boot_id;
  if (typeof id === 'string' && id !== '' && id !== oldBootId) return 'back';
  return now - startedAt >= RESTART_TIMEOUT_MS ? 'timeout' : 'waiting';
}

/**
 * The line under "restarting" in the overlay. A heartbeat stamped by a clock slightly ahead of the server's reads as 0 s, never
 * as a negative age.
 * @param {{ header?: { builder_heartbeat_age_s?: unknown } } | null | undefined} status
 */
export function describeRestartWait(status) {
  const age = status?.header?.builder_heartbeat_age_s;
  return typeof age === 'number'
    ? `Last builder heartbeat ${Math.max(0, Math.round(age))} s ago.`
    : 'Waiting for the builder to come back.';
}

// --- Row display --------------------------------------------------------------------------------------------------------------

const SOURCE_LABELS = { ui: 'Set here', env: 'From the container', default: 'Default' };

/** When a saved change takes effect, by the schema's `applies` value. `restart` keeps its badge instead. */
const TAKES_EFFECT = {
  next_show: 'Takes effect from the next show',
  next_episode: 'Takes effect from the next episode',
  next_merge_pass: 'Takes effect at the next merge pass',
  next_sweep: 'Takes effect at the next library sweep',
};

/** @param {{ key: string, applies?: string, managed_by?: string }} entry */
function takesEffectText(entry) {
  // Bootstrap rows are fixed by the container environment, so a saved change never applies to them.
  if (entry.managed_by === 'bootstrap' || entry.applies === 'restart') return '';
  const text = Object.hasOwn(TAKES_EFFECT, entry.applies ?? '')
    ? TAKES_EFFECT[/** @type {keyof typeof TAKES_EFFECT} */ (entry.applies)]
    : undefined;
  if (text === undefined) {
    console.warn(
      `settings: ${entry.key} has unknown applies value ${JSON.stringify(entry.applies)}; showing no takes-effect note`,
    );
    return '';
  }
  return text;
}

/**
 * One row's display model from its schema entry and its GET /api/settings info.
 * @param {any} entry
 * @param {any} info
 * @param {{ secretsWritable?: boolean, canEdit?: boolean } | null | undefined} ctx
 */
export function describeRow(entry, info, ctx) {
  const reason = readOnlyReason(entry, ctx);
  const source = info?.source ?? 'default';
  return {
    key: entry.key,
    label: entry.label,
    help: entry.help,
    type: entry.type,
    enum: entry.enum ?? [],
    secret: Boolean(entry.secret),
    restart: entry.applies === 'restart',
    takesEffect: takesEffectText(entry),
    value: info?.value,
    isSet: Boolean(info?.set),
    source,
    sourceLabel: SOURCE_LABELS[/** @type {keyof typeof SOURCE_LABELS} */ (source)] ?? source,
    overridesEnv: Boolean(info?.overridden_env),
    pending: Boolean(info?.pending),
    envInvalid: Boolean(info?.env_invalid),
    editable: reason === '',
    readOnlyReason: reason,
  };
}

/**
 * The text a read-only row shows. Secrets are only ever "Set" or "Not set".
 * @param {{ type: string, value?: unknown, isSet?: boolean }} row
 */
export function displayValue(row) {
  if (row.type === 'secret') return row.isSet ? 'Set' : 'Not set';
  if (typeof row.value === 'boolean') return row.value ? 'On' : 'Off';
  const text = row.value === null || row.value === undefined ? '' : String(row.value).trim();
  if (!text) return 'Not set';
  return text.length > 120 ? `${text.slice(0, 120)}…` : text;
}

/**
 * What to say on the General page when a spending cap is set and cannot be applied, or ''. ``read`` gives a setting's
 * value as the page shows it, unsaved edits included.
 * @param {(key: string) => unknown} read
 * @returns {string}
 */
export function capNotice(read) {
  /** @param {string} key */
  const text = (key) => String(read(key) ?? '').trim();
  if (!['EPISODE', 'DAY', 'MONTH'].some((k) => text(`BUDGET_CAP_${k}`))) return '';
  const priced = text('REPAIR_PRICE_IN_PER_MTOK') && text('REPAIR_PRICE_OUT_PER_MTOK');
  if (read('BUDGET_STRICT') === true) {
    const held = [!priced && 'language-model calls', !text('ASR_PRICE_PER_MINUTE') && 'transcription'].filter(
      Boolean,
    );
    return held.length
      ? `Strict budget holds is on and there is no price for ${held.join(' or ')}, so that work will wait. Set the prices; use 0 for your own server.`
      : '';
  }
  return priced
    ? ''
    : 'Your spending limit does not apply to language models yet. Fill in the model input and output prices under Settings > Repair, so the cost can be counted.';
}

// --- Connections (S-8) ------------------------------------------------------------------------------------------------------

/** @param {{ timeout_defaults?: { timeout_connect?: number, timeout_read?: number } } | null | undefined} rules */
export function blankConnection(rules) {
  const t = rules?.timeout_defaults ?? {};
  return {
    name: '',
    kind: 'llamacpp',
    url: '',
    model: '',
    extra_body: {},
    timeout_connect: t.timeout_connect ?? 10,
    timeout_read: t.timeout_read ?? 120,
    api_key: { set: false },
  };
}

/**
 * What a stage can pick: the connections of an accepted kind, plus "follow the decision stage" for verify and acquire.
 * @param {{ stages?: Array<{ id: string, kinds: string[] }>, via_decision?: string } | null | undefined} rules
 * @param {string} stage
 * @param {Array<{ name: string, kind: string }>} connections
 * @returns {Array<{ value: string, label: string }>}
 */
export function stageChoices(rules, stage, connections) {
  const kinds = rules?.stages?.find((s) => s.id === stage)?.kinds ?? [];
  const out = connections
    .filter((c) => c.name && kinds.includes(c.kind))
    .map((c) => ({ value: c.name, label: c.name }));
  if ((stage === 'verify' || stage === 'acquire') && rules?.via_decision)
    out.push({ value: rules.via_decision, label: 'Follow the decision stage' });
  return out;
}

/**
 * The text of an "extra body" box as the JSON object the server stores. Empty is {}.
 * @param {string} text
 * @returns {{ value: Record<string, unknown> | null, error: string }}
 */
export function parseExtraBody(text) {
  const trimmed = String(text ?? '').trim();
  if (trimmed === '') return { value: {}, error: '' };
  try {
    const parsed = JSON.parse(trimmed);
    if (parsed === null || typeof parsed !== 'object' || Array.isArray(parsed)) {
      return { value: null, error: 'Must be a JSON object, like {"reasoning": {"effort": "low"}}.' };
    }
    return { value: parsed, error: '' };
  } catch {
    return { value: null, error: 'Not valid JSON.' };
  }
}

const CONNECTION_FIELDS = [
  'name',
  'kind',
  'url',
  'model',
  'model_secondary',
  'extra_body',
  'timeout_connect',
  'timeout_read',
];

/**
 * The PUT `connections` list from the working copies. Each carries its stored fields; `key` (typed text, CLEAR, or absent) becomes
 * api_key only when the operator touched it, so an untouched connection keeps the key the server holds. The extra body is
 * write-only too: GET reports it as {set: bool} and that marker goes back as it came, which tells the server to keep the stored
 * body; a replaced body is the new object. Only OpenAI-compatible connections carry one.
 * @param {Array<any>} working
 */
export function connectionsBody(working) {
  return working.map((c) => {
    /** @type {Record<string, unknown>} */
    const item = Object.fromEntries(
      CONNECTION_FIELDS.filter((f) => c[f] !== undefined).map((f) => [f, c[f]]),
    );
    if (c.kind !== 'openai') item.extra_body = {};
    if (c.key === CLEAR) item.api_key = { clear: true };
    else if (typeof c.key === 'string' && c.key !== '') item.api_key = c.key;
    return item;
  });
}

/**
 * True when the working copies differ from the loaded connections, or any key was touched.
 * @param {Array<any>} loaded
 * @param {Array<any>} working
 */
export function connectionsChanged(loaded, working) {
  if (working.some((c) => c.key === CLEAR || (typeof c.key === 'string' && c.key !== ''))) return true;
  const strip = (/** @type {any[]} */ list) =>
    JSON.stringify(list.map((c) => Object.fromEntries(CONNECTION_FIELDS.map((f) => [f, c[f]]))));
  return strip(loaded) !== strip(working);
}

/**
 * The stage picks that differ from the loaded ones, as the PUT `stages` object (null removes a pick), or null for no change.
 * @param {Record<string, string> | undefined} loaded
 * @param {Record<string, string> | undefined} picks
 */
export function stagesBody(loaded, picks) {
  /** @type {Record<string, string | null>} */
  const out = {};
  for (const stage of new Set([...Object.keys(loaded ?? {}), ...Object.keys(picks ?? {})])) {
    const before = loaded?.[stage] ?? '';
    const after = picks?.[stage] ?? '';
    if (before !== after) out[stage] = after === '' ? null : after;
  }
  return Object.keys(out).length ? out : null;
}

/**
 * One plain sentence for a backend connectivity test. A carried HTTP status is mapped, never shown raw.
 * @param {{ ok?: unknown, latency_ms?: unknown, error?: unknown, status?: unknown } | null | undefined} result
 * @returns {string}
 */
export function describeTestResult(result) {
  if (result?.ok === true) {
    const ms = typeof result.latency_ms === 'number' ? result.latency_ms : 0;
    return `Connection ok in ${ms} ms.`;
  }
  const err =
    typeof result?.error === 'string' && result.error.trim() !== ''
      ? result.error.trim()
      : 'Connection failed.';
  if (typeof result?.status === 'number') {
    if (result.status === 429) return 'Too many checks. Wait a moment and retry.';
    if (result.status >= 500) return `The test failed (HTTP ${result.status}): ${err}`;
    return `${err} (HTTP ${result.status}).`;
  }
  return err;
}

/** @type {Record<string, string>} */
const PROBE_FLAGS = {
  'reasoning.enabled': 'reasoning: {enabled: false}',
  chat_template_kwargs: 'chat_template_kwargs: {enable_thinking: false}',
  'reasoning_effort:none': 'reasoning_effort: none',
  'reasoning_effort:minimal': 'reasoning_effort: minimal',
};
/** @type {Record<string, (flag: unknown) => string>} */
const PROBE_THINKING = {
  not_needed: () => 'No thinking to switch off',
  off: (flag) => {
    const shown = typeof flag === 'string' ? PROBE_FLAGS[flag] : undefined;
    return shown ? `Thinking switched off (${shown})` : 'Thinking switched off';
  },
  cannot_disable: () =>
    'Thinking cannot be switched off (raise the stage token limit if replies come back empty)',
  on_despite_flag: () => "Thinking stays on even with the server's off switch",
};
/** @type {Record<string, string>} */
const PROBE_CONTRACT = {
  ok: 'One-line replies: clean',
  wrapped: 'One-line replies: wrapped, cleaned up automatically',
  failed: 'One-line replies: failed',
};

/**
 * One line for what a Connection probe found. Only known values are rendered; anything else is left out.
 * @param {{ thinking?: unknown, flag?: unknown, json_mode?: unknown, contract?: unknown, requests?: unknown, probed_at?: unknown } | null | undefined} profile
 * @returns {string}
 */
export function describeProbe(profile) {
  if (!profile || typeof profile !== 'object') return '';
  const parts = [];
  const thinking = PROBE_THINKING[/** @type {string} */ (profile.thinking)];
  if (thinking) parts.push(thinking(profile.flag));
  if (profile.json_mode === true) parts.push('JSON mode: yes');
  if (profile.json_mode === false) parts.push('JSON mode: no');
  const contract = PROBE_CONTRACT[/** @type {string} */ (profile.contract)];
  if (contract) parts.push(contract);
  if (typeof profile.requests === 'number') {
    const day =
      typeof profile.probed_at === 'string' && /^\d{4}-\d{2}-\d{2}/.test(profile.probed_at)
        ? profile.probed_at.slice(0, 10)
        : '';
    parts.push(`${profile.requests} request${profile.requests === 1 ? '' : 's'}${day ? ` on ${day}` : ''}`);
  }
  return parts.join(' · ');
}

/**
 * One sentence for a Probe click.
 * @param {{ ok?: unknown, error?: unknown, profile?: unknown } | null | undefined} result
 * @returns {string}
 */
export function describeProbeResult(result) {
  if (result?.ok === true) return `Probed. ${describeProbe(/** @type {any} */ (result.profile))}`;
  const err = typeof result?.error === 'string' ? result.error.trim().replace(/\.$/, '') : '';
  return err ? `The probe failed: ${err}.` : 'The probe failed.';
}

/**
 * One plain sentence for a model-list fetch. A carried HTTP status is mapped, never shown raw.
 * @param {{ ok?: unknown, models?: unknown, error?: unknown }} result
 * @returns {string}
 */
export function describeModelsResult(result) {
  if (result?.ok === true) {
    const n = Array.isArray(result.models) ? result.models.length : 0;
    if (n === 0) return 'The server lists no models. Type the model name instead.';
    return `Found ${n} model${n === 1 ? '' : 's'}.`;
  }
  const err =
    typeof result?.error === 'string' && result.error.trim() !== ''
      ? result.error.trim()
      : 'Could not fetch the model list.';
  return err.endsWith('.') ? err : `${err}.`;
}

// --- Notifications (Connect) -------------------------------------------------------------------------------------------------

/** The triggers a brand-new provider turns on: everything except the per-episode one, which the design leaves off (verbose). */
const NOTIFICATION_OFF_BY_DEFAULT = ['episode.delivered'];

/** The one write-only secret field a kind stores. */
const SECRET_FIELD = /** @type {Record<string, string>} */ ({
  discord: 'url',
  webhook: 'url',
  ntfy: 'token',
});

/** @param {string} kind */
export function secretFieldFor(kind) {
  return SECRET_FIELD[kind] ?? 'url';
}

/**
 * A new provider row: Discord, on, every default trigger on, no secret stored yet.
 * @param {{ triggers?: string[] } | null | undefined} rules
 */
export function blankNotification(rules) {
  return {
    name: '',
    kind: 'discord',
    enabled: true,
    triggers: (rules?.triggers ?? []).filter((t) => !NOTIFICATION_OFF_BY_DEFAULT.includes(t)),
    url: { set: false },
    link_url: '',
  };
}

/**
 * A row switched to another kind. Its stored secret belongs to the old kind, so the row starts with no secret set; ntfy
 * also starts with an empty server and topic.
 * @param {any} row
 * @param {string} kind
 */
export function withNotificationKind(row, kind) {
  /** @type {any} */
  const next = {
    name: row.name,
    kind,
    enabled: row.enabled,
    triggers: [...(row.triggers ?? [])],
  };
  if (kind === 'ntfy') {
    next.server = '';
    next.topic = '';
    next.token = { set: false };
  } else {
    next.url = { set: false };
    if (kind === 'discord') next.link_url = '';
  }
  return next;
}

/** @param {string[]} triggers @param {string} trigger */
export function toggleTrigger(triggers, trigger) {
  return triggers.includes(trigger) ? triggers.filter((t) => t !== trigger) : [...triggers, trigger];
}

const NOTIFICATION_FIELDS = ['name', 'kind', 'enabled', 'triggers', 'server', 'topic', 'link_url'];

/**
 * The PUT `notifications` list from the working copies. Visible fields always travel; the secret field travels only when the
 * operator typed one (`secret` text) or asked to clear it (CLEAR), so an untouched row keeps the secret the server holds.
 * @param {Array<any>} working
 */
export function notificationsBody(working) {
  return working.map((c) => {
    /** @type {Record<string, unknown>} */
    const item = Object.fromEntries(
      NOTIFICATION_FIELDS.filter((f) => c[f] !== undefined).map((f) => [f, c[f]]),
    );
    item.triggers = [...(c.triggers ?? [])];
    const field = secretFieldFor(c.kind);
    if (c.secret === CLEAR) item[field] = { clear: true };
    else if (typeof c.secret === 'string' && c.secret !== '') item[field] = c.secret;
    return item;
  });
}

/**
 * True when the working copies differ from the loaded providers, or a secret was touched.
 * @param {Array<any>} loaded
 * @param {Array<any>} working
 */
export function notificationsChanged(loaded, working) {
  if (working.some((c) => c.secret === CLEAR || (typeof c.secret === 'string' && c.secret !== '')))
    return true;
  const strip = (/** @type {any[]} */ list) =>
    JSON.stringify(
      list.map((c) => [
        c.name,
        c.kind,
        c.enabled === true,
        [...(c.triggers ?? [])].sort(),
        c.server ?? '',
        c.topic ?? '',
        c.link_url ?? '',
      ]),
    );
  return strip(loaded) !== strip(working);
}

/**
 * One plain sentence for a notification test result. The server never returns the secret, so there is nothing to hide here.
 * @param {{ ok?: unknown, error?: unknown } | null | undefined} result
 * @returns {string}
 */
export function describeNotificationResult(result) {
  if (result?.ok === true) return 'Test notification sent.';
  const err = typeof result?.error === 'string' && result.error.trim() !== '' ? result.error.trim() : '';
  return err ? `The test failed: ${err}` : 'The test failed.';
}

/**
 * A saved provider can be tested only as the server holds it: same kind and visible fields, and no typed secret.
 * @param {any} row
 * @param {Array<any>} saved
 */
export function notificationTestable(row, saved) {
  const prior = saved.find((s) => s.name === row.name);
  if (!prior) return false;
  if (row.secret === CLEAR || (typeof row.secret === 'string' && row.secret !== '')) return false;
  const visible = (/** @type {any} */ c) => [c.kind, c.server ?? '', c.topic ?? '', c.link_url ?? ''];
  return JSON.stringify(visible(prior)) === JSON.stringify(visible(row));
}
