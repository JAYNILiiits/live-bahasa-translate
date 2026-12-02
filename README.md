# Live Bahasa Indonesia → English captions

Live captions for Teams calls (or any audio your PC plays). Bahasa Indonesia goes in, English text comes out.
**Nothing to download or install: open the page, click Start.**

**Live page:** https://jayniliiits.github.io/live-bahasa-translate/

The speech recognition and translation run **inside the host's own browser**, on the host's GPU (or CPU).
No server is involved, audio never leaves the host's computer, and nothing is recorded or saved.

---

## Who does what

| Role | What you do | What you need |
|---|---|---|
| **Host** (runs the translation) | Opens the page, clicks Start, shares the screen with system audio, sends out the viewer link | Chrome or Edge on Windows, a decent GPU recommended, internet |
| **Viewer** (just reads) | Opens the viewer link the host sent | Any phone or laptop browser. No GPU, no install |

Whoever clicks Start becomes the host of their own session. Their computer does the work.

---

## Host: step by step

1. Open the live page in **Chrome or Edge** on Windows.
2. Pick a model:
   - **Balanced** (whisper-small, ~0.5 GB): good default.
   - **Accurate** (large-v3-turbo, ~1 GB+): best quality, needs a stronger GPU.
   - **Fast** (whisper-base, ~0.2 GB): for weak machines or CPU only.
3. Tick **Also translate my microphone** only if you want your own voice translated too. Use headphones if you do, or the mic re-hears the call and you get duplicate lines.
4. Click **Start**.
5. In the share dialog choose **Entire screen** and tick **Also share system audio**, then Share.
   This captures everything the PC plays, so the Teams desktop app and the Teams browser tab both work.
   Sharing just a browser tab also works if you tick **Also share tab audio**.
6. Watch the setup steps finish: capture, speech model, translation model, live.
   The **first time** each model downloads (about 0.7 to 1.5 GB in total). It is then cached, so later starts are quick.
7. When it says **LIVE**, copy the **viewer link** and send it to the people who should see the captions.
8. Join or continue your Teams call as normal. English captions appear on the page. The grey line is a rough draft; the bold English line is the final caption.
9. Click **Stop** at the end. That ends the session and the viewer link stops working.

Keep the page open for the whole call. If the host closes it, sleeps the computer or loses internet, captions stop for everyone.

## Viewer: step by step

1. Open the viewer link (the page address followed by `#v=...`).
2. The status shows **connected**. English captions appear as the host's call goes on.
3. If it says **cannot connect**, the host has not started yet or has stopped. Ask for a fresh link.

---

## Cloud engine (most reliable for continuous speech)

The host can pick **Cloud: Azure Speech** in the Engine menu. Azure does streaming recognition and Indonesian to English
translation on Microsoft's servers, so it keeps up with continuous speech and needs no GPU.

1. In the Azure portal, create a **Speech** resource (free tier F0: 5 audio hours a month, then paid).
2. Copy its **Key** and **Region** (for example `southeastasia`).
3. On the page choose Engine = Cloud, paste the key and region, click Start. The key stays in that tab only.

Privacy changes with this engine: the audio is sent to Microsoft while it runs. The local engine never sends audio anywhere.
The free hours count every minute of streamed audio, silence included.

## Who can see the captions

- Only people who have the viewer link. The link contains a random one-time session code.
- **Stop** kills the link. A new Start makes a new link, so old links never work again.
- Share the link only with invited people. Anyone who has it can watch while the session runs.

## Privacy

- The call audio is processed on the host's computer and is never uploaded.
- Nothing is saved: no recordings, no transcripts.
- The English lines travel from the host straight to viewers (peer to peer). A free public relay (PeerJS) is used only to connect them, and it never sees the captions.
- Models are downloaded once from public model hosts (Hugging Face) and cached in the browser.

## Requirements and limits

- Chrome or Edge on Windows for system-audio capture. Mac Chrome shares tab audio only.
- A GPU with WebGPU support is much faster. Without it the page falls back to CPU and is slower.
- Machines with a small GPU (about 4 GB) should use Balanced or Fast. Accurate may be slow or fail to load; the page then retries on CPU.
- Typical delay is a few seconds after a speaker pauses, depending on the GPU and model.
- Translation is automatic and imperfect. Slang and informal Bahasa can be translated too literally, so do not rely on it for legal or medical decisions.
- Works only while the host's page stays open.

## Troubleshooting

| Problem | Fix |
|---|---|
| "No audio shared" | Press Start again, choose **Entire screen**, tick **Also share system audio** |
| No captions but audio is playing | Check the audio level bar moves. Make sure the call plays through this PC's speakers/headphones |
| Very slow first start | First run downloads the models. Wait for the download bars to finish |
| Model failed to load | Pick **Fast**, close other GPU-heavy tabs, and try again |
| Viewer cannot connect | Host must be live. Ask for a fresh link |
| Duplicate lines | Mic is on without headphones. Untick the mic option or use headphones |

---

## Advanced: desktop version (more accurate and faster)

The `build1-translation` style desktop service (Python, faster-whisper) is also in this repo:
`start.bat` runs it on a Windows PC with an NVIDIA GPU, captures the call audio and your mic with separate labels,
and gives viewers a private link through a tunnel. It needs a one-time Python install and larger downloads.
See `docs/DETAILS.md`. Use it for real calls where accuracy and low delay matter most.

## Licence note

The translation model (NLLB-200) is understood to be non-commercial. Check the model licences before any commercial use.
