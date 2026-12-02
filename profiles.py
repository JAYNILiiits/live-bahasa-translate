"""
Model profiles: one table that maps a GPU size to a speech model + translation model.

Run `python profiles.py` to see which profile suits this PC.
The numbers in `est_gb` are planning estimates (weights + working memory), not measurements.
The service measures the real GPU memory use after loading and shows it on the admin page.
"""
from __future__ import annotations

import b1core

NLLB_600M = ("facebook/nllb-200-distilled-600M", "nllb-200-distilled-600M-ct2")
NLLB_1P3B = ("facebook/nllb-200-distilled-1.3B", "nllb-200-distilled-1.3B-ct2")

# order = from lightest to heaviest. `min_mb`: comfortable fit (shown as Recommended).
# `try_mb`: below this the profile is disabled; between try_mb and min_mb it is allowed with a warning.
PROFILES = [
    dict(id="cpu", name="CPU only", tag="Any PC", device="cpu", min_mb=0, try_mb=0, est_gb=0.0,
         asr="small", asr_ct="int8", interim=None, beam=1, mt=NLLB_600M, mt_ct="int8", mt_beam=2,
         speed=2, accuracy=2, blurb="Works on any PC. Slower, so captions trail the speaker by several seconds."),
    dict(id="lite", name="Lite", tag="2 GB GPU", device="cuda", min_mb=2800, try_mb=1800, est_gb=1.4,
         asr="small", asr_ct="int8_float16", interim=None, beam=2, mt=NLLB_600M, mt_ct="int8_float16", mt_beam=2,
         speed=5, accuracy=3, blurb="Smallest GPU setup. Fast, fine for clear speech."),
    dict(id="balanced", name="Balanced", tag="3 to 5 GB GPU", device="cuda", min_mb=3600, try_mb=2800, est_gb=1.9,
         asr="small", asr_ct="int8_float16", interim=None, beam=4, mt=NLLB_600M, mt_ct="int8_float16", mt_beam=4,
         speed=5, accuracy=3, blurb="Default for 4 GB cards. Low delay with a wider search for better words."),
    dict(id="accurate", name="Accurate", tag="6 GB GPU", device="cuda", min_mb=5500, try_mb=3800, est_gb=3.2,
         asr="large-v3-turbo", asr_ct="int8_float16", interim="small", beam=3, mt=NLLB_600M, mt_ct="int8_float16",
         mt_beam=4, speed=3, accuracy=4,
         blurb="Large Whisper for finals, small Whisper for the live grey line. Fewer wrong words, about 1 s slower."),
    dict(id="pro", name="Pro", tag="8 GB GPU", device="cuda", min_mb=7500, try_mb=6000, est_gb=5.6,
         asr="large-v3-turbo", asr_ct="float16", interim="small", beam=5, mt=NLLB_1P3B, mt_ct="float16", mt_beam=4,
         speed=3, accuracy=5,
         blurb="Full-precision large Whisper and the bigger translation model. First run converts a 5 GB model."),
    dict(id="max", name="Max", tag="12 GB+ GPU", device="cuda", min_mb=11500, try_mb=9000, est_gb=8.0,
         asr="large-v3", asr_ct="float16", interim="small", beam=5, mt=NLLB_1P3B, mt_ct="float16", mt_beam=5,
         speed=2, accuracy=5, blurb="Highest accuracy. Adds delay; for workstations."),
]
BY_ID = {p["id"]: p for p in PROFILES}
ALIASES = {"light": "balanced", "turbo": "accurate", "auto": "auto"}


def detect_hw(force=None):
    """{'gpu': name|None, 'vram_mb': float, 'cuda': bool}. `force` = 'cpu' ignores the GPU."""
    g = None if force == "cpu" else b1core.gpu_info()
    return {"gpu": g[0] if g else None, "vram_mb": g[1] if g else 0.0,
            "cuda": bool(g) and b1core.cuda_device_count() > 0}


def fit(p, hw):
    """'ok' | 'tight' | 'no' for one profile on this hardware."""
    if p["device"] == "cpu":
        return "ok"
    if not hw["gpu"]:
        return "no"
    mb = hw["vram_mb"]
    return "ok" if mb >= p["min_mb"] else ("tight" if mb >= p["try_mb"] else "no")


def auto_profile(hw):
    """Best profile that fits comfortably. Never picks 'max' on its own (it adds delay)."""
    if not hw["gpu"] or not hw["cuda"]:
        return "cpu"
    best = "cpu"
    for p in PROFILES:
        if p["id"] != "max" and p["device"] == "cuda" and fit(p, hw) == "ok":
            best = p["id"]
    return best if best != "cpu" else "lite"


def resolve(name, hw):
    name = ALIASES.get(name, name) if name else "auto"
    return auto_profile(hw) if name == "auto" else (name if name in BY_ID else auto_profile(hw))


def fallback_chain(pid, hw):
    """The chosen profile first, then each lighter one that fits, ending on CPU."""
    ids = [p["id"] for p in PROFILES]
    i = ids.index(pid)
    chain = [x for x in reversed(ids[: i + 1]) if x == pid or (BY_ID[x]["device"] == "cuda" and fit(BY_ID[x], hw) != "no")]
    if "cpu" not in chain:
        chain.append("cpu")
    return chain


def public_table(hw):
    out = []
    for p in PROFILES:
        out.append({"id": p["id"], "name": p["name"], "tag": p["tag"], "blurb": p["blurb"], "fit": fit(p, hw),
                    "est_gb": p["est_gb"], "speed": p["speed"], "accuracy": p["accuracy"],
                    "asr": p["asr"], "mt": p["mt"][0].split("/")[-1], "beam": p["beam"]})
    return out


if __name__ == "__main__":
    hw = detect_hw()
    print(f"GPU: {hw['gpu'] or 'none'}  VRAM: {hw['vram_mb']:.0f} MB  CUDA usable: {hw['cuda']}")
    print(f"Auto pick: {auto_profile(hw)}\n")
    print(f"{'id':9} {'fit':6} {'speech model':16} {'translation':34} {'~GB':>4}  note")
    for p in PROFILES:
        print(f"{p['id']:9} {fit(p, hw):6} {p['asr']:16} {p['mt'][0].split('/')[-1]:34} {p['est_gb']:4.1f}  {p['tag']}")
