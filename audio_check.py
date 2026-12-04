"""Tries every capture device on this computer and says which ones open and carry sound.
Play any audio (a YouTube video) first, then run:  python audio_check.py   (Mac: python3 audio_check.py)
Paste the output if captions do not appear."""
import queue
import time

import numpy as np

import live_translate as L


def main():
    devs = L.capture_devices()
    print(f"{len(devs)} capture devices. Play some audio now; each device is listened to for 1.5 s.\n")
    for d in devs:
        d = dict(d)
        kind = "call audio (loopback)" if d["kind"] == "loopback" else "microphone"
        q = queue.Queue()
        try:
            close, how = L.open_device(d, q)
        except OSError as e:
            print(f"[{d['index']:>2}] FAILED  {kind:22} {d['name']}  -> {e}")
            continue
        time.sleep(1.5)
        peak = 0.0
        while not q.empty():
            peak = max(peak, float(np.max(np.abs(q.get()))))
        close()
        verdict = "SOUND" if peak > 0.003 else "silent"
        print(f"[{d['index']:>2}] opens ({how:18}) {verdict:6} peak {peak:.3f}  {kind:22} {d['name']}")
    hint = L.setup_hint()
    if hint:
        print("\nNo call-audio device found.\n" + hint)
    else:
        print("\nUse a device marked SOUND as 'Call audio' on the Admin page > Audio tab.")


if __name__ == "__main__":
    main()
