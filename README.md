# Live Bahasa Indonesia → English captions (Windows)

Listens to a Teams call (the audio your PC plays) and, optionally, your microphone, turns Bahasa
Indonesia into English text in about 1–2 seconds, and shows it on a web page that only people you
invite can open. It runs entirely on **your own PC**. Whoever starts it is the admin of their own copy.
Nothing is recorded: no audio and no transcripts are saved.

## Requirements
- Windows 10 or 11
- Python 3.10 or newer, installed with "Add Python to PATH" ticked
- An NVIDIA GPU with 4 GB or more is strongly recommended (CPU works but is slow)
- About 6 GB of free disk space and an internet connection for the first run (models download once)

## Start (3 steps)
1. Click **Code → Download ZIP** (or `git clone`) and unzip it.
2. Double-click **`start.bat`**. The first run installs packages and downloads models; this takes a few
   minutes. Do not close the window.
3. When the **READY** box appears, your admin page opens in the browser. Send each person their own
   viewer link from the box. Keep the Admin link for yourself.

Play the call through your speakers (use headphones to avoid echo). Captions appear on every page.
Press **Enter** in the start window to stop; every link then stops working.

## Options
```
start.bat -Viewers "Anna,Budi"      one link per person
start.bat -Model turbo              more accurate, about 1 s slower (default is the fast model)
start.bat -Capture loopback         call audio only (default: call audio + your microphone)
start.bat -Beam 1                   fastest decoding
start.bat -CartUrl "<link>"         also post captions into a Teams meeting (everyone with captions on sees them)
start.bat -LocalOnly                no public link; this PC only
```
The public link is a free Cloudflare quick tunnel and changes each time you start. Viewer links work
only while your PC is on and the window is open.

## Privacy and access
- Each start creates new tokens and cancels the old ones. Only people holding a link can read captions.
- The admin page has a Turn off button that stops translating and drops the audio at once.
- Do not share your Admin link, or the `links.txt` file written while running.
- Posting into Teams with `-CartUrl` is not restricted to your viewers.

## Limits
- Whisper small (default) makes mistakes on fast speech, names and noise; turbo is better but slower.
- Not tested on a live Teams call yet. Teams audio captured through the speakers; with `-Capture both`
  your microphone is paused while call audio is playing to avoid duplicate lines.
- Licences: Whisper models are MIT; the NLLB-200 translation model is understood to be under a
  non-commercial licence (CC-BY-NC); verify this yourself before any commercial use.

More detail (service options, Teams routes, benchmarks): [docs/DETAILS.md](docs/DETAILS.md).
