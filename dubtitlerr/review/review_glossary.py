"""The Glossary page's backend.

``/api/glossary`` reads and writes a show's own file: which wiki it uses and whether repair may run without subtitles.
``/api/glossary/draft`` is its glossary (glossary/draft.py): the entries, and what a person decided, added or corrected.
``show`` is resolved only against the server-side list of ``*.json`` in decisions.GLOSSARY_DIR, never used as a path, and
no media tree is ever walked.

A write holds glossary_lock.locked(path, "webui") and refuses a stale ``expected_version`` (sha256 of the raw file bytes).
A show's own file is copied to ``<file>.bak-<UTC timestamp>`` first (newest 20 kept) and swapped in atomically. A busy
glossary is a 503 the reviewer retries."""

import contextlib
import datetime
import hashlib
import json
import os
import re
import shutil
import unicodedata

from dubtitlerr.core import decisions, reset_state, unanchored
from dubtitlerr.core.common import MODE_KEEP, atomic_write_bytes, log
from dubtitlerr.glossary import draft, glossary_lock, wiki_api, wiki_discover
from dubtitlerr.glossary.wiki_build import KINDS

KEEP_BACKUPS = 20
MAX_BODY = 64 * 1024
MAX_WIKI = 300
MAX_TERM = 120
# Characters no term may carry: controls, format/bidi/zero-width, surrogates, private use, and the line and
# paragraph separators (which would split an audit log line). A plain space (Zs) is fine.
_BAD_CATEGORIES = frozenset(("Cc", "Cf", "Cs", "Co", "Zl", "Zp"))


class _Refused(Exception):
    """A request that fails validation: carries the (status, payload) to answer with."""

    def __init__(self, status, error, **extra):
        super().__init__(error)
        self.reply = (status, {"error": error, **extra})


def _dir():
    return decisions.GLOSSARY_DIR


def _path(show):
    return os.path.join(_dir(), show + ".json")


def list_shows(gdir=None):
    """Sorted stems of the glossary files in the directory; sidecars and backups are not glossaries."""
    root = gdir or _dir()
    try:
        entries = list(os.scandir(root))
        real_root = os.path.realpath(root)
    except OSError:
        return []
    return sorted(
        e.name[:-5]
        for e in entries
        if e.name.endswith(".json")
        and not reset_state.SIDECAR.search(e.name)
        and e.is_file(follow_symlinks=False)  # a regular file: not a symlink, not a directory
        and os.path.realpath(e.path).startswith(real_root + os.sep)
    )


def _check_show(show):
    """Resolve ``show`` against the server-side list. Anything that could be a path never reaches the disk."""
    if not isinstance(show, str) or not show or show in (".", "..") or any(c in show for c in "/\\\x00"):
        raise _Refused(400, "invalid show")
    known = next((name for name in list_shows() if name == show), None)
    if known is None:
        raise _Refused(404, "no such glossary")
    return known  # the server's own string: request text never becomes part of a path


def _load(show):
    """(raw bytes, parsed dict) of a deployed glossary, or a _Refused for a missing/unreadable/corrupt file."""
    try:
        fd = os.open(_path(show), os.O_RDONLY | os.O_NOFOLLOW)  # a symlink swapped in after listing is refused
        with os.fdopen(fd, "rb") as f:
            raw = f.read()
    except FileNotFoundError:
        raise _Refused(404, "no such glossary") from None
    except OSError:
        raise _Refused(500, "glossary unreadable") from None
    try:
        cfg = json.loads(raw.decode("utf-8"))
    except ValueError:  # JSONDecodeError and UnicodeDecodeError are both ValueErrors
        raise _Refused(500, "glossary corrupt") from None
    if not isinstance(cfg, dict):
        raise _Refused(500, "glossary corrupt")
    return raw, cfg


def _version(raw):
    return hashlib.sha256(raw).hexdigest()


def read_show(show):
    try:
        raw, cfg = _load(_check_show(show))
    except _Refused as r:
        return r.reply
    return 200, {
        "show": show,
        "version": _version(raw),
        "wiki": cfg["wiki"] if isinstance(cfg.get("wiki"), str) else "",
        # The one-click reply to "every target was skipped for want of a reference":
        # repair.record_unanchored() appends the affected episodes, and this is the read
        # side the Glossary page turns into a banner. An enabled show keeps its history
        # but renders no banner.
        "unanchored_repair": bool(cfg.get("unanchored_repair")),
        "unanchored": unanchored.read(show),
    }


def _text(value, what):
    """A trimmed, length-bounded string without control characters."""
    if not isinstance(value, str):
        raise _Refused(400, f"{what} must be a string")
    value = unicodedata.normalize("NFC", value.strip())
    if not value or len(value) > MAX_TERM:
        raise _Refused(400, f"{what} must be 1-{MAX_TERM} characters")
    if any(unicodedata.category(c) in _BAD_CATEGORIES for c in value):
        raise _Refused(400, f"{what} must not contain control or invisible characters")
    if "\\" in value:
        raise _Refused(400, f"{what} must not contain a backslash")
    return value


def _wiki(value):
    """The trimmed wiki override as typed ("" clears it). The URL rules are wiki_api.normalize_api's, not copied."""
    if not isinstance(value, str):
        raise _Refused(400, "wiki must be a string")
    value = unicodedata.normalize("NFC", value.strip())
    if len(value) > MAX_WIKI:
        raise _Refused(400, f"wiki must be at most {MAX_WIKI} characters")
    if any(unicodedata.category(c) in _BAD_CATEGORIES for c in value):
        raise _Refused(400, "wiki must not contain control or invisible characters")
    if value and (wiki_api.normalize_api(value) is None or wiki_api._wiki_url_problem(value, wiki_api._wiki_schemes())):
        raise _Refused(
            400,
            "wiki must be an https URL (http only with WIKI_ALLOW_HTTP=1) with a public host and no credentials, e.g. https://yugioh.fandom.com",
        )
    return value


def wiki_test(body):
    """(status, payload) for POST /api/glossary/wiki-test: one siteinfo GET through wiki_api's own fetch."""
    url = body.get("url") if isinstance(body, dict) else None
    api = wiki_api.normalize_api(url) if isinstance(url, str) and url.strip() else None
    if api is None:
        return 400, {"error": "url must be an https URL (http only with WIKI_ALLOW_HTTP=1) with a public host and no credentials"}
    try:
        sitename = wiki_api._http_json(api + "?action=query&meta=siteinfo&format=json")["query"]["general"]["sitename"]
    except KeyError:
        return 200, {"ok": False, "api": api, "error": "no MediaWiki siteinfo in the response"}
    except Exception as exc:  # noqa: BLE001 -- any fetch failure is a result for the operator, not a server error
        return 200, {"ok": False, "api": api, "error": (str(exc) or type(exc).__name__)[:200]}
    return 200, {"ok": True, "api": api, "sitename": sitename}


def wiki_find(body):
    """(status, payload) for POST /api/glossary/wiki-find: the wikis that could be this show's.

    ``in_use`` is the wiki the glossary reads now: the saved one, or what the last sweep found. It is
    always in the list, even when its name does not match the show, because that is the case to notice."""
    try:
        show = _check_show(body.get("show") if isinstance(body, dict) else None)
        _raw, cfg = _load(show)
    except _Refused as r:
        return r.reply
    title = cfg.get("show") if isinstance(cfg.get("show"), str) and cfg["show"] else show
    saved = wiki_api.normalize_api(cfg["wiki"]) if isinstance(cfg.get("wiki"), str) and cfg["wiki"] else None
    found = wiki_discover.discover(title)
    chosen = (draft.load(_path(show)) or (b"", {}))[1].get("wiki")
    api = saved or chosen or next((c["api"] for c in found if wiki_discover.big_enough(c)), None)
    current = wiki_discover.probe(api) if api else None
    if current:
        row = next((c for c in found if c["api"] == current["api"]), None)
        if row is None:
            found.insert(0, {**current, "match": "", "linked": False})
    return 200, {
        "ok": True,
        "show": show,
        "saved": bool(saved),
        "in_use": current["api"] if current else None,
        "unreachable": api if api and not current else None,
        "candidates": found,
    }


def _draft_payload(show, raw, data):
    keep = ("wiki", "better_wiki", "heard_only", "episodes", "entries")
    return {
        "draft": True,
        "show": show,
        "version": draft.version(raw),
        "decisions": data.get("decisions") or {},
        "corrections": draft.corrections(data, reset_state.clean_glossary(_load(show)[1])[0]),
        "left": draft.left(data),
        **{k: data[k] for k in keep if k in data},
    }


def read_draft(show):
    """(status, payload) for GET /api/glossary/draft: the glossary drafted from the wiki, or ``draft: false``."""
    try:
        found = draft.load(_path(_check_show(show)))
    except _Refused as r:
        return r.reply
    return (200, _draft_payload(show, *found)) if found else (200, {"show": show, "draft": False})


def _draft_change(body, show):
    """(change, what to log) of a valid request, where ``change(data)`` is the draft after it; raise _Refused otherwise."""
    if len(json.dumps(body, ensure_ascii=False).encode("utf-8", "surrogatepass")) > MAX_BODY:
        raise _Refused(413, "body too large")
    if sum(k in body for k in ("decide", "add", "heard")) != 1:
        raise _Refused(400, "send one of decide, add or heard")
    if "add" in body:
        name, kind = _text(body["add"], "add"), body.get("kind")
        if kind not in KINDS:
            raise _Refused(400, "kind must be " + ", ".join(KINDS))
        return lambda data: draft.add(data, name, kind), f"add={json.dumps(name, ensure_ascii=False)} kind={kind}"
    if "heard" in body:
        if "means" not in body:
            raise _Refused(400, "means is required; null takes the correction back")
        heard = _text(body["heard"], "heard")
        means = None if body["means"] is None else _text(body["means"], "means")
        if means is not None and _fold(heard) == _fold(means):
            raise _Refused(400, "a correction must change the text")
        what = f"heard={json.dumps(heard, ensure_ascii=False)} means={json.dumps(means, ensure_ascii=False)}"
        return lambda data: _corrected(show, data, heard, means), what
    keys, keep = body.get("decide"), body.get("keep", "missing")
    if not isinstance(keys, list) or not keys or not all(isinstance(k, str) for k in keys):
        raise _Refused(400, "decide must be a list of names")
    if not (keep is None or isinstance(keep, bool)):
        raise _Refused(400, "keep must be true, false or null")
    what = f"keep={json.dumps(keep)} count={len(keys)} names={json.dumps(keys[:20], ensure_ascii=False)}"
    return lambda data: draft.decide(data, keys, keep), what


def _corrected(show, data, heard, means):
    """One correction set or taken back. One accepted earlier lives in the show's own file, so it is dropped by an answer."""
    data = draft.correct(data, heard, means)
    old = draft.corrections(data, reset_state.clean_glossary(_load(show)[1])[0]) if means is None else {}
    for k, v in old.items():
        if _fold(k) == _fold(heard):
            data = {**data, "decisions": {**(data.get("decisions") or {}), draft.heard_key(k, v): draft.DROP}}
    return data


def write_draft(body, operator):
    """(status, payload) for POST /api/glossary/draft: ``decide`` (a list of keys) with ``keep`` true, false or
    null, ``add`` (a name) with its ``kind``, or ``heard`` with what it ``means``
    (null takes a correction back). The pipeline uses it from the next run on."""
    try:
        show = _check_show(body.get("show"))
        change, what = _draft_change(body, show)
        path = _path(show)
        with glossary_lock.locked(path, "webui") as got:
            if not got:
                return 503, {"error": "glossary busy"}
            found = draft.load(path)
            if not found:
                raise _Refused(404, "no draft for this show")
            raw, data = found
            if draft.version(raw) != body.get("expected_version"):
                return 409, {"error": "version conflict", "version": draft.version(raw)}
            try:
                data = change(data)
            except KeyError:
                raise _Refused(409, "this entry is no longer in the draft") from None
            try:
                raw = draft.save(path, data)
            except OSError:
                return 500, {"error": "draft write failed"}
    except _Refused as r:
        return r.reply
    at = datetime.datetime.now(datetime.UTC).isoformat(timespec="seconds")
    log(f"glossary draft: at={at} operator={operator} show={json.dumps(show)} {what}")
    return 200, {"ok": True, **_draft_payload(show, raw, data)}


def _fold(value):
    return unicodedata.normalize("NFC", str(value)).lower()


def _dump(raw, cfg):
    """Serialize ``cfg`` in the file's own style: its indent width (or tab) and trailing newline."""
    m = re.search(rb"\n([ \t]+)\S", raw)
    indent = "\t" if m and m.group(1).startswith(b"\t") else (len(m.group(1)) if m else 2)
    text = json.dumps(cfg, indent=indent, ensure_ascii=False)
    return (text + ("\n" if raw.endswith(b"\n") else "")).encode("utf-8")


def prune_backups(path, keep=KEEP_BACKUPS):
    """Keep only the newest ``keep`` ``<path>.bak-*`` files (the UTC stamp sorts chronologically)."""
    d, base = os.path.split(path)
    old = sorted(n for n in os.listdir(d) if n.startswith(base + ".bak-"))
    for name in old[: max(0, len(old) - keep)]:
        with contextlib.suppress(OSError):
            os.unlink(os.path.join(d, name))


def _write(path, new_bytes):
    """Back up the current file, then replace it atomically. Returns the backup's file name."""
    stamp = datetime.datetime.now(datetime.UTC).strftime("%Y%m%dT%H%M%S%fZ")
    backup = f"{path}.bak-{stamp}"
    n = 0
    while os.path.exists(backup):  # two writes in one clock tick must not overwrite the first undo point
        n += 1
        backup = f"{path}.bak-{stamp}-{n}"  # sorts after the plain stamp, so prune still keeps the newest
    try:
        shutil.copy2(path, backup)
        atomic_write_bytes(path, new_bytes, mode=MODE_KEEP, fsync=True)
    except BaseException:
        # Nothing was committed: the undo copy of an edit that never happened must not stay.
        with contextlib.suppress(OSError):
            os.unlink(backup)
        raise
    with contextlib.suppress(OSError):  # the edit is committed; a failed prune must not turn it into an error
        prune_backups(path)
    return os.path.basename(backup)


def write_show(body, operator, role="user"):
    """(status, payload) for POST /api/glossary: ``wiki`` (an admin's; "" goes back to automatic) or ``unanchored_repair``."""
    try:
        if len(json.dumps(body, ensure_ascii=False).encode("utf-8", "surrogatepass")) > MAX_BODY:
            raise _Refused(413, "body too large")
        if ("wiki" in body) == ("unanchored_repair" in body):
            raise _Refused(400, "send either wiki or unanchored_repair")
        if "wiki" in body:
            if role != "admin":  # the wiki steers what the server fetches
                raise _Refused(403, "admin only")
            key, value = "wiki", _wiki(body["wiki"])
        else:
            key, value = "unanchored_repair", body["unanchored_repair"]
            if not isinstance(value, bool):
                raise _Refused(400, "unanchored_repair must be true or false")
        show = _check_show(body.get("show"))
        path = _path(show)
        with glossary_lock.locked(path, "webui") as got:
            if not got:
                return 503, {"error": "glossary busy"}
            raw, cfg = _load(show)  # re-read under the lock: the version check and the write see one file
            if _version(raw) != body.get("expected_version"):
                return 409, {"error": "version conflict", "version": _version(raw)}
            new = {k: v for k, v in cfg.items() if k != key} | ({key: value} if value != "" else {})
            new_bytes = _dump(raw, new)
            try:
                backup = _write(path, new_bytes)
            except OSError:
                return 500, {"error": "glossary write failed"}
    except _Refused as r:
        return r.reply
    at = datetime.datetime.now(datetime.UTC).isoformat(timespec="seconds")
    log(
        f"glossary edit: at={at} operator={operator} show={json.dumps(show)} key={key} "
        f"value={json.dumps(value, ensure_ascii=False)} backup={backup}"
    )
    return 200, {"ok": True, "show": show, "version": _version(new_bytes), "backup": backup}


def handle(method, path, body, operator="anonymous", role="user"):
    """(status, payload) for /api/glossary. Authentication is the caller's: route() has already checked the token."""
    if path == "/api/glossary/draft" and method == "GET":
        return read_draft(body.get("show") if isinstance(body, dict) else None)
    if path == "/api/glossary/draft" and method == "POST":
        return write_draft(body, operator) if isinstance(body, dict) else (400, {"error": "a JSON object is required"})
    if path != "/api/glossary":
        return 404, {"error": "no such route"}
    if method == "GET":
        show = body.get("show") if isinstance(body, dict) else None
        if show is None or show == "":
            return 200, {"shows": list_shows()}
        return read_show(show)
    if method == "POST":
        if not isinstance(body, dict):
            return 400, {"error": "a JSON object is required"}
        return write_show(body, operator, role)
    return 404, {"error": "no such route"}
