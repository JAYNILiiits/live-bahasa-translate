"""
Build 1 shared core: CUDA setup, hardware defaults, Whisper ASR, translators, glossary.

Design for low latency on GPU: every model runs through CTranslate2 (faster-whisper for
speech, CTranslate2 for NLLB). CTranslate2 ships its own CUDA kernels, so PyTorch does not
need a CUDA build; a CPU-only torch is enough for the VAD and the one-time NLLB conversion.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
NLLB_HF = "facebook/nllb-200-distilled-600M"
NLLB_CT2_DIR = HERE / "models" / "nllb-200-distilled-600M-ct2"

# Phrases Whisper tends to invent on silence or noise (Indonesian). Matched only on
# short outputs so a real sentence containing them is never dropped.
HALLUCINATIONS = (
    "terima kasih telah menonton", "terima kasih sudah menonton", "subtitle by",
    "amara.org", "sampai jumpa di video berikutnya", "jangan lupa subscribe",
    "terima kasih atas perhatiannya", "terima kasih kerana menonton", "terima kasih banyak telah menonton",
    "thanks for watching", "thank you for watching", "selamat menonton", "sampai jumpa lagi",
)


_CUDA_DIRS = None


def cuda_diagnosis():
    """Which CUDA 12 DLLs this program can see (for error messages)."""
    dirs = setup_cuda_dlls()
    found = {}
    for name in ("cublas64_12.dll", "cudnn64_9.dll"):
        found[name] = next((str(Path(d) / name) for d in dirs if (Path(d) / name).exists()), None)
    return dirs, found


def setup_cuda_dlls():
    """Windows: make pip-installed nvidia-cublas / nvidia-cudnn DLLs findable. No-op elsewhere."""
    global _CUDA_DIRS
    if os.name != "nt":
        return []
    if _CUDA_DIRS is not None:
        return _CUDA_DIRS
    added = []
    for p in list(sys.path):
        root = Path(p) / "nvidia"
        if not root.is_dir():
            continue
        for b in root.glob("*/bin"):
            try:
                os.add_dll_directory(str(b))
            except Exception:
                pass
            os.environ["PATH"] = str(b) + os.pathsep + os.environ.get("PATH", "")
            added.append(str(b))
    _CUDA_DIRS = added
    return added


def gpu_info():
    """(name, total_MB) of the first NVIDIA GPU, or None."""
    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=5)
        if out.returncode == 0 and out.stdout.strip():
            name, mem = out.stdout.strip().splitlines()[0].rsplit(",", 1)
            return name.strip(), float(mem)
    except Exception:
        pass
    return None


def pick_defaults(device=None):
    """Choose models and precisions that fit the hardware. Always overridable by flags."""
    g = gpu_info()
    if device is None:
        device = "cuda" if g else "cpu"
    if device == "cuda":
        mem = g[1] if g else 0
        if mem >= 7500:
            d = dict(asr="large-v3-turbo", asr_ct="float16", mt_ct="float16")
        elif mem >= 3500:
            d = dict(asr="large-v3-turbo", asr_ct="int8_float16", mt_ct="int8_float16")
        else:
            d = dict(asr="small", asr_ct="int8_float16", mt_ct="int8_float16")
    else:
        d = dict(asr="small", asr_ct="int8", mt_ct="int8")
    d["device"] = device
    d["gpu"] = g
    return d


def cuda_device_count():
    setup_cuda_dlls()
    try:
        import ctranslate2
        return ctranslate2.get_cuda_device_count()
    except Exception:
        return 0


# ------------------------------------------------------------------ de-looping ---
_LOOP = re.compile(r"(\b[\w']+(?:\s+[\w']+){0,3}?)(?:[\s,.\-]+\1\b){2,}", re.I)


def collapse_loops(text):
    """'later later later later' -> 'later'. Only runs repeated 3+ times are touched,
    so a normal 'very very good' or 'no, no' stays."""
    prev = None
    while prev != text:
        prev, text = text, _LOOP.sub(r"\1", text)
    return text.strip()


# ------------------------------------------------------------------ glossary ---
def load_terms(path):
    """File lines: `bahasa term` or `bahasa term<TAB>english form`. '#' starts a comment."""
    terms, repl = [], {}
    if not path:
        return terms, repl
    for ln in Path(path).read_text(encoding="utf-8-sig").splitlines():
        ln = ln.strip()
        if not ln or ln.startswith("#"):
            continue
        parts = [p.strip() for p in ln.split("\t")]
        terms.append(parts[0])
        if len(parts) > 1 and parts[1]:
            repl[parts[0]] = parts[1]
    return terms, repl


def apply_glossary(text, repl):
    for k, v in repl.items():
        text = re.sub(r"\b" + re.escape(k) + r"\b", v, text, flags=re.I)
    return text


# ----------------------------------------------------------------------- ASR ---
WHISPER_CT2_DIR = HERE / "models" / "whisper-ct2"
_BUILTIN = {"tiny", "tiny.en", "base", "base.en", "small", "small.en", "medium", "medium.en", "large-v1",
            "large-v2", "large-v3", "large", "large-v3-turbo", "turbo", "distil-small.en", "distil-medium.en",
            "distil-large-v2", "distil-large-v3"}
_CT2_OWNERS = ("Systran/", "deepdml/", "mobiuslabsgmbh/", "guillaumekln/")


def resolve_whisper(name):
    """A faster-whisper size name or CT2 repo is used as is. A regular Hugging Face Whisper repo
    (for example an Indonesian fine-tune) is converted once to CTranslate2 and cached."""
    if name in _BUILTIN or name.startswith(_CT2_OWNERS) or Path(name).exists() or "/" not in name:
        return name
    out = WHISPER_CT2_DIR / name.replace("/", "__")
    if (out / "model.bin").exists():
        return str(out)
    print(f"First run: converting {name} to CTranslate2 (one time, a few minutes, needs torch + transformers)...")
    from ctranslate2.converters import TransformersConverter
    out.parent.mkdir(parents=True, exist_ok=True)
    try:
        TransformersConverter(name, copy_files=["tokenizer.json", "preprocessor_config.json"],
                              load_as_float16=True).convert(str(out), quantization="float16", force=True)
    except Exception as e:  # repo without tokenizer.json: faster-whisper falls back to the stock tokenizer
        print(f"  (retrying without tokenizer.json: {type(e).__name__})")
        TransformersConverter(name, copy_files=["preprocessor_config.json"],
                              load_as_float16=True).convert(str(out), quantization="float16", force=True)
    return str(out)


class Asr:
    """faster-whisper, tuned for short finished utterances and low latency."""

    def __init__(self, model, device, compute_type, beam=1, terms=None):
        setup_cuda_dlls()
        from faster_whisper import WhisperModel
        self.m = WhisperModel(resolve_whisper(model), device=device, compute_type=compute_type)
        self.beam = beam
        self.prompt = ("Istilah: " + ", ".join(terms) + ".") if terms else None

    def warmup(self):
        import numpy as np
        t = np.linspace(0, 1, 16000, dtype="float32")
        self.transcribe(0.05 * np.sin(2 * np.pi * 220 * t))

    @staticmethod
    def _level(audio):
        """Bring quiet speech up to a normal level (limited gain, so noise is not blown up)."""
        import numpy as np
        peak = float(np.max(np.abs(audio))) if len(audio) else 0.0
        if 0.005 < peak < 0.6:
            audio = audio * min(8.0, 0.7 / peak)
        return audio

    def transcribe(self, audio, final=True):
        """final=True: careful decode (beam search, retries on garbage). final=False: fast interim guess."""
        audio = self._level(audio)
        extra = dict(temperature=(0.0, 0.2, 0.4), compression_ratio_threshold=2.4,
                     log_prob_threshold=-1.0, no_speech_threshold=0.6) if final else dict(temperature=0.0)
        segs, _ = self.m.transcribe(
            audio, language="id", task="transcribe", beam_size=self.beam if final else 1,
            condition_on_previous_text=False, without_timestamps=True, vad_filter=False,
            initial_prompt=self.prompt, **extra)
        parts = []
        for s in segs:  # generator: decoding happens here
            if s.no_speech_prob > 0.6 and s.avg_logprob < -1.0:
                continue
            parts.append(s.text.strip())
        text = collapse_loops(" ".join(p for p in parts if p).strip())
        low = text.lower().strip(" .!?,")
        if len(low) < 60 and any(h in low for h in HALLUCINATIONS):
            return ""
        return text


class MlxAsr(Asr):
    """Whisper on the Apple GPU through MLX (Apple Silicon Macs). Greedy decoding with temperature
    fallback; MLX Whisper has no beam search, so the beam setting does not apply here."""

    def __init__(self, repo, terms=None):
        import mlx_whisper
        self.mlx, self.repo, self.beam = mlx_whisper, repo, 1
        self.prompt = ("Istilah: " + ", ".join(terms) + ".") if terms else None
        self.interim = None

    def transcribe(self, audio, final=True):
        audio = self._level(audio).astype("float32")
        extra = dict(temperature=(0.0, 0.2, 0.4), compression_ratio_threshold=2.4,
                     logprob_threshold=-1.0, no_speech_threshold=0.6) if final else dict(temperature=0.0)
        r = self.mlx.transcribe(audio, path_or_hf_repo=self.repo, language="id", task="transcribe",
                                condition_on_previous_text=False, initial_prompt=self.prompt,
                                word_timestamps=False, verbose=None, **extra)
        parts = []
        segs = r.get("segments") or []
        for s in segs:
            if s.get("no_speech_prob", 0.0) > 0.6 and s.get("avg_logprob", 0.0) < -1.0:
                continue
            parts.append(s.get("text", "").strip())
        text = " ".join(p for p in parts if p).strip() if segs else str(r.get("text", "")).strip()
        text = collapse_loops(text)
        low = text.lower().strip(" .!?,")
        if len(low) < 60 and any(h in low for h in HALLUCINATIONS):
            return ""
        return text


# --------------------------------------------------------------- translators ---
def ensure_nllb_ct2(ct_dir=NLLB_CT2_DIR, hf=NLLB_HF):
    ct_dir = Path(ct_dir)
    if (ct_dir / "model.bin").exists():
        return ct_dir
    print(f"First run: converting {hf} to CTranslate2 (downloads about 2.5 GB, one time)...")
    from ctranslate2.converters import TransformersConverter
    ct_dir.parent.mkdir(parents=True, exist_ok=True)
    TransformersConverter(hf).convert(str(ct_dir), quantization="float16", force=True)
    return ct_dir


class NllbCt2:
    """NLLB-200 distilled 600M on CTranslate2: much faster than the transformers version."""

    def __init__(self, device, compute_type, ct_dir=NLLB_CT2_DIR, hf=NLLB_HF, beam=2):
        setup_cuda_dlls()
        import ctranslate2
        import transformers
        ct_dir = ensure_nllb_ct2(ct_dir, hf)
        self.tr = ctranslate2.Translator(str(ct_dir), device=device, compute_type=compute_type)
        self.tok = transformers.AutoTokenizer.from_pretrained(hf, src_lang="ind_Latn")
        self.beam = beam

    def __call__(self, text):
        if not text:
            return ""
        # NLLB handles one sentence at a time and drops the rest of a longer input, so split first
        sents = [x for x in re.split(r"(?<=[.!?])\s+", text.strip()) if x]
        if not sents:
            return ""
        srcs = [self.tok.convert_ids_to_tokens(self.tok.encode(x)) for x in sents]
        longest = max(len(x) for x in srcs)
        res = self.tr.translate_batch(
            srcs, target_prefix=[["eng_Latn"]] * len(srcs), beam_size=self.beam,
            max_decoding_length=min(256, max(12, int(longest * 2.0) + 8)),  # output cannot run far past the input
            repetition_penalty=1.15, no_repeat_ngram_size=3)
        outs = [self.tok.decode(self.tok.convert_tokens_to_ids(r.hypotheses[0][1:]),
                                skip_special_tokens=True).strip() for r in res]
        return collapse_loops(" ".join(o for o in outs if o))


OPUS_HF = "Helsinki-NLP/opus-mt-id-en"          # Apache-2.0: fine for commercial use (NLLB is non-commercial)
OPUS_CT2_DIR = HERE / "models" / "opus-mt-id-en-ct2"


class OpusCt2:
    """Opus-MT Indonesian->English on CTranslate2. Commercially licensed (Apache-2.0), small and fast."""

    def __init__(self, device, compute_type, beam=4, ct_dir=OPUS_CT2_DIR, hf=OPUS_HF):
        setup_cuda_dlls()
        import ctranslate2
        import transformers
        ct_dir = Path(ct_dir)
        if not (ct_dir / "model.bin").exists():
            print(f"First run: converting {hf} to CTranslate2 (one time, small download)...")
            from ctranslate2.converters import TransformersConverter
            ct_dir.parent.mkdir(parents=True, exist_ok=True)
            TransformersConverter(hf).convert(str(ct_dir), quantization="float16", force=True)
        self.tr = ctranslate2.Translator(str(ct_dir), device=device, compute_type=compute_type)
        self.tok = transformers.AutoTokenizer.from_pretrained(hf)
        self.beam = beam

    def __call__(self, text):
        if not text:
            return ""
        sents = [x for x in re.split(r"(?<=[.!?])\s+", text.strip()) if x]
        if not sents:
            return ""
        srcs = [self.tok.convert_ids_to_tokens(self.tok.encode(x)) for x in sents]
        longest = max(len(x) for x in srcs)
        res = self.tr.translate_batch(srcs, beam_size=self.beam, repetition_penalty=1.15, no_repeat_ngram_size=3,
                                      max_decoding_length=min(256, max(12, int(longest * 2.0) + 8)))
        outs = [self.tok.decode(self.tok.convert_tokens_to_ids(r.hypotheses[0]), skip_special_tokens=True).strip()
                for r in res]
        return collapse_loops(" ".join(o for o in outs if o))


class OllamaMT:
    """Local LLM translator through Ollama. Slower than NLLB, usually more fluent."""

    def __init__(self, model="qwen2.5:7b", url="http://localhost:11434", terms=None):
        self.model = model
        self.url = url.rstrip("/") + "/api/generate"
        self.terms = terms or []
        self("selamat pagi")  # load the model now so the first real utterance is not slow

    def __call__(self, text):
        if not text:
            return ""
        prompt = ("Translate this Indonesian speech transcript into natural English. "
                  "Output only the translation, nothing else.\n")
        if self.terms:
            prompt += "Keep these terms as written: " + ", ".join(self.terms) + ".\n"
        prompt += "\n" + text
        body = json.dumps({"model": self.model, "prompt": prompt, "stream": False,
                           "keep_alive": "30m", "options": {"temperature": 0}}).encode()
        req = urllib.request.Request(self.url, body, {"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.loads(r.read())["response"].strip()


def load_nllb_ct2(device, compute_type, beam=2):
    return NllbCt2(device, compute_type, beam=beam)
