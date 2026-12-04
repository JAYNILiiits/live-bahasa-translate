"""
Model profiles: one table that maps a GPU size to a speech model + translation model.

Run `python profiles.py` to see which profile suits this PC.
The numbers in `est_gb` are planning estimates (weights + working memory), not measurements.
The service measures the real GPU memory use after loading and shows it on the admin page.
"""
from __future__ import annotations

import importlib.util
import platform
import subprocess
import sys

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
PROFILES += [
    dict(id="mac_small", name="Mac Small", tag="8 GB Mac", device="mlx", min_mb=7500, try_mb=5500, est_gb=1.2,
         asr="mlx-community/whisper-small-mlx", asr_ct=None, interim=None, beam=1, mt=NLLB_600M, mt_ct="int8", mt_beam=3,
         speed=4, accuracy=3, blurb="Apple GPU speech model, small. Fast on any Apple Silicon Mac."),
    dict(id="mac_turbo", name="Mac Turbo", tag="16 GB Mac", device="mlx", min_mb=15000, try_mb=7500, est_gb=2.8,
         asr="mlx-community/whisper-large-v3-turbo", asr_ct=None, interim="mlx-community/whisper-small-mlx", beam=1,
         mt=NLLB_600M, mt_ct="int8", mt_beam=4, speed=3, accuracy=4,
         blurb="Large Whisper on the Apple GPU for finals, small for the live line. Fewer wrong words."),
    dict(id="mac_large", name="Mac Large", tag="32 GB+ Mac", device="mlx", min_mb=30000, try_mb=15000, est_gb=4.5,
         asr="mlx-community/whisper-large-v3-mlx", asr_ct=None, interim="mlx-community/whisper-small-mlx", beam=1,
         mt=NLLB_600M, mt_ct="int8", mt_beam=5, speed=2, accuracy=5,
         blurb="Full large Whisper on the Apple GPU. Highest accuracy on a Mac; more delay."),
]
NOT_AUTO = {"max", "mac_large"}  # never picked automatically: they add delay
BY_ID = {p["id"]: p for p in PROFILES}
ALIASES = {"light": "balanced", "turbo": "accurate", "auto": "auto"}


def _sysctl(name):
    try:
        return subprocess.run(["sysctl", "-n", name], capture_output=True, text=True, timeout=3).stdout.strip()
    except Exception:
        return ""


def detect_hw(force=None):
    """What this computer offers. `force` = 'cpu' ignores the GPU.
    gpu/vram_mb: NVIDIA GPU and its memory, or on a Mac the chip and its unified memory."""
    if force == "cpu":
        return {"gpu": None, "vram_mb": 0.0, "cuda": False, "mlx": False, "platform": "other",
                "accel": "CPU only (forced)", "unit": "GPU"}
    if sys.platform == "darwin":
        ram = float(_sysctl("hw.memsize") or 0) / 1048576
        arm = platform.machine() == "arm64"
        mlx = arm and importlib.util.find_spec("mlx_whisper") is not None
        chip = _sysctl("machdep.cpu.brand_string") or "Mac"
        return {"gpu": f"{chip} (unified memory)" if arm else None, "vram_mb": ram if arm else 0.0, "cuda": False,
                "mlx": mlx, "platform": "mac", "unit": "memory",
                "accel": "Apple GPU (MLX)" if mlx else ("mlx-whisper not installed" if arm else "CPU (Intel Mac)")}
    g = b1core.gpu_info()
    cuda = bool(g) and b1core.cuda_device_count() > 0
    return {"gpu": g[0] if g else None, "vram_mb": g[1] if g else 0.0, "cuda": cuda, "mlx": False,
            "platform": "other", "unit": "GPU",
            "accel": "CUDA ready" if cuda else ("CUDA libraries missing" if g else "no GPU")}


def ladder(hw):
    """Profile ids that make sense on this platform, lightest first."""
    fam = "mlx" if hw.get("platform") == "mac" else "cuda"
    return [p["id"] for p in PROFILES if p["device"] in ("cpu", fam)]


def fit(p, hw):
    """'ok' | 'tight' | 'no' for one profile on this hardware."""
    if p["device"] == "cpu":
        return "ok"
    if p["device"] == "cuda" and (hw.get("platform") == "mac" or not hw["gpu"]):
        return "no"
    if p["device"] == "mlx" and not hw.get("mlx"):
        return "no"
    mb = hw["vram_mb"]
    return "ok" if mb >= p["min_mb"] else ("tight" if mb >= p["try_mb"] else "no")


def auto_profile(hw):
    """Best profile that fits comfortably. Never picks one in NOT_AUTO (they add delay)."""
    if hw.get("platform") == "mac":
        if not hw.get("mlx"):
            return "cpu"
        best = "mac_small"
        for pid in ladder(hw):
            p = BY_ID[pid]
            if p["device"] == "mlx" and pid not in NOT_AUTO and fit(p, hw) == "ok":
                best = pid
        return best
    if not hw["gpu"] or not hw["cuda"]:
        return "cpu"
    best = "cpu"
    for pid in ladder(hw):
        p = BY_ID[pid]
        if p["device"] == "cuda" and pid not in NOT_AUTO and fit(p, hw) == "ok":
            best = pid
    return best if best != "cpu" else "lite"


def resolve(name, hw):
    name = ALIASES.get(name, name) if name else "auto"
    if name == "auto" or name not in BY_ID or name not in ladder(hw):
        return auto_profile(hw)
    return name


def fallback_chain(pid, hw):
    """The chosen profile first, then each lighter one that fits, ending on CPU."""
    ids = ladder(hw)
    if pid not in ids:
        pid = auto_profile(hw)
    i = ids.index(pid)
    chain = [x for x in reversed(ids[: i + 1]) if x == pid or x == "cpu" or fit(BY_ID[x], hw) != "no"]
    if "cpu" not in chain:
        chain.append("cpu")
    return chain


def public_table(hw):
    out = []
    for p in PROFILES:
        if p["id"] not in ladder(hw):
            continue
        out.append({"id": p["id"], "name": p["name"], "tag": p["tag"], "blurb": p["blurb"], "fit": fit(p, hw),
                    "est_gb": p["est_gb"], "speed": p["speed"], "accuracy": p["accuracy"],
                    "asr": p["asr"].split("/")[-1], "mt": p["mt"][0].split("/")[-1], "beam": p["beam"]})
    return out


if __name__ == "__main__":
    hw = detect_hw()
    print(f"GPU: {hw['gpu'] or 'none'}  memory: {hw['vram_mb']:.0f} MB  accelerator: {hw['accel']}")
    print(f"Auto pick: {auto_profile(hw)}\n")
    print(f"{'id':9} {'fit':6} {'speech model':16} {'translation':34} {'~GB':>4}  note")
    for p in PROFILES:
        if p["id"] not in ladder(hw):
            continue
        print(f"{p['id']:9} {fit(p, hw):6} {p['asr'].split('/')[-1]:16} {p['mt'][0].split('/')[-1]:34} {p['est_gb']:4.1f}  {p['tag']}")
