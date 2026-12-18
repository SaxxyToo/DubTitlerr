# Security

## Supported versions

The most recent release tag receives fixes. Deployments should pin a release tag; `:latest`
follows the newest release and never `main`. Only a plain `vX.Y.Z` tag publishes — a
pre-release suffix is refused by the release workflow, because publishing it would move
`:latest` onto a candidate.

## Reporting a vulnerability

Report an exploit path privately through
[GitHub Security Advisories](https://github.com/SaxxyToo/DubTitlerr/security/advisories/new).
Do not open a public issue for it. For a non-sensitive hardening suggestion, a normal
[issue](https://github.com/SaxxyToo/DubTitlerr/issues) is fine.

Include the release (`python3 -m dubtitlerr --version`), the deployment shape (bind address,
`REVIEW_AUTH`, whether a reverse proxy sits in front) and the steps that reproduce it. Allow a
reasonable window to land a fix before public disclosure.

## The review server's auth model

`review_server.py` runs as root (it rewrites subtitle sidecars) and binds to `0.0.0.0` by
default, on the assumption that the container's LAN is the operator's own trusted network —
the same trust boundary as the Plex/Jellyfin server it sits next to. Anything beyond that
boundary (a port-forward, a public tunnel, a VPN with members you do not know) needs TLS and
its own auth in front:

- **Accounts** — `users.json` under the config folder (`0600`), one record per account with a
  scrypt hash (`n=2^14, r=8, p=1`) and a role, `admin` or `user`. Admin-only routes are the
  ones that change configuration, keys, accounts or the library; a `user` reads and reviews.
- **First run** — `POST /api/setup` creates the first admin and is the only unauthenticated
  write. A peer on this machine (loopback) may call it freely; any other peer must present the
  API key printed at first boot, so whoever reaches the port first cannot claim the install.
  `REVIEW_USERNAME` plus `REVIEW_PASSWORD` (or `REVIEW_PASSWORD_FILE`) creates the first admin
  at startup instead, which skips the window entirely.
- **Sessions** — an opaque session id in the `dubtitlerr_session` cookie (`HttpOnly`,
  `SameSite=Strict`, `Secure` when the request arrived over TLS or `REVIEW_COOKIE_SECURE=1`).
  The server stores only `sha256(id)`, so the sessions file cannot be replayed. Every
  state-changing request from a session must also carry `X-DubTitlerr-Request: 1` and an
  `Origin` matching the host it was sent to; that header is what stops a cross-site form.
- **API key** — `/config/apikey` (`0600`), sent as `X-Api-Key`; generated at first boot and
  never written to the log — read it with
  `docker compose exec dubtitlerr cat /config/apikey` (the compose service name). `REVIEW_TOKEN` seeds it on an upgrade from
  the 0.2.x token login; once a key file exists, `REVIEW_TOKEN` is ignored (the server says so
  once at startup). Scripts and the Sonarr/Radarr webhooks use the key, not a password.
- **`REVIEW_AUTH=off`** — the only way to disable authentication, and a deliberate operator
  opt-out for a network you already trust completely. **Do not** set it if the port is
  reachable beyond your LAN. `REQUIRE_TOKEN=1` makes the server refuse to start with auth off,
  which catches an `off` left behind in an old `.env`.

Failed logins are counted two ways, in memory, and they answer differently. Five failures in
five minutes from one **address** is a 429 for 60 seconds (the credentials are not even
compared); the table is bounded, so a flood of addresses evicts the oldest records rather than
growing. Per **username** there is no lockout on purpose — an IPv6 /64 holds enough addresses
to keep a 429 on an account's owner forever, which would be a denial of service rather than a
defence — so from five failures a login for that name is *slowed*: a pause that doubles per
extra failure up to 5 s, whoever asks, and a success clears it.

**Put a request rate limit on the proxy, not only here.** These counters are per process and
in memory: they reset on restart and see one address behind a proxy. A rule such as 5 requests
per minute per real client on `/api/login` (nginx `limit_req`, Caddy `rate_limit`, Traefik
`RateLimit`) is what keeps a distributed guessing attack cheap to refuse.

## Secrets

- Settings secrets (tokens, API keys) are **write-only**: the settings API reports `set: true`
  and never returns a value, and they live in `secrets.json` (`0600`) under the config folder.
- A saved credential is bound to the server it was saved for. Changing a Connection's URL (or
  a legacy `PLEX_URL` / `JELLYFIN_URL` / `WATCHSTATE_URL`) clears the stored key unless a new
  one arrives in the same save, so a stolen session cannot point a saved key at another host.
- The transcription endpoint's key variable is picked from a fixed list of provider names
  (`ASR_KEY_ENV`), and the key is only sent to the host the container was started with. Both
  rules exist because the setting is admin-writable while the value is not: without them,
  naming any environment variable and pointing the URL at your own host would read out
  any secret the container holds.
- A model provider key is only sent over https, or over plain http to loopback. Every stage
  that calls a model (transcription, repair, punctuation restore, glossary verify and acquire)
  refuses any other URL before the request is built; the glossary decision stage is stricter and
  sends its key only to its own provider's host.
- A Connection probe (`POST /api/settings/probe`, admin only) sends its few synthetic requests only to
  that Connection's own address, pinned and checked like the Test button's, with the key in the header.
  What it stores names a field from a fixed list, never free-form JSON, and is forgotten when the
  Connection's URL, kind or model changes.
- No secret is logged, returned in an error, or written to the audit trail: audit lines carry
  key *names*. The Plex refresh sends its token as a header, never in the URL.
- `WEBHOOK_TOKEN` is the credential for `POST /api/webhook/{sonarr,radarr}`; unset, the routes
  answer "no such route". These routes are not session-authenticated and carry no CSRF gate,
  so use a long random value and keep the port on the LAN.

## Review workspace audio previews

`/review` serves an inert public application shell; library data and `/api/audio` require a
session or the API key. The workspace keeps its credential in tab-scoped memory/storage and
sends it as a header, never in a URL.

Audio previews decode short clips from allow-listed episodes in memory, capped at 20 seconds,
with two concurrent extraction slots and bounded probe/decode timeouts. They select
English-tagged non-commentary audio and reject media paths outside the configured roots. No
whole-file media-serving endpoint is provided, and responses are marked `no-store`.
`REVIEW_AUTH=off` also disables audio authorization; do not expose that mode outside a trusted
network.

## Scope

This tool transcribes audio you already have and merges subtitle tracks you already have. It
does not fetch external media or phone home. Authenticated reviewers can request the short
local audio previews described above; it does not serve whole media files. The per-show
glossaries and dubtitle repositories it can publish to are separate, explicitly public
projects — see their own repositories for their content policies.
