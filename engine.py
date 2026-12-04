"""
Engine manager: loads the speech + translation models for a profile, reports progress,
falls back to a lighter profile if the GPU runs out of memory, and swaps profiles while running.
The web server never waits for this: it is up first and shows what is happening.
"""
from __future__ import annotations

import gc
import os
import statistics
import subprocess
import threading
import time
from pathlib import Path

import b1core
import profiles as P


class CudaUnavailable(RuntimeError):
    pass


def _hf_cache_dirs():
    roots = []
    if os.environ.get("HF_HUB_CACHE"):
        roots.append(Path(os.environ["HF_HUB_CACHE"]))
    roots.append(Path(os.environ.get("HF_HOME") or Path.home() / ".cache" / "huggingface") / "hub")
    return [r for r in roots if r.is_dir()]


def cache_mb():
    """Size of the Hugging Face download cache (grows while a model downloads)."""
    total = 0
    for root in _hf_cache_dirs():
        for dp, _, fs in os.walk(root):
            for f in fs:
                try:
                    fp = os.path.join(dp, f)
                    if not os.path.islink(fp):
                        total += os.path.getsize(fp)
                except OSError:
                    pass
    return total / 1048576


def gpu_used_mb():
    try:
        o = subprocess.run(["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
                           capture_output=True, text=True, timeout=4)
        if o.returncode == 0 and o.stdout.strip():
            return float(o.stdout.strip().splitlines()[0])
    except Exception:
        pass
    return None


class EngineMgr:
    def __init__(self, a, worker, audit, load_stub=None):
        self.a, self.worker, self.audit, self.load_stub = a, worker, audit, load_stub
        self.hw = P.detect_hw(a.hw) if a.engine != "stub" else {"gpu": None, "vram_mb": 0.0, "cuda": False, "mlx": False,
                                                                "platform": "other", "accel": "stub", "unit": "GPU"}
        self.lock = threading.Lock()
        self.busy = False
        self.ready = False
        self.profile = None
        self.requested = None
        self.stage, self.detail, self.error, self.note = "Starting", "", None, ""
        self.t0 = time.time()
        self.cache0 = cache_mb()
        self.vram_after = None
        self.lat = []          # recent end-of-speech -> English delays (seconds)
        self.lat_lock = threading.Lock()
        self.done_evt = threading.Event()

    # ---- status ----
    def _set(self, stage, detail=""):
        self.stage, self.detail = stage, detail
        print(f"[engine] {stage}" + (f" - {detail}" if detail else ""))

    def record_latency(self, s):
        with self.lat_lock:
            self.lat.append(float(s))
            del self.lat[:-60]

    def public(self):
        loading = self.busy
        return {"ready": self.ready and not loading, "loading": loading, "stage": self.stage, "detail": self.detail,
                "elapsed_s": int(time.time() - self.t0) if loading or not self.ready else 0,
                "downloaded_mb": int(max(0, cache_mb() - self.cache0)) if loading else 0,
                "error": self.error}

    def admin(self):
        with self.lat_lock:
            lat = sorted(self.lat)
        stats = {}
        if lat:
            stats = {"n": len(lat), "median": round(statistics.median(lat), 2),
                     "p95": round(lat[min(len(lat) - 1, int(len(lat) * 0.95))], 2), "last": round(self.lat[-1], 2)}
        pr = self.profile
        return {**self.public(), "profile": pr["id"] if pr else None, "requested": self.requested, "note": self.note,
                "hw": {"gpu": self.hw["gpu"], "vram_mb": int(self.hw["vram_mb"]), "cuda": self.hw["cuda"],
                       "accel": self.hw["accel"], "unit": self.hw["unit"]},
                "vram_used_mb": gpu_used_mb(), "vram_model_mb": self.vram_after,
                "auto": P.auto_profile(self.hw), "profiles": P.public_table(self.hw), "latency": stats,
                "models": ({"asr": pr["asr"], "interim": pr["interim"], "mt": pr["mt"][0].split("/")[-1],
                            "beam": pr["beam"]} if pr else None)}

    # ---- loading ----
    def boot(self):
        self.request(P.resolve(getattr(self.a, "profile", "auto"), self.hw), wait=True)

    def request(self, pid, wait=False):
        """Start loading `pid` (swaps out the current models). Returns False if already busy."""
        if pid not in P.BY_ID and self.a.engine != "stub":
            return False
        with self.lock:
            if self.busy:
                return False
            self.busy = True
        self.requested = pid
        t = threading.Thread(target=self._run, args=(pid,), daemon=True)
        t.start()
        if wait:
            t.join()
        return True

    def _drain(self):
        for q in (self.worker.finals, self.worker.partial):
            try:
                while True:
                    q.get_nowait()
            except Exception:
                pass

    def _run(self, pid):
        w = self.worker
        self.t0, self.error, self.note = time.time(), None, ""
        self.cache0 = cache_mb()
        w.loading = True
        for _ in range(100):  # let the current utterance finish (up to 10 s)
            if not w.busy:
                break
            time.sleep(0.1)
        self._drain()
        w.asr = w.mt = None
        self.ready, self.profile = False, None
        gc.collect()
        try:
            if self.a.engine == "stub":
                w.asr, w.mt, _ = self.load_stub(self.a)
                self.profile = {"id": "stub", "asr": "stub", "interim": None, "mt": ("stub/stub",), "beam": 1}
                self._set("Ready", "stub engine")
                self.ready = True
                return
            todo = P.fallback_chain(pid, self.hw)
            if not (self.hw["cuda"] or self.hw.get("mlx")):
                todo = ["cpu"]
                if self.hw["gpu"] and self.hw.get("platform") == "mac":
                    self.note = ("The Apple GPU speech engine is not installed, so this runs on the CPU. "
                                 "Fix: pip install mlx-whisper")
                elif self.hw["gpu"]:
                    self.note = ("GPU found but CUDA 12 libraries are missing, so this runs on the CPU. Fix: "
                                 "pip install nvidia-cublas-cu12 \"nvidia-cudnn-cu12==9.*\"")
            last_err = None
            while todo:
                cid = todo.pop(0)
                p = P.BY_ID[cid]
                try:
                    asr, mt = self._load(p)
                except CudaUnavailable as e:
                    self.note, last_err = str(e), e
                    todo = ["cpu"] if cid != "cpu" else []
                    continue
                except Exception as e:  # noqa: BLE001  (out of memory, conversion failure, download failure)
                    last_err = e
                    print(f"[engine] profile {cid} failed: {type(e).__name__}: {e}")
                    gc.collect()
                    if todo:
                        self.note = f"{p['name']} did not load ({type(e).__name__}); trying {P.BY_ID[todo[0]]['name']}"
                        self._set("Switching to a lighter profile", self.note)
                    continue
                w.asr, w.mt = asr, mt
                self.profile = p
                if cid != pid and "CUDA" not in self.note:
                    self.note = f"{P.BY_ID[pid]['name']} did not fit this GPU; running {p['name']} instead"
                self.vram_after = gpu_used_mb()
                self._set("Ready", f"{p['name']} profile")
                self.ready = True
                self.audit("system", "engine_ready", profile=cid)
                return
            self.error = f"No profile could be loaded: {last_err}"
            self._set("Failed", self.error)
        finally:
            w.loading = False
            self.busy = False
            self.done_evt.set()

    def _load(self, p):
        a = self.a
        kind = p["device"]  # cpu | cuda | mlx
        device = "cuda" if kind == "cuda" else "cpu"  # translation model: MLX has no CTranslate2 backend, so CPU
        if kind == "cuda" and not self.hw["cuda"]:
            raise CudaUnavailable("GPU found but CUDA 12 libraries are missing: run  pip install nvidia-cublas-cu12 \"nvidia-cudnn-cu12==9.*\"")
        terms, repl = b1core.load_terms(a.terms)
        beam = a.beam or p["beam"]
        asr_name = a.asr_model or p["asr"]
        if kind == "mlx" and "/" not in asr_name:
            asr_name = p["asr"]  # a faster-whisper name such as 'small' does not apply to MLX
        short = asr_name.split("/")[-1]
        self._set(f"Loading speech model ({short})", "First run downloads it; later starts take seconds")
        if kind == "mlx":
            asr = b1core.MlxAsr(asr_name, terms=terms)
        else:
            asr = b1core.Asr(asr_name, device, a.compute_type or p["asr_ct"], beam=beam, terms=terms)
        try:
            asr.warmup()
        except RuntimeError as e:
            if kind == "cuda" and any(k in str(e).lower() for k in ("cublas", "cudnn", "cuda")):
                raise CudaUnavailable(f"GPU decode failed ({e}). Run:  pip install nvidia-cublas-cu12 \"nvidia-cudnn-cu12==9.*\"")
            raise
        if p["interim"]:
            self._set(f"Loading live-line model ({p['interim'].split('/')[-1]})")
            try:
                asr.interim = (b1core.MlxAsr(p["interim"], terms=terms) if kind == "mlx"
                               else b1core.Asr(p["interim"], device, p["asr_ct"], beam=1, terms=terms))
                asr.interim.warmup()
            except Exception as e:  # noqa: BLE001
                print(f"[engine] interim model skipped ({type(e).__name__}); the main model draws the live line")
                asr.interim = None
        hf, ctd = p["mt"]
        if a.mt == "nllb":
            self._set(f"Loading translation model ({hf.split('/')[-1]})",
                      "First run converts it once (a few minutes); later starts take seconds")
            mt = b1core.NllbCt2(device, p["mt_ct"], ct_dir=b1core.HERE / "models" / ctd, hf=hf, beam=p["mt_beam"])
        elif a.mt == "opus":
            self._set("Loading translation model (opus-mt-id-en, commercial licence)",
                      "First run converts it once; later starts take seconds")
            mt = b1core.OpusCt2(device, p["mt_ct"], beam=p["mt_beam"])
        elif a.mt == "ollama":
            mt = b1core.OllamaMT(a.llm, a.ollama_url, terms)
        else:
            mt = lambda s: s  # noqa: E731
        mt("selamat pagi, apa kabar")
        if repl:
            base = mt
            mt = lambda s: b1core.apply_glossary(base(s), repl)  # noqa: E731
        return asr, mt
