# Live Bahasa Indonesia → English captions

Live captions for Teams calls, or any audio a Windows PC plays. Bahasa Indonesia goes in, English text comes out
within a few seconds. It runs **on your own PC and GPU**: no usage limit, no API keys, no accounts, nothing recorded.

## Start in one command

Open **PowerShell** and paste:

```powershell
irm https://raw.githubusercontent.com/JAYNILiiits/live-bahasa-translate/main/install.ps1 | iex
```

This installs Python if it is missing, downloads the project, installs the packages, picks the model profile that fits
your GPU, starts the service and opens the **Admin page**. The first run downloads the models; later starts take seconds.
Already have the folder? Run `.\start.bat` inside it.

## Mac (Apple Silicon recommended)

Paste in **Terminal**:

```bash
curl -fsSL https://raw.githubusercontent.com/JAYNILiiits/live-bahasa-translate/main/install.sh | bash
```

Already have the folder? Run `bash start.sh` inside it (`bash start.sh --help` lists the options).

**One-time audio setup.** macOS cannot record the sound a call plays without a free helper driver:

1. `brew install blackhole-2ch` (the launcher offers to do this).
2. Open **Audio MIDI Setup**, press **+**, **Create Multi-Output Device**, tick your speakers or headphones and **BlackHole 2ch**.
3. **System Settings > Sound > Output**: choose that Multi-Output Device. Volume keys do not work on it; set volume in the app.
4. On the Admin page, **Audio** tab, set Call audio to **BlackHole 2ch** (Auto finds it).
5. First microphone use: allow your terminal under **System Settings > Privacy & Security > Microphone**.

**Models on a Mac** are picked by unified memory. The speech model runs on the Apple GPU (MLX); translation runs on the CPU.

| Profile | Memory | Speech model | Use it when |
|---|---|---|---|
| CPU only | any | Whisper small (int8) | Intel Mac; slow |
| Mac Small | 8 GB+ | Whisper small | 8 GB Macs |
| **Mac Turbo** | 16 GB+ | Whisper large-v3-turbo | **default for 16 GB and up** |
| Mac Large | 32 GB+ | Whisper large-v3 | highest accuracy, more delay; never picked automatically |

Mac support was tested only against simulated devices. It has not been run on a real Mac, and delay and accuracy on
Apple chips are unmeasured. Report what you see.

## Pick a model for your hardware (Windows / NVIDIA)

The Admin page has a **Model** tab. It shows your GPU, its memory, and a profile for each size. Switch live; captions
pause for a moment while the new models load. If a profile does not fit, the service drops to the next lighter one by itself.

| Profile | GPU memory | Speech model | Translation | Use it when |
|---|---|---|---|---|
| CPU only | none | Whisper small (int8) | NLLB-600M / Opus-MT | no NVIDIA GPU; slower |
| Lite | 2 GB+ | Whisper small | 600M | very small GPU |
| **Balanced** | 4 GB+ | Whisper small, wider beam | 600M | **default for 4 GB cards** |
| Accurate | 6 GB+ | Whisper large-v3-turbo | 600M | fewer wrong words, about 1 s slower |
| Pro | 8 GB+ | large-v3-turbo (fp16) | NLLB-1.3B | best quality at live speed |
| Max | 12 GB+ | Whisper large-v3 | NLLB-1.3B | highest accuracy, more delay |

`python profiles.py` prints what suits this PC. Force one with `.\start.bat -Profile accurate`.
GPU-memory figures are planning estimates; the Admin page shows the real figure after loading.
Measured so far (12 synthetic clips, GTX 1650 4 GB): Whisper small 0.51 s per clip, WER 0.288; large-v3-turbo 1.63 s, WER 0.068.
Accuracy on real Teams calls is not measured yet.

## Using it

1. Start it. The Admin page opens; the PowerShell window must stay open (press Enter there to stop everything).
2. **Audio** tab: choose the **Call audio** device Teams plays through (for example "Speakers … [Loopback]"), **Apply**.
   Optional: turn on your microphone, and **Mute mic** to keep your own voice out.
3. Join the Teams call. Captions appear on the left. A–/A+ change text size; **Bahasa** shows or hides the original line.
4. **People** tab: add a name, copy that person's private link, send it to them only.

| Command | What it does |
|---|---|
| `.\start.bat -Viewers "Vidya,Rahul"` | private link per name at start |
| `.\start.bat -Profile balanced` | cpu, lite, balanced, accurate, pro, max |
| `.\start.bat -Commercial` | company use: Apache-licensed translator (see Licences) |
| `.\start.bat -Capture loopback` | call audio only, no microphone |
| `.\start.bat -Device "FxSound"` | force a call-audio device by name |
| `.\start.bat -Lan` | no internet link; reachable on the same Wi-Fi |
| `.\start.bat -LocalOnly` | this PC only |

## Who can see captions

- Only the Admin (this PC) and people you add. A viewer link works on **one device and one tab**; other devices and
  second tabs are refused. **New link** or **Remove** cuts access at once, even for someone already watching.
- Links go through a free Cloudflare tunnel, so no router setup. Every start creates new links; old ones die.

## Privacy

Audio is processed on this PC and never uploaded. Nothing is saved: logs hold timings and events only, never speech or text.

## Licences (read before company use)

- Whisper, faster-whisper, Silero VAD: MIT. cloudflared: Apache-2.0. Opus-MT id-en: Apache-2.0.
- **NLLB-200 (the default translator) is CC-BY-NC 4.0, non-commercial, and its model card says it is a research model.**
  For company use start with `-Commercial`, which uses Opus-MT instead. Its published Indonesian→English score on the
  Tatoeba set is chrF 0.647; we have not yet compared it with NLLB on our own clips.

## Troubleshooting

| Problem | Fix |
|---|---|
| Admin page shows "Loading models" for minutes | First run downloads about 2 to 5 GB; the page shows MB downloaded. Later starts are fast |
| Public link missing or not opening | The launcher tries two tunnel protocols. If your network blocks both, use `-Lan` (same Wi-Fi) or `-LocalOnly` |
| Service window closed | Run `.\start.bat` again and read the service window; paste its text if it repeats |
| No captions | **Audio** tab: pick the loopback device Teams uses, Apply, play audio. Still nothing: run `python audio_check.py` while audio plays and use a device it marks SOUND |
| "Unanticipated host error" (-9999) | Microphone: Windows Settings > Privacy & security > Microphone > allow desktop apps. Call audio: untick "Allow applications to take exclusive control" on the playback device. The app now tries other buffer settings and other devices by itself |
| "CUDA libraries missing" note | `pip install nvidia-cublas-cu12 "nvidia-cudnn-cu12==9.*"` in the same Python |
| Mac: no call audio (BlackHole missing) | Do the audio setup above, then run `python3 audio_check.py` while audio plays |
| Mac: microphone silent | System Settings > Privacy & Security > Microphone > allow your terminal app |
| Package install fails | Use Python 3.11 or 3.12 (3.14 often lacks packages) |
| Own voice repeated | Use headphones, or **Mute mic** |
| Slang translated too literally | Known limit of the translation model |

## Maintainer

`push.bat "message"` commits and pushes to GitHub. `publish.bat` was the one-time repo setup.
`index.html` is an older browser-only version (https://jayniliiits.github.io/live-bahasa-translate/): slower and less
reliable than the desktop app; use the desktop app for real calls. More detail in `docs/DETAILS.md`.

## Uninstall (frees all the storage)

Windows, PowerShell:
```powershell
irm https://raw.githubusercontent.com/JAYNILiiits/live-bahasa-translate/main/uninstall.ps1 | iex
```
Mac, Terminal:
```bash
curl -fsSL https://raw.githubusercontent.com/JAYNILiiits/live-bahasa-translate/main/uninstall.sh | bash
```
Each asks once, then removes the project folder, the downloaded models and the packages it installed. Python itself, torch,
transformers, numpy and scipy are left alone. Models other programs share from the Hugging Face cache with names containing
whisper, nllb, opus-mt-id-en or silero are removed too and re-download if needed.
