// The session the whole workspace shares: who is signed in, the one notice bar, and the single
// place a request is made.
//
// This was seven `$state` declarations inside App.svelte, plus the 401 branch of its `api()`
// wrapper. They belong together because they are one thing — a session — and because the 401 path
// is the only code that may rewrite it. Putting them here is what lets the workspace component
// become a frame instead of carrying session state it never reasons about.
//
// The one dependency the module cannot own is "which view is on screen": the 401 wording differs
// for the review views, where staged choices survive a re-login, and the form pages, where typed
// text does not. The host injects a getter with `useView()` rather than this module importing the
// router, so it stays testable without a history.
import { ApiError } from './api.js';
import { apiFetch } from './session.js';
import type { View } from './nav.js';

export type AccountState = 'loading' | 'setup' | 'login' | 'in';

export interface Account {
  state: AccountState;
  username: string;
  role: string;
}

/** A signed-out account: the shape the login panel and the 401 path both use. */
export const SIGNED_OUT: Account = { state: 'login', username: '', role: '' };

class Client {
  account = $state<Account>({ state: 'loading', username: '', role: '' });
  /** False when the accounts file cannot be read: the login panel then explains the recovery command. */
  accountsOk = $state(true);
  authenticated = $state(false);
  message = $state('');
  error = $state('');
  health = $state('Unknown');
  // The release the server is running, shown in the sidebar footer so a bug report can name it.
  appVersion = $state('');
  #view: () => View = () => 'audit';

  /** Tell the client which view is on screen; the 401 wording depends on it. */
  useView(fn: () => View): void {
    this.#view = fn;
  }

  async api<T>(path: string, body?: object, extra?: Record<string, string>, method?: string): Promise<T> {
    const res = await apiFetch(path, {
      method: method ?? (body ? 'POST' : 'GET'),
      headers: { ...extra, ...(body ? { 'Content-Type': 'application/json' } : {}) },
      ...(body ? { body: JSON.stringify(body) } : {}),
    });
    if (res.status === 401) {
      this.authenticated = false;
      this.account = { ...SIGNED_OUT };
      const view = this.#view();
      // Staged review choices live in this tab; glossary or run-form text does not survive the login panel.
      this.error =
        view === 'inbox' || view === 'shared'
          ? 'Your session ended. Sign in again. Your staged choices are still held in this tab.'
          : 'Your session ended. Sign in again; unsaved text on that page was not kept.';
      throw new Error(this.error);
    }
    const result = await res.json();
    // An ApiError keeps the HTTP status and body, so a page can tell a 409 from a 503 instead of matching message text.
    if (!res.ok || result.error)
      throw new ApiError(result.error || `Request failed (${res.status})`, res.status, result);
    return result as T;
  }

  /** Put a failure in the notice bar, with the same fallback wording everywhere. */
  report(exc: unknown): void {
    this.error = exc instanceof Error ? exc.message : 'Request failed. Please try again.';
  }

  /** The session ended: sign out locally and clear the notice bar. */
  signedOut(): void {
    this.authenticated = false;
    this.account = { ...SIGNED_OUT };
    this.message = '';
    this.error = '';
  }
}

export const client = new Client();
