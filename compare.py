"""Compare speech models on the SAME Bahasa clips: speed and (optionally) accuracy.

Put 10-20 short, clear Bahasa clips (.wav, any rate) in a folder, for example samples/.
For accuracy, add samples/refs.csv with one line per clip:
    file,ref_id,ref_en
    clip1.wav,"teks bahasa yang benar","the correct English"
(ref_id = what was really said, ref_en = a good English translation; either may be left empty.)

Run (from this folder, same Python as the service):
    python compare.py --clips samples
    python compare.py --clips samples --asr small,kesavamas/whisper-small-id,large-v3-turbo --beam 3

Nothing is kept except results/compare.csv. Models other than the built-in sizes are
converted to CTranslate2 on first use (one time).
"""
from __future__ import annotations

import argparse
import csv
import gc
import re
import statistics as st
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import b1core  # noqa: E402
import live_translate as L  # noqa: E402


def norm(t):
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s]", " ", (t or "").lower())).strip()


def wer(ref, hyp):
    r, h = norm(ref).split(), norm(hyp).split()
    if not r:
        return None
    d = list(range(len(h) + 1))
    for i, rw in enumerate(r, 1):
        prev, d[0] = d[0], i
        for j, hw in enumerate(h, 1):
            cur = min(d[j] + 1, d[j - 1] + 1, prev + (rw != hw))
            prev, d[j] = d[j], cur
    return d[len(h)] / len(r)


def chrf(ref, hyp):
    try:
        import sacrebleu
        return sacrebleu.sentence_chrf(hyp, [ref]).score
    except Exception:
        return None


def free_gpu():
    gc.collect()
    try:
        import torch
        torch.cuda.empty_cache()
    except Exception:
        pass


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--clips", default="samples")
    ap.add_argument("--asr", default="small,large-v3-turbo", help="comma-separated Whisper models to compare")
    ap.add_argument("--beam", type=int, default=3)
    ap.add_argument("--hw", choices=["cuda", "cpu"], default=None)
    ap.add_argument("--compute-type", default=None)
    ap.add_argument("--no-mt", action="store_true", help="speech recognition only")
    ap.add_argument("--terms", default=None)
    ap.add_argument("--out", default="results/compare.csv")
    a = ap.parse_args()

    clips = sorted(p for p in Path(a.clips).glob("*") if p.suffix.lower() in (".wav", ".flac", ".mp3", ".ogg", ".m4a"))
    if not clips:
        sys.exit(f"No audio clips in {a.clips}. Add .wav files first.")
    refs = {}
    rf = Path(a.clips) / "refs.csv"
    if rf.exists():
        with open(rf, newline="", encoding="utf-8-sig") as f:
            for row in csv.DictReader(f):
                refs[row["file"].strip()] = row
    d = b1core.pick_defaults(a.hw)
    device = d["device"]
    ct = a.compute_type or ("int8_float16" if device == "cuda" else "int8")
    terms, repl = b1core.load_terms(a.terms)
    print(f"Hardware: {d['gpu'] or 'CPU only'} -> {device}, {ct}; {len(clips)} clips, beam {a.beam}")

    audio = {c.name: L.load_audio_16k(str(c)) for c in clips}
    mt = None
    if not a.no_mt:
        t0 = time.monotonic()
        mt = b1core.NllbCt2(device, d["mt_ct"])
        mt("selamat pagi")
        print(f"MT loaded in {time.monotonic() - t0:.1f} s")

    rows, summary = [], []
    for name in [m.strip() for m in a.asr.split(",") if m.strip()]:
        print(f"\n=== {name} ===")
        try:
            t0 = time.monotonic()
            asr = b1core.Asr(name, device, ct, beam=a.beam, terms=terms)
            asr.warmup()
            load_s = time.monotonic() - t0
        except Exception as e:
            print(f"  could not load: {type(e).__name__}: {e}")
            summary.append((name, None, None, None, None, None))
            free_gpu()
            continue
        print(f"  loaded in {load_s:.1f} s")
        asr_t, mt_t, wers, chrfs = [], [], [], []
        for c in clips:
            x = audio[c.name]
            t1 = time.monotonic()
            src = asr.transcribe(x)
            t2 = time.monotonic()
            en = mt(src) if (mt and src) else ""
            t3 = time.monotonic()
            if repl:
                en = b1core.apply_glossary(en, repl)
            r = refs.get(c.name, {})
            w = wer(r.get("ref_id", ""), src) if r.get("ref_id") else None
            cf = chrf(r["ref_en"], en) if (r.get("ref_en") and en) else None
            asr_t.append(t2 - t1)
            mt_t.append(t3 - t2)
            if w is not None:
                wers.append(w)
            if cf is not None:
                chrfs.append(cf)
            print(f"  {c.name} ({len(x) / 16000:.1f}s audio)  asr {t2 - t1:.2f}s")
            print(f"     id: {src}")
            if en:
                print(f"     en: {en}")
            rows.append(dict(model=name, clip=c.name, audio_s=round(len(x) / 16000, 2), asr_s=round(t2 - t1, 3),
                             mt_s=round(t3 - t2, 3), src=src, en=en,
                             wer=None if w is None else round(w, 3), chrf=None if cf is None else round(cf, 1)))
        summary.append((name, st.median(asr_t), max(asr_t), st.median(mt_t),
                        st.mean(wers) if wers else None, st.mean(chrfs) if chrfs else None))
        del asr
        free_gpu()

    print("\n================ SUMMARY ================")
    print(f"{'model':42s} {'asr med':>8s} {'asr max':>8s} {'mt med':>7s} {'WER':>6s} {'chrF':>6s}")
    for n, am, ax, mm, w, cf in summary:
        if am is None:
            print(f"{n:42s}   (failed to load)")
            continue
        print(f"{n:42s} {am:8.2f} {ax:8.2f} {mm:7.2f} "
              f"{'-' if w is None else f'{w:.2f}':>6s} {'-' if cf is None else f'{cf:.0f}':>6s}")
    print("asr/mt times are per clip, seconds. Add a pause wait of about 0.3 s for end-to-end lag. "
          "Lower WER and higher chrF are better.")
    outp = Path(a.out)
    outp.parent.mkdir(parents=True, exist_ok=True)
    if rows:
        with open(outp, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
            w.writeheader()
            w.writerows(rows)
        print(f"Per-clip results: {outp}")


if __name__ == "__main__":
    main()
