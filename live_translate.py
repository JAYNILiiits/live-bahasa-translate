#!/usr/bin/env python
"""
Build 1 live pipeline: Bahasa Indonesia speech -> English captions, low latency, GPU first.

  capture (WASAPI loopback / mic / file)  ->  16 kHz mono frames
  -> VAD segmenter (Silero, energy fallback)  ->  one finished utterance at a time
  -> faster-whisper (Bahasa text)  ->  NLLB-200 on CTranslate2 (English text)
  -> sinks: console, JSONL latency log, local caption web page, Teams CART captions

Latency = time from the last spoken word of an utterance to the English text being ready
(and to it being posted into Teams). It is logged per utterance in the JSONL file and
summarised on exit. It includes the VAD hangover (--silence-ms), because the pipeline
cannot know speech ended before that much silence has passed.

Examples
  python live_translate.py --list
  python live_translate.py --source loopback                      # Teams call audio
  python live_translate.py --source loopback --cart-url "<link>"  # captions into the meeting
  python live_translate.py --file clip.wav                        # replay a clip in real time
  python live_translate.py --engine stub --file clip.wav          # test plumbing, no models
Stop with Ctrl+C; pending speech is finished and the summary is printed.
"""
from __future__ import annotations

import argparse
import collections
import json
import queue
import statistics
import sys
import threading
import time
import wave
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

SR = 16000
FRAME = 512  # 32 ms: the frame size Silero VAD expects at 16 kHz
FSEC = FRAME / SR


# ------------------------------------------------------------------ audio in ---
class Resampler:
    """Stateful, click-free resampler to 16 kHz (FIR low-pass + linear interpolation)."""

    def __init__(self, sr_in, sr_out=SR):
        self.step = sr_in / sr_out
        self.passthru = sr_in == sr_out
        self.carry = np.zeros(0, np.float64)
        self.pos = 0.0
        if not self.passthru:
            from scipy.signal import firwin
            self.b = firwin(65, min(7200, 0.45 * sr_in), fs=sr_in)
            self.zi = np.zeros(len(self.b) - 1)

    def __call__(self, x):
        if self.passthru:
            return x.astype(np.float32)
        from scipy.signal import lfilter
        y, self.zi = lfilter(self.b, [1.0], x, zi=self.zi)
        buf = np.concatenate([self.carry, y])
        if len(buf) < 2 or self.pos > len(buf) - 1:
            self.carry = buf
            return np.zeros(0, np.float32)
        n = int((len(buf) - 1 - self.pos) // self.step) + 1
        idx = self.pos + np.arange(n) * self.step
        i0 = idx.astype(np.int64)
        fr = idx - i0
        out = buf[i0] * (1 - fr) + buf[np.minimum(i0 + 1, len(buf) - 1)] * fr
        nxt = self.pos + n * self.step
        drop = int(nxt)
        self.carry = buf[drop:]
        self.pos = nxt - drop
        return out.astype(np.float32)


def load_audio_16k(path):
    p = str(path)
    if p.lower().endswith(".wav"):
        with wave.open(p, "rb") as w:
            ch, sw, rate = w.getnchannels(), w.getsampwidth(), w.getframerate()
            raw = w.readframes(w.getnframes())
        if sw == 2:
            x = np.frombuffer(raw, np.int16).astype(np.float32) / 32768.0
            x = x.reshape(-1, ch).mean(axis=1)
            return Resampler(rate)(x) if rate != SR else x
    import b1core
    b1core.setup_cuda_dlls()
    from faster_whisper.audio import decode_audio
    return decode_audio(p, sampling_rate=SR)


def file_frames(path, pace=True, tail_s=1.5):
    a = load_audio_16k(path)
    a = np.concatenate([a, np.zeros(int(tail_s * SR), np.float32)])
    t0 = time.monotonic()
    for i in range(0, len(a) - FRAME + 1, FRAME):
        if pace:
            delay = t0 + (i + FRAME) / SR - time.monotonic()
            if delay > 0:
                time.sleep(delay)
        yield a[i:i + FRAME], time.monotonic()


_PA = None
_PA_LOCK = threading.RLock()


def shared_pa():
    """ONE PortAudio instance for the whole process. Two threads each creating, enumerating and
    terminating their own instance crashes PortAudio on Windows (the process dies with no message)."""
    global _PA
    import pyaudiowpatch as pyaudio
    with _PA_LOCK:
        if _PA is None:
            _PA = pyaudio.PyAudio()
        return _PA


def _loopbacks(pa):
    """Every loopback endpoint, found by scanning all devices (the library's generator can come back
    empty when the default output is a virtual device such as FxSound)."""
    out = []
    for i in range(pa.get_device_count()):
        d = pa.get_device_info_by_index(i)
        if d.get("isLoopbackDevice") and d["maxInputChannels"] > 0:
            out.append(d)
    return out


def pick_device(pa, source, name_substr=None, index=None):
    import pyaudiowpatch as pyaudio
    if index is not None:
        return pa.get_device_info_by_index(index)
    if source == "mic":
        if name_substr:
            for i in range(pa.get_device_count()):
                d = pa.get_device_info_by_index(i)
                if d["maxInputChannels"] > 0 and not d.get("isLoopbackDevice") \
                        and name_substr.lower() in d["name"].lower():
                    return d
            sys.exit(f"No microphone matching '{name_substr}'. Use --list.")
        return pa.get_default_input_device_info()
    if name_substr:
        for lb in _loopbacks(pa):
            if name_substr.lower() in lb["name"].lower():
                return lb
        sys.exit(f"No loopback device matching '{name_substr}'. Use --list.")
    wasapi = pa.get_host_api_info_by_type(pyaudio.paWASAPI)
    spk = pa.get_device_info_by_index(wasapi["defaultOutputDevice"])
    if spk.get("isLoopbackDevice"):
        return spk
    loops = list(_loopbacks(pa))
    for lb in loops:
        base = lb["name"].replace(" [Loopback]", "")
        if spk["name"] in lb["name"] or base in spk["name"] or spk["name"].lower() in base.lower():
            return lb
    if loops:  # default speakers have no matching loopback: use the first available one and say so
        print(f"Default speakers '{spk['name']}' have no loopback of their own; capturing '{loops[0]['name']}' instead. "
              f"Others: {[l['name'] for l in loops[1:]]}. Pick one with --device NAME.")
        return loops[0]
    sys.exit("No loopback device found (is any playback device enabled?). Use --list and --device.")


IS_MAC = sys.platform == "darwin"
MAC_LOOP_HINTS = ("blackhole", "soundflower", "loopback", "aggregate")
MAC_SETUP = (
    "macOS cannot record the sound a call plays without a free helper driver. One-time setup: "
    "1) brew install blackhole-2ch (or download BlackHole 2ch from existential.audio). "
    "2) Open Audio MIDI Setup > + > Create Multi-Output Device, tick your speakers/headphones and BlackHole 2ch. "
    "3) System Settings > Sound > Output: choose that Multi-Output Device. "
    "4) Pick BlackHole 2ch as 'Call audio' here. (Volume keys do not work on a Multi-Output Device; use the app's volume.)")


class CaptureError(RuntimeError):
    """The audio device could not be opened. The message says why and what to try."""


def _norm(d):
    return {"index": d["index"], "name": d["name"], "ch": int(d["maxInputChannels"]),
            "rate": int(d["defaultSampleRate"]), "kind": "loopback" if d.get("isLoopbackDevice") else "mic"}


def _mac_devices():
    import sounddevice as sd
    out = []
    for i, d in enumerate(sd.query_devices()):
        if d["max_input_channels"] > 0:
            low = d["name"].lower()
            out.append({"index": i, "name": d["name"], "ch": int(d["max_input_channels"]),
                        "rate": int(d["default_samplerate"]),
                        "kind": "loopback" if any(h in low for h in MAC_LOOP_HINTS) else "mic"})
    return out


def capture_devices():
    """Every capture device as {index, name, ch, rate, kind: 'loopback' (call audio) | 'mic'}."""
    if IS_MAC:
        return _mac_devices()
    pa = shared_pa()
    with _PA_LOCK:
        out = []
        for i in range(pa.get_device_count()):
            d = pa.get_device_info_by_index(i)
            if d["maxInputChannels"] > 0:
                out.append(_norm(d))
    return out


def setup_hint():
    """Text to show on the Audio tab when call audio cannot be captured yet (macOS without BlackHole)."""
    try:
        if IS_MAC and not any(d["kind"] == "loopback" for d in capture_devices()):
            return MAC_SETUP
    except Exception:
        pass
    return ""


def list_devices():
    for d in capture_devices():
        kind = "LOOPBACK" if d["kind"] == "loopback" else "input   "
        print(f"[{d['index']:>2}] {kind} {d['name']} ({d['ch']} ch, {d['rate']} Hz)")


def _candidates(source, device, index):
    """Devices to try, best first. With an automatic call-audio choice every loopback is a fallback."""
    if IS_MAC:
        devs = _mac_devices()
        if index is not None:
            hit = [d for d in devs if d["index"] == index]
            if not hit:
                raise CaptureError(f"No capture device with index {index}.")
            return hit
        if source == "mic":
            mics = [d for d in devs if d["kind"] == "mic"]
            if device:
                mics = [d for d in mics if device.lower() in d["name"].lower()]
            if not mics:
                raise CaptureError("No microphone found.")
            try:
                import sounddevice as sd
                dflt = sd.query_devices(kind="input")["name"]
                mics.sort(key=lambda d: d["name"] != dflt)
            except Exception:
                pass
            return mics[:1]
        loops = [d for d in devs if d["kind"] == "loopback"]
        if device:
            loops = [d for d in loops if device.lower() in d["name"].lower()]
        if not loops:
            raise CaptureError(MAC_SETUP)
        return loops
    pa = shared_pa()
    with _PA_LOCK:
        primary = _norm(pick_device(pa, source, device, index))
        cands = [primary]
        if source == "loopback" and index is None and not device:
            cands += [_norm(d) for d in _loopbacks(pa) if d["index"] != primary["index"]]
    return cands


def _hint(source, errs):
    why = "; ".join(errs[-3:])
    if IS_MAC:
        if source == "mic":
            return (f"Could not open the microphone ({why}). macOS may be blocking it: System Settings > Privacy & "
                    "Security > Microphone > allow your terminal app, then start again.")
        return f"Could not open the call-audio device ({why}). " + MAC_SETUP
    if source == "mic":
        return (f"Could not open the microphone ({why}). Windows may be blocking it: Settings > Privacy & security > "
                "Microphone > allow desktop apps. Or another program holds it in exclusive mode.")
    return (f"Could not open the call-audio device ({why}). Try another 'Call audio' device on the Audio tab, or in "
            "Windows Sound settings > the device > Properties > Advanced, untick 'Allow applications to take "
            "exclusive control'.")


def _open_input(pa, info, make_cb):
    """Windows: open one device. WASAPI is strict about buffer size and sample format, so try the usual
    combinations in turn. Returns (stream, format name)."""
    import pyaudiowpatch as pyaudio
    ch, rate = info["ch"], info["rate"]
    last = None
    for name, fmt, fpb in (("int16/512", pyaudio.paInt16, 512), ("int16/auto", pyaudio.paInt16, 0),
                           ("int16/30ms", pyaudio.paInt16, int(rate * 0.03)),
                           ("float32/512", pyaudio.paFloat32, 512), ("float32/auto", pyaudio.paFloat32, 0)):
        try:
            st = pa.open(format=fmt, channels=ch, rate=rate, input=True, input_device_index=info["index"],
                         frames_per_buffer=fpb, stream_callback=make_cb(fmt == pyaudio.paFloat32))
            return st, name
        except OSError as e:
            last = e
    raise last


def open_device(info, q):
    """Start capturing `info` into queue q as float32 arrays (channels interleaved).
    Returns (close function, description). Raises OSError if the device will not open."""
    if IS_MAC:
        import sounddevice as sd
        info["ch"] = min(info["ch"], 2)

        def mcb(indata, frames, ti, status):
            q.put(indata.reshape(-1).astype(np.float32))  # astype copies: sounddevice reuses the buffer
        try:
            st = sd.InputStream(device=info["index"], channels=info["ch"], samplerate=info["rate"], dtype="float32",
                                blocksize=int(info["rate"] * 0.03), callback=mcb)
            st.start()
        except Exception as e:  # PortAudioError is not an OSError
            raise OSError(str(e))
        return (lambda: (st.stop(), st.close())), "coreaudio/float32"
    import pyaudiowpatch as pyaudio
    pa = shared_pa()

    def make_cb(is_float):
        def cb(data, n, ti, st):
            x = np.frombuffer(data, dtype=np.float32 if is_float else np.int16)
            q.put(x if is_float else x.astype(np.float32) / 32768.0)
            return (None, pyaudio.paContinue)
        return cb
    with _PA_LOCK:
        stream, how = _open_input(pa, info, make_cb)

    def close():
        with _PA_LOCK:
            try:
                stream.stop_stream()
                stream.close()
            except Exception:
                pass
    return close, how


def live_frames(source, device, index, stop, info_cb=None):
    """Yield (frame, wall_time). Loopback devices send nothing while the system is silent,
    so when the device goes quiet we generate silence in real time; otherwise the VAD would
    never see the end of an utterance."""
    q = queue.Queue()
    close, info, how, errs = None, None, "", []
    for cand in _candidates(source, device, index):
        cand = dict(cand)
        try:
            close, how = open_device(cand, q)
            info = cand
            break
        except OSError as e:
            errs.append(f"[{cand['index']}] {cand['name']}: {e}")
            print(f"  could not open [{cand['index']}] {cand['name']}: {e}")
    if close is None:
        raise CaptureError(_hint(source, errs))
    ch, rate = info["ch"], info["rate"]
    print(f"Capturing [{info['index']}] {info['name']} ({ch} ch, {rate} Hz, {how})")
    if info_cb:
        info_cb(info)
    rs, pend, idle = Resampler(rate), np.zeros(0, np.float32), False
    try:
        while not stop.is_set():
            try:
                raw = q.get(timeout=0.032 if idle else 0.1)
                idle = False
                x = raw[: len(raw) // ch * ch].reshape(-1, ch).mean(axis=1)
                pend = np.concatenate([pend, rs(x)])
            except queue.Empty:
                idle = True
                pend = np.concatenate([pend, np.zeros(FRAME, np.float32)])
            while len(pend) >= FRAME:
                yield pend[:FRAME].copy(), time.monotonic()
                pend = pend[FRAME:]
    finally:
        close()


# ------------------------------------------------------------------------ VAD ---
class EnergyVad:
    """Fallback voice detector: level above an adaptive noise floor."""

    def __init__(self):
        self.floor = -70.0

    def __call__(self, frame):
        db = 20 * np.log10(float(np.sqrt(np.mean(frame ** 2))) + 1e-9)
        if db < self.floor:
            self.floor = max(db, -80.0)
        else:
            self.floor = min(self.floor + 0.01, -45.0)
        return 1.0 if db > max(self.floor + 10.0, -50.0) else 0.0


class SileroVad:
    def __init__(self):
        import torch
        from silero_vad import load_silero_vad
        self.torch = torch
        try:
            self.model = load_silero_vad(onnx=True)
        except Exception:  # onnxruntime missing: use the torch model instead
            self.model = load_silero_vad(onnx=False)

    def __call__(self, frame):
        return float(self.model(self.torch.from_numpy(frame), SR).item())


def make_vad(kind):
    if kind in ("auto", "silero"):
        try:
            v = SileroVad()
            print("VAD: Silero")
            return v
        except Exception as e:
            if kind == "silero":
                raise
            print(f"VAD: Silero unavailable ({type(e).__name__}: {e}); using energy VAD. "
                  "pip install silero-vad torch for better accuracy.")
    else:
        print("VAD: energy")
    return EnergyVad()


@dataclass
class Segment:
    audio: np.ndarray
    t_start: float
    t_end: float  # wall time of the last spoken frame (latency is measured from here)
    forced: bool
    meta: dict | None = None  # who spoke (set by service.py)


class Segmenter:
    """Turns frames into finished utterances: start on speech, end after a pause."""

    def __init__(self, vad, silence_ms=450, min_speech_ms=250, max_s=8.0, pre_ms=320,
                 thr_on=0.5, thr_off=0.35):
        self.vad, self.thr_on, self.thr_off = vad, thr_on, thr_off
        self.hang = max(1, int(silence_ms / 1000 / FSEC))
        self.min_f = max(1, int(min_speech_ms / 1000 / FSEC))
        self.max_f = int(max_s / FSEC)
        self.pre = collections.deque(maxlen=max(1, int(pre_ms / 1000 / FSEC)))
        self._reset()

    def _reset(self):
        self.buf, self.in_speech, self.sil, self.voiced, self.t_last = [], False, 0, 0, 0.0

    def snapshot(self, max_s=10.0):
        if not self.in_speech or not self.buf:
            return None
        frames = [f for f, _ in self.buf[-int(max_s / FSEC):]]
        return np.concatenate(frames)

    def push(self, frame, t):
        p = self.vad(frame)
        if not self.in_speech:
            if p >= self.thr_on:
                self.in_speech = True
                self.buf = list(self.pre) + [(frame, t)]
                self.pre.clear()
                self.sil, self.voiced, self.t_last = 0, 1, t
            else:
                self.pre.append((frame, t))
            return []
        self.buf.append((frame, t))
        if p >= self.thr_off:
            self.sil, self.t_last = 0, t
            if p >= self.thr_on:
                self.voiced += 1
        else:
            self.sil += 1
        if self.sil >= self.hang:
            return self._finish()
        if len(self.buf) >= self.max_f:
            return self._force_cut()
        return []

    def flush(self):
        return self._finish() if self.in_speech else []

    def _finish(self):
        keep = len(self.buf) - max(0, self.sil - 5)  # keep ~160 ms of trailing silence
        frames, voiced, t_last = self.buf[:keep], self.voiced, self.t_last
        self._reset()
        if voiced < self.min_f or not frames:
            return []
        return [Segment(np.concatenate([f for f, _ in frames]), frames[0][1], t_last, False)]

    def _force_cut(self):
        """Utterance too long: cut at the quietest frame of the last 1.5 s."""
        lo = max(1, len(self.buf) - int(1.5 / FSEC))
        k = min(range(lo, len(self.buf)), key=lambda i: float(np.mean(self.buf[i][0] ** 2)))
        head, rest = self.buf[:k + 1], self.buf[k + 1:]
        self.buf, self.sil, self.voiced = rest, 0, len(rest)
        return [Segment(np.concatenate([f for f, _ in head]), head[0][1], head[-1][1], True)]


# -------------------------------------------------------------------- engines ---
class StubAsr:
    def __init__(self):
        self.n = 0

    def transcribe(self, audio, final=True):
        time.sleep(0.12)
        self.n += 1
        return f"ucapan nomor {self.n}"


class StubMt:
    def __call__(self, text):
        time.sleep(0.04)
        return text.replace("ucapan nomor", "utterance number") if text else ""


def load_engines(a):
    if a.engine == "stub":
        return StubAsr(), StubMt(), {"device": "stub"}
    import b1core
    d = b1core.pick_defaults(a.hw)
    device = d["device"]
    if device == "cuda" and b1core.cuda_device_count() == 0:
        print("WARNING: NVIDIA GPU found but CTranslate2 cannot use CUDA. Install the CUDA 12 libs:\n"
              "  pip install nvidia-cublas-cu12 \"nvidia-cudnn-cu12==9.*\"\nFalling back to CPU.")
        d = b1core.pick_defaults("cpu")
        device = "cpu"
    if a.preset == "light":
        d["asr"] = "small"
        d["asr_ct"] = "int8_float16" if device == "cuda" else "int8"
    asr_model = a.asr_model or d["asr"]
    asr_ct = a.compute_type or d["asr_ct"]
    print(f"Hardware: {d['gpu'] if d['gpu'] else 'no NVIDIA GPU'} -> device={device}, "
          f"ASR={asr_model} ({asr_ct}), MT={a.mt}")
    terms, repl = b1core.load_terms(a.terms)
    t0 = time.monotonic()
    asr = b1core.Asr(asr_model, device, asr_ct, beam=a.beam, terms=terms)
    print(f"ASR loaded in {time.monotonic() - t0:.1f} s")
    t0 = time.monotonic()
    if a.mt == "nllb":
        mt = b1core.NllbCt2(device, d["mt_ct"])
    elif a.mt == "ollama":
        mt = b1core.OllamaMT(a.llm, a.ollama_url, terms)
    else:
        mt = lambda s: s  # noqa: E731  (show Bahasa only)
    print(f"MT loaded in {time.monotonic() - t0:.1f} s")
    try:
        asr.warmup()
    except RuntimeError as e:
        if device == "cuda" and any(k in str(e).lower() for k in ("cublas", "cudnn", "cuda")):
            dirs, found = b1core.cuda_diagnosis()
            print(f"\nGPU decode failed: {e}")
            print(f"CUDA 12 libraries this program can see: {found}")
            print(f"nvidia folders searched: {dirs or 'none found'}")
            print("Fix: run this in the SAME Python, then start again:\n  "
                  f"\"{sys.executable}\" -m pip install nvidia-cublas-cu12 \"nvidia-cudnn-cu12==9.*\"")
            print("(Installing the CUDA toolkit from NVIDIA does not help; it must be the CUDA 12 pip packages.)")
            print("Continuing on the CPU for now: slower, but you can test the pipeline.\n")
            a.hw = "cpu"
            return load_engines(a)
        raise
    mt("selamat pagi")
    if getattr(a, "interim_asr", None):  # small fast model for the grey live line; the big one only for finals
        try:
            asr.interim = b1core.Asr(a.interim_asr, device, asr_ct, beam=1, terms=terms)
            asr.interim.warmup()
            print(f"Interim model: {a.interim_asr}")
        except Exception as e:  # for example not enough GPU memory
            print(f"Interim model not loaded ({type(e).__name__}); interim captions will use the main model.")
    print("Warm-up done.")
    base = mt
    mt = (lambda s: b1core.apply_glossary(base(s), repl)) if repl else base
    return asr, mt, d


# ------------------------------------------------------------------- workers ---
class Worker(threading.Thread):
    """ASR then translation, one utterance at a time; partials only when idle."""

    def __init__(self, asr, mt, out_q):
        super().__init__(daemon=True)
        self.asr, self.mt, self.out_q = asr, mt, out_q
        self.finals, self.partial = queue.Queue(), queue.Queue(maxsize=1)
        self.busy = False
        self.partial_mt = False  # also translate partials (live interim English)
        self.last_src = ""
        self.n = 0
        self.loading = False  # True while the engine manager swaps models: audio is dropped, not queued

    def run(self):
        while True:
            if self.loading or self.asr is None or self.mt is None:
                for q in (self.finals, self.partial):
                    try:
                        while True:
                            q.get_nowait()
                    except queue.Empty:
                        pass
                time.sleep(0.05)
                continue
            seg = None
            try:
                seg = self.finals.get(timeout=0.01)
            except queue.Empty:
                try:
                    audio = self.partial.get_nowait()
                except queue.Empty:
                    continue
                self.busy = True
                try:
                    psrc = (getattr(self.asr, "interim", None) or self.asr).transcribe(audio, final=False)
                    pen = self.mt(psrc) if (self.partial_mt and psrc) else ""
                    self.out_q.put({"kind": "partial", "src": psrc, "en": pen})
                except Exception as e:
                    print(f"[partial error] {e}")
                self.busy = False
                continue
            if seg is None:
                break
            self.busy = True
            try:
                t0 = time.monotonic()
                src = self.asr.transcribe(seg.audio)
                t1 = time.monotonic()
                en = self.mt(src) if src else ""
                t2 = time.monotonic()
            except Exception as e:
                print(f"[pipeline error] {type(e).__name__}: {e}")
                self.busy = False
                continue
            self.busy = False
            if not src:
                continue
            if len(src) > 15 and src.strip().lower() == self.last_src:  # same long line twice = hallucination loop
                continue
            self.last_src = src.strip().lower()
            self.n += 1
            ev = {"kind": "final", "id": self.n, "src": src, "en": en,
                            "audio_s": round(len(seg.audio) / SR, 2), "forced": seg.forced,
                            "asr_s": round(t1 - t0, 3), "mt_s": round(t2 - t1, 3),
                            "queue_s": round(t0 - seg.t_end, 3),
                            "lat_ready_s": round(t2 - seg.t_end, 3), "t_end": seg.t_end}
            ev.update(seg.meta or {})
            self.out_q.put(ev)


class Hub:
    """Fan-out of events to browser pages over Server-Sent Events."""

    def __init__(self):
        self.subs, self.lock = [], threading.Lock()

    def publish(self, msg):
        with self.lock:
            for q in self.subs:
                q.put(msg)


PAGE = """<!doctype html><meta charset=utf-8><title>Live captions</title>
<style>body{margin:0;background:#101418;color:#f2f2f2;font:28px/1.35 system-ui,Segoe UI,sans-serif;
padding:24px}.l{margin:0 0 18px}.s{color:#8a96a3;font-size:18px}.e{font-weight:600}.p{color:#6f7b87;
font-style:italic}</style><div id=c></div><div class=p id=p></div>
<script>const c=document.getElementById('c'),p=document.getElementById('p');
new EventSource('/events').onmessage=m=>{const d=JSON.parse(m.data);
if(d.kind=='partial'){p.textContent=d.src;return}p.textContent='';
const n=document.createElement('div');n.className='l';
n.innerHTML='<div class=s></div><div class=e></div>';
n.children[0].textContent=d.src;n.children[1].textContent=d.en;c.appendChild(n);
while(c.children.length>4)c.removeChild(c.firstChild);};</script>"""


def start_web(port, hub):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            if self.path == "/events":
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                q = queue.Queue()
                with hub.lock:
                    hub.subs.append(q)
                try:
                    while True:
                        try:
                            msg = q.get(timeout=15)
                            self.wfile.write(("data: " + json.dumps(msg, ensure_ascii=False) + "\n\n").encode())
                        except queue.Empty:
                            self.wfile.write(b": ping\n\n")
                        self.wfile.flush()
                except Exception:
                    pass
                finally:
                    with hub.lock:
                        if q in hub.subs:
                            hub.subs.remove(q)
            elif self.path in ("/", "/index.html"):
                body = PAGE.encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            else:
                self.send_error(404)

    srv = ThreadingHTTPServer(("127.0.0.1", port), H)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    print(f"Caption page: http://127.0.0.1:{port}/")


class CartThread(threading.Thread):
    """Posts English lines into the Teams meeting; never blocks the pipeline."""

    def __init__(self, url, max_chars, show_src, done_cb):
        super().__init__(daemon=True)
        self.url, self.max_chars, self.show_src, self.done_cb = url, max_chars, show_src, done_cb
        self.q = queue.Queue()
        self.dead = False
        self.warned = 0.0

    def run(self):
        from teams_cart_post import post_caption, split_caption
        while True:
            ev = self.q.get()
            if ev is None:
                break
            lines = (split_caption(ev["src"], self.max_chars) if self.show_src else []) \
                + split_caption(ev["en"], self.max_chars)
            ok = not self.dead
            for ln in lines if ok else []:
                ok, code, msg = post_caption(self.url, ln)
                if not ok:
                    if code == 401:
                        self.dead = True
                    if time.monotonic() - self.warned > 10:
                        print(f"[CART] {code} {msg}")
                        self.warned = time.monotonic()
                    break
            ev["post_ok"] = ok
            ev["lat_posted_s"] = round(time.monotonic() - ev["t_end"], 3) if ok else None
            self.done_cb(ev)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--list", action="store_true", help="list capture devices and exit")
    ap.add_argument("--source", choices=["loopback", "mic"], default="loopback")
    ap.add_argument("--device", help="substring of the device name")
    ap.add_argument("--index", type=int, help="device index from --list")
    ap.add_argument("--file", help="replay an audio file instead of capturing")
    ap.add_argument("--no-pace", action="store_true", help="file mode: feed as fast as possible (latency numbers meaningless)")
    ap.add_argument("--engine", choices=["real", "stub"], default="real")
    ap.add_argument("--hw", choices=["cuda", "cpu"], default=None, help="force cuda or cpu (auto if omitted)")
    ap.add_argument("--asr-model", default=None, help="default: chosen from your GPU memory")
    ap.add_argument("--compute-type", default=None)
    ap.add_argument("--beam", type=int, default=1)
    ap.add_argument("--preset", choices=["auto", "light"], default="auto",
                    help="light = Whisper small (about 6x less compute than turbo), 350 ms pause; lowest latency, lower accuracy")
    ap.add_argument("--mt", choices=["nllb", "ollama", "none"], default="nllb")
    ap.add_argument("--llm", default="qwen2.5:7b")
    ap.add_argument("--ollama-url", default="http://localhost:11434")
    ap.add_argument("--terms", help="file of domain terms (see b1core.load_terms)")
    ap.add_argument("--vad", choices=["auto", "silero", "energy"], default="auto")
    ap.add_argument("--silence-ms", type=int, default=None, help="pause that ends an utterance; default 450 (350 with --preset light); lower = faster, more splits")
    ap.add_argument("--max-seg-s", type=float, default=8.0)
    ap.add_argument("--partials", action="store_true", help="show Bahasa partials (console and web only)")
    ap.add_argument("--partial-every", type=float, default=0.8)
    ap.add_argument("--web", type=int, default=0, help="serve a caption page on this port")
    ap.add_argument("--cart-url", default=None, help="Teams CART link; posts English lines to the meeting")
    ap.add_argument("--cart-max-chars", type=int, default=100)
    ap.add_argument("--cart-show-source", action="store_true", help="also post the Bahasa line")
    ap.add_argument("--log", default="logs/session.jsonl", help="timing log (no speech text unless --save-transcript)")
    ap.add_argument("--save-transcript", action="store_true", help="also write the Bahasa and English text to the log")
    a = ap.parse_args()

    if a.list:
        list_devices()
        return

    asr, mt, hw = load_engines(a)
    vad = make_vad("energy" if a.engine == "stub" and a.vad == "auto" else a.vad)
    seg = Segmenter(vad, silence_ms=a.silence_ms or (350 if a.preset == "light" else 450), max_s=a.max_seg_s)

    out_q = queue.Queue()
    worker = Worker(asr, mt, out_q)
    worker.start()
    hub = Hub()
    if a.web:
        start_web(a.web, hub)

    Path(a.log).parent.mkdir(parents=True, exist_ok=True)
    logf = open(a.log, "a", encoding="utf-8")
    finals, lock = [], threading.Lock()

    def finish(ev):
        with lock:
            finals.append(ev)
            drop = {"t_end"} if a.save_transcript else {"t_end", "src", "en"}
            logf.write(json.dumps({k: v for k, v in ev.items() if k not in drop}, ensure_ascii=False) + "\n")
            logf.flush()

    cart = None
    if a.cart_url:
        cart = CartThread(a.cart_url, a.cart_max_chars, a.cart_show_source, finish)
        cart.start()

    def sink():
        while True:
            ev = out_q.get()
            if ev is None:
                break
            hub.publish({k: v for k, v in ev.items() if k != "t_end"})
            if ev["kind"] == "partial":
                if a.partials and ev["src"]:
                    print(f"      ... {ev['src']}", end="\r")
                continue
            print(f"{ev['id']:>3}  {ev['lat_ready_s']:.2f}s  (asr {ev['asr_s']:.2f} + mt {ev['mt_s']:.2f}"
                  f"{', cut' if ev['forced'] else ''})\n     ID: {ev['src']}\n     EN: {ev['en']}")
            if cart:
                cart.q.put(ev)
            else:
                finish(ev)

    st = threading.Thread(target=sink, daemon=True)
    st.start()

    stop = threading.Event()
    if a.file:
        frames = file_frames(a.file, pace=not a.no_pace)
        print(f"Replaying {a.file}" + ("" if not a.no_pace else "  (unpaced: latency not meaningful)"))
    else:
        frames = live_frames(a.source, a.device, a.index, stop)
    print("Listening. Ctrl+C to stop.\n")

    last_partial = 0.0
    try:
        for frame, t in frames:
            for s in seg.push(frame, t):
                worker.finals.put(s)
                if worker.finals.qsize() > 3:
                    print("[warning] pipeline is falling behind real time; use a smaller model or --beam 1")
            if a.partials and seg.in_speech and not worker.busy and worker.partial.empty() \
                    and t - last_partial >= a.partial_every:
                snap = seg.snapshot()
                if snap is not None and len(snap) > SR // 2:
                    worker.partial.put(snap)
                    last_partial = t
    except KeyboardInterrupt:
        print("\nStopping...")
    finally:
        stop.set()
        for s in seg.flush():
            worker.finals.put(s)
        while worker.finals.qsize() or worker.busy:
            time.sleep(0.05)
        worker.finals.put(None)
        worker.join(timeout=30)
        time.sleep(0.1)
        out_q.put(None)
        st.join(timeout=5)
        if cart:
            while not cart.q.empty():
                time.sleep(0.05)
            cart.q.put(None)
            cart.join(timeout=15)
        logf.close()

    summarize(finals, bool(cart), a.log)


def summarize(finals, has_cart, log):
    if not finals:
        print("\nNo utterances were translated.")
        return

    def stat(vals):
        vals = sorted(vals)
        return (f"median {statistics.median(vals):.2f}  p95 {vals[max(0, round(0.95 * len(vals)) - 1)]:.2f}"
                f"  max {vals[-1]:.2f}")

    print(f"\n=== {len(finals)} utterances ===")
    print("end of speech -> English ready (s):", stat([e["lat_ready_s"] for e in finals]))
    if has_cart:
        posted = [e["lat_posted_s"] for e in finals if e.get("lat_posted_s")]
        if posted:
            print("end of speech -> posted in Teams (s):", stat(posted))
    print("ASR time (s):", stat([e["asr_s"] for e in finals]))
    print("MT time  (s):", stat([e["mt_s"] for e in finals]))
    print(f"Log: {log}")


if __name__ == "__main__":
    main()
