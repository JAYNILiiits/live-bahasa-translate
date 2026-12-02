"""
Day 3 audio-capture test for Build 1 (live Bahasa-English translation).

Windows only. Records a few seconds from a WASAPI loopback device or a virtual
audio cable, saves it twice (native format and 16 kHz mono for speech models),
and reports whether any sound actually arrived.

Setup (once):
    pip install PyAudioWPatch numpy

Usage:
    python capture_test.py --list
    python capture_test.py                       # loopback of the default speakers
    python capture_test.py --device "CABLE"      # first device whose name contains CABLE
    python capture_test.py --index 12 --seconds 20 --out teams_test

While it records, play something (or join a Teams call and have someone talk).
"""
import argparse
import sys
import wave

import numpy as np

try:
    import pyaudiowpatch as pyaudio
except ImportError:
    sys.exit("PyAudioWPatch is not installed. Run: pip install PyAudioWPatch numpy")

TARGET_RATE = 16000


def input_devices(pa):
    """Every device we can record from: normal inputs plus WASAPI loopbacks."""
    found = []
    for i in range(pa.get_device_count()):
        d = pa.get_device_info_by_index(i)
        if d["maxInputChannels"] > 0:
            found.append(d)
    return found


def list_devices(pa):
    print(f"{'idx':>3}  {'type':<9} {'ch':>2} {'rate':>6}  name")
    for d in input_devices(pa):
        kind = "loopback" if d.get("isLoopbackDevice") else "input"
        print(f"{d['index']:>3}  {kind:<9} {d['maxInputChannels']:>2} {int(d['defaultSampleRate']):>6}  {d['name']}")


def default_loopback(pa):
    """Loopback twin of the current default speakers."""
    try:
        wasapi = pa.get_host_api_info_by_type(pyaudio.paWASAPI)
    except OSError:
        sys.exit("WASAPI is not available on this machine.")
    speakers = pa.get_device_info_by_index(wasapi["defaultOutputDevice"])
    if speakers.get("isLoopbackDevice"):
        return speakers
    for lb in pa.get_loopback_device_info_generator():
        if speakers["name"] in lb["name"]:
            return lb
    sys.exit("No loopback device found for the default speakers. Try --list and pick one with --index.")


def pick_device(pa, args):
    if args.index is not None:
        return pa.get_device_info_by_index(args.index)
    if args.device:
        matches = [d for d in input_devices(pa) if args.device.lower() in d["name"].lower()]
        if not matches:
            sys.exit(f'No input device name contains "{args.device}". Run --list.')
        loop = [d for d in matches if d.get("isLoopbackDevice")]
        return (loop or matches)[0]
    return default_loopback(pa)


def to_16k_mono(pcm16, channels, rate):
    x = np.frombuffer(pcm16, dtype=np.int16).astype(np.float32)
    if channels > 1:
        x = x.reshape(-1, channels).mean(axis=1)
    if rate != TARGET_RATE:
        n_out = int(len(x) * TARGET_RATE / rate)
        x = np.interp(np.linspace(0, len(x) - 1, n_out), np.arange(len(x)), x)
    return np.clip(x, -32768, 32767).astype(np.int16)


def write_wav(path, data, channels, rate):
    with wave.open(path, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(data)


def dbfs(x):
    x = x.astype(np.float32) / 32768.0
    rms = float(np.sqrt(np.mean(x ** 2))) if len(x) else 0.0
    peak = float(np.max(np.abs(x))) if len(x) else 0.0
    f = lambda v: -120.0 if v <= 1e-6 else 20 * np.log10(v)
    return f(rms), f(peak)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--list", action="store_true", help="list recordable devices and exit")
    ap.add_argument("--device", help="substring of the device name, e.g. CABLE")
    ap.add_argument("--index", type=int, help="exact device index from --list")
    ap.add_argument("--seconds", type=float, default=10.0)
    ap.add_argument("--out", default="capture", help="output file prefix")
    args = ap.parse_args()

    with pyaudio.PyAudio() as pa:
        if args.list:
            list_devices(pa)
            return

        dev = pick_device(pa, args)
        rate = int(dev["defaultSampleRate"])
        ch = int(dev["maxInputChannels"])
        print(f"Recording {args.seconds:.0f} s from [{dev['index']}] {dev['name']} ({ch} ch, {rate} Hz)")
        print("Play audio or talk on the call now...")

        chunk = 1024
        frames = []
        with pa.open(format=pyaudio.paInt16, channels=ch, rate=rate, input=True,
                     input_device_index=dev["index"], frames_per_buffer=chunk) as stream:
            for _ in range(int(rate / chunk * args.seconds)):
                frames.append(stream.read(chunk, exception_on_overflow=False))
        raw = b"".join(frames)

    write_wav(f"{args.out}_native.wav", raw, ch, rate)
    mono16k = to_16k_mono(raw, ch, rate)
    write_wav(f"{args.out}_16k_mono.wav", mono16k.tobytes(), 1, TARGET_RATE)

    rms, peak = dbfs(mono16k)
    print(f"Saved {args.out}_native.wav and {args.out}_16k_mono.wav")
    print(f"Level: RMS {rms:.1f} dBFS, peak {peak:.1f} dBFS")
    if peak < -60:
        print("RESULT: silent. Nothing reached this device. Check which output Teams is using, "
              "or pick another device with --list / --index.")
    elif peak > -1:
        print("RESULT: audio arrived but is clipping. Lower the Teams or system volume.")
    else:
        print("RESULT: audio captured. Play the 16k file back to confirm the speech is clean.")


if __name__ == "__main__":
    main()
