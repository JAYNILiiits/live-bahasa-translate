# Build 1: live Bahasa to English captions

Files
- live_translate.py  the live pipeline (capture, VAD, ASR, translation, sinks)
- b1core.py          models, CUDA setup, glossary (shared)
- benchmark.py       Day 4 benchmark of the candidate stacks
- teams_cart_post.py posts caption lines into a Teams meeting
- capture_test.py    Day 3 capture check
- setup_build1.ps1   one-time environment setup

Setup (once):  .\setup_build1.ps1  then  .\.venv\Scripts\Activate.ps1
First real run downloads the models (Whisper turbo ~1.5 GB, NLLB ~2.5 GB, converted once).

Run
  python live_translate.py --list                          devices
  python live_translate.py --file samples\clip.wav         replay a clip in real time
  python live_translate.py --source loopback --web 8765    Teams call audio, caption page
  python live_translate.py --source loopback --cart-url "<link>"   captions into the meeting
  python benchmark.py --samples samples --candidates A2,B,C        Day 4 benchmark

Latency tuning (all flags on live_translate.py)
  --silence-ms 450   pause that ends an utterance. 300 is faster but splits sentences.
  --beam 1           greedy decoding, fastest.
  --asr-model        default picked from GPU memory; try --asr-model small on weak hardware.
  --partials         live Bahasa preview on console and web page (not sent to Teams).

Teams: organizer enables Meeting options > Provide CART Captions, copies the link, starts the
meeting and turns on live captions. Keep the link private.

Troubleshooting
- "CTranslate2 cannot use CUDA": pip install nvidia-cublas-cu12 "nvidia-cudnn-cu12==9.*"
- Silent capture: Teams' speaker must be the device you capture; check with --list.
- Every utterance cut mid-sentence: raise --silence-ms or --max-seg-s.

Service for the Teams bot (access control, on/off, audio over WebSocket)
  python service.py --make-token "Vidya" --role admin     create tokens (shown once, stored hashed)
  python service.py --make-token "Jay" --role viewer
  python service.py --ingest-key "<secret>" --host 0.0.0.0
  viewer page   http://HOST:8780/?token=<token>
  bot audio in  ws://HOST:8781/ingest?key=<secret>&meeting=<id>&speaker=<aad-id>&name=<name>
                binary messages: int16 PCM, 16 kHz mono
  Admins get an on/off button. Viewers cannot switch it. Revoke by deleting a user from
  access.json (or "disabled": true). Audit trail: logs/audit.jsonl. While OFF, audio is dropped.
  Put TLS in front before exposing it beyond one machine. Tokens are a stand-in for Teams SSO.

Gated live run on one laptop (admin/viewer tokens, on/off button, audit log)
  python service.py --make-token "Vidya" --role admin
  python service.py --make-token "Jay" --role viewer
  python service.py --capture loopback --preset light
  open http://127.0.0.1:8780/?token=<token>
Presets: --preset light = Whisper small + 350 ms pause (lowest latency, lower accuracy).
Default on a 4 GB GPU = Whisper large-v3-turbo int8. live_translate.py has no access control.

Easy free route (no Azure, no bot): laptop + Teams CART captions
  1. Organizer: Meeting options > Provide CART Captions > Save > Copy link. Start the meeting, turn on live captions.
  2. python service.py --capture loopback --preset light --cart-url "<link>"
  3. Attendees turn on live captions and read the English. Admin on/off stops the posting.


## One-command start (laptop + public HTTPS link)
  start.bat -Viewers "Vidya,Rahul"
Starts the service, opens a public link, creates fresh tokens and prints one link per person
(admin link opens on your laptop). Press Enter in that window to stop; every link dies.
Options: -Model turbo, -CartUrl "<Teams CART link>", -LocalOnly. Captions reach phones through the
free tunnel by polling (about 0.4 s extra), live interim line shown in grey while someone speaks.
Tuning: --silence-ms (pause wait), --max-seg-s (longest piece, default 4), --no-partials.

## Pick the best model from numbers
  python compare.py --clips samples --asr small,kesavamas/whisper-small-id,large-v3-turbo
Prints each model's Bahasa text, English, seconds per clip, and WER/chrF if samples/refs.csv holds
the true text. Non-built-in Hugging Face Whisper models are converted once. Then run the winner with
  start.bat -AsrModel <name>   (and -Beam 1 for speed, -Beam 3 or 5 for accuracy)


## Model profiles (v2)
`profiles.py` holds one table: GPU size -> speech model, precision, beam, translation model. `engine.py` loads a profile
in the background (the web page is up first and shows progress), measures GPU memory after loading, falls back to a
lighter profile on out-of-memory, and swaps profiles live from the Admin page. `--preset light` is now `--profile balanced`;
`-Model turbo` is `-Profile accurate`. `--mt opus` (or `-Commercial`) swaps NLLB (CC-BY-NC) for Opus-MT (Apache-2.0).
Not yet measured on real hardware: Pro and Max profiles, NLLB-1.3B, Opus-MT quality on our clips, real Teams calls.
