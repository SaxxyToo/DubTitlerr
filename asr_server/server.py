#!/usr/bin/env python3
"""WhisperX behind an OpenAI-compatible /v1/audio/transcriptions endpoint (#527).

One request at a time, verbose_json only. Each audio is cut at pauses in the speech, every piece
is transcribed with the request's ``prompt`` in front of it, and the words are timed by forced
alignment. Built with help of Claude (Anthropic).

Two things plain WhisperX does not return, and the pipeline needs:
  * a probability per word. Repair picks its lines from it. The decoder itself supplies it, given
    the same prompt; a word split into several tokens takes its lowest token, as the pipeline
    already does for whisper.cpp's token pieces.
  * the words of a piece the aligner cannot time. WhisperX returns that piece with no words; here
    they are kept and spread over the piece.

/v1/audio/speakers takes a whole episode and returns who speaks when, as numbered voices (#630).
"""

import argparse
import email.parser
import email.policy
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import threading
import warnings
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# pyannote (voice detection) reports each start and the length of each file to its maker unless told not to, and the
# model hub library counts downloads. Set before either is imported. Someone who wants them can still set them.
os.environ.setdefault("PYANNOTE_METRICS_ENABLED", "false")
os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
# pyannote warns, with pages of tracebacks, when it cannot read audio files itself. It never has to: it gets the samples.
warnings.filterwarnings("ignore", message=r"\s*torchcodec is not installed correctly")

RATE = 16000
MAX_BODY = 512 * 1024 * 1024


def form_fields(content_type, body):
    """{name: bytes} of a multipart/form-data body (last value wins)."""
    head = f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode()
    msg = email.parser.BytesParser(policy=email.policy.HTTP).parsebytes(head + body)
    if not msg.is_multipart():
        raise ValueError("expected multipart/form-data")
    out = {}
    for part in msg.iter_parts():
        name = part.get_param("name", header="content-disposition")
        if name:
            out[str(name)] = part.get_payload(decode=True) or b""
    return out


def token_words(pieces, probs):
    """Join token pieces into whitespace-separated words: [(word, lowest token probability)]."""
    out = []
    for piece, p in zip(pieces, probs, strict=False):
        if not piece:
            continue
        if piece[:1].isspace() or not out:
            out.append([piece.strip(), p])
        else:
            out[-1][0] += piece
            out[-1][1] = min(out[-1][1], p)
    return [(w, p) for w, p in out if w]


LOOP_PHRASE = 6  # words in the longest phrase that counts as one repeating
LOOP_TIMES = 8  # this many times in a row is the decoder stuck, not somebody repeating themselves


def looped(text):
    """How many words of ``text`` are one short phrase repeated over and over."""
    w = re.findall(r"[a-z0-9']+", text.lower())
    total = i = 0
    while i < len(w):
        best = 0
        for n in range(1, LOOP_PHRASE + 1):
            j = i + n
            while j + n <= len(w) and w[j : j + n] == w[i : i + n]:
                j += n
            if (j - i) // n >= LOOP_TIMES:
                best = max(best, j - i)
        total += best
        i += best or 1
    return total


def attach(words, scored, fallback):
    """A probability for each aligned word; the piece's own confidence where the words disagree."""
    same = len(words) == len(scored)
    for i, w in enumerate(words):
        w["probability"] = round(float(scored[i][1] if same else fallback), 4)
    return words


def spread(text, start, end):
    """Words of a piece the aligner could not time, spread evenly over it."""
    parts = text.split()
    step = (end - start) / max(1, len(parts))
    return [{"word": w, "start": start + i * step, "end": start + (i + 1) * step} for i, w in enumerate(parts)]


def fill_times(words, start, end):
    """Give untimed words (digits, symbols) the gap between their timed neighbours."""
    last = start
    for i, w in enumerate(words):
        if w.get("start") is None or w.get("end") is None:
            nxt = next((x["start"] for x in words[i + 1 :] if x.get("start") is not None), end)
            w["start"], w["end"] = last, max(last, min(nxt, last + 0.5))
        w["start"] = max(last, float(w["start"]))
        w["end"] = max(w["start"], float(w["end"]))
        last = w["end"]
    return words


# How a stuck piece is decoded again, in this order: (with the names, longest part in seconds). Each way alone brought
# back about as much on ten stuck stretches of the test episodes; the first is the quickest and was slightly ahead (#628).
# Who speaks when. transformers, which WhisperX brings, runs it. The revision is pinned: it is the one measured.
SPEAKERS = ("nvidia/Nemotron-3-Diarization", "52a432672732425e4c19765b9fec9b5810e6f4ba")

RETRIES = ((False, 30), (True, 10), (False, 10))


def _stuck(decoded):
    """Sorts results: fewest repeated words first, then most words. No text at all comes after any other."""
    texts = [p["text"] for p, _ in decoded]
    words = sum(len(t.split()) for t in texts)
    return (sum(map(looped, texts)) if words else math.inf, -words)


class Engine:
    def __init__(self, model, device, compute_type, batch, cache):
        import logging

        import torch
        import whisperx
        from whisperx.vads import Pyannote

        self.wx, self.device, self.batch = whisperx, device, batch
        logging.getLogger("whisperx").setLevel(logging.ERROR)  # its warnings quote the transcript
        vad = Pyannote(torch.device(device), token=None, chunk_size=30, vad_onset=0.5, vad_offset=0.363)
        self.asr = whisperx.load_model(
            model, device, compute_type=compute_type, language="en", vad_model=vad, download_root=cache
        )
        self.align, self.meta = whisperx.load_align_model("en", device, model_dir=cache)
        self.scored = []
        self.voices = None  # loaded by the first request for speakers
        self._hook(self.asr.model)

    def _hook(self, m):
        """Keep the encoder output of each batch and ask the decoder how sure it was of each token."""
        encode, generate = m.encode, m.generate_segment_batched

        def keep(features):
            m._kept = encode(features)
            return m._kept

        def scored(features, tokenizer, options, **kw):
            out = generate(features, tokenizer, options, **kw)
            lead = list(tokenizer.sot_sequence)
            if options.initial_prompt:
                lead = m.get_prompt(tokenizer, tokenizer.encode(" " + options.initial_prompt.strip()), without_timestamps=True)
            # A looping piece runs to the decoder's limit; the prompt and end token must still fit.
            room = m.max_length - len(lead) - 4
            res = m.model.align(m._kept, lead, [list(t)[:room] for t in out["tokens"]], features.shape[-1] // 2)
            for toks, r in zip(out["tokens"], res, strict=True):
                pieces, groups = tokenizer.split_to_word_tokens(list(toks) + [tokenizer.eot])
                sure = list(r.text_token_probs)
                sure += [min(sure, default=0.0)] * (len(toks) - len(sure))
                probs, at = [], 0
                for g in groups[:-1]:
                    probs.append(min(sure[at : at + len(g)], default=0.0))
                    at += len(g)
                self.scored.append(token_words(pieces[:-1], probs))
            m._kept = None
            return out

        m.encode, m.generate_segment_batched = keep, scored

    def _decode(self, audio, prompt, seconds=30):
        """[(piece, its scored words)] of ``audio``, in pieces of at most ``seconds``."""
        self.asr.options.initial_prompt = prompt or None
        self.scored = []
        pieces = self.asr.transcribe(audio, batch_size=self.batch, chunk_size=seconds)["segments"]
        if len(pieces) != len(self.scored):
            raise RuntimeError(f"{len(pieces)} pieces but {len(self.scored)} scored")
        return list(zip(pieces, self.scored, strict=True))

    def _again(self, audio, prompt, piece, scored):
        """A piece where the decoder got stuck repeating, decoded other ways: the first that is not stuck, else the
        least stuck. The repeats stand where speech was, and WhisperX itself never tries again (#628)."""
        a, b = float(piece["start"]), float(piece["end"])
        part = audio[int(a * RATE) : int(b * RATE)]
        best = [(piece, scored)]
        for words, seconds in RETRIES:
            new = self._decode(part, prompt if words else "", seconds)
            new = [({**p, "start": float(p["start"]) + a, "end": float(p["end"]) + a}, s) for p, s in new]
            if _stuck(new) < _stuck(best):
                best = new
            if not _stuck(best)[0]:
                break
        return best

    def transcribe(self, path, prompt):
        audio = self.wx.load_audio(path)
        decoded = self._decode(audio, prompt)
        segs, stats = [], {"pieces": len(decoded), "unaligned": 0, "unscored": 0, "looped": 0}
        unstuck = []
        for piece, scored in decoded:
            if looped(piece["text"]):
                stats["looped"] += 1
                unstuck += self._again(audio, prompt, piece, scored)
            else:
                unstuck.append((piece, scored))
        for piece, scored in unstuck:
            text = piece["text"].strip()
            if not text:
                continue
            a, b, conf = float(piece["start"]), float(piece["end"]), min(1.0, math.exp(piece["avg_logprob"]))
            timed = self.wx.align([dict(piece)], self.align, self.meta, audio, self.device)["segments"]
            rows = [(s["text"].strip(), [dict(w) for w in s.get("words") or []]) for s in timed]
            if sum(len(ws) for _, ws in rows) != len(text.split()):
                stats["unaligned"] += 1
                rows = [(text, spread(text, a, b))]
            flat = fill_times([w for _, ws in rows for w in ws], a, b)
            stats["unscored"] += len(flat) != len(scored)
            attach(flat, scored, conf)
            for t, ws in rows:
                if ws:
                    logs = [math.log(max(w["probability"], 1e-4)) for w in ws]
                    segs.append((t, ws, sum(logs) / len(logs)))
        out = [
            {
                "id": i,
                "start": round(ws[0]["start"], 3),
                "end": round(ws[-1]["end"], 3),
                "text": " " + t,
                "avg_logprob": round(lp, 4),
                "no_speech_prob": 0.0,  # turbo gives no usable value on any backend
                "words": [
                    {
                        "word": " " + w["word"],
                        "start": round(w["start"], 3),
                        "end": round(w["end"], 3),
                        "probability": w["probability"],
                    }
                    for w in ws
                ],
            }
            for i, (t, ws, lp) in enumerate(segs)
        ]
        print("pieces {pieces} unaligned {unaligned} unscored {unscored} looped {looped}".format(**stats), flush=True)
        return {
            "task": "transcribe",
            "language": "en",
            "duration": len(audio) / RATE,
            "text": "".join(s["text"] for s in out),
            "segments": out,
        }

    def speakers(self, path):
        """[{start, end, voice}] of the whole audio. ``voice`` is a number, good only for telling neighbours apart."""
        import torch
        from transformers import AutoModelForAudioFrameClassification, AutoProcessor

        if self.voices is None:
            name, revision = SPEAKERS
            model = AutoModelForAudioFrameClassification.from_pretrained(
                name, revision=revision, token=False, dtype=torch.float32
            )
            self.voices = AutoProcessor.from_pretrained(name, revision=revision, token=False), model.to(self.device).eval()
        processor, model = self.voices
        given = processor(self.wx.load_audio(path), sampling_rate=RATE).to(self.device, dtype=torch.float32)
        with torch.inference_mode():
            logits = model(**given).logits
        found = processor.extract_speaker_dict(logits, given.get("attention_mask"))[0]
        turns = [
            {"start": round(float(t["Start"]), 2), "end": round(float(t["End"]), 2), "voice": int(t["Speaker"])} for t in found
        ]
        if self.device == "cuda":
            torch.cuda.empty_cache()  # the next transcription needs the room
        print(f"speakers: {len(turns)} turns", flush=True)
        return {"speakers": sorted(turns, key=lambda t: t["start"])}


def handler(engine):
    lock = threading.Lock()

    class H(BaseHTTPRequestHandler):
        def _send(self, code, doc):
            raw = json.dumps(doc).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            self._send(200, {"status": "ok", "speakers": True}) if self.path in ("/", "/health") else self._send(
                404, {"error": "not found"}
            )

        def do_POST(self):
            path = self.path.rstrip("/")
            if path not in ("/v1/audio/transcriptions", "/v1/audio/speakers"):
                return self._send(404, {"error": "not found"})
            try:
                size = int(self.headers.get("Content-Length") or 0)
                if not 0 < size <= MAX_BODY:
                    return self._send(413, {"error": "bad body size"})
                f = form_fields(self.headers.get("Content-Type", ""), self.rfile.read(size))
                if not f.get("file"):
                    return self._send(400, {"error": "no file"})
            except ValueError as e:
                return self._send(400, {"error": str(e)})
            try:
                with tempfile.NamedTemporaryFile(suffix=".audio") as t, lock:
                    t.write(f["file"])
                    t.flush()
                    if path == "/v1/audio/speakers":
                        doc = engine.speakers(t.name)
                    else:
                        doc = engine.transcribe(t.name, f.get("prompt", b"").decode("utf-8", "replace").strip())
            except subprocess.CalledProcessError:
                return self._send(400, {"error": "unreadable audio"})
            except Exception as e:  # noqa: BLE001 - the client retries a 500; the server stays up
                print(f"{path} failed: {type(e).__name__}: {str(e)[:200]}", file=sys.stderr, flush=True)
                return self._send(500, {"error": type(e).__name__})
            self._send(200, doc)

        def log_message(self, *a):
            pass

    return H


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8178)
    p.add_argument("--model", default="large-v3-turbo")
    p.add_argument("--device", default="cuda")
    p.add_argument("--compute-type", help="default: int8_float16 on a graphics card, int8 without one")
    p.add_argument("--batch", type=int, default=4)
    p.add_argument("--cache", help="folder for the downloaded models")
    a = p.parse_args()
    a.compute_type = a.compute_type or ("int8" if a.device == "cpu" else "int8_float16")
    engine = Engine(a.model, a.device, a.compute_type, a.batch, a.cache)
    print("ready", flush=True)
    ThreadingHTTPServer((a.host, a.port), handler(engine)).serve_forever()


if __name__ == "__main__":
    main()
