#!/usr/bin/env python
"""
Build 1 translation service for the Teams bot: access control, on/off switch, audio in
over WebSocket, captions out to authorised viewers only.

  Teams bot (C#)  --WebSocket, 16 kHz mono PCM, one connection per speaker-->  this service
  this service    --Server-Sent Events, token required-->  caption page / Teams side panel

Access control
  * Viewers and admins are listed in access.json by token HASH. Create one with
      python service.py --make-token "Vidya" --role admin
      python service.py --make-token "Jay" --role viewer
    The token is printed once. Remove or set "disabled": true in access.json to revoke:
    takes effect within seconds, including for open streams.
  * Only admins can switch translation on or off (POST /api/control). While OFF, incoming
    audio is dropped immediately and nothing is processed or stored.
  * The bot authenticates to /ingest with a shared --ingest-key.
  * Every connection, toggle and revocation is written to logs/audit.jsonl.
  * Static tokens are a stand-in for sign-in. In Teams, replace them with Entra ID
    single sign-on (validate the user's token, then look the user up in access.json).
  * Serve this only behind TLS (reverse proxy) when it leaves the machine.

Run
  python service.py --capture loopback --preset light          # this laptop, Teams call audio, gated
  python service.py --capture loopback --preset light --cart-url "<link>"   # + English captions inside the meeting
  python service.py --engine stub --ingest-key test            # plumbing test, no models
  python service.py --ingest-key "<secret>" --host 0.0.0.0     # real models on the VM
Viewer page:  http://HOST:8780/?token=<token>
Bot ingest :  ws://HOST:8781/ingest?key=<ingest-key>&meeting=<id>&speaker=<aad-id>&name=<name>
              then binary messages of little-endian int16 PCM, 16 kHz mono (20 ms chunks fine).
"""
from __future__ import annotations

import argparse
import asyncio
import collections
import hashlib
from http.cookies import SimpleCookie
import hmac
import json
import queue
import secrets
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import live_translate as L  # noqa: E402


# --------------------------------------------------------------------- access ---
class Access:
    def __init__(self, path):
        self.path, self._mtime, self._users = Path(path), None, {}
        self.lock, self.claims, self.raw = threading.Lock(), {}, {}

    def _load(self):
        try:
            st = self.path.stat()
            m = (st.st_mtime_ns, st.st_size)
        except FileNotFoundError:
            self._users, self._mtime = {}, None
            return
        if m != self._mtime:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            self._users = {u["sha256"]: u for u in data.get("users", []) if not u.get("disabled")}
            self._mtime = m

    def check(self, token):
        if not token:
            return None
        self._load()
        return self._users.get(hashlib.sha256(token.encode()).hexdigest())

    # ---- one device + one tab per viewer link (in memory only) ----
    def claim(self, user, cid, tab):
        """First browser to use a viewer link owns it; only one tab of that browser may be live at a time."""
        if user.get("role") != "viewer":
            return "ok", None
        sha, now = user["sha256"], time.monotonic()
        with self.lock:
            c = self.claims.get(sha)
            if c is None:
                new = secrets.token_urlsafe(16)
                self.claims[sha] = {"cid": new, "tab": tab, "last": now}
                return "ok", new
            if not cid or not hmac.compare_digest(cid, c["cid"]):
                return "device", None
            if c["tab"] != tab and now - c["last"] < 20:
                return "tab", None
            c["tab"], c["last"] = tab, now
            return "ok", None

    def touch(self, user, tab):
        with self.lock:
            c = self.claims.get(user.get("sha256"))
            if c and c["tab"] == tab:
                c["last"] = time.monotonic()

    # ---- member management (admin page) ----
    def members(self):
        self._load()
        now, out = time.monotonic(), []
        for sha, u in self._users.items():
            if u.get("role") != "viewer":
                continue
            c = self.claims.get(sha)
            out.append({"id": sha[:12], "name": u["name"], "token": self.raw.get(sha),
                        "status": "unused" if not c else ("active" if now - c["last"] < 20 else "claimed")})
        return out

    def _rw(self, fn):
        with self.lock:
            d = json.loads(self.path.read_text(encoding="utf-8")) if self.path.exists() else {"users": []}
            res = fn(d)
            self.path.write_text(json.dumps(d, indent=2), encoding="utf-8")
            self._mtime = None
            return res

    def add_member(self, name):
        tok = secrets.token_urlsafe(24)
        h = hashlib.sha256(tok.encode()).hexdigest()
        def fn(d):
            d["users"].append({"name": name, "role": "viewer", "sha256": h,
                               "created": time.strftime("%Y-%m-%dT%H:%M:%S")})
        self._rw(fn)
        self.raw[h] = tok
        return h[:12], tok

    def regen(self, mid):
        tok = secrets.token_urlsafe(24)
        h = hashlib.sha256(tok.encode()).hexdigest()
        box = {}
        def fn(d):
            for u in d["users"]:
                if u["sha256"].startswith(mid) and u.get("role") == "viewer" and not u.get("disabled"):
                    box["old"], box["name"], u["sha256"] = u["sha256"], u["name"], h
        self._rw(fn)
        if "old" not in box:
            return None
        self.claims.pop(box["old"], None)
        self.raw.pop(box["old"], None)
        self.raw[h] = tok
        return box["name"], tok

    def remove(self, mid):
        box = {}
        def fn(d):
            for u in d["users"]:
                if u["sha256"].startswith(mid) and u.get("role") == "viewer":
                    u["disabled"] = True
                    box["n"], box["sha"] = u["name"], u["sha256"]
        self._rw(fn)
        if "sha" in box:
            self.claims.pop(box["sha"], None)
            self.raw.pop(box["sha"], None)
        return box.get("n")

    @staticmethod
    def add(path, name, role):
        token = secrets.token_urlsafe(24)
        p = Path(path)
        data = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {"users": []}
        data["users"].append({"name": name, "role": role,
                              "sha256": hashlib.sha256(token.encode()).hexdigest(),
                              "created": time.strftime("%Y-%m-%dT%H:%M:%S")})
        p.write_text(json.dumps(data, indent=2), encoding="utf-8")
        return token


def _public_url():
    try:
        return Path("public_url.txt").read_text(encoding="utf-8").strip().rstrip("/")
    except Exception:
        return ""


class Audit:
    def __init__(self, path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.f, self.lock = open(path, "a", encoding="utf-8"), threading.Lock()

    def __call__(self, who, action, **kw):
        with self.lock:
            self.f.write(json.dumps({"t": time.strftime("%Y-%m-%dT%H:%M:%S"), "who": who,
                                     "action": action, **kw}, ensure_ascii=False) + "\n")
            self.f.flush()


class State:
    def __init__(self, hub, audit):
        self.enabled, self.hub, self.audit = True, hub, audit
        self.mic_muted = False

    def set(self, enabled, who):
        if enabled != self.enabled:
            self.enabled = enabled
            self.audit(who, "translation_on" if enabled else "translation_off")
            print(f"Translation {'ON' if enabled else 'OFF'} (by {who})")
        self.hub.publish({"kind": "status", "enabled": self.enabled})


# ------------------------------------------------------------------- web page ---
PAGE = """<!doctype html><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1">
<title>Live captions</title>
<style>body{margin:0;background:#101418;color:#f2f2f2;font:26px/1.35 system-ui,Segoe UI,sans-serif;
padding:20px}.l{margin:0 0 16px}.s{color:#8a96a3;font-size:17px}.e{font-weight:600}.n{color:#6f7b87;
font-size:15px}#bar{position:sticky;top:0;background:#101418;padding-bottom:8px;font-size:16px}
button{font:inherit;padding:4px 14px;margin-left:10px;cursor:pointer}.off{color:#e8a33d}
#p{color:#9aa7b4;font-style:italic;min-height:1.4em}
#dev{display:none;margin-top:28px;border-top:1px solid #2a343f;padding-top:14px;font-size:16px}#dev select{font:inherit;max-width:100%;padding:4px}#dev .r{margin:8px 0}
#adm{display:none;margin-top:28px;border-top:1px solid #2a343f;padding-top:14px;font-size:16px}
#adm input{font:inherit;padding:4px 8px}#adm .m{margin:10px 0;word-break:break-all}#adm button{font-size:14px;margin-left:6px}</style>
<div id=bar><span id=st>connecting</span><button id=tg style=display:none></button><button id=mm style=display:none></button></div>
<div id=c></div><div id=p></div><div id=dev></div><div id=adm></div>
<script>const q=location.search,c=document.getElementById('c'),st=document.getElementById('st'),
tg=document.getElementById('tg'),mm=document.getElementById('mm'),muted=false,pp=document.getElementById('p');let on=true,admin=false,got=false,seq=-1,es=null;
function show(){st.textContent=on?'Translation ON':'Translation OFF';st.className=on?'':'off';
tg.textContent=on?'Turn off':'Turn on';tg.style.display=admin?'':'none';mm.textContent=muted?'Unmute mic':'Mute mic';mm.style.display=admin?'':'none';if(!on)pp.textContent=''}
function handle(d){if(d.kind=='status'){on=d.enabled;show();return}
if(d.kind=='revoked'){st.textContent='Access removed';if(es)es.close();seq=-2;return}
if(d.kind=='partial'){pp.textContent=on?(d.en||d.src||''):'';return}
if(d.kind!='final')return;pp.textContent='';const n=document.createElement('div');n.className='l';
n.innerHTML='<div class=n></div><div class=s></div><div class=e></div>';
n.children[0].textContent=d.name||'';n.children[1].textContent=d.src;n.children[2].textContent=d.en;
c.appendChild(n);while(c.children.length>5)c.removeChild(c.firstChild)}
const tab=Math.random().toString(36).slice(2),Q=q+(q?'&':'?')+'tab='+tab;let pub='';
fetch('/api/me'+Q).then(r=>r.ok?r.json():r.json().then(j=>Promise.reject(j))).then(m=>{admin=m.role=='admin';on=m.enabled;muted=!!m.mic_muted;pub=m.public||'';show();if(admin){initAdm();initDev()}})
.catch(j=>{st.textContent=(j&&j.message)||'Not authorised';seq=-2;if(es)es.close()});
function initDev(){const a=document.getElementById('dev');a.style.display='block';loadDev()}
function loadDev(){fetch('/api/devices'+Q).then(r=>r.json()).then(d=>{const a=document.getElementById('dev');a.innerHTML='<b>Audio sources</b> (what gets translated)';
const mk=(label,id,opts,cur)=>{const r=document.createElement('div');r.className='r';r.textContent=label+' ';const s=document.createElement('select');s.id=id;
opts.forEach(o=>{const e=document.createElement('option');e.value=o[0];e.textContent=o[1];if(String(o[0])==String(cur))e.selected=true;s.appendChild(e)});r.appendChild(s);a.appendChild(r)};
const lb=d.devices.filter(x=>x.kind=='loopback').map(x=>[x.index,'['+x.index+'] '+x.name]),mc=d.devices.filter(x=>x.kind=='mic').map(x=>[x.index,'['+x.index+'] '+x.name]);
mk('Call audio (what the PC plays):','dc',[['auto','Auto (default speakers)'],['off','Off']].concat(lb),d.sel.call);
mk('My microphone:','dm',[['off','Off'],['auto','Default microphone']].concat(mc),d.sel.mic);
const st=document.createElement('div');st.className='r n';st.textContent='Now: call = '+d.status.call.text+' | mic = '+d.status.mic.text;a.appendChild(st);
bt(a,'Apply',()=>{fetch('/api/capture'+Q,{method:'POST',body:JSON.stringify({call:document.getElementById('dc').value,mic:document.getElementById('dm').value})}).then(()=>setTimeout(loadDev,1500))});
bt(a,'Refresh list',loadDev)}).catch(()=>{})}
function api(a,b){return fetch('/api/members/'+a+Q,{method:'POST',body:JSON.stringify(b||{})}).then(r=>r.json())}
function bt(p,t,f){const b=document.createElement('button');b.textContent=t;b.onclick=f;p.appendChild(b)}
function initAdm(){const a=document.getElementById('adm');a.style.display='block';
a.innerHTML='<b>Members</b> (each gets a private link: one device, one tab) <input id=nm placeholder="Name"> <button id=ad>Add</button><div id=ml></div>';
document.getElementById('ad').onclick=()=>{const n=document.getElementById('nm').value.trim();if(!n)return;
api('add',{name:n}).then(()=>{document.getElementById('nm').value='';refresh()})};refresh();setInterval(refresh,3000)}
function refresh(){fetch('/api/members'+Q).then(r=>r.json()).then(d=>{pub=d.public||pub;const ml=document.getElementById('ml');ml.innerHTML='';
if(!d.members.length)ml.textContent='No members yet.';
d.members.forEach(m=>{const x=document.createElement('div');x.className='m';const h=document.createElement('b');h.textContent=m.name;x.appendChild(h);
const s=document.createElement('span');s.className='n';s.textContent='  ['+m.status+'] ';x.appendChild(s);
if(m.token){const link=(pub||location.origin)+'/?token='+m.token;bt(x,'Copy link',()=>navigator.clipboard.writeText(link))}
bt(x,'New link',()=>api('regen',{id:m.id}).then(refresh));
bt(x,'Remove',()=>{if(confirm('Remove '+m.name+'?'))api('remove',{id:m.id}).then(refresh)});ml.appendChild(x)})})}
mm.onclick=()=>fetch('/api/mic'+Q,{method:'POST',body:JSON.stringify({muted:!muted})}).then(r=>r.json()).then(j=>{muted=j.mic_muted;show()});
tg.onclick=()=>fetch('/api/control'+Q,{method:'POST',body:JSON.stringify({enabled:!on})});
let pv=-1;function poll(){if(seq==-2)return;fetch('/poll'+Q+'&since='+seq+'&pv='+pv+'&wait=1').then(r=>{
if(r.status==401){st.textContent='Access removed or not authorised';seq=-2;return Promise.reject()}
if(r.status==403||r.status==409){return r.json().then(j=>{st.textContent=j.message;seq=-2;return Promise.reject()})}return r.json()})
.then(d=>{on=d.enabled;show();if(seq>=0)d.events.forEach(handle);seq=d.seq;pv=d.pseq;
if(d.partial&&on)pp.textContent=d.partial.en||d.partial.src||'';else if(!d.partial)pp.textContent='';
poll()}).catch(()=>{if(seq!=-2)setTimeout(poll,1500)})}
function startPoll(){if(es)es.close();poll()}
es=new EventSource('/events'+Q);
es.onmessage=m=>{got=true;handle(JSON.parse(m.data))};
es.onerror=()=>{if(!got)startPoll()};
setTimeout(()=>{if(!got)startPoll()},2500);</script>"""


class Hub:
    """Fan-out to live (SSE) viewers, plus a short in-memory buffer for viewers that poll
    (a proxy may hold SSE back). Nothing here is written to disk."""

    def __init__(self):
        self.subs, self.lock = [], threading.Lock()
        self.cond = threading.Condition(self.lock)
        self.seq, self.pseq, self.recent, self.partial = 0, 0, collections.deque(maxlen=30), None

    def publish(self, msg):
        with self.lock:
            k = msg.get("kind")
            if k in ("final", "status", "revoked"):
                self.seq += 1
                msg = {**msg, "seq": self.seq}
                self.recent.append((time.monotonic(), msg))
                if k == "final" or (k == "status" and not msg.get("enabled", True)):
                    self.partial = None
                    self.pseq += 1
            elif k == "partial":
                self.partial = {"en": msg.get("en", ""), "src": msg.get("src", "")}
                self.pseq += 1
            for q in self.subs:
                q.put(msg)
            self.cond.notify_all()


def sse(msg):
    return ("data: " + json.dumps(msg, ensure_ascii=False) + "\n\n").encode()


def make_handler(access, state, hub, audit, mgr=None):
    class H(BaseHTTPRequestHandler):
        _cookie = None
        _tab = ""

        def log_message(self, *a):
            pass

        def _lock(self, user):
            ck = SimpleCookie(self.headers.get("Cookie", ""))
            name = "lbt" + user["sha256"][:8]
            cid = ck[name].value if name in ck else ""
            self._tab = parse_qs(urlparse(self.path).query).get("tab", [""])[0]
            st, new = access.claim(user, cid, self._tab)
            if new:
                self._cookie = f"{name}={new}; Path=/; HttpOnly; SameSite=Lax; Max-Age=86400"
            if st == "device":
                audit(user["name"], "denied_other_device")
                self._send(403, {"error": "device", "message": "This link is already in use on another device. Ask the admin for a new link."})
                return False
            if st == "tab":
                self._send(409, {"error": "tab", "message": "This link is open in another tab. Close that tab first."})
                return False
            return True

        def _body(self):
            try:
                n = int(self.headers.get("Content-Length", 0))
                return json.loads(self.rfile.read(n) or b"{}")
            except Exception:
                return {}

        def _auth(self):
            q = parse_qs(urlparse(self.path).query)
            tok = self.headers.get("Authorization", "").replace("Bearer ", "").strip() \
                or q.get("token", [""])[0]
            return access.check(tok), tok

        def _send(self, code, body, ctype="application/json"):
            b = body if isinstance(body, bytes) else json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(b)))
            self.send_header("Cache-Control", "no-store")
            if self._cookie:
                self.send_header("Set-Cookie", self._cookie)
            self.end_headers()
            self.wfile.write(b)

        def do_GET(self):
            path = urlparse(self.path).path
            if path in ("/", "/index.html"):
                return self._send(200, PAGE.encode(), "text/html; charset=utf-8")
            user, tok = self._auth()
            if not user:
                audit("anonymous", "denied", path=path)
                return self._send(401, {"error": "not authorised"})
            if path in ("/api/me", "/poll", "/events") and not self._lock(user):
                return
            if path == "/api/devices":
                if user["role"] != "admin" or mgr is None:
                    return self._send(403, {"error": "admin only"})
                try:
                    devs = list_capture_devices()
                except Exception as e:
                    return self._send(500, {"error": str(e)})
                return self._send(200, {"devices": devs, "sel": mgr.sel, "status": mgr.st, "mic_muted": state.mic_muted})
            if path == "/api/members":
                if user["role"] != "admin":
                    return self._send(403, {"error": "admin only"})
                return self._send(200, {"members": access.members(), "public": _public_url()})
            if path == "/api/me":
                return self._send(200, {"name": user["name"], "role": user["role"], "enabled": state.enabled,
                                        "public": _public_url() if user["role"] == "admin" else "",
                                        "mic_muted": state.mic_muted})
            if path == "/poll":
                qs = parse_qs(urlparse(self.path).query)
                try:
                    since = int(qs.get("since", ["-1"])[0])
                    pv = int(qs.get("pv", ["-1"])[0])
                except ValueError:
                    since, pv = -1, -1
                if since >= 0 and qs.get("wait", ["0"])[0] == "1":  # long-poll: answer the moment something new exists
                    end = time.monotonic() + 12
                    with hub.cond:
                        while hub.seq <= since and hub.pseq == pv and time.monotonic() < end:
                            hub.cond.wait(timeout=1.0)
                            if not access.check(tok):  # revoked while waiting
                                break
                    if not access.check(tok):
                        audit(user["name"], "viewer_revoked")
                        return self._send(401, {"error": "not authorised"})
                now = time.monotonic()
                with hub.lock:
                    seq, pseq, part = hub.seq, hub.pseq, hub.partial
                    ev = [m for t, m in hub.recent if m["seq"] > since and now - t < 120] if since >= 0 else []
                return self._send(200, {"seq": seq, "pseq": pseq, "events": ev, "enabled": state.enabled,
                                        "partial": part if state.enabled else None})
            if path != "/events":
                return self._send(404, {"error": "not found"})
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache, no-transform")
            self.send_header("X-Accel-Buffering", "no")
            if self._cookie:
                self.send_header("Set-Cookie", self._cookie)
            self.end_headers()
            q = queue.Queue()
            with hub.lock:
                hub.subs.append(q)
            audit(user["name"], "viewer_connect")
            try:
                self.wfile.write(sse({"kind": "status", "enabled": state.enabled}))
                while True:
                    try:
                        out = sse(q.get(timeout=5))
                    except queue.Empty:
                        out = b": ping\n\n"
                    access.touch(user, self._tab)
                    if not access.check(tok):  # revoked while connected
                        self.wfile.write(sse({"kind": "revoked"}))
                        audit(user["name"], "viewer_revoked")
                        break
                    self.wfile.write(out)
                    self.wfile.flush()
            except Exception:
                pass
            finally:
                with hub.lock:
                    if q in hub.subs:
                        hub.subs.remove(q)
                audit(user["name"], "viewer_disconnect")

        def do_POST(self):
            path = urlparse(self.path).path
            if path != "/api/control" and path not in ("/api/capture", "/api/mic") and not path.startswith("/api/members/"):
                return self._send(404, {"error": "not found"})
            user, _ = self._auth()
            if not user:
                audit("anonymous", "denied", path=path)
                return self._send(401, {"error": "not authorised"})
            if user["role"] != "admin":
                audit(user["name"], "denied_control")
                return self._send(403, {"error": "admin only"})
            body = self._body()
            if path == "/api/mic":
                state.mic_muted = bool(body.get("muted", True))
                audit(user["name"], "mic_muted" if state.mic_muted else "mic_unmuted")
                print(f"Microphone {'MUTED' if state.mic_muted else 'LIVE'} (by {user['name']})")
                return self._send(200, {"mic_muted": state.mic_muted})
            if path == "/api/capture":
                if mgr is None:
                    return self._send(400, {"error": "capture is not managed in this mode"})
                def norm(v):
                    return v if v in ("off", "auto") else int(v)
                try:
                    c, m = norm(body.get("call", "auto")), norm(body.get("mic", "off"))
                except Exception:
                    return self._send(400, {"error": "bad device"})
                mgr.apply(c, m)
                audit(user["name"], "capture_changed", call=str(c), mic=str(m))
                return self._send(200, {"sel": mgr.sel})
            if path == "/api/control":
                if "enabled" not in body:
                    return self._send(400, {"error": 'send {"enabled": true|false}'})
                state.set(bool(body["enabled"]), user["name"])
                return self._send(200, {"enabled": state.enabled})
            act = path.rsplit("/", 1)[1]
            if act == "add":
                name = str(body.get("name", "")).strip()[:40]
                if not name:
                    return self._send(400, {"error": "name required"})
                mid, tok = access.add_member(name)
                audit(user["name"], "member_added", member=name)
                return self._send(200, {"id": mid, "token": tok})
            if act == "regen":
                r = access.regen(str(body.get("id", "")))
                if not r:
                    return self._send(404, {"error": "no such member"})
                audit(user["name"], "member_new_link", member=r[0])
                return self._send(200, {"token": r[1]})
            if act == "remove":
                n = access.remove(str(body.get("id", "")))
                audit(user["name"], "member_removed", member=n or "?")
                return self._send(200 if n else 404, {"removed": n})
            return self._send(404, {"error": "not found"})

    return H


# --------------------------------------------------------------------- ingest ---
async def run_ingest(args, worker, state, audit):
    from websockets.asyncio.server import serve
    from websockets.exceptions import ConnectionClosed

    async def handler(ws):
        q = parse_qs(urlparse(ws.request.path).query)
        if not hmac.compare_digest(q.get("key", [""])[0], args.ingest_key):
            audit("anonymous", "ingest_denied")
            await ws.close(4401, "unauthorised")
            return
        meta = {"meeting": q.get("meeting", [""])[0], "speaker": q.get("speaker", ["?"])[0],
                "name": q.get("name", ["Speaker"])[0]}
        audit("bot", "ingest_connect", **meta)
        seg = L.Segmenter(L.make_vad(args.vad), silence_ms=args.silence_ms, max_s=args.max_seg_s)
        pend, idle = np.zeros(0, np.float32), False
        try:
            while True:
                try:
                    msg = await asyncio.wait_for(ws.recv(), timeout=0.032 if idle else 0.1)
                    idle = False
                except asyncio.TimeoutError:
                    idle, msg = True, None
                if msg is None:  # speaker muted or silent: keep the VAD clock running
                    pend = np.concatenate([pend, np.zeros(L.FRAME, np.float32)])
                elif isinstance(msg, (bytes, bytearray)):
                    n = len(msg) // 2 * 2
                    pend = np.concatenate([pend, np.frombuffer(msg[:n], np.int16).astype(np.float32) / 32768.0])
                while len(pend) >= L.FRAME:
                    frame, pend = pend[:L.FRAME].copy(), pend[L.FRAME:]
                    if not state.enabled:  # OFF: drop audio at once, keep nothing
                        seg._reset()
                        seg.pre.clear()
                        continue
                    for s in seg.push(frame, time.monotonic()):
                        s.meta = dict(meta)
                        worker.finals.put(s)
        except ConnectionClosed:
            pass
        finally:
            for s in seg.flush():
                s.meta = dict(meta)
                worker.finals.put(s)
            audit("bot", "ingest_disconnect", **meta)

    async with serve(handler, args.host, args.ingest_port, max_size=2 ** 20):
        print(f"Bot ingest: ws://{args.host}:{args.ingest_port}/ingest?key=...&meeting=..&speaker=..&name=..")
        await asyncio.Future()


def _capture_one(args, worker, state, audit, source, device, index, name, speaker, gate, is_call,
                 stop=None, status=None):
    """One local audio source -> its own pause detector -> the shared caption pipeline."""
    seg = L.Segmenter(L.make_vad(args.vad), silence_ms=args.silence_ms, max_s=args.max_seg_s)
    meta = {"meeting": "local", "speaker": speaker, "name": name}
    audit("local", "capture_start", source=args.file or source)
    stop = stop or threading.Event()
    say = status or (lambda *a: None)
    say(source, False, "starting...")
    try:
        frames = L.file_frames(args.file) if args.file else \
            L.live_frames(source, device, index, stop,
                          lambda i: say(source, True, f"capturing [{i['index']}] {i['name']}"))
        last_partial = 0.0
        for frame, t in frames:
            if not state.enabled:  # OFF: drop audio at once, keep nothing
                seg._reset()
                seg.pre.clear()
                continue
            if not is_call and state.mic_muted:  # mic muted from the admin page: drop it at once
                seg._reset()
                seg.pre.clear()
                continue
            if not is_call and not args.no_echo_gate and t < gate["until"]:
                seg._reset()  # the mic is hearing the call through the speakers: skip it
                seg.pre.clear()
                continue
            for s in seg.push(frame, t):
                s.meta = dict(meta)
                worker.finals.put(s)
            if is_call and seg.in_speech:
                gate["until"] = t + 0.6
            if not args.no_partials and seg.in_speech and not worker.busy and worker.partial.empty() \
                    and worker.finals.empty() and t - last_partial >= args.partial_every:
                snap = seg.snapshot()
                if snap is not None and len(snap) > L.SR // 2:
                    worker.partial.put(snap)
                    last_partial = t
        for s in seg.flush():
            s.meta = dict(meta)
            worker.finals.put(s)
        if not stop.is_set():
            say(source, False, "stopped")
    except SystemExit as e:  # device not found: say so, keep the other source running
        say(source, False, str(e))
        print(f"\n[{name}] could not start: {e}")
        print("Devices you can capture (use --device NAME or --index N):")
        try:
            L.list_devices()
        except Exception:
            pass
    audit("local", "capture_end", source=source)


def list_capture_devices():
    pa = L.shared_pa()
    out = []
    with L._PA_LOCK:
        for i in range(pa.get_device_count()):
            d = pa.get_device_info_by_index(i)
            if d["maxInputChannels"] > 0:
                out.append({"index": i, "name": d["name"], "rate": int(d["defaultSampleRate"]),
                            "kind": "loopback" if d.get("isLoopbackDevice") else "mic"})
    return out


class CaptureMgr:
    """Starts, stops and switches the local audio sources while the service runs."""

    def __init__(self, args, worker, state, audit):
        self.args, self.worker, self.state, self.audit = args, worker, state, audit
        self.stops, self.lock = [], threading.Lock()
        self.sel = {"call": "off", "mic": "off"}
        self.st = {"call": {"ok": False, "text": "not started"}, "mic": {"ok": False, "text": "off"}}

    def _say(self, key):
        def f(source, ok, text):
            self.st[key] = {"ok": ok, "text": text}
        return f

    def apply(self, call, mic):
        """call / mic: 'off', 'auto' (system default) or a device index."""
        a = self.args
        with self.lock:
            for e in self.stops:
                e.set()
            if self.stops:
                time.sleep(0.5)  # let the old streams close
            self.stops = []
            self.sel = {"call": call, "mic": mic}
            gate = {"until": 0.0}
            for key, val in (("mic", mic), ("call", call)):
                if val == "off":
                    self.st[key] = {"ok": False, "text": "off"}
                    continue
                ev = threading.Event()
                self.stops.append(ev)
                idx = None if val == "auto" else int(val)
                is_call = key == "call"
                threading.Thread(daemon=True, target=_capture_one, args=(
                    a, self.worker, self.state, self.audit, "loopback" if is_call else "mic",
                    a.device if (val == "auto" and is_call) else (a.mic_device if val == "auto" else None),
                    idx if idx is not None else (a.index if is_call else None),
                    a.capture_name if is_call else a.mic_name, "local" if is_call else "mic", gate, is_call),
                    kwargs={"stop": ev, "status": self._say(key)}).start()


def run_local_capture(args, worker, state, audit):
    """Listen on this machine: loopback (what Teams plays), the microphone (your own voice), or both."""
    time.sleep(args.capture_delay)
    gate = {"until": 0.0}
    if args.capture == "both" and not args.file:
        threading.Thread(target=_capture_one, daemon=True, args=(
            args, worker, state, audit, "mic", args.mic_device, None, args.mic_name, "mic", gate, False)).start()
        _capture_one(args, worker, state, audit, "loopback", args.device, args.index,
                     args.capture_name, "local", gate, True)
    else:
        src = "loopback" if args.capture == "none" else args.capture
        _capture_one(args, worker, state, audit, src, args.device, args.index,
                     args.mic_name if src == "mic" else args.capture_name, "local", gate, src != "mic")


def main():
    import faulthandler
    faulthandler.enable()  # a native crash now prints where it happened instead of vanishing
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--make-token", metavar="NAME", help="create an access token and exit")
    ap.add_argument("--role", choices=["viewer", "admin"], default="viewer")
    ap.add_argument("--access-file", default="access.json")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--web-port", type=int, default=8780)
    ap.add_argument("--ingest-port", type=int, default=8781)
    ap.add_argument("--ingest-key", default=None)
    ap.add_argument("--engine", choices=["real", "stub"], default="real")
    ap.add_argument("--hw", choices=["cuda", "cpu"], default=None)
    ap.add_argument("--asr-model", default=None)
    ap.add_argument("--compute-type", default=None)
    ap.add_argument("--beam", type=int, default=3, help="beam size for final captions (1 = fastest)")
    ap.add_argument("--mt", choices=["nllb", "ollama", "none"], default="nllb")
    ap.add_argument("--llm", default="qwen2.5:7b")
    ap.add_argument("--ollama-url", default="http://localhost:11434")
    ap.add_argument("--terms", default=None)
    ap.add_argument("--vad", choices=["auto", "silero", "energy"], default="auto")
    ap.add_argument("--silence-ms", type=int, default=None)
    ap.add_argument("--preset", choices=["auto", "light"], default="auto", help="light = Whisper small, 350 ms pause")
    ap.add_argument("--capture", choices=["none", "loopback", "mic", "both"], default="none",
                    help="listen on this machine: loopback = Teams call audio, mic = your voice, both = call + you")
    ap.add_argument("--device", help="capture device name substring")
    ap.add_argument("--index", type=int)
    ap.add_argument("--capture-name", default="Call audio", help="speaker label for the call audio")
    ap.add_argument("--mic-device", default=None, help="microphone name substring (default: Windows default mic)")
    ap.add_argument("--mic-name", default="You", help="speaker label for the microphone")
    ap.add_argument("--no-echo-gate", action="store_true",
                    help="do not pause the mic while call audio is playing (use only with headphones)")
    ap.add_argument("--file", help="replay an audio file as the local source (testing)")
    ap.add_argument("--cart-url", default=None, help="Teams CART link: also post English lines into the meeting as captions")
    ap.add_argument("--cart-max-chars", type=int, default=100)
    ap.add_argument("--capture-delay", type=float, default=0.0, help=argparse.SUPPRESS)
    ap.add_argument("--max-seg-s", type=float, default=4.0, help="cut long speech into pieces of at most this length")
    ap.add_argument("--interim-asr", default=None, help="small fast model for the grey interim line, e.g. small")
    ap.add_argument("--no-partials", action="store_true", help="turn off the grey live interim line")
    ap.add_argument("--partial-every", type=float, default=0.9, help="seconds between interim updates")
    ap.add_argument("--new-session", metavar="NAMES", help="reset access.json to one admin ('Admin') plus these "
                    "comma-separated viewers, print their tokens as 'role|name|token', and exit")
    ap.add_argument("--log", default="logs/service.jsonl")
    ap.add_argument("--audit", default="logs/audit.jsonl")
    a = ap.parse_args()

    if a.new_session is not None:
        Path(a.access_file).write_text(json.dumps({"users": []}), encoding="utf-8")
        print("admin|Admin|" + Access.add(a.access_file, "Admin", "admin"))
        for nm in [x.strip() for x in a.new_session.split(",") if x.strip()]:
            print("viewer|" + nm + "|" + Access.add(a.access_file, nm, "viewer"))
        return
    if a.make_token:
        tok = Access.add(a.access_file, a.make_token, a.role)
        print(f"Created {a.role} '{a.make_token}' in {a.access_file}.\nToken (shown once): {tok}\n"
              f"Page: http://HOST:{a.web_port}/?token={tok}")
        return
    if not a.ingest_key:
        a.ingest_key = secrets.token_urlsafe(18)
        print(f"No --ingest-key given; generated one for this run: {a.ingest_key}")
    if a.vad == "auto" and a.engine == "stub":
        a.vad = "energy"
    a.silence_ms = a.silence_ms or (300 if a.preset == "light" else 450)

    audit = Audit(a.audit)
    hub = Hub()
    state = State(hub, audit)
    access = Access(a.access_file)
    asr, mt, _ = L.load_engines(a)

    out_q = queue.Queue()
    worker = L.Worker(asr, mt, out_q)
    worker.partial_mt = not a.no_partials
    worker.start()
    cart = None
    if a.cart_url:
        cart = L.CartThread(a.cart_url, a.cart_max_chars, False, lambda ev: None)
        cart.start()
        print("Teams CART posting: ON (stops whenever an admin switches translation off)")

    Path(a.log).parent.mkdir(parents=True, exist_ok=True)
    logf = open(a.log, "a", encoding="utf-8")

    def sink():
        while True:
            ev = out_q.get()
            if ev is None:
                break
            if not state.enabled:  # switched off while this was in the pipeline: do not publish
                continue
            if ev["kind"] == "partial":
                hub.publish({"kind": "partial", "en": ev.get("en", ""), "src": ev.get("src", "")})
                continue
            if ev["kind"] != "final":
                continue
            pub = {k: v for k, v in ev.items() if k != "t_end"}
            hub.publish(pub)
            if cart:
                cart.q.put(ev)
            logf.write(json.dumps({k: v for k, v in pub.items() if k not in ("src", "en")},
                                  ensure_ascii=False) + "\n")  # latency only; no transcript on disk
            logf.flush()
            print(f"[{ev.get('name', '?')}] {ev['lat_ready_s']:.2f}s  {ev['src']}  ->  {ev['en']}")

    threading.Thread(target=sink, daemon=True).start()

    mgr = None if a.file else CaptureMgr(a, worker, state, audit)
    srv = ThreadingHTTPServer((a.host, a.web_port), make_handler(access, state, hub, audit, mgr))
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    access._load()
    n_users = len(access._users)
    print(f"Viewer page: http://{a.host}:{a.web_port}/?token=...   ({n_users} access entries in {a.access_file})")
    if a.file:
        threading.Thread(target=run_local_capture, args=(a, worker, state, audit), daemon=True).start()
    elif a.capture != "none":
        time.sleep(a.capture_delay)
        mgr.apply("auto" if a.capture in ("loopback", "both") else "off",
                  "auto" if a.capture in ("mic", "both") else "off")
    try:
        asyncio.run(run_ingest(a, worker, state, audit))
    except KeyboardInterrupt:
        print("\nStopping.")


if __name__ == "__main__":
    main()
