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
    P.configure("https://ntfy.sh/", "x")
    check(False, "configure refuses a bad URL")
except ValueError:
    check(True, "configure refuses a bad URL")
P.configure("https://ntfy.example/clippy", "tk_secret", True)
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
P.configure("https://ntfy.example/clippy", "tk_secret", False)
check(not P.announce(e1), "turned off: no ping")
P.configure("https://ntfy.example/clippy", "tk_secret", True)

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
check(headers.get("Authorization") == "Bearer tk_secret", "bearer token sent")
check(body == "New clip on XPS", f"body names the computer ({body!r})")

# the phone fetched it before the ping went out: dropped
posted.clear()
e3 = storage.add_text("fetched before the ping", "text/plain")
P.announce(e3)
B._note_given(storage.get(e3).hash)
wait_posts(1, timeout=0.5)
check(not posted, "clip fetched before the ping fired: dropped")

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
R.configure(base + "/clippy", "good")
ok, msg = R.send(test=True)
check(ok and seen and seen[-1][0] == "/clippy" and seen[-1][2] == "Clippy",
      f"real POST accepted ({msg})")
R.configure(base + "/clippy", "bad")
ok, msg = R.send()
check(not ok and "token" in msg and R.status()["last_error"] == msg,
      f"403 -> {msg}")
srv.shutdown()
srv.server_close()
ok, msg = R.send()
check(not ok and msg.startswith("Can't reach"), f"server down -> {msg}")

# --- 5. over IPC, as `clippy iphone push` uses it ---------------------------------------
from clippy import daemon, ipc   # noqa: E402
isrv = ipc.Server(handler=lambda c: None, query=daemon._sync_query(None, B))
isrv.start()
reply = ipc.send('iphone-push-set {"url": "https://ntfy.example/other"}')
data = json.loads(reply)
check(data["url"].endswith("/other") and data["token_set"],
      "set over IPC changes the URL and keeps the token")
check(ipc.send('iphone-push-set {"url": "nope"}').startswith("err"),
      "bad URL over IPC -> err")
posted.clear()
check(ipc.send("iphone-push-test").startswith("ok "), "test over IPC")
check(posted and posted[-1][1].startswith("Test from XPS"), "test ping body")
isrv.stop()

print("\nALL OK" if not fails else f"\n{fails} FAILED")
raise SystemExit(1 if fails else 0)
