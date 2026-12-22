"""Read picture-based (PGS) subtitle tracks as text, with Tesseract (#454).

Blu-ray releases ship their subtitles as pictures. 84 library episodes in 7 shows have English
subtitles in no other form, so repair had no reference and the signs merge no signs. This module
decodes the pictures and has Tesseract read them, on the CPU.

Used only where a video has no usable text track (``reftracks.classify``, ``common._signs_plan``).
A dub-titled track is never read (#479). Without Tesseract, or on any failure, the video is
treated as having no subtitles, as before.

Measured on three episodes that carry both forms: 1.2-2.7% of words wrong, in about 10 s.

The text is kept in the artifact store under ``picture-text``, keyed to the file's size and
modification time, because several stages ask for it.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import struct
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace

import pysubs2

CODEC = "hdmv_pgs_subtitle"
KIND = "picture-text"
READER_VERSION = 1  # raise to read every track again

MIN_MS = 100  # shorter showings are frames of a fade
JOIN_MS = 200  # the same text again this soon is one showing
PAD = 20  # white border in pixels; Tesseract misses text that touches the edge
INK = 160  # a row with nothing darker than this is blank
SPLIT_SHARE = 0.1  # a blank band this tall, as a share of the screen, separates two captions
TOP_SHARE = 0.4  # a caption that ends above this share of the screen is placed at the top
EXTRACT_TIMEOUT = 900
OCR_TIMEOUT = 60
WORKERS = max(1, min(4, os.cpu_count() or 1))

_warned = set()


@dataclass(frozen=True)
class PictureTrack:
    """One English picture track. ``lines`` is ``((start_ms, end_ms, at_top, text), ...)``, or None
    when it has not been read."""

    index: int
    lang: str
    title: str
    signs: bool  # it names itself as signs, or carries the "forced" flag
    lines: tuple | None


MAX_PIXELS = 4096 * 4096
MAX_CODED = 16 * 1024 * 1024  # bytes of one picture before decoding
LAST_MS = 3000  # how long the last caption shows when the file never takes it down


@dataclass
class _Picture:
    start: int
    end: int
    y: int
    width: int
    rows: list
    screen: int


def _log_once(message):
    from dubtitlerr.core.common import log

    if message not in _warned:
        _warned.add(message)
        log(message)


# --- decoding -----------------------------------------------------------------


def _rows(data, width, height):
    """Run-length coded palette indices as one ``bytes`` per row."""
    rows, row, i, n = [], bytearray(), 0, len(data)
    while i < n and len(rows) < height:
        color, run = data[i], 1
        i += 1
        if color == 0:
            if i >= n:
                break
            flag = data[i]
            i += 1
            if flag == 0:  # end of line
                rows.append(bytes(row[:width]).ljust(width, b"\0"))
                row = bytearray()
                continue
            run = flag & 0x3F
            if flag & 0x40:
                if i >= n:
                    break
                run = run << 8 | data[i]
                i += 1
            if flag & 0x80:
                if i >= n:
                    break
                color = data[i]
                i += 1
        row += bytes((color,)) * min(run, width - len(row))  # nothing past the edge is shown
    return rows


def _shades(palette):
    """Palette index -> grey level: bright opaque text becomes black, its dark outline and the
    transparent background white."""
    table = bytearray(b"\xff" * 256)
    for index, (luma, alpha) in palette.items():
        table[index] = 255 - luma * alpha // 255
    return bytes(table)


def decode(data):
    """The pictures of one ``.sup`` stream, in time order."""
    out, palettes, objects = [], {}, {}
    shown, current, i = None, None, 0

    def close(at):
        for picture in shown["pictures"] if shown else ():
            picture.end = at
            out.append(picture)

    while i + 13 <= len(data) and data[i : i + 2] == b"PG":
        pts, _dts, kind, size = struct.unpack(">IIBH", data[i + 2 : i + 13])
        seg = data[i + 13 : i + 13 + size]
        if len(seg) < max(size, 2 if kind == 0x14 else 0):
            break  # cut short
        i += 13 + size
        if kind == 0x16 and len(seg) >= 11:  # what is on screen from here
            if seg[7] & 0x80:
                palettes, objects = {}, {}
            current = {"ms": pts // 90, "screen": struct.unpack(">H", seg[2:4])[0], "palette": seg[9], "new": False}
            placed, q = [], 11
            for _ in range(seg[10]):
                if q + 8 > len(seg):
                    break
                obj, _window, flags, x, y = struct.unpack(">HBBHH", seg[q : q + 8])
                q += 16 if flags & 0x80 else 8
                placed.append((y, x, obj))
            current["placed"] = sorted(placed)
        elif kind == 0x14:
            palette = palettes.setdefault(seg[0], {})
            for q in range(2, len(seg) - 4, 5):
                palette[seg[q]] = (seg[q + 1], seg[q + 4])
        elif kind == 0x15 and len(seg) >= 4:
            obj = seg[0] << 8 | seg[1]
            if seg[3] & 0x80 and len(seg) >= 11:
                width, height = struct.unpack(">HH", seg[7:11])
                if width * height > MAX_PIXELS:  # no real screen: damaged data
                    objects.pop(obj, None)
                    continue
                objects[obj] = (width, height, bytearray(seg[11:]))
                if current:
                    current["new"] = True
            elif obj in objects:
                objects[obj][2].extend(seg[4:])
                if len(objects[obj][2]) > MAX_CODED:  # damaged data: no picture codes to more than this
                    del objects[obj]
        elif kind == 0x80 and current:
            palette = palettes.get(current["palette"], {})
            strength = sum(luma * alpha for luma, alpha in palette.values())
            fade = shown and not current["new"] and current["placed"] == shown["placed"]
            if fade and strength <= shown["strength"]:
                current = None  # the same picture in a fainter palette: still the same showing
                continue
            pictures, table = [], _shades(palette)
            for y, _x, obj in current["placed"]:
                if obj in objects:
                    width, height, coded = objects[obj]
                    rows = [row.translate(table) for row in _rows(coded, width, height)]
                    pictures.append(_Picture(current["ms"], current["ms"], y, width, rows, current["screen"]))
            if fade:
                for picture in pictures:
                    picture.start = shown["ms"]
                current["ms"] = shown["ms"]
            else:
                close(current["ms"])
            shown = {**current, "strength": strength, "pictures": pictures} if pictures else None
            current = None
    if shown:  # the file ends while a caption is on screen
        close(shown["ms"] + LAST_MS)
    return [p for p in out if p.end - p.start >= MIN_MS]


def _captions(picture):
    """``picture`` cut at tall blank bands: one image can hold a sign and the dialogue under it."""
    band = max(1, int(picture.screen * SPLIT_SHARE))
    out, first, last = [], None, None
    for n, row in enumerate(picture.rows):
        if min(row, default=255) > INK:
            continue
        if first is not None and n - last > band:
            out.append((first, last))
            first = None
        first, last = n if first is None else first, n
    if first is not None:
        out.append((first, last))
    return [(picture.y + a, picture.y + b, picture.rows[a : b + 1]) for a, b in out]


def _pgm(rows, width):
    """The image as a PGM file with a white border."""
    side, blank = b"\xff" * PAD, b"\xff" * (width + 2 * PAD)
    body = blank * PAD + b"".join(side + r + side for r in rows) + blank * PAD
    return b"P5\n%d %d\n255\n" % (width + 2 * PAD, len(rows) + 2 * PAD) + body


# --- reading ------------------------------------------------------------------


def clean(text):
    """Tesseract's text on one line. It reads a lone "I" as "|", its most common mistake by far."""
    text = " ".join(text.split())
    text = re.sub(r"(?<!\w)\|(?=[\s'’,.!?…-]|$)", "I", text)
    return text if any(ch.isalnum() for ch in text) else ""


def _ocr(image):
    r = subprocess.run(
        ["tesseract", "-", "-", "-l", "eng", "--psm", "6"],
        input=image,
        capture_output=True,
        timeout=OCR_TIMEOUT,
        env={**os.environ, "OMP_THREAD_LIMIT": "1"},
        check=True,
    )
    return clean(r.stdout.decode("utf-8", "replace"))


def read_sup(data):
    """``((start_ms, end_ms, at_top, text), ...)`` for one ``.sup`` stream."""
    items, images = [], {}
    for picture in decode(data):
        for top, bottom, rows in _captions(picture):
            image = _pgm(rows, picture.width)
            images.setdefault(image, None)
            items.append((picture.start, picture.end, bottom < picture.screen * TOP_SHARE, top, image))
    with ThreadPoolExecutor(WORKERS) as pool:
        images = dict(zip(images, pool.map(_ocr, images)))
    out, last = [], {}
    for start, end, at_top, _y, image in sorted(items, key=lambda r: (r[0], r[3])):
        text = images[image]
        seen = last.get((at_top, text))
        if not text:
            continue
        if seen and start - seen[1] <= JOIN_MS:
            seen[1] = max(seen[1], end)
        else:
            last[(at_top, text)] = [start, end, at_top, text]
            out.append(last[(at_top, text)])
    return tuple(tuple(line) for line in out)


# --- tracks -------------------------------------------------------------------


def _probe(video):
    """The English picture tracks that may be read, unread. ``[]`` when ffprobe fails."""
    from dubtitlerr.core import common, reftracks

    entries = "stream=index,codec_name:stream_tags=language,title:stream_disposition=forced"
    cmd = ["ffprobe", "-v", "error", "-select_streams", "s", "-show_entries", entries, "-of", "json", video]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=90)
        streams = json.loads(r.stdout or "{}").get("streams", [])
    except Exception as e:  # noqa: BLE001 - a failed probe means no picture tracks
        common.log(f"  picture subtitles: ffprobe failed ({type(e).__name__})")
        return []
    out = []
    for st in streams:
        lang = ((st.get("tags") or {}).get("language") or "").lower()
        title = common.stream_title(st)
        if st.get("codec_name") != CODEC or lang not in set(common.SUB_LANGS) | {"zxx"}:
            continue
        if common.is_our_track(title) or reftracks.dub_like_title(title):
            continue
        forced = bool((st.get("disposition") or {}).get("forced"))
        out.append(PictureTrack(st["index"], lang, title, forced or bool(common.SIGNS_TITLE.search(title or "")), None))
    return out


def signs_track(video):
    """The index of the first picture-based signs track, or None."""
    return next((t.index for t in _probe(video) if t.signs), None)


def _identity(video):
    st = os.stat(video)
    return [READER_VERSION, st.st_size, st.st_mtime_ns]


def _stored(video):
    from dubtitlerr.core import artifact_store

    try:
        doc = artifact_store.get_json(os.path.splitext(video)[0], KIND)
        if isinstance(doc, dict) and doc.get("file") == _identity(video):
            return {int(i): tuple(tuple(line) for line in lines) for i, lines in doc["tracks"].items()}
    except Exception as e:  # noqa: BLE001 - an unreadable copy only means reading the pictures again
        _log_once(f"  picture subtitles: stored text unreadable ({type(e).__name__})")
    return None


def _read_all(video, indices):
    """Every track's lines, from one pass over the file."""
    with tempfile.TemporaryDirectory() as td:
        cmd = ["ffmpeg", "-nostdin", "-y", "-v", "error", "-i", video]
        for index in indices:
            cmd += ["-map", f"0:{index}", "-c:s", "copy", os.path.join(td, f"{index}.sup")]
        subprocess.run(cmd, capture_output=True, stdin=subprocess.DEVNULL, timeout=EXTRACT_TIMEOUT, check=True)
        out = {}
        for index in indices:
            with open(os.path.join(td, f"{index}.sup"), "rb") as f:
                out[index] = read_sup(f.read())
        return out


def tracks(video, read=True):
    """The video's English picture tracks, read. ``read=False`` never starts a read: a track with no
    stored text comes back with ``lines=None``. Never raises."""
    from dubtitlerr.core import artifact_store
    from dubtitlerr.core.common import log

    found = _probe(video)
    if not found:
        return []
    lines = _stored(video)
    if lines is None and read:
        if not shutil.which("tesseract"):
            _log_once("  picture subtitles found but not read: tesseract is not installed")
        else:
            try:
                identity = _identity(video)
                lines = _read_all(video, [t.index for t in found])
                log(f"  picture subtitles read: {len(lines)} track(s), {sum(map(len, lines.values()))} lines")
                doc = {"file": identity, "tracks": {str(i): v for i, v in lines.items()}}
                artifact_store.put_text(os.path.splitext(video)[0], KIND, json.dumps(doc, ensure_ascii=False))
            except Exception as e:  # noqa: BLE001 - unread pictures leave the episode as it was before
                log(f"  WARNING: picture subtitles not read ({type(e).__name__})")
    lines = lines or {}
    return [replace(t, lines=lines.get(t.index)) for t in found]


def is_picture(video, index):
    """True when stream ``index`` is a picture track this module may read."""
    return index in {t.index for t in _probe(video)}


def to_subs(track):
    """``track`` as a pysubs2 file. A caption at the top of the picture keeps its place (``\\an8``)."""
    subs = pysubs2.SSAFile()
    for start, end, at_top, text in track.lines or ():
        event = pysubs2.SSAEvent(start=start, end=end)
        event.plaintext = text
        event.text = ("{\\an8}" if at_top else "") + event.text
        subs.events.append(event)
    return subs


def save(video, index, out):
    """Write picture track ``index`` to ``out`` as text. False when it is not one, or has no text."""
    if not is_picture(video, index):
        return False  # a text track that failed to extract must not start a read
    track = next((t for t in tracks(video) if t.index == index), None)
    if not track or not track.lines:
        return False
    to_subs(track).save(out)
    return True
