"""
Build 1 - Day 4 benchmark: Bahasa Indonesia speech -> English text.

Candidates
  A  faster-whisper + NLLB-200 distilled (transformers)
  A2 faster-whisper + NLLB-200 distilled on CTranslate2 (the live pipeline's stack)
  B  faster-whisper + local LLM through Ollama
  C  SeamlessM4T v2 speech->English text (offline model, see caveat)
  dummy  fake candidate, only to self-test the harness (no models needed)

What it measures, per clip and per candidate
  latency   seconds from "whole clip handed to the pipeline" to final English text
            (split into ASR and translation), and real-time factor = latency / audio length
  memory    peak process RAM (RSS), and peak GPU memory if nvidia-smi exists
  accuracy  WER of the Bahasa transcript (needs ref_id), chrF and BLEU of the English
            (needs ref_en). Without references you still get latency and memory.

CAVEAT: this is an OFFLINE benchmark. It feeds each finished clip, so it measures
"time to final text after the speaker stops", not first-partial latency in a live
stream. Streaming behaviour is Day 5.

Install (use Python 3.11 or 3.12 in a venv; 3.14 may lack wheels for torch/ctranslate2):
  pip install faster-whisper transformers sentencepiece sacrebleu jiwer psutil soundfile
  pip install torch            (CUDA build from pytorch.org if you have an NVIDIA GPU)
  Ollama: install from ollama.com, then   ollama pull qwen2.5:7b

Samples: put clips in a folder (wav/mp3/m4a/flac, ideally 5-30 s each). Optional
samples.csv in that folder with columns: file,ref_id,ref_en

Run
  python benchmark.py --samples samples --candidates A,B,C
  python benchmark.py --selftest
"""
import argparse
import csv
import gc
import json
import re
import statistics
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

import psutil

sys.path.insert(0, str(Path(__file__).resolve().parent))

AUDIO_EXT = {".wav", ".mp3", ".m4a", ".flac", ".ogg", ".opus"}


# ----------------------------------------------------------------- memory ---
def gpu_used_mb():
    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=3)
        if out.returncode == 0 and out.stdout.strip():
            return float(out.stdout.strip().splitlines()[0])
    except Exception:
        pass
    return None


class MemSampler(threading.Thread):
    """Samples process RSS and GPU memory every 0.2 s while running."""

    def __init__(self):
        super().__init__(daemon=True)
        self.proc = psutil.Process()
        self.stop_flag = threading.Event()
        self.peak_rss = 0.0
        self.peak_gpu = None

    def run(self):
        while not self.stop_flag.is_set():
            self.peak_rss = max(self.peak_rss, self.proc.memory_info().rss / 1e6)
            g = gpu_used_mb()
            if g is not None:
                self.peak_gpu = g if self.peak_gpu is None else max(self.peak_gpu, g)
            time.sleep(0.2)

    def stop(self):
        self.stop_flag.set()
        self.join(timeout=2)


# ------------------------------------------------------------- candidates ---
def load_audio(path):
    from faster_whisper.audio import decode_audio
    return decode_audio(str(path), sampling_rate=16000)


class Dummy:
    name = "dummy"

    def load(self, a):
        time.sleep(0.2)

    def run(self, path, audio):
        time.sleep(0.1)
        t0 = time.perf_counter()
        time.sleep(0.05)
        return "halo dunia", "hello world", 0.1, time.perf_counter() - t0

    def unload(self):
        pass


class WhisperASR:
    def load_asr(self, a):
        from faster_whisper import WhisperModel
        self.device = a.device
        ctype = a.compute_type or ("float16" if a.device == "cuda" else "int8")
        self.asr = WhisperModel(a.asr_model, device=a.device, compute_type=ctype)
        self.beam = a.beam

    def transcribe(self, audio):
        t0 = time.perf_counter()
        segs, _ = self.asr.transcribe(audio, language="id", beam_size=self.beam,
                                      condition_on_previous_text=False)
        text = " ".join(s.text.strip() for s in segs).strip()  # generator: consumed here
        return text, time.perf_counter() - t0


class CandA(WhisperASR):
    name = "A_whisper+nllb"

    def load(self, a):
        import torch
        from transformers import AutoModelForSeq2SeqLM, AutoTokenizer
        self.load_asr(a)
        self.torch = torch
        self.tok = AutoTokenizer.from_pretrained(a.nllb_model, src_lang="ind_Latn")
        self.mt = AutoModelForSeq2SeqLM.from_pretrained(a.nllb_model)
        self.dev = "cuda" if a.device == "cuda" else "cpu"
        self.mt.to(self.dev).eval()

    def translate(self, text):
        t0 = time.perf_counter()
        if not text:
            return "", 0.0
        enc = self.tok(text, return_tensors="pt", truncation=True, max_length=512).to(self.dev)
        with self.torch.no_grad():
            out = self.mt.generate(
                **enc, forced_bos_token_id=self.tok.convert_tokens_to_ids("eng_Latn"),
                max_new_tokens=256, num_beams=2)
        return self.tok.batch_decode(out, skip_special_tokens=True)[0], time.perf_counter() - t0

    def run(self, path, audio):
        src, t_asr = self.transcribe(audio)
        en, t_mt = self.translate(src)
        return src, en, t_asr, t_mt

    def unload(self):
        del self.asr, self.mt, self.tok
        gc.collect()
        if self.dev == "cuda":
            self.torch.cuda.empty_cache()


class CandA2:
    """Same stack as live_translate.py: faster-whisper + NLLB on CTranslate2 (fast)."""
    name = "A2_whisper+nllb-ct2"

    def load(self, a):
        import b1core
        b1core.setup_cuda_dlls()
        ct = a.compute_type or ("float16" if a.device == "cuda" else "int8")
        self.asr = b1core.Asr(a.asr_model, a.device, ct, beam=a.beam)
        self.mt = b1core.load_nllb_ct2(a.device, ct)

    def run(self, path, audio):
        t0 = time.perf_counter()
        src = self.asr.transcribe(audio)
        t1 = time.perf_counter()
        en = self.mt(src)
        return src, en, t1 - t0, time.perf_counter() - t1

    def unload(self):
        del self.asr, self.mt
        gc.collect()


class CandB(WhisperASR):
    name = "B_whisper+llm"

    def load(self, a):
        self.load_asr(a)
        self.llm = a.llm
        self.url = a.ollama_url.rstrip("/") + "/api/generate"
        self.translate("selamat pagi")  # make Ollama load the model now, not in the timing

    def translate(self, text):
        t0 = time.perf_counter()
        if not text:
            return "", 0.0
        prompt = ("Translate this Indonesian speech transcript into natural English. "
                  "Output only the translation, nothing else.\n\n" + text)
        body = json.dumps({"model": self.llm, "prompt": prompt, "stream": False,
                           "options": {"temperature": 0}}).encode()
        req = urllib.request.Request(self.url, body, {"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=300) as r:
            en = json.loads(r.read())["response"].strip()
        return en, time.perf_counter() - t0

    def run(self, path, audio):
        src, t_asr = self.transcribe(audio)
        en, t_mt = self.translate(src)
        return src, en, t_asr, t_mt

    def unload(self):
        del self.asr
        gc.collect()


class CandC:
    name = "C_seamless"

    def load(self, a):
        import torch
        from transformers import AutoProcessor, SeamlessM4Tv2ForSpeechToText
        self.torch = torch
        self.dev = "cuda" if a.device == "cuda" else "cpu"
        self.proc = AutoProcessor.from_pretrained(a.seamless_model)
        self.model = SeamlessM4Tv2ForSpeechToText.from_pretrained(a.seamless_model)
        self.model.to(self.dev).eval()

    def run(self, path, audio):
        t0 = time.perf_counter()
        inp = self.proc(audios=audio, sampling_rate=16000, return_tensors="pt").to(self.dev)
        with self.torch.no_grad():
            out = self.model.generate(**inp, tgt_lang="eng")
        en = self.proc.batch_decode(out, skip_special_tokens=True)[0].strip()
        return "", en, 0.0, time.perf_counter() - t0  # no Bahasa transcript from this model

    def unload(self):
        del self.model, self.proc
        gc.collect()
        if self.dev == "cuda":
            self.torch.cuda.empty_cache()


CANDS = {"A": CandA, "A2": CandA2, "B": CandB, "C": CandC, "DUMMY": Dummy}


# ---------------------------------------------------------------- scoring ---
def norm(s):
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s]", " ", s.lower())).strip()


def score(src, en, ref_id, ref_en):
    wer = chrf = bleu = None
    try:
        if ref_id and src:
            import jiwer
            wer = jiwer.wer(norm(ref_id), norm(src))
        if ref_en and en:
            import sacrebleu
            chrf = sacrebleu.sentence_chrf(en, [ref_en]).score
            bleu = sacrebleu.sentence_bleu(en, [ref_en]).score
    except ImportError as e:
        print(f"  (scoring skipped: {e})")
    return wer, chrf, bleu


# ------------------------------------------------------------------- main ---
def read_samples(folder):
    folder = Path(folder)
    refs = {}
    mf = folder / "samples.csv"
    if mf.exists():
        with open(mf, newline="", encoding="utf-8-sig") as f:
            for r in csv.DictReader(f):
                refs[r["file"].strip()] = (r.get("ref_id", "").strip(), r.get("ref_en", "").strip())
    files = sorted(p for p in folder.iterdir() if p.suffix.lower() in AUDIO_EXT)
    return [(p, *refs.get(p.name, ("", ""))) for p in files]


def fmt(x, nd=2):
    return "-" if x is None else f"{x:.{nd}f}"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--samples", default="samples")
    ap.add_argument("--candidates", default="A2,B,C", help="A2 = fast CTranslate2 stack (recommended); A = slower transformers NLLB")
    ap.add_argument("--out", default="results")
    ap.add_argument("--device", default=None, help="cuda or cpu (auto if omitted)")
    ap.add_argument("--compute-type", dest="compute_type", default=None)
    ap.add_argument("--asr-model", default="large-v3-turbo",
                    help="faster-whisper model name or path (e.g. a CTranslate2 Indonesian fine-tune)")
    ap.add_argument("--beam", type=int, default=1)
    ap.add_argument("--nllb-model", default="facebook/nllb-200-distilled-600M")
    ap.add_argument("--llm", default="qwen2.5:7b")
    ap.add_argument("--ollama-url", default="http://localhost:11434")
    ap.add_argument("--seamless-model", default="facebook/seamless-m4t-v2-large")
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args()

    if a.device is None:
        a.device = "cuda" if gpu_used_mb() is not None else "cpu"
    if a.selftest:
        a.candidates = "dummy"
        samples = [(Path("selftest.wav"), "halo dunia", "hello world")]
    else:
        samples = read_samples(a.samples)
        if not samples:
            sys.exit(f"No audio files found in {a.samples}")
    print(f"device={a.device}  clips={len(samples)}  candidates={a.candidates}")

    rows, summary = [], []
    for key in [c.strip().upper() for c in a.candidates.split(",")]:
        cand = CANDS[key]()
        print(f"\n== {cand.name}")
        sampler = MemSampler()
        sampler.start()
        t0 = time.perf_counter()
        try:
            cand.load(a)
        except Exception as e:
            sampler.stop()
            print(f"  LOAD FAILED: {type(e).__name__}: {e}")
            summary.append((cand.name, None, None, None, None, None, None, None, "load failed"))
            continue
        load_s = time.perf_counter() - t0

        def get_audio(p):
            return None if a.selftest else load_audio(p)

        first = get_audio(samples[0][0])
        try:
            cand.run(samples[0][0], first)  # warm-up, not timed
        except Exception as e:
            print(f"  WARM-UP FAILED: {type(e).__name__}: {e}")
        lat, rtf, wers, chrfs = [], [], [], []
        for path, ref_id, ref_en in samples:
            audio = get_audio(path)
            dur = 0.0 if audio is None else len(audio) / 16000
            t1 = time.perf_counter()
            try:
                src, en, t_asr, t_mt = cand.run(path, audio)
            except Exception as e:
                print(f"  {path.name}: FAILED {type(e).__name__}: {e}")
                continue
            total = time.perf_counter() - t1
            wer, chrf, bleu = score(src, en, ref_id, ref_en)
            lat.append(total)
            if dur:
                rtf.append(total / dur)
            if wer is not None:
                wers.append(wer)
            if chrf is not None:
                chrfs.append(chrf)
            rows.append(dict(candidate=cand.name, file=path.name, audio_s=round(dur, 2),
                             asr_s=round(t_asr, 3), mt_s=round(t_mt, 3), total_s=round(total, 3),
                             rtf=round(total / dur, 3) if dur else "", wer=wer, chrf=chrf, bleu=bleu,
                             src=src, en=en))
            print(f"  {path.name}: {fmt(total)} s (asr {fmt(t_asr)} + mt {fmt(t_mt)})  "
                  f"audio {fmt(dur, 1)} s  -> {en[:70]}")
        sampler.stop()
        p95 = sorted(lat)[max(0, int(round(0.95 * len(lat))) - 1)] if lat else None
        summary.append((cand.name, load_s, statistics.median(lat) if lat else None, p95,
                        statistics.median(rtf) if rtf else None, sampler.peak_rss, sampler.peak_gpu,
                        statistics.mean(wers) if wers else None,
                        statistics.mean(chrfs) if chrfs else None))
        cand.unload()
        gc.collect()

    out = Path(a.out)
    out.mkdir(exist_ok=True)
    if rows:
        with open(out / "clips.csv", "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
            w.writeheader()
            w.writerows(rows)
    head = ["candidate", "load_s", "median_latency_s", "p95_latency_s", "median_rtf",
            "peak_ram_MB", "peak_gpu_MB", "mean_WER", "mean_chrF"]
    with open(out / "summary.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(head)
        for s in summary:
            w.writerow([s[0]] + [fmt(v, 3) if isinstance(v, float) else v for v in s[1:]])

    print("\n" + " | ".join(head))
    for s in summary:
        print(" | ".join([s[0]] + [fmt(v) if not isinstance(v, str) else v for v in s[1:]]))
    print(f"\nSaved {out / 'summary.csv'} and {out / 'clips.csv'}")
    print("Peak RAM/GPU are for the whole process during that candidate (load + run). "
          "GPU memory is whole-GPU usage from nvidia-smi, so close other GPU apps first.")


if __name__ == "__main__":
    main()
