#!/usr/bin/env python3
"""Self-test for the computer → iPhone ping (clippy/push.py).

  1. settings: URL checks, 0600 file, token kept across a URL change over IPC;
  2. nothing is sent while off, without a linked phone, or for a clip the
     iPhone sent us or just got from us (no ping-pong);
  3. a burst of copies is one ping, with the title the iPhone automation
     matches and the bearer token;
  4. a real HTTP round trip against a tiny local "ntfy": 200, 403 and an
     unreachable server, each with a sentence for the user;
  5. `clippy iphone push` over the daemon's IPC socket.

Run:  PYTHONPATH=. python3 scripts/iphone_push_test.py
"""
import json
import os
import stat
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

_TMP_XDG = tempfile.mkdtemp(prefix="clippy-push-test-")
for _var in ("XDG_DATA_HOME", "XDG_CONFIG_HOME", "XDG_RUNTIME_DIR"):
    os.environ[_var] = os.path.join(_TMP_XDG, _var.lower())
    os.makedirs(os.environ[_var], exist_ok=True)

sys.path.insert(0, ".")
import pathlib                      # noqa: E402

from clippy import iphone, push, storage, sync   # noqa: E402
import clippy.clipboard as cb       # noqa: E402

sync._SYNC_LOG = pathlib.Path(tempfile.mkdtemp()) / "sync.log"
cb.copy_text = lambda text: None
push.DEBOUNCE = 0.2
push.MIN_GAP = 0.0   # spacing is tested on its own in 4d

fails = 0


def check(cond, label):
    global fails
    print(("ok   " if cond else "FAIL ") + label)
    if not cond:
        fails += 1


posted = []


def fake_post(url, body, headers):
    posted.append((url, body.decode(), dict(headers)))
    return True, "ok"


state = tempfile.mkdtemp()
B = iphone.Bridge(port=48072, state_dir=state, machine_name=lambda: "XPS")
P = push.Pusher(B, path=os.path.join(state, "iphone-push.json"), post=fake_post)
B.push = P

# --- 1. settings --------------------------------------------------------------------
check(push.check_url("https://ntfy.sh/clippy-abc") is None, "topic URL accepted")
check(push.check_url("ntfy.sh/clippy") is not None, "URL without scheme refused")
check(push.check_url("https://ntfy.sh/") is not None, "URL without topic refused")
check(push.check_url("https://ntfy.sh/a/b") is not None, "URL with a path refused")
try:
    P.configure("https://ntfy.sh/", "x", mode="server")
    check(False, "configure refuses a bad URL")
except ValueError:
    check(True, "configure refuses a bad URL")
P.configure("https://ntfy.example/clippy", "tk_secret", True, mode="server")
mode = stat.S_IMODE(os.stat(P._path).st_mode)
check(mode == 0o600, f"settings file is 0600 ({oct(mode)})")
check(P.status()["token_set"] and "tk_secret" not in json.dumps(P.status()),
      "status says a token is set without showing it")


def wait_posts(n, timeout=2.0):
    end = time.time() + timeout
    while time.time() < end and len(posted) < n:
        time.sleep(0.02)
    time.sleep(push.DEBOUNCE + 0.1)   # and nothing more after


# --- 2. when nothing is sent ----------------------------------------------------------
e1 = storage.add_text("hello from the laptop", "text/plain")
check(not P.announce(e1), "no linked phone: no ping")
B.add_phone("Test iPhone")
P.configure("https://ntfy.example/clippy", "tk_secret", False, mode="server")
check(not P.announce(e1), "turned off: no ping")
P.configure("https://ntfy.example/clippy", "tk_secret", True, mode="server")

B._note_received(storage.get(e1).hash)
check(not P.announce(e1), "clip that came from the iPhone: no ping")
e2 = storage.add_text("something the phone just fetched", "text/plain")
B._note_given(storage.get(e2).hash)
check(not P.announce(e2), "clip the iPhone just got from us: no ping")
check(not P.announce(999999), "unknown entry: no ping")

# --- 3. a burst is one ping -----------------------------------------------------------
ids = [storage.add_text(f"burst {i}", "text/plain") for i in range(4)]
for i in ids:
    check(P.announce(i), f"copy {i} scheduled")
wait_posts(1)
check(len(posted) == 1, f"4 quick copies -> 1 ping ({len(posted)})")
url, body, headers = posted[-1]
check(url == "https://ntfy.example/clippy", "posted to the topic")
check(headers.get("Title") == push.TITLE, "title is what the automation matches")
check("Priority" not in headers, "default priority: a low one stops the automation")
check(headers.get("Authorization") == "Bearer tk_secret", "bearer token sent")
check(body == "New clip on XPS", f"body names the computer ({body!r})")

# the phone fetched it before the ping went out: dropped
posted.clear()
e3 = storage.add_text("fetched before the ping", "text/plain")
P.announce(e3)
B._note_given(storage.get(e3).hash)
wait_posts(1, timeout=0.5)
check(not posted, "clip fetched before the ping fired: dropped")

# --- 3b. a restart doesn't announce the clip that was already there --------------------
e4 = storage.add_text("on the clipboard when Clippy restarts", "text/plain")
check(P.announce(e4), "a new copy is scheduled")
wait_posts(1)
posted.clear()
P2 = push.Pusher(B, path=os.path.join(state, "iphone-push.json"), post=fake_post)
mode = stat.S_IMODE(os.stat(P2._last_path).st_mode)
check(mode == 0o600, f"the last-clip file is 0600 ({oct(mode)})")
check(not P2.announce(e4), "after a restart, the watcher's report of that clip: no ping")
e5 = storage.add_text("copied while Clippy was off", "text/plain")
P3 = push.Pusher(B, path=os.path.join(state, "iphone-push.json"), post=fake_post)
P3._boot_hash = storage.get(e4).hash     # what the previous run saw last
check(P3.announce(e5), "a clip copied while Clippy was off is announced")
wait_posts(1)
check(len(posted) == 1, f"and the ping goes out ({len(posted)})")
posted.clear()
P4 = push.Pusher(B, path=os.path.join(state, "iphone-push.json"), post=fake_post)
P4._boot -= push.BOOT_WINDOW + 1         # well after the start
check(P4.announce(e5), "the same clip copied again later is announced")
wait_posts(1)
posted.clear()
for extra in (P2, P3, P4):
    extra.stop()

# --- 4. real HTTP --------------------------------------------------------------------
seen = []


class Ntfy(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        seen.append((self.path, self.headers.get("Authorization"),
                     self.headers.get("Title"), self.rfile.read(n).decode()))
        ok = self.headers.get("Authorization") == "Bearer good"
        self.send_response(200 if ok else 403)
        self.end_headers()
        self.wfile.write(b'{"id":"x"}' if ok else b'{"code":40301}')


srv = ThreadingHTTPServer(("127.0.0.1", 0), Ntfy)
threading.Thread(target=srv.serve_forever, daemon=True).start()
base = f"http://127.0.0.1:{srv.server_address[1]}"
R = push.Pusher(B, path=os.path.join(state, "real.json"))
R.configure(base + "/clippy", "good", mode="server")
ok, msg = R.send(test=True)
check(ok and seen and seen[-1][0] == "/clippy" and seen[-1][2] == "Clippy",
      f"real POST accepted ({msg})")
R.configure(base + "/clippy", "bad", mode="server")
ok, msg = R.send()
check(not ok and "token" in msg and R.status()["last_error"] == msg,
      f"403 -> {msg}")
srv.shutdown()
srv.server_close()
ok, msg = R.send()
check(not ok and msg.startswith("Can't reach"), f"server down -> {msg}")

# --- 4b. built-in ntfy server (one device: Clippy is the server) -------------------
import hashlib, urllib.request, urllib.error   # noqa: E401,E402
check(push.topic_hash("https://example.com/", "alerts") ==
      hashlib.sha256(b"https://example.com/alerts").hexdigest(),
      "topic hash = sha256(base/topic), trailing slash dropped (as the iOS app)")
st2 = tempfile.mkdtemp()
fresh = push.Pusher(B, path=os.path.join(st2, "p.json"), post=fake_post)
check(fresh.settings()["mode"] == "builtin", "a new install defaults to the built-in server")
check(P.settings()["mode"] == "server", "a file with a server URL stays in server mode")
legacy = os.path.join(st2, "legacy.json")
open(legacy, "w").write('{"url": "https://ntfy.example/x", "enabled": true}')
check(push.Pusher(B, path=legacy).settings()["mode"] == "server",
      "pre-builtin settings file reads as server mode")

B.push = fresh
B.start()
port = B.port
fresh.configure(enabled=True, mode="builtin")
topic = fresh.settings()["topic"]
check(topic.startswith("clippy-") and len(topic) == 23, f"random topic ({topic})")


def get(path):
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=5) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


st, body = get(f"/{topic}/auth")
check(st == 200 and json.loads(body)["success"] is True, "app's auth check -> success")
check(get("/other-topic/json?poll=1")[0] == 404, "another topic -> 404")
posted.clear()
ok, msg = fresh.send(test=True)
url, body0, headers = posted[-1]
check(ok and url == "https://ntfy.sh/" + push.topic_hash(fresh.base_url(), topic),
      "wake-up goes to ntfy.sh/<hash of our topic URL>")
check(body0 == "" and headers.get("X-Poll-ID") and "Title" not in headers,
      "wake-up carries only the message id, no text")
mid = headers["X-Poll-ID"]
st, body = get(f"/{topic}/json?poll=1&id={mid}")
m = json.loads(body.strip())
check(st == 200 and m["id"] == mid and m["title"] == "Clippy" and m["event"] == "message"
      and m["topic"] == topic and m["message"].startswith("Test from XPS"),
      "app fetches the message by id")
fresh.send()
st, body = get(f"/{topic}/json?poll=1&since={mid}")
lines = [json.loads(x) for x in body.splitlines()]
check(len(lines) == 1 and lines[0]["message"] == "New clip on XPS", "since=<id> -> newer only")
st, body = get(f"/{topic}/json?poll=1&since=all")
check(len(body.splitlines()) == 2, "since=all -> both")
fresh.configure(enabled=False)
check(get(f"/{topic}/auth")[0] == 404, "turned off -> the ntfy paths are 404")
check(fresh.settings()["topic"] == topic, "topic kept when turned off")
B.stop()
B.push = P

# --- 4c. one retry for an automatic ping that couldn't get through ----------------
push.RETRY_AFTER = 0.05
answers = []


def flaky_post(url, body, headers):
    posted.append((url, body.decode(), dict(headers)))
    return answers.pop(0)


B.push = fresh
fresh.configure(enabled=True, mode="builtin")
fresh._post = flaky_post
posted.clear()
answers[:] = [(False, "Can't reach the server (timed out)."), (True, "ok")]
ok, _m = fresh.send()
check(ok and len(posted) == 2 and posted[0][2]["X-Poll-ID"] == posted[1][2]["X-Poll-ID"],
      "timeout -> retried once, same message id")
st_, body_ = 200, fresh.serve(f"/{topic}/json", "poll=1&since=all")[1]
check(body_.count(b"\n") == 3, "a retried message is kept once (2 earlier + 1)")
posted.clear()
answers[:] = [(False, "Can't reach the server (x)."), (False, "Can't reach the server (y).")]
ok, m = fresh.send()
check(not ok and len(posted) == 2 and "(y)" in m, "fails twice -> gives up, says why")
posted.clear()
answers[:] = [(False, "The server answered 502.")] + [(True, "ok")]
check(fresh.send()[0] and len(posted) == 2, "5xx -> retried")
posted.clear()
fresh.configure(url="https://ntfy.example/t", token="bad", enabled=True, mode="server")
answers[:] = [(False, "The server refused the token (check it can write to this topic).")]
ok, _m = fresh.send()
check(not ok and len(posted) == 1, "refused token -> not retried")
answers[:] = [(False, "Can't reach the server (x).")]
posted.clear()
ok, _m = fresh.send(test=True)
check(not ok and len(posted) == 1, "a test isn't retried")
fresh.configure(enabled=False, mode="builtin")
B.push = P

# --- 4d. pings spaced apart; a used-up quota pauses them --------------------------------
import io, urllib.error   # noqa: E402
B.push = fresh
fresh.configure(enabled=True, mode="builtin")
fresh._post = flaky_post
fresh._last_ping = -100.0
push.MIN_GAP = 0.6
posted.clear()
answers[:] = [(True, "ok"), (True, "ok")]
B.add_phone("Gap iPhone")
ga = storage.add_text("gap test one", "text/plain")
gb = storage.add_text("gap test two", "text/plain")
t0 = time.monotonic()
fresh.announce(ga)
time.sleep(push.DEBOUNCE + 0.15)
check(len(posted) == 1, "first ping goes out after the short wait")
fresh.announce(gb)
time.sleep(push.DEBOUNCE + 0.1)
check(len(posted) == 1, "a second copy right after waits for the gap")
time.sleep(0.6)
check(len(posted) == 2 and time.monotonic() - t0 >= 0.6, "then it goes out")
push.MIN_GAP = 0.0

posted.clear()
answers[:] = [(False, "Too many notifications today. Try again later.")]
ok, m = fresh.send()
check(not ok and fresh.paused_until > time.time() + 3000, "quota refusal pauses pings for an hour")
check("Refresh the ntfy app" in fresh.last_error, "status says how to see clips meanwhile")
n_msgs = fresh.serve(f"/{topic}/json", "poll=1&since=all")[1].count(b"\n")
ok, _m = fresh.send()
check(not ok and len(posted) == 1, "while paused: no request to ntfy.sh")
check(fresh.serve(f"/{topic}/json", "poll=1&since=all")[1].count(b"\n") == n_msgs + 1,
      "while paused: the message is still kept for the app")
check(fresh.status()["paused_until"] > 0, "status shows the pause")
answers[:] = [(True, "ok")]
check(fresh.send(test=True)[0] and fresh.paused_until == 0.0, "a test that gets through ends the pause")
fresh.configure(enabled=False, mode="builtin")
B.push = P

logged = []
orig_log = push._log
push._log = logged.append
orig_open = push.urllib.request.urlopen


def refuse(req, timeout=None):
    raise urllib.error.HTTPError(req.full_url, 429, "Too Many Requests", {"Retry-After": "600"},
                                 io.BytesIO(b'{"code":42908,"error":"limit reached: daily message quota"}'))


push.urllib.request.urlopen = refuse
ok, m = push._http_post("https://ntfy.sh/abc", b"", {})
push.urllib.request.urlopen = orig_open
push._log = orig_log
check(not ok and m.startswith("Too many"), "429 still reads as the quota")
check(any("ntfy.sh answered 429" in l and "Retry-After: 600" in l and "daily message quota" in l
          for l in logged), "the log keeps ntfy.sh's own words and Retry-After")

# --- 5. over IPC, as `clippy iphone push` uses it ---------------------------------------
from clippy import daemon, ipc   # noqa: E402
isrv = ipc.Server(handler=lambda c: None, query=daemon._sync_query(None, B))
isrv.start()
reply = ipc.send('iphone-push-set {"url": "https://ntfy.example/other", "mode": "server"}')
data = json.loads(reply)
check(data["url"].endswith("/other") and data["token_set"],
      "set over IPC changes the URL and keeps the token")
check(ipc.send('iphone-push-set {"url": "nope", "mode": "server"}').startswith("err"),
      "bad URL over IPC -> err")
posted.clear()
check(ipc.send("iphone-push-test").startswith("ok "), "test over IPC")
check(posted and posted[-1][1].startswith("Test from XPS"), "test ping body")
isrv.stop()

print("\nALL OK" if not fails else f"\n{fails} FAILED")
raise SystemExit(1 if fails else 0)
