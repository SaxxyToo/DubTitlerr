"""Compare two dialogue tracks against independent WebRTC speech detection.

Run with python -m tools.speech_audit dub.wav old.ass new.ass.work.
Exit 1 flags lost speech coverage for review. Exit 2 means insufficient evidence.
The audio must be a 16 kHz mono 16-bit PCM WAV on the subtitle timeline.
"""

import argparse
import json
import sys
import wave

from dubtitlerr.pipeline import episode_quality
from tools import vad


def voiced_intervals(path):
    """Stream every complete frame, including spans with no captions on either side."""
    if vad.webrtcvad is None:
        raise RuntimeError("install webrtcvad-wheels to detect speech")
    detector = vad.webrtcvad.Vad(2)
    ms = vad.DEFAULT_FRAME_MS
    samples = vad.SAMPLE_RATE * ms // 1000
    intervals = []
    with wave.open(str(path), "rb") as audio:
        if (audio.getnchannels(), audio.getsampwidth(), audio.getframerate()) != (1, vad.SAMPLE_WIDTH, vad.SAMPLE_RATE):
            raise ValueError("expected mono 16-bit PCM at 16 kHz")
        count, tail = divmod(audio.getnframes(), samples)
        if not count:
            raise ValueError("no complete audio frame")
        for index in range(count):
            frame = audio.readframes(samples)
            if len(frame) != samples * vad.SAMPLE_WIDTH:
                raise ValueError("truncated audio")
            if detector.is_speech(frame, vad.SAMPLE_RATE):
                start = index * ms
                if intervals and intervals[-1][1] == start:
                    intervals[-1][1] += ms
                else:
                    intervals.append([start, start + ms])
        # Validate trailing PCM without padding it into a detector frame.
        if tail and len(audio.readframes(tail)) != tail * vad.SAMPLE_WIDTH:
            raise ValueError("truncated audio")
    return intervals


def subtract(intervals, covered):
    """Subtract sorted, merged half-open intervals in milliseconds."""
    result = []
    i = 0
    for start, end in intervals:
        while i < len(covered) and covered[i][1] <= start:
            i += 1
        while i < len(covered) and covered[i][0] < end:
            left, right = covered[i]
            if left > start:
                result.append([start, left])
            start = max(start, right)
            if right >= end:
                break
            i += 1
        if start < end:
            result.append([start, end])
    return result


def compare(speech, before, after):
    speech, before, after = map(episode_quality._merge_intervals, (speech, before, after))
    original = subtract(speech, before)
    uncovered = subtract(speech, after)
    lost, gained = subtract(uncovered, original), subtract(original, uncovered)
    duration = sum(b - a for a, b in speech)
    return {
        "speech_ms": duration,
        "before_coverage": episode_quality._overlap_total(speech, before) / duration if duration else None,
        "coverage": episode_quality._overlap_total(speech, after) / duration if duration else None,
        "uncovered": uncovered,
        "lost_ms": sum(b - a for a, b in lost),
        "gained_ms": sum(b - a for a, b in gained),
        "lost": lost,
        "gained": gained,
    }


def dialogue(path):
    cues, revision = episode_quality.collect_cues(path)
    return [[c["start_ms"], c["end_ms"]] for c in cues if c["role"] == "dialogue" and c["text"].strip()], revision


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("audio", "before", "after"):
        parser.add_argument(arg)
    args = parser.parse_args(argv)
    try:
        before, old_id = dialogue(args.before)
        after, new_id = dialogue(args.after)
        if not before:
            raise ValueError("no baseline dialogue")
        result = compare(voiced_intervals(args.audio), before, after)
    except (OSError, EOFError, wave.Error, RuntimeError, ValueError) as exc:
        print(f"speech audit unavailable: {exc}", file=sys.stderr)
        return 2
    result.update(before_revision=old_id, after_revision=new_id)
    print(json.dumps(result))
    if not result["before_coverage"]:
        print("speech audit unavailable: no detected speech overlaps baseline dialogue", file=sys.stderr)
        return 2
    return int(bool(result["lost"]))


if __name__ == "__main__":
    sys.exit(main())
