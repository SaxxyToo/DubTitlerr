#!/usr/bin/env python3
"""Transparent spend estimates and a hard-cap reservation ledger for paid endpoints.

The handoff (WP E) asks for budget control before paid retries, in two separable layers:
an *estimate* that is honest about what it does not know, and a *reservation ledger* that
can enforce caps transactionally before a paid request is dispatched. This module is both,
kept conservative and stdlib-only so the shell-loop CLIs can use it without pysubs2.

Why the rules are what they are
-------------------------------
* **Money is integer microcurrency** (1 unit = 1e-6 of the currency). No floats touch the
  ledger or the arithmetic; configured decimal strings are parsed with ``Decimal`` and must
  fit exactly in micro units (more than 6 decimal places is a config error, not a silent
  round).
* **An unknown price is unknown, never zero.** With no configured rate the estimate returns
  ``{"known": False, "reason": "price_unknown", "amount_micro": None}``. The module never
  hardcodes vendor pricing; the rate, its currency, revision, effective date and source all
  come from the operator's settings and are repeated on every estimate.
* **Billable rounding happens per request, upward.** A provider that bills per second or per
  minute is simulated with ``rounding_s``: each request's audio duration rounds UP to that
  granularity and is then priced. Retry windows are merged (union) and clamped to the media
  duration before costing, so overlapping retry windows are one request, not two.
* **Audio and token-priced repair are estimated separately** (``estimate_audio`` /
  ``estimate_tokens``) and only combined by ``combine_estimates`` when they share a currency
  or an explicit ``fx`` rate was supplied. Mixing currencies silently is refused.
* **Caps are opt-in.** With no ``BUDGET_CAP_*`` set, ``reserve`` returns
  ``{"ok": True, "enforced": False}`` and never creates the ledger: defaults are unchanged.
  When caps are set, a reservation takes an exclusive ``flock`` on ``budget.json.lock``,
  checks existing committed reservations plus the new amount against the episode, day and
  month caps, and records the reservation before the caller dispatches anything.
* **Committed means committed.** ``reserved`` and ``uncertain`` reservations count at their
  full reserved amount; ``settled`` counts the actual usage; ``released`` counts zero. A
  request that timed out after sending is marked ``uncertain`` and stays charged until a
  human or a reconciliation settles/releases it (``release`` refuses an uncertain entry
  unless ``reconciled=True``). Duplicate reservation ids never dispatch twice and a
  replayed settlement never charges twice.
* **Periods are calendar days / calendar months in the configured timezone**
  (``BUDGET_TIMEZONE``, default UTC); the ledger persists the timezone and the boundary
  rule it was created with and refuses operations that would reinterpret old records under
  a different one. A cap hold reports the next eligible boundary.
* **Reason names do not conflate causes.** Budget holds use the names in
  ``BUDGET_HOLD_REASONS``; a provider 429 is ``quota_ledger``'s concern, bad credentials are
  the endpoint preflight's, and a permanently unsupported request is a config/HTTP-4xx
  concern elsewhere -- none of them is reported as local budget exhaustion.

The CLI prints an estimate or the ledger status as JSON:

    python3 -m dubtitlerr.pipeline.budget --estimate-audio 1440
    python3 -m dubtitlerr.pipeline.budget --status [--episode-id ep]
"""

from __future__ import annotations

import contextlib
import datetime
import decimal
import json
import os

from dubtitlerr.core.atomic_file import MODE_KEEP, atomic_write
from dubtitlerr.core.processing_state import config_dir

MICRO = 1_000_000
SCHEMA_VERSION = 1
LEDGER_FILENAME = "budget.json"
LEDGER_ENV = "BUDGET_LEDGER"  # path override (like REPAIR_QUOTA_LEDGER), not a stored setting
PERIOD_BOUNDARY = "calendar_local_midnight"
DEFAULT_TIMEZONE = "UTC"
DEFAULT_CURRENCY = "USD"

BUDGET_HOLD_REASONS = {
    "day_cap": "the local daily cap would be exceeded; retry at next_eligible",
    "month_cap": "the local monthly cap would be exceeded; retry at next_eligible",
    "episode_cap": "this episode's cap would be exceeded",
    "day_exceeds_cap": "one request costs more than the daily cap; waiting cannot help",
    "month_exceeds_cap": "one request costs more than the monthly cap; waiting cannot help",
    "episode_exceeds_cap": "one request costs more than the episode cap; waiting cannot help",
    "episode_id_required": "an episode cap is set but the request carries no episode id",
    "upper_bound_unavailable": "strict mode: the cost upper bound is unknown, so paid dispatch is held",
    "currency_mismatch": "the reservation and the cap are in different currencies with no conversion policy",
    "timezone_mismatch": "the ledger was created with another period timezone",
    "uncertain_unreconciled": "an earlier attempt after sending is unresolved; reconcile before retrying",
}


class BudgetError(ValueError):
    """Invalid budget input or a ledger that cannot be trusted."""


class PriceConfigError(BudgetError):
    """A configured rate/cap string is malformed."""


class BudgetHoldError(Exception):
    """A paid dispatch was refused by the local budget ledger (hard caps).

    Carries the ledger's result dict (reason, cap, next_eligible) so the caller can log
    why and when the budget reopens. Deliberately not a RuntimeError: callers must not
    mistake a hold for a broken GPU / unreachable provider, poison an episode, or count
    it toward retiring an episode as no-speech. Stages map it to their own safe outcome
    (generate logs FATAL/hold and clears the marker; repair_http logs the hold and returns
    its unreachable sentinel so the existing outage guard refuses the rewrite)."""

    def __init__(self, result):
        self.result = dict(result or {})
        super().__init__(f"budget hold: {self.result.get('reason')}")


# --- money ---------------------------------------------------------------------------


def parse_micro(value, *, field: str = "amount"):
    """Exact decimal currency amount -> integer micro units. ``""``/None -> None (unset).

    More than 6 decimal places, negatives, NaN/Inf and non-numbers raise BudgetError.
    """
    if value is None:
        return None
    text = str(value).strip()
    if text == "":
        return None
    try:
        d = decimal.Decimal(text)
    except decimal.InvalidOperation as e:
        raise PriceConfigError(f"{field}: {text!r} is not a decimal amount") from e
    if not d.is_finite() or d < 0:
        raise PriceConfigError(f"{field}: {text!r} must be a finite, non-negative amount")
    micro = d * MICRO
    if micro != micro.to_integral_value():
        raise PriceConfigError(f"{field}: {text!r} has more precision than 6 decimal places (micro units)")
    return int(micro)


def format_micro(amount_micro, currency: str = "") -> str:
    """Human-readable amount for logs/CLI; trimming trailing zeros."""
    d = (decimal.Decimal(int(amount_micro)) / MICRO).normalize()
    s = format(d, "f")
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return f"{currency} {s}".strip()


# --- configured prices (only what the operator set) ----------------------------------


def audio_price_from_env(environ=None):
    """The configured ASR audio price, or None when no rate is set (unknown, not free)."""
    env = os.environ if environ is None else environ
    raw = (env.get("ASR_PRICE_PER_MINUTE") or "").strip()
    if not raw:
        return None
    amount = parse_micro(raw, field="ASR_PRICE_PER_MINUTE")
    rounding = _positive_int(env.get("ASR_PRICE_ROUNDING_S"), 1, "ASR_PRICE_ROUNDING_S")
    currency = (env.get("ASR_PRICE_CURRENCY") or DEFAULT_CURRENCY).strip().upper() or DEFAULT_CURRENCY
    return {
        "kind": "audio",
        "unit": "per_minute",
        "amount_micro": amount,
        "currency": currency,
        "rounding_s": rounding,
        "revision": (env.get("ASR_PRICE_REVISION") or "").strip(),
        "effective": (env.get("ASR_PRICE_EFFECTIVE") or "").strip(),
        "source": (env.get("ASR_PRICE_SOURCE") or "").strip(),
    }


def token_price_from_env(environ=None):
    """The configured repair token price (per million tokens), or None when neither is set."""
    env = os.environ if environ is None else environ
    raw_in = (env.get("REPAIR_PRICE_IN_PER_MTOK") or "").strip()
    raw_out = (env.get("REPAIR_PRICE_OUT_PER_MTOK") or "").strip()
    if not raw_in and not raw_out:
        return None
    currency = (env.get("REPAIR_PRICE_CURRENCY") or DEFAULT_CURRENCY).strip().upper() or DEFAULT_CURRENCY
    return {
        "kind": "tokens",
        "input_per_mtok_micro": parse_micro(raw_in, field="REPAIR_PRICE_IN_PER_MTOK") if raw_in else None,
        "output_per_mtok_micro": parse_micro(raw_out, field="REPAIR_PRICE_OUT_PER_MTOK") if raw_out else None,
        "currency": currency,
        "revision": (env.get("REPAIR_PRICE_REVISION") or "").strip(),
        "effective": (env.get("REPAIR_PRICE_EFFECTIVE") or "").strip(),
        "source": (env.get("REPAIR_PRICE_SOURCE") or "").strip(),
    }


def _positive_int(value, default: int, field: str) -> int:
    if value is None or str(value).strip() == "":
        return default
    try:
        n = int(str(value).strip())
    except ValueError as e:
        raise PriceConfigError(f"{field}: {value!r} is not an integer") from e
    if n < 1:
        raise PriceConfigError(f"{field}: must be at least 1")
    return n


def _price_block(price: dict) -> dict:
    """The provenance block repeated on every estimate."""
    out = {
        "currency": price["currency"],
        "revision": price.get("revision", ""),
        "effective": price.get("effective", ""),
        "source": price.get("source", ""),
    }
    if price["kind"] == "audio":
        out["unit"] = price["unit"]
        out["amount_micro"] = price["amount_micro"]
        out["rounding_s"] = price.get("rounding_s", 1)
    else:
        out["unit"] = "per_million_tokens"
        out["input_per_mtok_micro"] = price.get("input_per_mtok_micro")
        out["output_per_mtok_micro"] = price.get("output_per_mtok_micro")
    return out


def _unknown(reason: str) -> dict:
    return {"known": False, "reason": reason, "amount_micro": None, "currency": None, "price": None}


# --- estimates ------------------------------------------------------------------------


def _round_up_seconds(seconds, rounding_s: int) -> int:
    """Billable seconds for one request: duration rounded UP to ``rounding_s``."""
    if seconds is None:
        return 0
    if seconds < 0:
        raise BudgetError("audio duration cannot be negative")
    d = decimal.Decimal(str(seconds)) / decimal.Decimal(int(rounding_s))
    return int(d.to_integral_value(rounding=decimal.ROUND_CEILING)) * int(rounding_s)


def _merge_seconds(windows, max_s=None):
    """Union of ``(start_s, end_s)`` windows, clamped to ``[0, max_s]``; drops empty."""
    clean = []
    for item in windows or []:
        if not isinstance(item, (list, tuple)) or len(item) != 2:
            continue
        a, b = float(item[0]), float(item[1])
        if max_s is not None:
            a, b = max(0.0, a), min(float(max_s), b)
        if b > a:
            clean.append((a, b))
    clean.sort()
    out = []
    for a, b in clean:
        if out and a <= out[-1][1]:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return out


def _audio_charge(billable_seconds: int, unit: str, amount_micro: int) -> int:
    if unit == "per_minute":
        # ceil(seconds * micro-per-minute / 60), integer arithmetic
        return -(-billable_seconds * amount_micro // 60)
    if unit == "per_second":
        return billable_seconds * amount_micro
    if unit == "per_request":
        return amount_micro
    raise PriceConfigError(f"unknown audio price unit {unit!r}")


def estimate_audio(duration_s, price, *, retry_windows=None, request_durations_s=None) -> dict:
    """Transparent cost forecast for paid transcription requests.

    ``duration_s`` is the actual selected audio duration (seconds); ``retry_windows`` are
    ``(start_s, end_s)`` intervals on the same audio that may be retried -- overlapping
    windows are merged to their union and clamped to ``duration_s`` before costing.
    ``request_durations_s`` (optional) overrides the per-request split when the caller
    already knows the chunk boundaries. Unknown/absent price returns ``known: False``.
    """
    if not isinstance(price, dict) or price.get("kind") != "audio" or price.get("amount_micro") is None:
        return _unknown("price_unknown")
    unit = price.get("unit") or "per_minute"
    rounding_s = int(price.get("rounding_s") or 1)
    amount = int(price["amount_micro"])
    if duration_s is not None and float(duration_s) < 0:
        raise BudgetError("audio duration cannot be negative")

    requests_s = []
    if request_durations_s is not None:
        requests_s = [_round_up_seconds(float(x), rounding_s) for x in request_durations_s]
    else:
        requests_s = [_round_up_seconds(duration_s, rounding_s)] if duration_s is not None else []
    merged = _merge_seconds(retry_windows, duration_s)
    retry_requests = [_round_up_seconds(b - a, rounding_s) for a, b in merged]

    if unit == "per_request":
        total_requests = len(requests_s) + len(retry_requests)
        total_micro = total_requests * amount
    else:
        total_micro = sum(_audio_charge(s, unit, amount) for s in requests_s + retry_requests)
    billable = sum(requests_s) + sum(retry_requests)
    return {
        "known": True,
        "kind": "audio",
        "currency": price["currency"],
        "unit": unit,
        "amount_micro": total_micro,
        "billable_seconds": billable,
        "breakdown": {
            "base_seconds": sum(requests_s),
            "retry_seconds": sum(retry_requests),
            "retry_windows_s": merged,
            "requests_s": requests_s + retry_requests,
            "rounding_s": rounding_s,
        },
        "price": _price_block(price),
    }


def estimate_tokens(prompt_tokens, completion_tokens, price) -> dict:
    """Transparent cost forecast for token-priced repair, separate from audio pricing."""
    if not isinstance(price, dict) or price.get("kind") != "tokens":
        return _unknown("price_unknown")
    in_rate = price.get("input_per_mtok_micro")
    out_rate = price.get("output_per_mtok_micro")
    if in_rate is None or out_rate is None:
        return _unknown("price_unknown")
    p, c = int(prompt_tokens), int(completion_tokens)
    if p < 0 or c < 0:
        raise BudgetError("token counts cannot be negative")
    input_micro = -(-p * int(in_rate) // MICRO)
    output_micro = -(-c * int(out_rate) // MICRO)
    return {
        "known": True,
        "kind": "tokens",
        "currency": price["currency"],
        "unit": "per_million_tokens",
        "amount_micro": input_micro + output_micro,
        "breakdown": {
            "prompt_tokens": p,
            "completion_tokens": c,
            "input_micro": input_micro,
            "output_micro": output_micro,
        },
        "price": _price_block(price),
    }


def combine_estimates(estimates, *, currency=None, fx=None) -> dict:
    """Sum estimates when they share a currency, or with an explicit ``fx`` rate map.

    ``fx`` maps ``"FROM->TO"`` to an exact decimal string (e.g. ``{"EUR->USD": "1.10"}``).
    Different currencies with no rate are refused (``currency_mismatch``), never added.
    """
    parts = [e for e in (estimates or []) if isinstance(e, dict)]
    for e in parts:
        if not e.get("known"):
            return {"known": False, "reason": e.get("reason") or "price_unknown", "amount_micro": None}
    target = (currency or (parts[0].get("currency") if parts else None) or DEFAULT_CURRENCY).strip().upper()
    total = 0
    converted = []
    for e in parts:
        cur = (e.get("currency") or DEFAULT_CURRENCY).strip().upper()
        amt = int(e["amount_micro"])
        if cur != target:
            rate_raw = (fx or {}).get(f"{cur}->{target}")
            if rate_raw is None:
                return {
                    "known": False,
                    "reason": "currency_mismatch",
                    "amount_micro": None,
                    "currencies": sorted({cur, target}),
                }
            try:
                rate = decimal.Decimal(str(rate_raw))
            except decimal.InvalidOperation as e:  # noqa: B023 - shadowed name is fine here
                raise PriceConfigError(f"fx {cur}->{target}: {rate_raw!r} is not a decimal rate") from e
            if not rate.is_finite() or rate <= 0:
                raise PriceConfigError(f"fx {cur}->{target}: rate must be finite and positive")
            amt = int((decimal.Decimal(amt) * rate).quantize(decimal.Decimal(1), rounding=decimal.ROUND_HALF_UP))
        total += amt
        converted.append({"currency": cur, "amount_micro": int(e["amount_micro"])})
    return {"known": True, "amount_micro": total, "currency": target, "parts": converted}


# --- caps -----------------------------------------------------------------------------


def caps_from_env(environ=None) -> dict:
    """Budget caps from settings. All amounts unset = caps off (default behaviour)."""
    env = os.environ if environ is None else environ

    def cap(key):
        raw = (env.get(key) or "").strip()
        return parse_micro(raw, field=key) if raw else None

    return {
        "episode": cap("BUDGET_CAP_EPISODE"),
        "day": cap("BUDGET_CAP_DAY"),
        "month": cap("BUDGET_CAP_MONTH"),
        "currency": (env.get("BUDGET_CAP_CURRENCY") or DEFAULT_CURRENCY).strip().upper() or DEFAULT_CURRENCY,
        "timezone": (env.get("BUDGET_TIMEZONE") or DEFAULT_TIMEZONE).strip() or DEFAULT_TIMEZONE,
        "strict": str(env.get("BUDGET_STRICT", "")).strip().lower() in ("1", "true", "yes", "on"),
    }


def caps_enabled(caps) -> bool:
    return any(caps.get(k) is not None for k in ("episode", "day", "month"))


# --- ledger ---------------------------------------------------------------------------


def ledger_path(environ=None) -> str:
    environ = os.environ if environ is None else environ
    return environ.get(LEDGER_ENV) or os.path.join(config_dir(environ), LEDGER_FILENAME)


def _tz(name: str):
    name = (name or DEFAULT_TIMEZONE).strip() or DEFAULT_TIMEZONE
    try:
        return datetime.timezone.utc if name.upper() in ("UTC", "Z") else __import__("zoneinfo").ZoneInfo(name)
    except Exception as e:  # noqa: BLE001 - any invalid zone name is a config error
        raise BudgetError(f"unknown budget timezone {name!r}") from e


def _now(at=None) -> datetime.datetime:
    if at is None:
        return datetime.datetime.now(datetime.timezone.utc)
    if isinstance(at, datetime.datetime):
        return at if at.tzinfo is not None else at.replace(tzinfo=datetime.timezone.utc)
    text = str(at).strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    dt = datetime.datetime.fromisoformat(text)
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=datetime.timezone.utc)


def _periods(at: datetime.datetime, tz) -> tuple[str, str]:
    local = at.astimezone(tz)
    return local.date().isoformat(), local.strftime("%Y-%m")


def _next_day(at: datetime.datetime, tz) -> str:
    local = at.astimezone(tz)
    nxt = datetime.datetime.combine(local.date() + datetime.timedelta(days=1), datetime.time.min, tzinfo=tz)
    return nxt.isoformat()


def _next_month(at: datetime.datetime, tz) -> str:
    local = at.astimezone(tz)
    y = local.year + (1 if local.month == 12 else 0)
    m = 1 if local.month == 12 else local.month + 1
    return datetime.datetime(y, m, 1, tzinfo=tz).isoformat()


@contextlib.contextmanager
def _locked(path: str):
    """Exclusive flock around one ledger read-modify-write (threads and processes both)."""
    try:
        import fcntl
    except ImportError as e:  # pragma: no cover - Linux/macOS only
        raise BudgetError("the budget ledger needs fcntl file locking") from e
    lock_path = path + ".lock"
    parent = os.path.dirname(os.path.abspath(lock_path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def _read(path: str):
    try:
        with open(path, encoding="utf-8") as f:
            doc = json.load(f)
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as e:
        raise BudgetError(f"budget ledger unreadable: {e}") from e
    if not isinstance(doc, dict) or doc.get("schema_version") != SCHEMA_VERSION or not isinstance(doc.get("reservations"), dict):
        raise BudgetError("budget ledger has an unsupported shape")
    if not isinstance(doc.get("period_timezone"), str) or doc.get("boundary") != PERIOD_BOUNDARY:
        raise BudgetError("budget ledger is missing its period timezone/boundary; refusing to guess")
    return doc


def _empty_ledger(tz_name: str) -> dict:
    return {
        "schema_version": SCHEMA_VERSION,
        "period_timezone": tz_name,
        "boundary": PERIOD_BOUNDARY,
        "reservations": {},
    }


def _write(path: str, doc: dict) -> None:
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    # fsync: this file is an account of what may have been spent.
    atomic_write(path, lambda f: json.dump(doc, f, indent=2, sort_keys=True), mode=MODE_KEEP, fsync=True)


def _committed(entry: dict) -> int:
    status = entry.get("status")
    if status in ("reserved", "uncertain"):
        return int(entry.get("amount_micro") or 0)
    if status == "settled":
        settled = entry.get("settled_micro")
        return int(settled) if settled is not None else int(entry.get("amount_micro") or 0)
    return 0  # released


def _entry_period(entry: dict, tz) -> tuple[str, str]:
    return _periods(_now(entry.get("reserved_at")), tz)


def _sum_committed(doc: dict, *, tz, day=None, month=None, episode_id=None, currency=None) -> int:
    total = 0
    for entry in doc["reservations"].values():
        if not isinstance(entry, dict):
            continue
        if currency is not None:
            entry_currency = (entry.get("currency") or DEFAULT_CURRENCY).strip().upper() or DEFAULT_CURRENCY
            if entry_currency != currency:
                continue
        if episode_id is not None and entry.get("episode_id") != episode_id:
            continue
        if day is not None or month is not None:
            d, m = _entry_period(entry, tz)
            if day is not None and d != day:
                continue
            if month is not None and m != month:
                continue
        total += _committed(entry)
    return total


def _caps_or_env(caps, environ) -> dict:
    return caps_from_env(environ) if caps is None else dict(caps)


def reserve(
    reservation_id: str,
    amount_micro,
    *,
    currency: str = DEFAULT_CURRENCY,
    episode_id: str | None = None,
    caps=None,
    strict=None,
    at=None,
    path: str | None = None,
    environ=None,
) -> dict:
    """Reserve a conservative upper bound before a paid dispatch. Transactional under flock.

    ``amount_micro=None`` means the upper bound is unknown: strict mode refuses
    (``upper_bound_unavailable``), non-strict allows without recording. With no caps
    configured the call is a no-op that always allows (default behaviour unchanged).
    """
    c = _caps_or_env(caps, environ)
    if strict is not None:
        c["strict"] = bool(strict)
    if not reservation_id or not isinstance(reservation_id, str):
        raise BudgetError("reservation_id must be a non-empty string")
    if not caps_enabled(c):
        return {"ok": True, "enforced": False}
    cur = (currency or DEFAULT_CURRENCY).strip().upper() or DEFAULT_CURRENCY
    if amount_micro is None:
        if c.get("strict"):
            return {"ok": False, "reason": "upper_bound_unavailable", "enforced": True, "next_eligible": None}
        return {"ok": True, "enforced": False, "reason": "upper_bound_unavailable"}
    amount = int(amount_micro)
    if amount < 0:
        raise BudgetError("reservation amount cannot be negative")
    path = path or ledger_path(environ)
    tz_name = c.get("timezone") or DEFAULT_TIMEZONE
    tz = _tz(tz_name)
    when = _now(at)
    day_key, month_key = _periods(when, tz)

    with _locked(path):
        doc = _read(path)
        if doc is None:
            doc = _empty_ledger(tz_name)
        elif doc["period_timezone"] != tz_name:
            return {
                "ok": False,
                "reason": "timezone_mismatch",
                "enforced": True,
                "ledger_timezone": doc["period_timezone"],
                "requested_timezone": tz_name,
            }
        existing = doc["reservations"].get(reservation_id)
        if isinstance(existing, dict):
            status = str(existing.get("status") or "unknown")
            if status == "released":
                # release means confirmed non-billing (for example a clean 401):
                # the same reservation id may be re-opened for a corrected retry.
                doc["reservations"].pop(reservation_id, None)
            else:
                reason = {
                    "reserved": "already_reserved",
                    "uncertain": "uncertain_unreconciled",
                    "settled": "already_settled",
                }.get(status, "already_exists")
                return {"ok": False, "reason": reason, "enforced": True, "existing_status": status}

        cap_currency = (c.get("currency") or DEFAULT_CURRENCY).strip().upper() or DEFAULT_CURRENCY
        if cur != cap_currency:
            return {
                "ok": False,
                "reason": "currency_mismatch",
                "enforced": True,
                "cap_currency": cap_currency,
                "reservation_currency": cur,
            }

        if c.get("episode") is not None and not episode_id:
            return {
                "ok": False,
                "reason": "episode_id_required",
                "enforced": True,
                "scope": "episode",
                "next_eligible": None,
            }
        used_day = _sum_committed(doc, tz=tz, day=day_key, currency=cap_currency)
        used_month = _sum_committed(doc, tz=tz, month=month_key, currency=cap_currency)
        used_episode = _sum_committed(doc, tz=tz, episode_id=episode_id, currency=cap_currency) if episode_id else 0
        checks = (
            ("episode", c.get("episode"), used_episode, None),
            ("day", c.get("day"), used_day, _next_day(when, tz)),
            ("month", c.get("month"), used_month, _next_month(when, tz)),
        )
        for scope, cap, used, next_at in checks:
            if cap is None:
                continue
            if amount > cap:
                return {
                    "ok": False,
                    "reason": f"{scope}_exceeds_cap",
                    "enforced": True,
                    "scope": scope,
                    "cap_micro": cap,
                    "amount_micro": amount,
                    "next_eligible": None,
                }
            if used + amount > cap:
                return {
                    "ok": False,
                    "reason": f"{scope}_cap",
                    "enforced": True,
                    "scope": scope,
                    "used_micro": used,
                    "cap_micro": cap,
                    "amount_micro": amount,
                    "next_eligible": next_at,
                }
        doc["reservations"][reservation_id] = {
            "amount_micro": amount,
            "currency": cur,
            "status": "reserved",
            "episode_id": episode_id,
            "reserved_at": when.isoformat(),
            "settled_micro": None,
            "settled_at": None,
            "reason": None,
        }
        _write(path, doc)
    return {
        "ok": True,
        "enforced": True,
        "reservation_id": reservation_id,
        "reserved_micro": amount,
        "currency": cur,
        "next_eligible": None,
    }


def settle(reservation_id: str, used_micro, *, at=None, path: str | None = None, environ=None) -> dict:
    """Settle a reservation against trustworthy usage; release any unused headroom.

    Idempotent: replaying the settlement for an already-settled id returns ``duplicate``
    and does not charge again. Actual usage above the reserved bound is recorded (with
    ``overrun_micro``) rather than hidden.
    """
    used = int(used_micro)
    if used < 0:
        raise BudgetError("settled usage cannot be negative")
    path = path or ledger_path(environ)
    when = _now(at)
    with _locked(path):
        doc = _read(path)
        if doc is None:
            return {"ok": False, "reason": "unknown_reservation"}
        entry = doc["reservations"].get(reservation_id)
        if not isinstance(entry, dict):
            return {"ok": False, "reason": "unknown_reservation"}
        status = entry.get("status")
        if status == "settled":
            return {
                "ok": True,
                "duplicate": True,
                "reservation_id": reservation_id,
                "reserved_micro": int(entry.get("amount_micro") or 0),
                "settled_micro": entry.get("settled_micro"),
            }
        if status == "released":
            return {"ok": False, "reason": "already_released"}
        reserved = int(entry.get("amount_micro") or 0)
        entry.update({"status": "settled", "settled_micro": used, "settled_at": when.isoformat(), "reason": None})
        overrun = max(0, used - reserved)
        if overrun:
            entry["overrun_micro"] = overrun
        _write(path, doc)
    return {
        "ok": True,
        "duplicate": False,
        "reservation_id": reservation_id,
        "reserved_micro": reserved,
        "settled_micro": used,
        "released_micro": max(0, reserved - used),
        "overrun_micro": overrun,
    }


def mark_uncertain(
    reservation_id: str, *, reason: str = "connection_lost", at=None, path: str | None = None, environ=None
) -> dict:
    """A paid request was sent and the outcome is unknown: it stays fully charged until reconciled."""
    path = path or ledger_path(environ)
    when = _now(at)
    with _locked(path):
        doc = _read(path)
        if doc is None:
            return {"ok": False, "reason": "unknown_reservation"}
        entry = doc["reservations"].get(reservation_id)
        if not isinstance(entry, dict):
            return {"ok": False, "reason": "unknown_reservation"}
        status = entry.get("status")
        if status == "uncertain":
            return {"ok": True, "duplicate": True, "status": "uncertain", "reservation_id": reservation_id}
        if status != "reserved":
            return {"ok": False, "reason": f"already_{status}"}
        entry.update({"status": "uncertain", "uncertain_reason": reason, "uncertain_at": when.isoformat()})
        _write(path, doc)
    return {"ok": True, "duplicate": False, "status": "uncertain", "reservation_id": reservation_id}


def release(
    reservation_id: str, *, reason: str = "not_sent", reconciled: bool = False, at=None, path: str | None = None, environ=None
) -> dict:
    """Release a reservation that was not sent (or an uncertain one after reconciliation)."""
    path = path or ledger_path(environ)
    when = _now(at)
    with _locked(path):
        doc = _read(path)
        if doc is None:
            return {"ok": False, "reason": "unknown_reservation"}
        entry = doc["reservations"].get(reservation_id)
        if not isinstance(entry, dict):
            return {"ok": False, "reason": "unknown_reservation"}
        status = entry.get("status")
        if status == "released":
            return {"ok": True, "duplicate": True, "status": "released", "reservation_id": reservation_id}
        if status == "settled":
            return {"ok": False, "reason": "already_settled"}
        if status == "uncertain" and not reconciled:
            return {"ok": False, "reason": "uncertain_unreconciled"}
        entry.update({"status": "released", "reason": reason, "released_at": when.isoformat()})
        _write(path, doc)
    return {"ok": True, "duplicate": False, "status": "released", "reservation_id": reservation_id}


def usage(*, caps=None, at=None, path: str | None = None, environ=None, episode_id: str | None = None) -> dict:
    """Committed spend against the caps for the current local day / month (and episode)."""
    c = _caps_or_env(caps, environ)
    path = path or ledger_path(environ)
    when = _now(at)
    tz_name = c.get("timezone") or DEFAULT_TIMEZONE
    tz = _tz(tz_name)
    doc = _read(path) if os.path.exists(path) else None
    if doc is not None and doc["period_timezone"] != tz_name:
        return {
            "ok": False,
            "reason": "timezone_mismatch",
            "ledger_timezone": doc["period_timezone"],
            "requested_timezone": tz_name,
        }
    doc = doc or _empty_ledger(tz_name)
    day_key, month_key = _periods(when, tz)
    cap_currency = (c.get("currency") or DEFAULT_CURRENCY).strip().upper() or DEFAULT_CURRENCY
    day_used = _sum_committed(doc, tz=tz, day=day_key, currency=cap_currency)
    month_used = _sum_committed(doc, tz=tz, month=month_key, currency=cap_currency)

    def block(used, cap):
        return {
            "committed_micro": used,
            "cap_micro": cap,
            "remaining_micro": None if cap is None else cap - used,
        }

    day_block = {"period": day_key, **block(day_used, c.get("day"))}
    month_block = {"period": month_key, **block(month_used, c.get("month"))}
    paused_reason = None
    next_eligible = None
    if c.get("day") is not None and c["day"] - day_used <= 0:
        paused_reason, next_eligible = "day_cap", _next_day(when, tz)
    elif c.get("month") is not None and c["month"] - month_used <= 0:
        paused_reason, next_eligible = "month_cap", _next_month(when, tz)
    out = {
        "ok": True,
        "currency": (c.get("currency") or DEFAULT_CURRENCY),
        "timezone": tz_name,
        "boundary": PERIOD_BOUNDARY,
        "day": day_block,
        "month": month_block,
        "active_reservations": sum(
            1 for e in doc["reservations"].values() if isinstance(e, dict) and e.get("status") in ("reserved", "uncertain")
        ),
        "paused": paused_reason is not None,
        "paused_reason": paused_reason,
        "next_eligible": next_eligible,
    }
    if episode_id is not None:
        ep_used = _sum_committed(doc, tz=tz, episode_id=episode_id, currency=cap_currency)
        ep_block = block(ep_used, c.get("episode"))
        out["episode"] = ep_block
        if paused_reason is None and c.get("episode") is not None and c["episode"] - ep_used <= 0:
            out["paused"] = True
            out["paused_reason"] = "episode_cap"
    return out


def main(argv=None) -> int:
    import argparse

    ap = argparse.ArgumentParser(description="Budget estimate and reservation status")
    ap.add_argument("--status", action="store_true", help="print committed spend against the caps")
    ap.add_argument("--estimate-audio", type=float, metavar="SECONDS", help="estimate one transcription of SECONDS of audio")
    ap.add_argument("--episode-id", help="include this episode's cap in --status")
    ap.add_argument("--json", action="store_true", help="print JSON (default)")
    a = ap.parse_args(argv)
    if a.estimate_audio is not None:
        out = estimate_audio(a.estimate_audio, audio_price_from_env())
    else:
        out = usage(episode_id=a.episode_id)
    print(json.dumps(out, indent=1, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
