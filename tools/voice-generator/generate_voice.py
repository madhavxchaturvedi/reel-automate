"""
voice-generator: turns a day's script.json into the reel's voice track with Gemini TTS. See README.md.

    python tools/voice-generator/generate_voice.py [--date YYYY-MM-DD | --script FILE] [--config FILE] [--model NAME] [--new]

Writes next to the script:
  voice.raw.wav  what Gemini returned (1x), kept so a speed or loudness change doesn't need a new ~3 minute call
  voice.wav      the final track: sped up (pitch kept) and loudness-normalised
  voice.json     model, voice per character, durations, and a hash of the lines the raw audio was made from
The whole dialogue is one multi-speaker request, so the two characters react to each other; every character always
gets the same voice and notes from the config. When voice.raw.wav was made from the same lines and voices it is reused
(only the ffmpeg step runs again) unless --new is given.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import io
import json
import math
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import tomllib
import urllib.error
import urllib.request
import wave
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_CONFIG = Path(__file__).resolve().parent / "config.toml"
SECTION = "voice"  # this tool's table in the master config and the mode files

def load_config(path: Path, section: str = SECTION) -> dict:
    """This tool's own config (complete: the tool runs and is configured on its own), then the master config's
    [<section>] (config.toml at the repo root, or $VG_MASTER) and the run mode's [<section>] ($VG_MODE_FILE, set by
    run.py) on top. A path in an overlay is relative to that overlay file."""
    cfg = tomllib.loads(path.read_text(encoding="utf-8"))
    root = Path(__file__).resolve().parents[2]
    for f in (os.environ.get("VG_MASTER") or root / "config.toml", os.environ.get("VG_MODE_FILE"), os.environ.get("VG_SET_FILE")):
        if f and Path(f).is_file():
            over = tomllib.loads(Path(f).read_text(encoding="utf-8")).get(section)
            if over:
                _merge(cfg, over, Path(f).resolve().parent, section)
    return cfg


def _merge(dst: dict, src: dict, src_dir: Path, where: str) -> None:
    for k, v in src.items():
        if k not in dst:
            print(f"config: {where}.{k} is not in the tool's own config.toml; add it there too", file=sys.stderr)
        if isinstance(v, dict) and isinstance(dst.get(k), dict):
            _merge(dst[k], v, src_dir, f"{where}.{k}")
            continue
        is_path = where.endswith(".paths") or k.endswith(("_dir", "_file")) or k in ("env_files", "file")
        if is_path and isinstance(v, str) and v and not Path(v).is_absolute():
            v = str((src_dir / v).resolve())
        elif is_path and isinstance(v, list):
            v = [str((src_dir / x).resolve()) if isinstance(x, str) and not Path(x).is_absolute() else x for x in v]
        dst[k] = v

API = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"


def load_env_files(files: list[Path]) -> None:
    for f in files:
        if not f.exists():
            continue
        for line in f.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


# ---- request ----

def cast_of(script: dict, cfg: dict) -> dict[str, dict]:
    """Speaker id -> its config entry, in the order they first speak."""
    out = {}
    for ln in script["lines"]:
        sid = ln["speaker"]
        if sid in out:
            continue
        c = cfg["characters"].get(sid)
        if not c:
            sys.exit(f"no voice for character {sid!r}: add [characters.{sid}] to the config")
        out[sid] = c
    if len({c["voice"] for c in out.values()}) < len(out):
        sys.exit("two characters in this script share a voice; give each its own in the config")
    return out


def pitch_warnings(cast: dict, cfg: dict, base: Path) -> list[str]:
    """Two voices too close in pitch sound like one person (2026-10-30: Puck 121 Hz vs Gacrux 122 Hz)."""
    a = cfg.get("audition", {})
    f = (base / a.get("results", "voice-pitch.json")).resolve()
    if not f.exists():
        return []
    hz = {v: s["median_hz"] for v, s in json.loads(f.read_text(encoding="utf-8")).items()}
    out, items = [], list(cast.values())
    for i in range(len(items)):
        for j in range(i + 1, len(items)):
            x, y = hz.get(items[i]["voice"]), hz.get(items[j]["voice"])
            if not x or not y:
                if "-" not in items[i]["voice"] and "-" not in items[j]["voice"]:
                    out.append(f"{items[i]['voice']} or {items[j]['voice']} has no pitch in voice-pitch.json; run audition.py")
                continue
            gap = abs(12 * math.log2(x / y))
            if gap < a.get("min_gap_semitones", 3):
                out.append(f"{items[i]['label']} ({items[i]['voice']}, {x:.0f} Hz) and {items[j]['label']} ({items[j]['voice']}, {y:.0f} Hz) "
                           f"are only {gap:.1f} semitones apart; they will sound alike")
    return out


def build_prompt(script: dict, cast: dict, cfg: dict) -> str:
    v = cfg["voice"]
    notes = [v["direction"]] + [c["notes"] for c in cast.values()]
    shocked = [f'"{ln.get("tts_text") or ln["text"]}"' for ln in script["lines"] if ln.get("expression") == "shocked"]
    if shocked and v.get("shocked"):
        notes.append(v["shocked"].format(lines=", ".join(shocked)))
    # each line's own delivery from the script ("Bunty (nervous, quiet): ..."), so the energy moves line by line
    delivered = [
        f'{cast[ln["speaker"]]["label"]}, "{ln.get("tts_text") or ln["text"]}": {ln["delivery"]}'
        for ln in script["lines"]
        if ln.get("delivery") and not cast[ln["speaker"]].get("ignore_delivery")
    ]
    if delivered and v.get("delivery"):
        notes.append(v["delivery"] + "\n" + "\n".join(delivered))
    transcript = [
        ln.get("tts_text") or ln["text"] if len(cast) == 1 else f"{cast[ln['speaker']]['label']}: {ln.get('tts_text') or ln['text']}"
        for ln in script["lines"]
    ]
    return "\n".join(notes) + "\n\n" + "\n".join(transcript)


def per_line(model: str, cfg: dict | None) -> bool:
    """The gemini-3.x TTS models take one part per line (speaker in speechMetadata, style as an inline [tag]) and
    reject director notes; gemini-2.5 takes the whole transcript with notes as one text. A newer generation found by
    resolve_models (gemini-4...) is assumed to work like 3.x."""
    pats = (cfg or {}).get("tts", {}).get("per_line_models", ["gemini-3"])
    return any(model.startswith(p) for p in pats) or not model.startswith(("gemini-2", "gemini-1"))


GEMINI_TTS = re.compile(r"^gemini-(\d+(?:\.\d+)?)-flash(-lite)?(?:-preview)?-tts(?:-preview)?$")


def resolve_models(models: list[str], key: str, cfg: dict, log, specs: dict | None = None, trail: list | None = None) -> list[str]:
    """Meant to run for years untouched (user, 2026-11-04), while Google retires models: configured TTS models no longer
    listed are dropped, and up to tts.discover_newer flash TTS models newer than the newest configured one are added at
    the end. If the listing fails, the configured list is used as is. specs gets model -> specs (for the report),
    trail a {model, outcome} for each dropped model."""
    try:
        names, token = {}, ""
        while True:
            req = urllib.request.Request(
                "https://generativelanguage.googleapis.com/v1beta/models?pageSize=1000" + (f"&pageToken={token}" if token else ""),
                headers={"x-goog-api-key": key, "User-Agent": "video-generator/1.0 (voice-generator)"})
            data = with_deadline(lambda: json.loads(urllib.request.urlopen(req, timeout=30).read().decode("utf-8")), 40)
            names |= {m["name"].split("/")[-1]: {"provider": "Google Gemini", "name": m.get("displayName"), "version": m.get("version"),
                                                  "input_tokens": m.get("inputTokenLimit"), "output_tokens": m.get("outputTokenLimit")}
                      for m in data.get("models", []) if "generateContent" in m.get("supportedGenerationMethods", [])}
            token = data.get("nextPageToken")
            if not token:
                break
    except Exception as e:
        log(f"model list failed ({e!r}"[:150] + "); using the configured TTS models")
        return models
    if specs is not None:
        specs.update({n: {k: v for k, v in s.items() if v is not None} for n, s in names.items()})
    out = [m for m in models if m in names]
    for m in models:
        if m not in names:
            log(f"{m}: no longer offered, skipped (update the config)")
            if trail is not None:
                trail.append({"model": m, "outcome": "no longer offered by the provider"})
    version = lambda n: (tuple(int(x) for x in GEMINI_TTS.match(n).group(1).split(".")), not GEMINI_TTS.match(n).group(2))  # noqa: E731
    newest = max((version(m) for m in models if GEMINI_TTS.match(m)), default=((0,), False))
    newer = sorted((n for n in names if GEMINI_TTS.match(n) and n not in out and version(n) > newest),
                   key=version, reverse=True)[: cfg["tts"].get("discover_newer", 2)]
    if newer:
        log(f"newer TTS models found, added as fallbacks: {', '.join(newer)}")
    return out + newer


def style_for_line(ln: dict, char_cfg: dict, cfg: dict) -> str:
    """Short delivery direction for speechMetadata.style (gemini-3.8-flash-tts).
    Never shifts Bhau (ignore_delivery=true) into a brighter/higher tone on '(calm)'."""
    base = char_cfg.get("style") or re.sub(r"[\[\]]", "", char_cfg.get("tag", "")).strip()
    if ln.get("expression") == "shocked":
        return char_cfg.get("shocked_style") or (f"{base}, shocked" if base else "shocked")
    if ln.get("delivery") and not char_cfg.get("ignore_delivery"):
        return f"{base}, {ln['delivery']}" if base else ln["delivery"]
    return base


def to_devanagari_lines(lines: list[dict], key: str, cache_path: Path, log) -> list[str]:
    """Transliterates Hindi words to Devanagari while keeping English words/acronyms in English."""
    texts = [ln["text"] for ln in lines]
    digest = hashlib.sha256(json.dumps(texts, ensure_ascii=False).encode("utf-8")).hexdigest()[:16]
    if cache_path.is_file():
        try:
            cached = json.loads(cache_path.read_text(encoding="utf-8"))
            if cached.get("hash") == digest and len(cached.get("lines", [])) == len(texts):
                return cached["lines"]
        except (ValueError, KeyError):
            pass
    prompt = (
        "Convert each Hinglish line below for Indian Hindi-English TTS:\n"
        "- Write Hindi words in natural Devanagari (e.g. 'bhava' -> 'भावा', 'solah' -> 'सोलह', 'jam rahi' -> 'जम रही').\n"
        "- Keep English words, tech terms, and acronyms in English Roman script (e.g. AC, WiFi, HTTPS, 5G, iPhone, Ping, GG, FPS, remote, phone, fridge, cells, bro, lobby, clutch).\n"
        "- Preserve punctuation and exact word count/order. Return ONLY a JSON array of strings matching the input length.\n\n"
        + json.dumps(texts, ensure_ascii=False)
    )
    for model in ("gemini-3.5-flash", "gemini-3.5-flash-lite"):
        try:
            req = urllib.request.Request(
                API.format(model=model),
                data=json.dumps({
                    "contents": [{"parts": [{"text": prompt}]}],
                    "generationConfig": {"temperature": 0.1, "responseMimeType": "application/json"},
                }).encode("utf-8"),
                method="POST",
                headers={"Content-Type": "application/json", "x-goog-api-key": key},
            )
            data = with_deadline(lambda: json.loads(urllib.request.urlopen(req, timeout=45).read().decode("utf-8")), 45)
            out = json.loads(data["candidates"][0]["content"]["parts"][0]["text"])
            if isinstance(out, list) and len(out) == len(texts):
                cache_path.write_text(json.dumps({"hash": digest, "lines": out}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                log(f"transliterated {len(out)} lines to Devanagari-mixed TTS text via {model}")
                return [str(x) for x in out]
        except Exception as e:
            log(f"devanagari transliteration ({model}) failed: {e!r}"[:140])
    return texts


def call_tts(model: str, key: str, prompt: str, cast: dict, timeout: int, lines: list[tuple[str, str, str]] | None = None,
             cfg: dict | None = None) -> bytes:
    """Returns 16-bit mono PCM at 24 kHz. Raises ValueError when the reply has no audio.
    lines: [(label, style, verbatim_text)] for per-line models (gemini-3.8-flash-tts)."""
    solo = len(cast) == 1  # one voice: a plain single-speaker request, so the model can't swap voices (2026-12-12)
    use_per_line = per_line(model, cfg)
    voice_of = lambda c: c["voice"] if use_per_line else (c.get("fallback_voice") or c["voice"])
    if use_per_line and lines:
        parts_payload = []
        for s, st_dir, txt in lines:
            meta: dict[str, str] = {} if solo else {"speaker": s}
            if st_dir:
                meta["style"] = st_dir
            parts_payload.append({"text": txt, **({"speechMetadata": meta} if meta else {})})
        contents = [{"role": "user", "parts": parts_payload}]
    else:
        contents = [{"parts": [{"text": prompt}]}]
    if solo:
        speech = {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": voice_of(next(iter(cast.values())))}}}
    else:
        speech = {"multiSpeakerVoiceConfig": {"speakerVoiceConfigs": [
            {"speaker": c["label"], "voiceConfig": {"prebuiltVoiceConfig": {"voiceName": voice_of(c)}}} for c in cast.values()
        ]}}
    body = {
        "contents": contents,
        "generationConfig": {"responseModalities": ["AUDIO"], "speechConfig": speech},
    }
    req = urllib.request.Request(
        API.format(model=model), data=json.dumps(body).encode("utf-8"), method="POST",
        headers={"Content-Type": "application/json", "x-goog-api-key": key, "User-Agent": "video-generator/1.0 (voice-generator)"},
    )
    data = with_deadline(lambda: json.loads(urllib.request.urlopen(req, timeout=timeout).read().decode("utf-8")), timeout)
    cand = (data.get("candidates") or [{}])[0]
    parts = (cand.get("content") or {}).get("parts") or []
    audio = [p["inlineData"] for p in parts if "inlineData" in p]
    if not audio:  # happens now and then (2026-10-29); a retry fixes it
        raise ValueError(f"no audio in the reply (finishReason={cand.get('finishReason')}, feedback={data.get('promptFeedback')})")
    raw = b"".join(base64.b64decode(a["data"]) for a in audio)
    if "wav" in audio[0].get("mimeType", "").lower() or raw[:4] == b"RIFF":
        with wave.open(io.BytesIO(raw)) as w:
            rate, ch, width = w.getframerate(), w.getnchannels(), w.getsampwidth()
            raw = w.readframes(w.getnframes())
        if (rate, ch, width) != (24000, 1, 2):
            raw = to_pcm24k(raw, rate, ch, width)
    return raw


def to_pcm24k(raw: bytes, rate: int, ch: int, width: int) -> bytes:
    """Any wav payload -> 16-bit mono 24 kHz, so every model's audio fits the same pipeline."""
    import subprocess as sp
    fmt = {1: "u8", 2: "s16le", 4: "s32le"}[width]
    r = sp.run(["ffmpeg", "-v", "error", "-f", fmt, "-ar", str(rate), "-ac", str(ch), "-i", "-", "-f", "s16le", "-ar", "24000", "-ac", "1", "-"],
               input=raw, capture_output=True)
    if r.returncode != 0:
        raise ValueError(f"could not convert {rate} Hz / {ch} ch audio: {r.stderr[:200]!r}")
    return r.stdout


def with_deadline(fn, seconds: float):
    """urlopen's timeout is per socket read, so a slow trickle can run far past it (Gemini calls hung 10+ min on
    2026-10-29). This caps the whole call; one that runs over is left in a daemon thread."""
    box: dict = {}

    def run():
        try:
            box["value"] = fn()
        except BaseException as e:  # handed to the caller below
            box["error"] = e

    t = threading.Thread(target=run, daemon=True)
    t.start()
    t.join(seconds)
    if t.is_alive():
        raise TimeoutError(f"no reply within {seconds} s")
    if "error" in box:
        raise box["error"]
    return box["value"]


def heartbeat(stop: threading.Event, log, label: str) -> None:
    start = time.time()
    while not stop.wait(30):
        log(f"{label}: still waiting, {time.time() - start:.0f} s")


def two_speaker_parts(lines: list[dict], apart: list | None = None, isolate: set[str] | None = None) -> list[list[dict]]:
    """Runs of consecutive lines with at most two speakers each, in order.
    isolate: speakers (e.g. bhau) kept in their own segments so they keep 1.0x speed and beat pauses."""
    pairs = {frozenset(p) for p in (apart or [])}
    iso = isolate or set()
    parts: list[list[dict]] = []
    for ln in lines:
        spk = ln["speaker"]
        if parts and spk not in iso and not ({x["speaker"] for x in parts[-1]} & iso):
            both = {x["speaker"] for x in parts[-1]} | {spk}
            if len(both) <= 2 and frozenset(both) not in pairs:
                parts[-1].append(ln)
                continue
        elif parts and spk in iso and {x["speaker"] for x in parts[-1]} == {spk}:
            parts[-1].append(ln)
            continue
        parts.append([ln])
    return parts


def generate(script: dict, cast: dict, cfg: dict, key: str, models: list[str], log, trail: list | None = None,
             solo: list | None = None, segments_out: list[dict] | None = None) -> tuple[bytes, str]:
    """trail gets one {model, outcome} per model tried (why it was passed over, or 'used'), for the report. solo gets the
    1-based numbers of the lines made in a single-voice request: those can't be in another character's voice."""
    trail = [] if trail is None else trail
    solo = [] if solo is None else solo
    isolate = set(cfg["voice"].get("no_speedup_speakers", []))
    need_split = len(cast) > 2 or bool(set(cast) & isolate)
    if need_split:
        parts = two_speaker_parts(script["lines"], cfg["voice"].get("apart"), isolate=isolate)
        if len(parts) > 1:
            number = {id(ln): i for i, ln in enumerate(script["lines"], 1)}
            log(f"{len(cast)} speakers: making the voice in {len(parts)} parts (isolating {', '.join(sorted(isolate)) or 'none'})")
            pcm, model = b"", ""
            banter_gap = cfg["voice"].get("banter_gap", 0.06)
            beat_gap = cfg["voice"].get("beat_gap", 0.28)
            beat_spks = set(cfg["voice"].get("beat_speakers", []))
            for k, part in enumerate(parts, 1):
                sub = {**script, "lines": part}
                sub_cast = {sid: c for sid, c in cast.items() if sid in {ln["speaker"] for ln in part}}
                log(f"part {k}/{len(parts)}: {len(part)} lines, " + " + ".join(c["label"] for c in sub_cast.values()))
                audio, model = generate(sub, sub_cast, cfg, key, models, log, trail)
                if len(sub_cast) == 1:
                    solo += [number[id(ln)] for ln in part]
                gap_before = 0.0 if k == 1 else (beat_gap if part[0]["speaker"] in beat_spks else banter_gap)
                pause = b"\x00\x00" * int(24000 * gap_before)
                if segments_out is not None:
                    segments_out.append({
                        "speakers": sorted(sub_cast),
                        "words": sum(len(ln["text"].split()) for ln in part),
                        "gap_before": gap_before,
                        "pcm": audio,
                    })
                pcm += pause + audio
            return pcm, model
    t = cfg["tts"]
    prompt = build_prompt(script, cast, cfg)
    words = sum(len(ln["text"].split()) for ln in script["lines"])
    # Verbatim text + speechMetadata.style for gemini-3.8-flash-tts (never inject acting notes into text)
    tagged = [
        (cast[ln["speaker"]]["label"], style_for_line(ln, cast[ln["speaker"]], cfg), ln.get("tts_text") or ln["text"])
        for ln in script["lines"]
    ]
    for model in models:
        outcome = ""  # why this model was passed over; the last reason wins
        for attempt in range(1, t["attempts"] + 1):
            label = f"{model} attempt {attempt}"
            log(f"{label}: asking for {words} words (usually ~3 min)")
            stop = threading.Event()
            threading.Thread(target=heartbeat, args=(stop, log, label), daemon=True).start()
            started = time.time()
            try:
                pcm = call_tts(model, key, prompt, cast, t["timeout_seconds"], tagged, cfg)
            except urllib.error.HTTPError as e:
                detail = e.read()[:2000].decode("utf-8", "replace")
                log(f"{label}: HTTP {e.code} {detail.strip()}")
                outcome = {404: "not found (HTTP 404): retired or not open to this key", 429: "rate limited (HTTP 429)",
                           500: "server error (HTTP 500) after retries", 503: "overloaded (HTTP 503) after retries"}.get(e.code, f"HTTP {e.code}")
                if e.code == 429 and re.search(r"PerDay|per day|\"limit\"\s*:\s*0|\"quotaValue\"\s*:\s*\"0\"", detail, re.I):
                    log(f"{label}: daily/zero quota exhausted, aborting retries for {model}")
                    outcome = "free daily quota used up (HTTP 429)"
                    break
                if e.code in (429, 500, 503) and attempt < t["attempts"]:
                    time.sleep(20 * attempt)
                    continue
                break  # 404 (no such model), 400, or out of retries: next model
            except Exception as e:  # no audio, dropped connections, timeouts
                log(f"{label}: failed: {e!r}"[:300])
                outcome = "no audio in the reply" if isinstance(e, ValueError) else f"failed: {type(e).__name__}"
                time.sleep(5)
                continue
            finally:
                stop.set()
            seconds = len(pcm) / 48000
            wps = words / seconds if seconds else 0
            # a line of a few words ("Ruko! Phir se.") is mostly breath and pause, so only the upper limit holds there
            low = t["min_words_per_second"] if words >= t.get("short_words", 6) else 0
            if not (low <= wps <= t["max_words_per_second"]):
                log(f"{label}: {seconds:.1f} s for {words} words ({wps:.1f}/s) looks cut off or garbled, retrying")
                outcome = "audio cut off or garbled"
                continue
            # 2026-12-14: Gemini ad-libbed past the line. "Bas aise hi. Likh liya." (5 words, under short_words, so no
            # lower limit) came back with ~19 s of an invented scene after it, and a 7-word line with ~3 s of extra
            # Hindi; both were posted. Speech (pauses cut as finish_audio cuts them) longer than the words can take
            # means words that aren't in the script. The slowest good line in 15 takes was words/1.5 + 0.2 s.
            speech = speech_seconds(pcm, cfg["voice"])
            most = words / t["min_words_per_second"] + t.get("extra_speech_slack", 1.5)
            if speech > most:
                log(f"{label}: {speech:.1f} s of speech for {words} words (at most {most:.1f}): words not in the script, retrying")
                outcome = "spoke words not in the script"
                continue
            log(f"{label}: ok, {seconds:.1f} s of audio in {time.time() - started:.0f} s")
            trail.append({"model": model, "outcome": f"used (attempt {attempt})"})
            return pcm, model
        trail.append({"model": model, "outcome": outcome or "out of attempts"})
    sys.exit("no model returned usable audio")


# ---- files ----

def write_wav(path: Path, pcm: bytes, rate: int = 24000) -> None:
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)


def speech_seconds(pcm: bytes, v: dict, rate: int = 24000) -> float:
    """Seconds of 16-bit mono PCM once pauses longer than max_gap are cut to max_gap, as finish_audio cuts them
    (quiet = 20 ms windows below gap_threshold_db)."""
    import numpy as np  # only here: the rest of the tool runs without it
    x = np.frombuffer(pcm[: len(pcm) // 2 * 2], dtype=np.int16).astype(np.float32) / 32768.0
    win = int(rate * 0.02)
    if len(x) < win:
        return len(x) / rate
    fr = x[: len(x) // win * win].reshape(-1, win)
    quiet = 20 * np.log10(np.sqrt((fr ** 2).mean(axis=1)) + 1e-9) < v.get("gap_threshold_db", -35)
    gap = v.get("max_gap") or 0.0
    total, run = 0.0, 0
    for q in list(quiet) + [False]:
        if q:
            run += 1
            continue
        total += min(run * 0.02, gap) if gap else run * 0.02
        run = 0
    return total + (~quiet).sum() * 0.02


def wav_seconds(path: Path) -> float:
    with wave.open(str(path)) as w:
        return w.getnframes() / w.getframerate()


def find_ffmpeg(configured: str) -> str:
    path = configured or shutil.which("ffmpeg")
    if not path or (not Path(path).exists() and not shutil.which(path)):
        sys.exit("ffmpeg not found. Install FFmpeg (Windows: winget install --id Gyan.FFmpeg -e) and open a new terminal, or set paths.ffmpeg.")
    return path


def pick_speed(v: dict, words: int, raw_seconds: float) -> float:
    """The speed-up that lands the voice at target_wps words per second, within [min_speed, max_speed]; the fixed
    `speed` when no target is set. Models talk at different rates (2026-10-30: gemini-3.8-flash-tts read 141 words in
    72 s, 2.5 in ~54 s), so a fixed 1.25x made the 3.8 reel 58 s and slow."""
    target = v.get("target_wps")
    if not target or not words or raw_seconds <= 0:
        return v["speed"]
    return round(min(v.get("max_speed", 1.6), max(v.get("min_speed", 1.15), target / (words / raw_seconds))), 3)


def finish_segments(ffmpeg: str, segments: list[dict], folder: Path, out: Path, v: dict) -> float:
    """Process each speaker segment with beat-aware gaps & per-speaker speed (1.0x for no_speedup_speakers),
    then join and loudnorm once to -14 LUFS at sample_rate."""
    no_speed = set(v.get("no_speedup_speakers", []))
    banter_gap = v.get("banter_gap", 0.06)
    thresh = v.get("gap_threshold_db", -35)
    # Compute shared speed-up across normal (non-Bhau) segments
    normal_words = sum(s["words"] for s in segments if not (set(s["speakers"]) & no_speed))
    normal_secs = sum(len(s["pcm"]) / 48000 for s in segments if not (set(s["speakers"]) & no_speed))
    fast_speed = pick_speed(v, normal_words, normal_secs) if normal_words and normal_secs > 0 else 1.0

    tmp_files: list[Path] = []
    concat_parts: list[str] = []
    try:
        for idx, seg in enumerate(segments):
            seg_raw = folder / f"_seg_{idx}.raw.wav"
            seg_proc = folder / f"_seg_{idx}.wav"
            write_wav(seg_raw, seg["pcm"])
            tmp_files += [seg_raw, seg_proc]
            is_slow = bool(set(seg["speakers"]) & no_speed)
            spd = 1.0 if is_slow else fast_speed
            gap = v.get("max_gap", 0.12) if is_slow else banter_gap
            af = [
                f"silenceremove=start_periods=1:start_duration=0.02:start_threshold={thresh}dB:"
                f"stop_periods=-1:stop_duration={gap}:stop_threshold={thresh}dB:stop_silence={gap}:detection=rms:window=0.02",
                "areverse",
                f"silenceremove=start_periods=1:start_duration=0.02:start_threshold={thresh}dB",
                "areverse",
            ]
            if spd != 1.0:
                af.append(f"atempo={spd}")
            r = subprocess.run(
                [ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-i", str(seg_raw), "-af", ",".join(af),
                 "-ar", str(v["sample_rate"]), "-ac", "1", "-c:a", "pcm_s16le", str(seg_proc)],
                capture_output=True, text=True,
            )
            if r.returncode != 0:
                sys.exit(f"ffmpeg segment failed: {r.stderr.strip()[:400]}")
            if idx > 0 and seg.get("gap_before", 0) > 0:
                gap_wav = folder / f"_seg_gap_{idx}.wav"
                tmp_files.append(gap_wav)
                with wave.open(str(gap_wav), "wb") as gw:
                    gw.setnchannels(1)
                    gw.setsampwidth(2)
                    gw.setframerate(v["sample_rate"])
                    gw.writeframes(b"\x00\x00" * int(v["sample_rate"] * seg["gap_before"]))
                concat_parts.append(f"file '{gap_wav.name}'\n")
            concat_parts.append(f"file '{seg_proc.name}'\n")

        list_file = folder / "_seg_concat.txt"
        joined = folder / "_seg_joined.wav"
        tmp_files += [list_file, joined]
        list_file.write_text("".join(concat_parts), encoding="utf-8")
        r = subprocess.run(
            [ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(list_file), "-c", "copy", str(joined)],
            capture_output=True, text=True,
        )
        if r.returncode != 0:
            sys.exit(f"ffmpeg concat failed: {r.stderr.strip()[:400]}")
        part = out.with_suffix(".part.wav")
        target_i = float(v["loudness_lufs"]) + 0.6 if v.get("loudness_lufs") else 0
        af_norm = [f"loudnorm=I={target_i}:TP=-1.5:LRA=11"] if target_i else []
        cmd = [ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-i", str(joined)]
        if af_norm:
            cmd += ["-af", ",".join(af_norm)]
        cmd += ["-ar", str(v["sample_rate"]), "-ac", "1", "-c:a", "pcm_s16le", str(part)]
        r2 = subprocess.run(cmd, capture_output=True, text=True)
        if r2.returncode != 0:
            part.unlink(missing_ok=True)
            sys.exit(f"ffmpeg loudnorm failed: {r2.stderr.strip()[:400]}")
        part.replace(out)
    finally:
        for tf in tmp_files:
            tf.unlink(missing_ok=True)
    return fast_speed


def finish_audio(ffmpeg: str, raw: Path, out: Path, v: dict, speed: float | None = None) -> None:
    """Trim only long dead silences (> max_gap), gentle speed, loudnorm, and add trailing pad so last word never clips."""
    filters = []
    if v.get("max_gap"):
        g = v["max_gap"]
        filters.append(f"silenceremove=stop_periods=-1:stop_duration={g}:stop_threshold={v.get('gap_threshold_db', -35)}dB:"
                       f"stop_silence={g}:detection=rms:window=0.02")
    speed = speed or v["speed"]
    if speed != 1:
        filters.append(f"atempo={speed}")
    if v.get("loudness_lufs"):
        filters.append(f"loudnorm=I={v['loudness_lufs']}:TP=-1.5:LRA=11")
    pad = float(v.get("trailing_pad", 0.30))
    if pad > 0:
        filters.append(f"apad=pad_dur={pad:.2f}")
    part = out.with_suffix(".part.wav")
    cmd = [ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-i", str(raw)]
    if filters:
        cmd += ["-af", ",".join(filters)]
    cmd += ["-ar", str(v["sample_rate"]), "-ac", "1", "-c:a", "pcm_s16le", str(part)]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        part.unlink(missing_ok=True)
        sys.exit(f"ffmpeg failed: {r.stderr.strip()[:500]}")
    part.replace(out)


def lines_hash(cast: dict, prompt: str, model_list: list[str]) -> str:
    """Changes when anything that shapes the raw audio changes: lines, voices, notes or models."""
    key = json.dumps({"prompt": prompt, "voices": {k: c["voice"] for k, c in cast.items()}, "models": model_list}, sort_keys=True)
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]


def revoice_groups(script: dict, numbers: list[int]) -> list[list[int]]:
    """The 1-based lines to re-voice, in runs of consecutive lines by one speaker (one request each, so a speaker's
    two lines in a row keep their flow)."""
    groups: list[list[int]] = []
    for n in sorted(set(numbers)):
        if groups and groups[-1][-1] == n - 1 and script["lines"][n - 2]["speaker"] == script["lines"][n - 1]["speaker"]:
            groups[-1].append(n)
        else:
            groups.append([n])
    return groups


def revoice(script_path: Path, numbers: list[int], cfg: dict, base: Path, ffmpeg: str, models: list[str], log) -> None:
    """Re-make lines that came back in another character's voice, each run as a single-voice request (one voice: it
    can't be swapped), and splice them into voice.wav in place, with timeline.json moved to match.

    Why (2026-12-17): Gemini's two-voice requests swap speakers now and then. 6 of the 8 reels held back from 9 to
    17 Dec were swaps (17 Dec: Verma's line in a young voice, Riya's two in Verma's), and nothing local can fix a
    voice. The user allowed these few calls (one per run of lines, at most tts.revoice_max_requests) over making every
    line on its own. The take before is kept as voice.swapped.wav and timeline.swapped.json."""
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import voice_check
    folder = script_path.parent
    script = json.loads(script_path.read_text(encoding="utf-8"))
    meta = json.loads((folder / "voice.json").read_text(encoding="utf-8"))
    timeline = json.loads((folder / "timeline.json").read_text(encoding="utf-8"))
    if len(timeline.get("lines", [])) != len(script["lines"]):
        sys.exit("timeline.json doesn't have the script's lines; make the captions first")
    groups = revoice_groups(script, numbers)
    most = cfg["tts"].get("revoice_max_requests", 3)
    if len(groups) > most:
        sys.exit(f"{len(groups)} runs of lines to re-voice, more than tts.revoice_max_requests ({most}): not re-voicing")
    load_env_files([(base / f).resolve() for f in cfg["tts"].get("env_files", [])])
    key = os.environ.get(cfg["tts"]["key_env"], "").strip()
    if not key:
        sys.exit(f"API key missing: set {cfg['tts']['key_env']}")
    cast = cast_of(script, cfg)
    tried = resolve_models(models, key, cfg, log)
    # the take's own speed; no loudness pass on a short clip (replace_lines levels it to the speech it replaces)
    v = {**cfg["voice"], "loudness_lufs": 0}
    clips, trail, done = [], meta.get("tried", []), []
    for g in groups:
        lines = [script["lines"][n - 1] for n in g]
        spk = lines[0]["speaker"]
        log(f"re-voicing line{'s' if len(g) > 1 else ''} {', '.join(map(str, g))} ({cast[spk]['label']}) on its own")
        pcm, model = generate({**script, "lines": lines}, {spk: cast[spk]}, cfg, key, tried, log, trail)
        raw = folder / f"revoice-{g[0]}.raw.wav"
        write_wav(raw, pcm)
        clip = folder / f"revoice-{g[0]}.wav"
        finish_audio(ffmpeg, raw, clip, v, meta.get("speed"))
        clips.append({"first": g[0] - 1, "last": g[-1] - 1, "wav": clip})
        done.append({"lines": g, "model": model})
    if not (folder / "voice.swapped.wav").exists():
        (folder / "voice.wav").replace(folder / "voice.swapped.wav")
        (folder / "timeline.json").replace(folder / "timeline.swapped.json")
    new = voice_check.replace_lines(folder / "voice.swapped.wav", timeline, clips, folder / "voice.wav")
    (folder / "timeline.json").write_text(json.dumps(new, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    meta["solo_lines"] = sorted(set(meta.get("solo_lines", [])) | {n for g in groups for n in g})
    meta["revoiced"] = meta.get("revoiced", []) + done
    meta["tried"] = trail
    meta["seconds"] = round(wav_seconds(folder / "voice.wav"), 2)
    (folder / "voice.json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
    log(f"wrote {folder / 'voice.wav'} ({meta['seconds']} s) with lines {', '.join(str(n) for g in groups for n in g)} "
        "re-voiced, and timeline.json; the take before is voice.swapped.wav")


def generate_takes_per_line(
    script: dict, cast: dict, cfg: dict, key: str, models: list[str], takes: int, takes_dir: Path, ffmpeg: str, out_path: Path, log
) -> tuple[bytes, str]:
    """Generate ONE call per line with `takes` takes each, saving all takes in `takes_dir`,
    then stitch with 0.08s banter gaps, 0.25s pre-Bhau beat, 0.30s trailing pad, and -14 LUFS."""
    takes_dir.mkdir(parents=True, exist_ok=True)
    t_cfg = cfg["tts"]
    v_cfg = cfg["voice"]
    thresh = v_cfg.get("gap_threshold_db", -35)
    beat_spks = set(v_cfg.get("beat_speakers", ["bhau"]))
    tmp_files: list[Path] = []
    concat_parts: list[str] = []
    raw_pcm = b""
    used_model = models[0]

    try:
        for idx, ln in enumerate(script["lines"], 1):
            spk = ln["speaker"]
            char_cfg = cast[spk]
            style = ln.get("style_override") or style_for_line(ln, char_cfg, cfg)
            tts_txt = ln.get("tts_text") or ln["text"]
            words = len(ln["text"].split())
            best_pcm, best_score = b"", -1.0

            for tk in range(1, takes + 1):
                take_wav = takes_dir / f"line_{idx:02d}_take_{tk}.wav"
                pcm = b""
                if take_wav.is_file() and take_wav.stat().st_size > 1000:
                    with wave.open(str(take_wav)) as rw:
                        pcm = rw.readframes(rw.getnframes())
                else:
                    for m in models:
                        for attempt in range(1, t_cfg["attempts"] + 1):
                            try:
                                pcm = call_tts(m, key, tts_txt, {spk: char_cfg}, t_cfg["timeout_seconds"],
                                               [(char_cfg["label"], style, tts_txt)], cfg)
                                used_model = m
                                break
                            except urllib.error.HTTPError as e:
                                detail = e.read()[:2000].decode("utf-8", "replace")
                                log(f"line {idx} take {tk} ({m}): HTTP {e.code} {detail.strip()}")
                                if e.code == 429 and not re.search(r"PerDay|per day|\"limit\"\s*:\s*0|\"quotaValue\"\s*:\s*\"0\"", detail, re.I):
                                    time.sleep(20)
                                    continue
                                break
                            except Exception as e:
                                log(f"line {idx} take {tk} ({m}): {e!r}"[:150])
                                time.sleep(3)
                        if pcm:
                            break
                    if pcm:
                        write_wav(take_wav, pcm)
                if not pcm:
                    continue
                secs = len(pcm) / 48000
                wps = words / secs if secs else 0
                # Prefer natural pace (~2.0-4.2 wps) without clipping/rambling
                score = 10.0 - abs(wps - 3.0) if 1.3 <= wps <= 5.2 else -abs(wps - 3.0)
                log(f"line {idx} ({char_cfg['label']}) take {tk}: {secs:.2f}s ({wps:.2f} wps) -> {take_wav.name}")
                if score > best_score:
                    best_score, best_pcm = score, pcm
                time.sleep(1)

            if not best_pcm:
                sys.exit(f"No usable audio generated for line {idx}")

            raw_pcm += best_pcm
            seg_raw = takes_dir / f"_sel_{idx:02d}.raw.wav"
            seg_proc = takes_dir / f"_sel_{idx:02d}.wav"
            write_wav(seg_raw, best_pcm)
            tmp_files += [seg_raw, seg_proc]

            # Cap mid-line silences > 0.25s down to 0.16s (without touching normal short breaths) + trim leading/trailing dead air
            af = [
                f"silenceremove=start_periods=1:start_duration=0.04:start_threshold={thresh}dB:"
                f"stop_periods=-1:stop_duration=0.25:stop_threshold={thresh}dB:stop_silence=0.16:detection=rms:window=0.02",
                "areverse",
                f"silenceremove=start_periods=1:start_duration=0.04:start_threshold={thresh}dB",
                "areverse",
            ]
            # User note on bhau_hi_2: speed up gently if slow (<2.4 wps)
            secs = len(best_pcm) / 48000
            if spk == "bhau" and secs > 0 and (words / secs) < 2.4:
                af.append("atempo=1.15")

            r = subprocess.run(
                [ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-i", str(seg_raw), "-af", ",".join(af),
                 "-ar", str(v_cfg["sample_rate"]), "-ac", "1", "-c:a", "pcm_s16le", str(seg_proc)],
                capture_output=True, text=True,
            )
            if r.returncode != 0:
                sys.exit(f"ffmpeg segment {idx} failed: {r.stderr[:300]}")

            if idx > 1:
                gap_s = 0.20 if spk in beat_spks else 0.06
                gap_wav = takes_dir / f"_gap_{idx:02d}.wav"
                tmp_files.append(gap_wav)
                with wave.open(str(gap_wav), "wb") as gw:
                    gw.setnchannels(1); gw.setsampwidth(2); gw.setframerate(v_cfg["sample_rate"])
                    gw.writeframes(b"\x00\x00" * int(v_cfg["sample_rate"] * gap_s))
                concat_parts.append(f"file '{gap_wav.name}'\n")
            concat_parts.append(f"file '{seg_proc.name}'\n")

        list_f = takes_dir / "_concat.txt"
        joined = takes_dir / "_joined.wav"
        tmp_files += [list_f, joined]
        list_f.write_text("".join(concat_parts), encoding="utf-8")
        subprocess.run([ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(list_f), "-c", "copy", str(joined)], check=True)
        part = out_path.with_suffix(".part.wav")
        subprocess.run(
            [ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-i", str(joined),
             "-af", f"loudnorm=I={v_cfg['loudness_lufs']}:TP=-1.5:LRA=11,apad=pad_dur=0.30",
             "-ar", str(v_cfg["sample_rate"]), "-ac", "1", "-c:a", "pcm_s16le", str(part)],
            check=True,
        )
        part.replace(out_path)
    finally:
        for tf in tmp_files:
            tf.unlink(missing_ok=True)
    return raw_pcm, used_model


def main() -> None:
    p = argparse.ArgumentParser(description="Make the reel's voice track from a script.")
    p.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    p.add_argument("--date", help="YYYY-MM-DD (default: the latest script)")
    p.add_argument("--script", type=Path, help="a script.json anywhere (output goes next to it)")
    p.add_argument("--model", help="use only this model (overrides config & VG_TTS_MODEL)")
    p.add_argument("--tts-devanagari", action="store_true", help="convert Hindi words to Devanagari for TTS while keeping Roman captions")
    p.add_argument("--takes", type=int, default=0, help="generate N takes per line (one call per line) and save all takes in takes/")
    p.add_argument("--new", action="store_true", help="always ask Gemini again, even if voice.raw.wav matches the script")
    p.add_argument("--revoice", help="comma-separated 1-based lines in the wrong voice: re-make only those, single-voice, "
                                     "into the existing voice.wav and timeline.json (run.py's voice repair)")
    args = p.parse_args()

    cfg = load_config(args.config)
    base = args.config.resolve().parent
    log = lambda m: print(m, file=sys.stderr, flush=True)  # noqa: E731
    forced_model = args.model or os.environ.get("VG_TTS_MODEL", "").strip() or None
    env_deva = os.environ.get("VG_TTS_DEVANAGARI", "").strip().lower()
    use_devanagari = args.tts_devanagari or (env_deva in ("1", "true", "yes") if env_deva else bool(cfg["voice"].get("tts_devanagari", False)))

    content = (base / cfg["paths"]["content_dir"]).resolve()
    if args.script:
        script_path = args.script.resolve()
    elif args.date:
        script_path = content / args.date / "script.json"
    else:
        days = sorted(d for d in content.iterdir() if (d / "script.json").exists()) if content.exists() else []
        if not days:
            sys.exit(f"no scripts in {content}; run script-writer first")
        script_path = days[-1] / "script.json"
    if not script_path.exists():
        sys.exit(f"script not found: {script_path}")
    script = json.loads(script_path.read_text(encoding="utf-8"))
    ffmpeg = find_ffmpeg(cfg["paths"].get("ffmpeg", ""))
    if args.revoice:
        numbers = [int(n) for n in args.revoice.split(",") if n.strip()]
        if not numbers or not all(1 <= n <= len(script["lines"]) for n in numbers):
            sys.exit(f"--revoice: lines must be 1-{len(script['lines'])}")
        revoice(script_path, numbers, cfg, base, ffmpeg, [forced_model] if forced_model else cfg["tts"]["models"], log)
        return

    cast = cast_of(script, cfg)
    for w in pitch_warnings(cast, cfg, base):
        log(f"WARNING: {w}")
    models = [forced_model] if forced_model else cfg["tts"]["models"]
    folder = script_path.parent
    raw_path, out_path, meta_path = folder / "voice.raw.wav", folder / "voice.wav", folder / "voice.json"
    old = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.exists() else {}

    load_env_files([(base / f).resolve() for f in cfg["tts"].get("env_files", [])])
    key = os.environ.get(cfg["tts"]["key_env"], "").strip()
    if use_devanagari and key:
        deva_lines = to_devanagari_lines(script["lines"], key, folder / "tts_devanagari.json", log)
        script = {
            **script,
            "lines": [{**ln, "tts_text": dt} for ln, dt in zip(script["lines"], deva_lines)],
        }

    prompt = build_prompt(script, cast, cfg)
    digest = lines_hash(cast, prompt + f"|deva={use_devanagari}", models)
    log(f"script: {script_path} ({len(script['lines'])} lines, " + ", ".join(f"{c['label']}={c['voice']}" for c in cast.values()) + ")")

    reuse = not args.new and not args.takes and raw_path.exists() and old.get("hash") == digest
    specs, trail, solo, segments = {}, [], [], []
    if reuse:
        log("voice.raw.wav already matches this script; reusing it (use --new to ask Gemini again)")
        model = old.get("model")
        specs, trail, solo = {model: old.get("spec", {})}, old.get("tried", []), old.get("solo_lines", [])
    elif args.takes > 0:
        if not key:
            sys.exit(f"API key missing: set {cfg['tts']['key_env']} in the environment or in {cfg['tts'].get('env_files')}")
        tried = models if forced_model else resolve_models(models, key, cfg, log, specs, trail)
        pcm, model = generate_takes_per_line(script, cast, cfg, key, tried, args.takes, folder / "takes", ffmpeg, out_path, log)
        write_wav(raw_path, pcm)
        solo = list(range(1, len(script["lines"]) + 1))
        speed = 1.0
    else:
        if not key:
            sys.exit(f"API key missing: set {cfg['tts']['key_env']} in the environment or in {cfg['tts'].get('env_files')}")
        tried = models if forced_model else resolve_models(models, key, cfg, log, specs, trail)
        pcm, model = generate(script, cast, cfg, key, tried, log, trail, solo, segments_out=segments)
        write_wav(raw_path, pcm)

    if args.takes <= 0:
        if segments and not reuse:
            speed = finish_segments(ffmpeg, segments, folder, out_path, cfg["voice"])
        else:
            speed = pick_speed(cfg["voice"], sum(len(ln["text"].split()) for ln in script["lines"]), wav_seconds(raw_path))
            finish_audio(ffmpeg, raw_path, out_path, cfg["voice"], speed)
    meta = {
        "script": script_path.name,
        "model": model,
        # for the email report: the model's specs and why earlier models were passed over
        "spec": specs.get(model) or {"provider": "Google Gemini"},
        "tried": trail,
        "voices": {sid: {"label": c["label"], "voice": c["voice"]} for sid, c in cast.items()},
        "solo_lines": solo,  # made with one voice only (the voice check trusts these)
        "speed": speed,
        "loudness_lufs": cfg["voice"].get("loudness_lufs") or None,
        "raw_seconds": round(wav_seconds(raw_path), 2),
        "seconds": round(wav_seconds(out_path), 2),
        "hash": digest,
        "generated_at": old["generated_at"] if reuse else datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    meta_path.write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
    log(f"wrote {out_path} ({meta['seconds']} s at {meta['speed']}x), voice.raw.wav ({meta['raw_seconds']} s) and voice.json")


if __name__ == "__main__":
    main()
