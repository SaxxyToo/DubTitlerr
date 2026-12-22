"""Budget enforcement at the paid ASR dispatch boundary (handoff WP E, wiring slice).

Caps are opt-in: with no BUDGET_CAP_* the endpoint path is untouched and no ledger is
created. With caps set, each paid POST reserves a conservative upper bound (all allowed
retry attempts, billable rounding included) before any network call, settles to one
successful request on 200, releases on a definitive 4xx refusal, and leaves a timed-out
or dropped attempt charged as uncertain -- the content-addressed reservation id stops the
same audio chunk from being billed twice.
"""

import json
import os
import sys
import urllib.error
import wave

import pytest

from dubtitlerr.core import artifact_store
from dubtitlerr.pipeline import budget, generate
from dubtitlerr.pipeline import generate_config as gc


@pytest.fixture(autouse=True)
def approved_glossary(monkeypatch):
    """These runs have no glossary file; the approval hold (#450) has its own tests."""
    monkeypatch.setattr(generate.approval, "held", lambda path: "")


def _wav(path, seconds=60):
    with open(path, "wb") as fh:
        with wave.open(fh, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(16000)
            w.writeframes(b"\x00\x00" * int(16000 * seconds))


def _stub_endpoint(monkeypatch, *, post=None):
    """The minimal endpoint plumbing: a fake mp3, a fake key, a stubbed duration."""
    seen = []

    def fake_mp3(wav, out):
        with open(out, "wb") as f:
            f.write(b"mp3-payload-for-tests")
        return True

    def default_post(url, fields, filename, payload, content_type, headers, timeout):
        seen.append(filename)
        doc = {
            "text": "Hi",
            "segments": [{"start": 0.0, "end": 1.0, "text": "Hi", "no_speech_prob": 0.0}],
            "words": [{"word": " Hi", "start": 0.0, "end": 1.0, "probability": 0.9}],
        }
        return 200, json.dumps(doc)

    monkeypatch.setattr(generate, "_flac_for_upload", fake_mp3)
    monkeypatch.setattr(generate, "_wav_duration", lambda p: 60.0)
    monkeypatch.setattr(generate, "_asr_key", lambda: "")
    monkeypatch.setattr(generate, "endpoint_key_problem", lambda: "")
    monkeypatch.setattr(generate, "_post_multipart", post or default_post)
    return seen


def _budget_env(tmp_path, monkeypatch, **over):
    env = {
        "BUDGET_LEDGER": str(tmp_path / "budget.json"),
        "BUDGET_CAP_CURRENCY": "USD",
        "BUDGET_TIMEZONE": "UTC",
        "BUDGET_CAP_EPISODE": "",
        "BUDGET_CAP_DAY": "1",
        "BUDGET_CAP_MONTH": "",
        "BUDGET_STRICT": "0",
        "ASR_PRICE_PER_MINUTE": "0.006",
        "ASR_PRICE_CURRENCY": "USD",
        "ASR_PRICE_ROUNDING_S": "1",
        "ASR_PRICE_REVISION": "test-rate",
        "ASR_PRICE_EFFECTIVE": "2026-12-18",
        "ASR_PRICE_SOURCE": "test",
    }
    env.update(over)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    return env["BUDGET_LEDGER"]


def test_without_caps_the_endpoint_path_is_unchanged_and_no_ledger_is_written(tmp_path, monkeypatch):
    for k in ("BUDGET_CAP_EPISODE", "BUDGET_CAP_DAY", "BUDGET_CAP_MONTH", "BUDGET_STRICT"):
        monkeypatch.delenv(k, raising=False)
    path = str(tmp_path / "budget.json")
    monkeypatch.setenv("BUDGET_LEDGER", path)
    seen = _stub_endpoint(monkeypatch)
    wav = tmp_path / "a.wav"
    _wav(wav, 60)

    segs, words = generate.endpoint_transcribe(str(wav), episode_id="ep1")
    assert segs and words and len(seen) == 1
    assert not os.path.exists(path), "caps off must not create a budget ledger"


def test_endpoint_request_reserves_a_conservative_bound_and_settles_to_one_request(tmp_path, monkeypatch):
    path = _budget_env(tmp_path, monkeypatch, BUDGET_CAP_DAY="1")
    seen = _stub_endpoint(monkeypatch)
    wav = tmp_path / "a.wav"
    _wav(wav, 60)

    segs, words = generate.endpoint_transcribe(str(wav), episode_id="ep1")
    assert segs and words and len(seen) == 1

    doc = json.loads(open(path, encoding="utf-8").read())
    entry = next(iter(doc["reservations"].values()))
    # 60 s at USD 0.006/min = 6000 micro per request; the bound reserved for all retry
    # attempts (1 + ENDPOINT_RETRIES = 3 -> 18 000) and settled at one successful request.
    assert entry["status"] == "settled"
    assert entry["settled_micro"] == 6000
    assert entry["amount_micro"] == 6000 * (1 + gc.ENDPOINT_RETRIES)
    assert entry["episode_id"] == "ep1"
    st = budget.usage(caps=budget.caps_from_env(), path=path)
    assert st["day"]["committed_micro"] == 6000


def test_a_cap_hold_refuses_the_request_before_any_network_call(tmp_path, monkeypatch):
    path = _budget_env(tmp_path, monkeypatch, BUDGET_CAP_DAY="0.001")  # 1000 micro; 60 s costs 6000
    seen = _stub_endpoint(monkeypatch)
    wav = tmp_path / "a.wav"
    _wav(wav, 60)

    with pytest.raises(generate.BudgetHoldError) as ei:
        generate.endpoint_transcribe(str(wav), episode_id="ep1")
    assert ei.value.result["reason"] == "day_exceeds_cap"
    assert seen == [], "a held request must never reach the endpoint"
    assert not os.path.exists(path) or json.loads(open(path).read())["reservations"] == {}


def test_a_timed_out_post_stays_charged_uncertain_and_a_retry_is_refused(tmp_path, monkeypatch):
    path = _budget_env(tmp_path, monkeypatch, BUDGET_CAP_DAY="1")
    attempts = []

    def timing_out(*_a, **_k):
        attempts.append(1)
        raise TimeoutError("read timed out")

    monkeypatch.setattr(generate, "_retry_sleep", lambda _s: None)
    _stub_endpoint(monkeypatch, post=timing_out)
    wav = tmp_path / "a.wav"
    _wav(wav, 60)

    with pytest.raises(TimeoutError):
        generate.endpoint_transcribe(str(wav), episode_id="ep1")
    assert len(attempts) == 1 + gc.ENDPOINT_RETRIES  # retries exhausted, then the error surfaces

    doc = json.loads(open(path, encoding="utf-8").read())
    entry = next(iter(doc["reservations"].values()))
    assert entry["status"] == "uncertain"
    upper = 6000 * (1 + gc.ENDPOINT_RETRIES)
    assert budget.usage(caps=budget.caps_from_env(), path=path)["day"]["committed_micro"] == upper

    # Restart / retry of the identical audio chunk: the reservation exists and is unresolved,
    # so it is refused locally instead of being billed a second time.
    before = len(attempts)
    with pytest.raises(generate.BudgetHoldError) as ei:
        generate.endpoint_transcribe(str(wav), episode_id="ep1")
    assert ei.value.result["reason"] == "uncertain_unreconciled"
    assert len(attempts) == before, "no second network attempt after the unresolved first"


def test_a_definitive_4xx_releases_the_reservation(tmp_path, monkeypatch):
    path = _budget_env(tmp_path, monkeypatch, BUDGET_CAP_DAY="1")

    def unauthorized(url, *_a, **_k):
        raise urllib.error.HTTPError(url, 401, "Unauthorized", {}, None)

    _stub_endpoint(monkeypatch, post=unauthorized)
    wav = tmp_path / "a.wav"
    _wav(wav, 60)

    with pytest.raises(urllib.error.HTTPError):
        generate.endpoint_transcribe(str(wav), episode_id="ep1")
    doc = json.loads(open(path, encoding="utf-8").read())
    entry = next(iter(doc["reservations"].values()))
    assert entry["status"] == "released"
    assert budget.usage(caps=budget.caps_from_env(), path=path)["day"]["committed_micro"] == 0


def test_a_day_cap_hold_in_main_is_logged_with_next_eligible_and_does_not_poison(monkeypatch, tmp_path, capsys):
    v = tmp_path / "ep.mkv"
    v.write_bytes(b"x" * 1000)
    monkeypatch.setattr(gc, "ASR_BACKEND", "local")
    monkeypatch.setattr(gc, "GLOSS_DIR", str(tmp_path))
    monkeypatch.setattr(generate, "WhisperModel", lambda *a, **kw: object())
    hold = generate.BudgetHoldError({"reason": "day_cap", "next_eligible": "2026-12-19T00:00:00+00:00"})
    monkeypatch.setattr(generate, "process", lambda video: (_ for _ in ()).throw(hold))
    monkeypatch.setattr(sys, "argv", ["generate.py", str(v)])

    generate.main()
    out = capsys.readouterr().out
    assert "BUDGET HOLD: day_cap" in out
    assert "2026-12-19T00:00:00+00:00" in out
    assert not artifact_store.exists(os.path.splitext(str(v))[0], "fail"), "a hold must not poison the episode"


def _good_doc():
    return json.dumps(
        {
            "text": "Hi",
            "segments": [{"start": 0.0, "end": 1.0, "text": "Hi", "no_speech_prob": 0.0}],
            "words": [{"word": " Hi", "start": 0.0, "end": 1.0, "probability": 0.9}],
        }
    )


def test_a_timeout_then_success_charges_every_attempt_that_may_have_billed(tmp_path, monkeypatch):
    path = _budget_env(tmp_path, monkeypatch, BUDGET_CAP_DAY="1")
    monkeypatch.setattr(gc, "ENDPOINT_RETRIES", 1)
    monkeypatch.setattr(generate, "_retry_sleep", lambda _s: None)
    calls = []

    def flaky(url, *_a, **_k):
        calls.append(1)
        if len(calls) == 1:
            raise TimeoutError("read timed out")
        return 200, _good_doc()

    _stub_endpoint(monkeypatch, post=flaky)
    wav = tmp_path / "a.wav"
    _wav(wav, 60)

    segs, words = generate.endpoint_transcribe(str(wav), episode_id="ep1")
    assert segs and words and len(calls) == 2
    doc = json.loads(open(path, encoding="utf-8").read())
    entry = next(iter(doc["reservations"].values()))
    # 60 s = 6000 micro per request; the timed-out first attempt may have been billed, so both count.
    assert entry["amount_micro"] == 12000
    assert entry["status"] == "settled" and entry["settled_micro"] == 12000
    assert budget.usage(caps=budget.caps_from_env(), path=path)["day"]["committed_micro"] == 12000


def test_the_same_audio_on_a_different_episode_gets_its_own_reservation(tmp_path, monkeypatch):
    path = _budget_env(tmp_path, monkeypatch, BUDGET_CAP_DAY="1", BUDGET_CAP_EPISODE="1")
    seen = _stub_endpoint(monkeypatch)
    wav = tmp_path / "a.wav"
    _wav(wav, 60)

    for ep in ("ep1", "ep2"):
        segs, words = generate.endpoint_transcribe(str(wav), episode_id=ep)
        assert segs and words
    assert len(seen) == 2

    doc = json.loads(open(path, encoding="utf-8").read())
    entries = list(doc["reservations"].values())
    assert len(entries) == 2
    assert {e["episode_id"] for e in entries} == {"ep1", "ep2"}
    assert all(e["status"] == "settled" for e in entries)
    assert budget.usage(caps=budget.caps_from_env(), path=path, episode_id="ep1")["episode"]["committed_micro"] == 6000
    # Same episode again is still refused as already settled (no second bill for identical work).
    with pytest.raises(generate.BudgetHoldError) as ei:
        generate.endpoint_transcribe(str(wav), episode_id="ep1")
    assert ei.value.result["reason"] == "already_settled"


def test_retry_then_definitive_401_keeps_the_possibly_billed_attempt_charged(tmp_path, monkeypatch):
    """A timeout or 5xx followed by a 401 must not release the earlier possibly billed POST."""
    import urllib.error

    path = _budget_env(tmp_path, monkeypatch, BUDGET_CAP_DAY="1")
    wav = tmp_path / "trial.wav"
    _wav(wav, 60)
    monkeypatch.setattr(gc, "ENDPOINT_RETRIES", 1)
    monkeypatch.setattr(generate, "_retry_sleep", lambda _s: None)

    def first_500_then_401(url, *args, **kwargs):
        if getattr(first_500_then_401, "n", 0) == 0:
            first_500_then_401.n = 1
            raise urllib.error.HTTPError(url, 500, "boom", {}, None)
        raise urllib.error.HTTPError(url, 401, "unauthorized", {}, None)

    _stub_endpoint(monkeypatch, post=first_500_then_401)
    with pytest.raises(urllib.error.HTTPError):
        generate.endpoint_transcribe(str(wav), episode_id="ep1")
    used = budget.usage(caps=budget.caps_from_env(), path=path)["day"]["committed_micro"]
    assert used == 12000, "the 5xx attempt may have billed, so the reservation stays charged"
    _stub_endpoint(monkeypatch)
    with pytest.raises(generate.BudgetHoldError) as ei:
        generate.endpoint_transcribe(str(wav), episode_id="ep1")
    assert ei.value.result["reason"] == "uncertain_unreconciled"


def test_timeout_then_definitive_401_keeps_the_possibly_billed_attempt_charged(tmp_path, monkeypatch):
    import urllib.error

    path = _budget_env(tmp_path, monkeypatch, BUDGET_CAP_DAY="1")
    wav = tmp_path / "trial.wav"
    _wav(wav, 60)
    monkeypatch.setattr(gc, "ENDPOINT_RETRIES", 1)
    monkeypatch.setattr(generate, "_retry_sleep", lambda _s: None)

    def first_timeout_then_401(url, *args, **kwargs):
        if getattr(first_timeout_then_401, "n", 0) == 0:
            first_timeout_then_401.n = 1
            raise TimeoutError("read timed out")
        raise urllib.error.HTTPError(url, 401, "unauthorized", {}, None)

    _stub_endpoint(monkeypatch, post=first_timeout_then_401)
    with pytest.raises(urllib.error.HTTPError):
        generate.endpoint_transcribe(str(wav), episode_id="ep1")
    used = budget.usage(caps=budget.caps_from_env(), path=path)["day"]["committed_micro"]
    assert used == 12000
    _stub_endpoint(monkeypatch)
    with pytest.raises(generate.BudgetHoldError) as ei:
        generate.endpoint_transcribe(str(wav), episode_id="ep1")
    assert ei.value.result["reason"] == "uncertain_unreconciled"


def test_a_clean_401_releases_and_the_corrected_retry_can_dispatch(tmp_path, monkeypatch):
    import urllib.error

    path = _budget_env(tmp_path, monkeypatch, BUDGET_CAP_DAY="1")
    wav = tmp_path / "trial.wav"
    _wav(wav, 60)

    def unauthorized(url, *args, **kwargs):
        raise urllib.error.HTTPError(url, 401, "unauthorized", {}, None)

    _stub_endpoint(monkeypatch, post=unauthorized)
    with pytest.raises(urllib.error.HTTPError):
        generate.endpoint_transcribe(str(wav), episode_id="ep1")
    assert budget.usage(caps=budget.caps_from_env(), path=path)["day"]["committed_micro"] == 0

    _stub_endpoint(monkeypatch)
    segs, words = generate.endpoint_transcribe(str(wav), episode_id="ep1")
    assert segs and words
    doc = json.loads(open(path, encoding="utf-8").read())
    assert list(doc["reservations"]) and next(iter(doc["reservations"].values()))["status"] == "settled"
    assert budget.usage(caps=budget.caps_from_env(), path=path)["day"]["committed_micro"] == 6000


@pytest.mark.parametrize(
    ("strict", "key", "said"),
    [("0", "paid", "does NOT apply to transcription"), ("0", "", ""), ("1", "", "transcription is held: BUDGET_STRICT needs")],
)
def test_a_cap_that_cannot_count_transcription_says_so(tmp_path, monkeypatch, capsys, strict, key, said):
    """A server of one's own (no key) costs nothing, so only strict mode has something to say about it."""
    for name, value in {"BUDGET_CAP_DAY": "1", "BUDGET_STRICT": strict, "BUDGET_LEDGER": str(tmp_path / "b.json")}.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("ASR_PRICE_PER_MINUTE", raising=False)
    monkeypatch.setattr(generate, "_asr_key", lambda: key)
    monkeypatch.setattr(generate, "_wav_seconds", lambda _wav: 60.0)
    if strict == "1":
        with pytest.raises(generate.BudgetHoldError):
            generate._asr_budget_begin("x.wav", b"mp3", "ep")
    else:
        assert generate._asr_budget_begin("x.wav", b"mp3", "ep") is None
    out = capsys.readouterr().out
    assert said in out and (said or "WARNING" not in out)
