"""Tries every capture device on this PC and says which ones open and carry sound.
Play any audio (a YouTube video) first, then run:  python audio_check.py
Paste the output if captions do not appear."""
import queue
import time

import numpy as np

import live_translate as L


def main():
    import pyaudiowpatch as pyaudio
    pa = L.shared_pa()
    found = [pa.get_device_info_by_index(i) for i in range(pa.get_device_count())]
    found = [d for d in found if d["maxInputChannels"] > 0]
    print(f"{len(found)} capture devices. Play some audio now; each device is listened to for 1.5 s.\n")
    for d in found:
        kind = "call audio (loopback)" if d.get("isLoopbackDevice") else "microphone"
        q = queue.Queue()

        def make_cb(is_float):
            def cb(data, n, ti, st):
                x = np.frombuffer(data, dtype=np.float32 if is_float else np.int16)
                q.put(x if is_float else x.astype(np.float32) / 32768.0)
                return (None, pyaudio.paContinue)
            return cb
        try:
            st, how = L._open_input(pa, d, make_cb)
        except OSError as e:
            print(f"[{d['index']:>2}] FAILED  {kind:22} {d['name']}  -> {e}")
            continue
        time.sleep(1.5)
        peak = 0.0
        while not q.empty():
            peak = max(peak, float(np.max(np.abs(q.get()))))
        st.stop_stream()
        st.close()
        verdict = "SOUND" if peak > 0.003 else "silent"
        print(f"[{d['index']:>2}] opens ({how:12}) {verdict:6} peak {peak:.3f}  {kind:22} {d['name']}")
    print("\nUse a device marked SOUND as 'Call audio' on the Admin page > Audio tab.")


if __name__ == "__main__":
    main()
