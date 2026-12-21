"""Every artifact this stage writes: the word list, the QC record, and the sidecars.

The stage's evidence about an episode -- what the decoder said, what the cards came out as,
which version of the glossary and model produced them -- is written here and nowhere else.
A stale copy beside the media is PARKED rather than deleted, so a bad re-run can be undone by
hand, and every write is atomic (a failed write leaves the previous file intact).
"""

import hashlib
import os
import sys

from dubtitlerr.core import artifact_store, names
from dubtitlerr.core.common import TRANSCRIBE_VERSION, WORDS_SCHEMA_VERSION
from dubtitlerr.pipeline import generate_config as gc
from dubtitlerr.pipeline.generate_common import log

# Per-run counters the last write_words left, so build_lastrun can report what the cached
# text tier skipped (missing words, a version mismatch, reused rows).
_LAST_WORDS_STATS: dict = {}


def write_words(stem, words, segments, audio_duration, initial_prompt=""):
    """Persist the word list so a TEXT-tier change can re-run without the GPU.

    Written at exactly one point: AFTER punctuation.restore() has mutated word["text"]
    in place, and BEFORE reflow splits anything. That is what makes a replay free of the
    punctuation LLM call while still reproducing the same cards.

    ``segments`` is persisted alongside, and is NOT redundant: card_confidence() reads
    each card's no_speech_prob from the SEGMENT list (reflow.py), and that value exists
    nowhere on a word. A sidecar without it would replay every card at nsp 0.0, silently
    disabling the music drop rule and the maybe_silence flag on the cheap path.
    ``audio_duration`` likewise -- time_cards() clamps the tail against it and raises
    CascadeInfeasible from it; it is measured from the wav, which is long gone by replay.

    ``initial_prompt`` is stored as the STRING, not as a hash of the glossary file: the
    prompt is the only glossary-derived input the decoder ever sees, so comparing it is
    what distinguishes a glossary edit that needs the GPU from one that does not.

    The decoder fields (model, plus the backend marker on the endpoint backend) come from
    _words_decoder_identity(), i.e. from the SAME decoder_identity() read_words compares.
    They used to be written from MODEL unconditionally, which made every endpoint sidecar
    fail its own reuse check -- see _words_decoder_identity's docstring.

    The words are stored as generate holds them -- pre-reflow-transform. reflow's
    _normalize/_clamp_to_segments/_dejitter are pure and cost microseconds, the
    silence normalization is deterministic from these words plus the cached silence
    regions, and _card_word_probs() joins against that same pre-reflow list, so
    storing the post-transform words would make the replay diverge from the original
    run for no gain.

    P39: the document is a store row (kind ``words``) in the config-volume SQLite store, not
    a file beside the video. ``common.read_words`` reads the same row. A store failure
    propagates, exactly as the atomic file write did: a run that lost the words must not
    report ok (see the caller's "episode stays GPU-only" log line)."""
    doc = {
        "schema_version": WORDS_SCHEMA_VERSION,
        "transcribe_version": TRANSCRIBE_VERSION,
        **_words_decoder_identity(initial_prompt),
        "audio_duration": audio_duration,
        "segments": segments,
        "words": words,
    }
    artifact_store.put_json(stem, "words", doc)


def decoder_identity() -> dict:
    """What today's process would use to transcribe."""
    if gc.ASR_BACKEND == "endpoint":
        # backend + model only: the URL is transport, not identity -- repointing ASR_URL
        # (same model, different address) must not invalidate sidecars (owner decision,
        # 2026-11-20: keep the semantic name, drop the address).
        return {
            "backend": "endpoint",
            "model": gc.ASR_MODEL,
            "initial_prompt": gc.INITIAL_PROMPT,
        }
    # Deliberately unchanged from before the endpoint backend existed: this dict is the
    # words.json identity, so adding a key here invalidates every existing transcript and
    # forces a full re-transcription of the library.
    return {
        "model": gc.MODEL,
        "initial_prompt": gc.INITIAL_PROMPT,
        "compute_type": gc.COMPUTE,
        "beam_size": int(os.environ.get("WHISPER_BEAM_SIZE", "7")),
    }


def _words_decoder_identity(initial_prompt: str) -> dict:
    """The decoder fields a words.json RECORDS, from the same definition read_words compares.

    Sourcing them from decoder_identity() is what makes a sidecar reusable by the process
    that wrote it. Recording MODEL directly stored WHISPER_MODEL on EVERY backend, while an
    endpoint install compares ASR_MODEL: every endpoint sidecar therefore failed its own
    reuse check (words_config_mismatch), the text tier never replayed, and each TEXT_VERSION
    bump cost GPU on exactly the installs the tier split exists to keep off it.

    ``initial_prompt`` comes from the argument, not the identity: it is the prompt actually
    handed to the decoder for this run, which is the value a replay must reproduce.

    ``backend`` is recorded on BOTH backends even though the local identity dict carries
    only model/initial_prompt/compute_type/beam_size. The local dict itself stays frozen --
    adding a key there would count every one of the library's existing sidecars as
    words_config_unknown -- but a sidecar that says which backend wrote it lets a later
    endpoint-configured process reject a local transcript instead of reusing it because the
    two model names happen to collide. It is not compared under the local identity, so no
    existing sidecar changes status.
    """
    ident = dict(decoder_identity())
    ident.setdefault("backend", gc.ASR_BACKEND)
    ident["initial_prompt"] = initial_prompt
    return ident


def park_stale_sidecars(stem):
    """Move the sidecars LEFT BEHIND by a superseded pipeline version (see
    common.stale_version_stamp) out of the way. They are last version's output, not
    pending work: left in place they'd make the skips in process() return
    "already-ass"/"already-srt" forever while mux re-embedded that same old subtitle and
    stamped it as current -- and a leftover qc.json would aggregate as this version's
    measurement.

    They are RENAMED to <name>.stale, not deleted. This ran before the already-srt guard
    and before transcription, so on a version bump under the DEFAULT SKIP_IF_SRT=1 the
    previous srt and conf were destroyed and only THEN could reflow raise
    CascadeInfeasible -- leaving no srt, no conf and a permanent .fail marker that
    retires the episode until an operator clears it by hand. Deleting output before
    knowing a replacement exists is the destructive half of a swap done in the wrong
    order. Parked files are invisible to every consumer (mux, the assemble pass and the
    stall detector all match on exact suffixes), so nothing muxes last version's content
    while they sit there, and a failed replacement is one rename from being undone.
    drop_parked_sidecars() clears them once this run has written its own.

    A sidecar counts as a leftover only if it PREDATES the stamp. The run that wrote the
    stamp wrote its sidecars first and deleted them just after stamping, so anything older
    than the stamp belongs to that finished run. Anything NEWER is this regeneration's own
    fresh work: the stamp only advances when mux succeeds, so a re-transcribed sidecar sits
    beside a still-stale stamp for at least one MERGE_INTERVAL — and indefinitely if the
    mux keeps failing (skip-no-room, verify-*). Deleting that would re-run Whisper on every
    resume pass, and since gen_loop.sh's stall detector counts .srt files, the deletions
    would read as "no progress" and abandon the show mid-regeneration.

    The store rows use ``artifact_store.mtime`` (the row's updated_at, refreshed on every
    write) as the same kind of evidence; the file deliverables keep their filesystem mtime.
    """
    try:
        stamp_mtime = artifact_store.mtime(stem, "done")
    except Exception:  # noqa: BLE001 - an unreadable store must not abort the sweep
        stamp_mtime = None
    if stamp_mtime is None:
        return  # no stamp -> nothing is attributable to it
    for kind in gc.STORE_SIDECAR_KINDS:
        try:
            written = artifact_store.mtime(stem, kind)
            if written is None or written > stamp_mtime:
                continue  # absent, or newer than the stamp -> this run's work
            if artifact_store.park(stem, kind):
                log("  parked stale-version artifact", kind)
        except Exception as exc:  # noqa: BLE001 - parking is opportunistic; a store hiccup must not abort the sweep
            log(f"  WARNING: could not park stale artifact {kind} ({type(exc).__name__})")
    for suff in gc.FILE_SIDECAR_SUFFIXES:
        p = stem + suff
        try:
            if os.path.getmtime(p) > stamp_mtime:
                continue  # newer than the stamp -> this run's work
            os.replace(p, p + gc.STALE_SUFFIX)
            log("  parked stale-version sidecar", os.path.basename(p))
        except OSError:
            # Parking is opportunistic: a sidecar that cannot be renamed is left where it is and the run continues.
            pass


# Every file name a park can leave a ``.stale`` copy of: the working files, and the house
# names a forced redo (or a pre-#429 park) moved aside.
_PARKABLE_FILES = gc.FILE_SIDECAR_SUFFIXES + names.HOUSE_SUFFIXES


def parked_sidecars(stem):
    """Names of this episode's parked previous output, sorted. Empty when there is none."""
    found = [os.path.basename(stem + s + gc.STALE_SUFFIX) for s in _PARKABLE_FILES if os.path.exists(stem + s + gc.STALE_SUFFIX)]
    found += [f"{kind} (store)" for kind in gc.STORE_SIDECAR_KINDS if artifact_store.has_parked(stem, kind)]
    return sorted(found)


def drop_parked_sidecars(stem):
    """Called once this run has written its own srt, conf, qc and words: the parked copies
    were insurance against a failed replacement, and the replacement landed."""
    for kind in gc.STORE_SIDECAR_KINDS:
        try:
            artifact_store.delete(stem, artifact_store.parked_kind(kind))
        except Exception:  # noqa: BLE001, S110 - an unreachable parked copy is harmless; cleanup must never fail the run
            pass
    for suff in _PARKABLE_FILES:
        try:
            os.remove(stem + suff + gc.STALE_SUFFIX)
        except OSError:
            # Best effort: an unreachable parked copy is harmless, and cleanup must never fail the run.
            pass


def force_park_sidecars(stem, keep_words=False):
    """FORCE_REDO: park an episode's delivered and intermediate sidecars so this run
    rebuilds them.

    The same parking park_stale_sidecars uses, for the same reason: a failed rebuild is one
    unpark away from being undone, and drop_parked_sidecars() clears the parked copy once the
    replacement is written. This is the scoped alternative to bumping TEXT_VERSION --
    regenerate one show from a request instead of re-running the library, and without an
    operator moving files aside by hand.

    Store rows (conf/qc/words) park into the store; the .ass/.srt deliverables rename to
    ``.stale`` beside the media because that is where a deliverable must be to be delivered.
    """
    prefix = os.environ.get("SIDECAR_SUFFIX", ".eng.dubtitles") or ".eng.dubtitles"
    # keep_words: a text-tier replay READS the words row, so parking it would turn a cheap
    # replay into a re-transcription -- the opposite of what force means (see
    # _forced_partition).
    for kind in gc.STORE_SIDECAR_KINDS:
        if keep_words and kind == "words":
            continue
        artifact_store.park(stem, kind)
    # The working files, and the house-named delivered ones: a forced redo is the one rebuild
    # that clears the delivered subtitle first (#429), so nothing of the old run is re-shipped.
    paths = [stem + s for s in gc.FILE_SIDECAR_SUFFIXES + names.HOUSE_SUFFIXES]
    # A configured suffix that resolves to the sourced .dub.en names must never park the
    # sourced lane's files; only our own house suffix (or another non-sourced one) may.
    paths += [stem + prefix + ext for ext in (".ass", ".srt") if not (stem + prefix + ext).endswith(gc.SOURCED_SUFFIXES)]
    paths = list(dict.fromkeys(paths))
    # The delivery MARKERS matter more than the artefacts: process() decides "already-muxed"
    # from the stored `done` artifact and the merge pass decides from the stage record, so
    # parking only the files leaves the episode delivered and the run reports success with
    # nothing to do -- measured 2026-11-18: a forced season request finished "done" in nine
    # minutes having produced zero subtitles.
    #
    # The two markers are store rows, not files: they are DELETED here rather than parked.
    # The old rename-to-`.stale` gave failed replacements a one-rename undo; a stamp has
    # nothing to undo -- it is derived from the video's size+mtime and the tier versions,
    # and the next successful mux rewrites it. Parking it would only add a stale row.
    artifact_store.delete(stem, "done")
    artifact_store.delete(stem, "stages")
    for path in paths:
        if not os.path.exists(path):
            continue
        try:
            os.replace(path, path + gc.STALE_SUFFIX)
        except OSError:
            # Best effort: a stamp that cannot be parked is replaced in place by this run's own.
            pass


def _write_qc(rec, stem):
    """Build and write the qc artifact. Observability only: a write failure is logged, never
    fatal (see qc.write's docstring), so this is safe on the failure path too.

    P39: the document is a store row (kind ``qc``), the same shape qc.write emitted."""
    show = os.environ.get("SHOW_NAME", "") or gc.GLOSS.get("show", "") or "unknown_show"
    doc = rec.build(
        show=show, episode=os.path.basename(stem), stem=stem, glossary_sha=_glossary_version(), pipeline_version=_model_version()
    )
    try:
        artifact_store.put_json(stem, "qc", doc)
    except Exception as e:  # noqa: BLE001 - a store failure must not fail an episode that generated correctly
        log(f"  qc artifact write failed for {os.path.basename(stem)}: {e}")


def _clear_failure_markers(stem):
    """A successful episode supersedes its failure markers.

    Without this, a crash.json from an earlier attempt (or a no-speech marker from
    before the endpoint key was fixed) survives the episode that fixed it: the retry
    counter never resets, and anyone triaging sees a failure on an episode that
    delivered.
    """
    for kind in (gc.CRASH_KIND, gc.NO_SPEECH_KIND):
        try:
            artifact_store.delete(stem, kind)
        except Exception:  # noqa: BLE001, S110
            # Both markers are advisory; one that cannot be removed is retried next pass rather than failing a run that delivered.
            pass


def _note_words_stats(rec):
    """Snapshot this episode's words_* counters so main() can add them into
    lastrun.json regardless of the episode's overall status."""
    _LAST_WORDS_STATS.clear()
    _LAST_WORDS_STATS.update({k: rec.counters.get(k, 0) for k in ("words_missing", "words_version_mismatch", "words_reused")})


def _glossary_version() -> str:
    """Short content hash of the active GLOSSARY_FILE (so lastrun.json records exactly
    which glossary revision produced a run) -- 'none' if no glossary file is configured."""
    path = os.environ.get("GLOSSARY_FILE", "")
    if not path or not os.path.exists(path):
        return "none"
    try:
        with open(path, "rb") as f:
            return hashlib.sha256(f.read()).hexdigest()[:12]
    except OSError:
        return "none"


def _model_version() -> str:
    """faster_whisper's package version, for the lastrun.json audit trail. Reads the
    already-imported module from sys.modules (real or the tests' stub) rather than
    importing it again, so this stays a no-op in the CPU-only dev/test environment."""
    fw = sys.modules.get("faster_whisper")
    return getattr(fw, "__version__", "unknown") if fw is not None else "unknown"
