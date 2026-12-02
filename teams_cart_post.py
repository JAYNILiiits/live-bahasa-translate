"""
Post caption lines into a live Teams meeting through the Teams CART Captions API.

Why: this is the shortest path from "English text on my laptop" to "English captions
inside a Teams meeting", with no Azure, no bot and no app install. Day 5's pipeline
imports post_caption() and split_caption() from here.

Setup (once per meeting)
  1. The meeting organizer opens Meeting options and turns on "Provide CART Captions",
     then Save, then Copy link. (Calendar > open the meeting > Meeting options.)
  2. Start the meeting. Somebody must turn on live captions
     (More actions > Language and speech > Show live captions), or the API answers 404.
  3. Paste the copied link as --url. Do not edit it. It carries a secret token that
     expires; treat it like a password and do not paste it into logs, chats or the repo.

Use
  python teams_cart_post.py --url "<copied CART link>" --test
  python teams_cart_post.py --url "<link>" --text "Good morning, everyone."
  python teams_cart_post.py --url "<link>" --file lines.txt --delay 1.5
  echo "Hello" | python teams_cart_post.py --url "<link>" --stdin
  python teams_cart_post.py --dry-run --text "..."     (prints the lines, sends nothing)
  The link can also be supplied as the TEAMS_CART_URL environment variable.

Facts taken from Microsoft's meeting-apps API page: POST with Content-Type text/plain
(UTF-8), body is only the caption text; each POST becomes one new caption line; keeping
each body to roughly 80-120 characters is recommended; 400 bad request, 401 bad or
expired token, 404 meeting not found or not started, 500 server error.
"""
import argparse
import os
import re
import sys
import time
import urllib.error
import urllib.request

HINTS = {
    400: "Bad request. The response body says what is missing; check the link was pasted whole.",
    401: "Token is wrong or expired. Copy a fresh CART link from Meeting options.",
    404: "Meeting not found or not started. Start the meeting and turn on live captions, then retry.",
    500: "Teams server error. Retry once; if it persists, report it to Microsoft.",
}


def mask(url):
    return re.sub(r"(token=)[^&]+", r"\1***", url)


def split_caption(text, max_chars=100):
    """Split text into lines of at most max_chars, preferring sentence then word breaks."""
    text = re.sub(r"\s+", " ", text).strip()
    if not text:
        return []
    out = []
    # first split on sentence ends so lines read naturally
    for sent in re.split(r"(?<=[.!?])\s+", text):
        while len(sent) > max_chars:
            cut = sent.rfind(" ", 0, max_chars + 1)
            if cut < max_chars * 0.5:  # no good space; hard cut
                cut = max_chars
            out.append(sent[:cut].strip())
            sent = sent[cut:].strip()
        if sent:
            out.append(sent)
    # merge short neighbours so we do not waste caption lines
    merged = []
    for line in out:
        if merged and len(merged[-1]) + 1 + len(line) <= max_chars:
            merged[-1] += " " + line
        else:
            merged.append(line)
    return merged


def post_caption(url, text, timeout=10):
    """POST one caption line. Returns (ok, status_code, message)."""
    req = urllib.request.Request(
        url, data=text.encode("utf-8"), method="POST",
        headers={"Content-Type": "text/plain; charset=utf-8"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return True, r.status, ""
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")[:200]
        return False, e.code, f"{HINTS.get(e.code, '')} {body}".strip()
    except Exception as e:  # network down, DNS, timeout
        return False, 0, f"{type(e).__name__}: {e}"


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--url", default=os.environ.get("TEAMS_CART_URL"))
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--text")
    g.add_argument("--file")
    g.add_argument("--stdin", action="store_true")
    g.add_argument("--test", action="store_true", help="send three short test lines")
    ap.add_argument("--max-chars", type=int, default=100)
    ap.add_argument("--delay", type=float, default=1.5, help="seconds between lines")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()

    if a.test:
        raw = ["Caption test 1 of 3: if you can read this, the link works.",
               "Caption test 2 of 3: each post appears as one new line.",
               "Caption test 3 of 3: done."]
    elif a.text:
        raw = [a.text]
    elif a.file:
        with open(a.file, encoding="utf-8") as f:
            raw = [ln for ln in f.read().splitlines() if ln.strip()]
    elif a.stdin:
        raw = [ln for ln in sys.stdin.read().splitlines() if ln.strip()]
    else:
        sys.exit("Give one of --text, --file, --stdin or --test.")

    lines = [piece for r in raw for piece in split_caption(r, a.max_chars)]
    if a.dry_run:
        for i, ln in enumerate(lines, 1):
            print(f"{i:>2} [{len(ln):>3}] {ln}")
        return
    if not a.url:
        sys.exit("No link. Pass --url or set TEAMS_CART_URL.")

    print(f"Posting {len(lines)} line(s) to {mask(a.url)}")
    for i, ln in enumerate(lines, 1):
        ok, code, msg = post_caption(a.url, ln)
        print(f"{i:>2} {'OK ' if ok else 'ERR'} {code} {ln[:60]}")
        if not ok:
            print("   " + msg)
            sys.exit(1)
        if i < len(lines):
            time.sleep(a.delay)


if __name__ == "__main__":
    main()
