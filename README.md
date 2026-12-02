# Live Bahasa Indonesia → English captions

Live captions for Teams calls, or any audio your Windows PC plays. Bahasa Indonesia goes in, English text comes out
in about 1 to 3 seconds. It runs **entirely on your own PC and GPU**: free, no limits, no keys, no accounts, nothing recorded.

## Start in one command

Open **PowerShell** and paste:

```powershell
irm https://raw.githubusercontent.com/JAYNILiiits/live-bahasa-translate/main/install.ps1 | iex
```

That installs Python if needed, downloads this repo, installs the packages, picks a model that fits your GPU
(6 GB or more: accurate model, otherwise the light one), and starts everything. The first run downloads the models;
after that it starts in seconds. Your Admin page opens in the browser when it is ready.

Already have the folder? Run `.\start.bat` inside it.

## What you need

- Windows 10 or 11, Python 3.10+ (the installer adds it), an NVIDIA GPU recommended (CPU works but is slow).
- About 6 GB free disk for models. Internet for the first run only (and for the viewer link).

## Using it

1. Start it (above). The **Admin page** opens. Keep the PowerShell window open; press Enter in it to stop everything.
2. In Admin, open **Audio sources** and pick the **Call audio** device Teams plays through (for example
   "Speakers (Realtek) [Loopback]" or "FxSound Speakers [Loopback]"), then **Apply**. It can be changed live.
3. Join your Teams call (desktop app or browser). Captions appear on the Admin page.
4. **Mute mic / Unmute mic** at the top controls whether your own voice is translated. **Turn off / Turn on** pauses all translation.
5. To let others watch, add them under **Members**. Each person gets a private link (Copy link). Share it with them only.

Useful options:

| Command | What it does |
|---|---|
| `.\start.bat -Viewers "Vidya,Rahul"` | Creates a private link per name at start |
| `.\start.bat -Model turbo` | Big accurate model (needs about 6 GB GPU memory) |
| `.\start.bat -Capture loopback` | Call audio only (no microphone) |
| `.\start.bat -Device "FxSound"` | Force a call-audio device by name |
| `.\start.bat -LocalOnly` | No public link; this PC only |

## Who can see the captions

- Only the Admin (this PC) and people you add. Each viewer link works on **one device and one tab**:
  the first browser to open it owns it; other devices are refused, and a second tab is refused while the first is open.
- **New link** or **Remove** in the Members list cuts access at once, even for someone already watching.
- Viewer links go through a free Cloudflare tunnel, so the PC does not need open ports. Every start makes new links.

## Privacy

- Audio is processed on this PC and never uploaded. Nothing is recorded or saved; logs hold timings and events only.
- Captions travel to viewers over the tunnel. Models are downloaded once from public hosts and cached in `models/`.

## Troubleshooting

| Problem | Fix |
|---|---|
| Admin page "refused to connect" | The service window closed or crashed. Run `.\start.bat` again and read the service window |
| No captions | In Admin → Audio sources pick the loopback device Teams uses, Apply, and play audio |
| "No loopback device" | Enable a playback device in Windows Sound settings, then Refresh list |
| Out of GPU memory | Use `.\start.bat -Model light` |
| Duplicate lines from your own voice | Use headphones, or Mute mic |
| Slang translated too literally | Known limit of the translation model |

## Update or publish changes (for the maintainer)

`push.bat "message"` saves and pushes everything to GitHub. `publish.bat` was the one-time repo setup.

## Browser-only version (no install)

`index.html` is a lighter web page: https://jayniliiits.github.io/live-bahasa-translate/ . It runs the models in the
browser, so it is slower and less reliable than the desktop version. It has an optional Azure Speech engine (free tier
limited to 5 hours a month, audio goes to Microsoft). Use the desktop version for real calls.

## More detail

See `docs/DETAILS.md` for the pipeline, models, benchmarks and design notes.

## Licence note

The translation model (NLLB-200) is understood to be non-commercial. Check the model licences before any commercial use.
