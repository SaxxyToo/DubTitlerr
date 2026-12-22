"""Which embedded track is the reference, and what slice of it the prompt sees.

A reference is release-native dialogue: the English subtitles for the Japanese audio. Dub
captions are never used (#479), except on an English-original show, whose English captions
transcribe its original audio; there they rank ``dub`` over ``translation``, because their
wording is evidence, while a translation is a different script and can only be evidence of
the scene. Sign, karaoke and
positioned cues are excluded -- joining across them is how a prompt ends up quoting a song.
"""

import os
import re

from dubtitlerr.core import reftracks
from dubtitlerr.pipeline.repair_common import log

REF_WINDOW_CAP = 300  # chars of reference text the prompt sees and the queue records


REF_ROLE_RANK = {reftracks.ROLE_DUB: 0, reftracks.ROLE_TRANSLATION: 1}


def overlap_ref(ivals, a, b):
    hits = [t for (s, e, t) in ivals if e > a and s < b]  # any time overlap
    return " ".join(hits)[:300]


def _ref_classic() -> bool:
    """REPAIR_REF_CLASSIC=1: use the legacy merged-pool reference (rollback / A/B). Read per call."""
    return os.environ.get("REPAIR_REF_CLASSIC", "") not in ("", "0")


def ref_scope() -> bool:
    """REPAIR_REF_SCOPE=1: show the reference only where it is evidence about a name.

    Measured on the 2026-12 anchored bench (370 lines, CSM S01): scoping the reference to
    name-suspect lines kept 16 of 17 shipped name fixes and 27 of 37 word-changing repairs
    while halving admitted fansub borrowings (24 -> 13). Read per call so a run can flip it.
    """
    return os.environ.get("REPAIR_REF_SCOPE", "") not in ("", "0")


def _lev(a, b, cap=3):
    if abs(len(a) - len(b)) > cap:
        return cap + 1
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def name_suspect(text, gloss, max_dist=2):
    """True when a capitalised token is a near miss of a glossary name.

    Capitalisation is the cheap discriminator: the dub transcript capitalises names, so
    ordinary vocabulary is skipped before any distance work. A name spelled already
    correctly also counts -- the reference still corroborates it.
    """
    names = [n.lower() for n in (gloss or {}).get("names", []) if len(n) >= 3]
    if not names:
        return False
    for tok in re.findall(r"[A-Za-z']+", text or ""):
        if len(tok) < 3 or tok[0].islower():
            continue
        low = tok.lower()
        for nm in names:
            if abs(len(low) - len(nm)) <= max_dist and _lev(low, nm, max_dist) <= max_dist:
                return True
    return False


def ref_for_prompt(text, ref, gloss):
    """The reference slice the prompt may see, honouring REPAIR_REF_SCOPE."""
    if not ref:
        return ""
    if not ref_scope():
        return ref
    return ref if name_suspect(text, gloss) else ""


def reference_tracks(video, conf=None, include_captions=False):
    """The episode's classified repair-reference tracks (one classify() pass per episode).

    ``include_captions``: the episode is an English original, so its English captions may be a
    reference (#479); everywhere else dub-like tracks are skipped.

    ``conf`` is the episode's ASR card list; its (pre-repair) text is the dub transcript
    that lets the classifier confirm or override a track's title-derived role. A
    classifier failure is not an episode failure -- the episode is treated as unanchored,
    which is exactly what a video with no readable English subtitles already does.
    """
    try:
        sample = " ".join(str(c.get("text") or "") for c in (conf or ()))
        tracks = reftracks.references(video, sample_text=sample, include_captions=include_captions)
    except Exception as e:  # noqa: BLE001 - observability must never fail the episode
        log("  WARNING reference classification failed; treating this episode as unanchored:", e)
        return []
    return [_synced(t, conf) for t in tracks]


def captions_allowed(video):
    """True for an English-original show: its English captions transcribe the original audio, so they
    may be a repair reference (#479). A probe failure answers False -- the stricter rule."""
    from dubtitlerr.core import media_select

    try:
        return media_select.classify_original(video)[0] == media_select.ORIGINAL_ENGLISH
    except Exception:  # noqa: BLE001 - unknown is not English-original
        return False


def legacy_pool(video, conf=None, include_captions=False):
    """REPAIR_REF_CLASSIC's merged reference pool, from the same tracks :func:`reference_tracks` may use.

    ``conf`` is the episode's cards: without their words an untitled dub-caption track cannot be told apart
    and would be used (#479)."""
    from dubtitlerr.core.common import dialogue_intervals

    sample = " ".join(str(c.get("text") or "") for c in (conf or ()))
    tracks = reftracks.references(video, sample_text=sample, include_captions=include_captions)
    return dialogue_intervals(video, [t.index for t in tracks])


def _synced(track, conf):
    """``track`` moved onto the dub audio's timeline when it is measurably offset.

    Selection is by time overlap, so an offset track gives every card another line's reference
    (measured 2026-12-18 on 37 offset episodes: 80% of target cards got a reference sharing no
    word with the card; 9% after the shift). A track the estimate cannot decide is left as is.
    """
    if not conf:
        return track
    off = reftracks.estimate_offset(track.events, conf)
    if not off:
        return track
    log(f"  reference track {track.index} is offset from the audio by {off:+.2f}s; shifting it")
    return reftracks.shift_track(track, off)


def select_reference(tracks, a, b):
    """Pick ONE reference track for the card whose audio spans ``[a, b)``.

    Candidates are reference tracks (native, not signs) with at least one dialogue cue
    overlapping the window. Role wins first (dub > translation), then the track holding
    the most overlapping characters, then the lowest stream index so the choice is
    deterministic. Returns ``(Track, text)`` with that track's overlapping cues joined and
    capped at REF_WINDOW_CAP, or ``None`` when nothing overlaps -- never a cross-track join.
    """
    best = None
    for t in tracks or ():
        if not t.is_reference or t.role not in REF_ROLE_RANK:
            continue
        hits = [ev.text for ev in t.events if ev.end > a and ev.start < b]
        if not hits:
            continue
        key = (REF_ROLE_RANK[t.role], -sum(len(h) for h in hits), t.index)
        if best is None or key < best[0]:
            best = (key, t, " ".join(hits)[:REF_WINDOW_CAP])
    return None if best is None else (best[1], best[2])


def anchor_mode(roles_used):
    """Summary-level ``anchor_mode`` from the roles actually used across this episode's cards.

    ``native-dub`` / ``native-translation`` when every anchored card used that one role,
    ``mixed`` when cards genuinely used both, ``none`` when no card had a reference.
    """
    used = {r for r in roles_used if r}
    if not used:
        return "none"
    if len(used) > 1:
        return "mixed"
    return "native-dub" if reftracks.ROLE_DUB in used else "native-translation"
