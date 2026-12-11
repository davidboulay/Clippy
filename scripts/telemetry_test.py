"""Self-test for clippy/telemetry.py (anonymous usage stats). No network.

Runs in a throwaway XDG home, replaces the HTTP POST with a recorder, and
checks: off without a GA property, counters, the once-a-day gate, the
install/active/update event names, counters kept across an in-flight count,
the opt-outs (setting and environment), and that the payload stays inside
GA4's limits and carries no clipboard content.
"""
import os
import sys
import tempfile

TMP = tempfile.mkdtemp(prefix="clippy-telemetry-test-")
os.environ["XDG_CONFIG_HOME"] = os.path.join(TMP, "config")
os.environ["XDG_DATA_HOME"] = os.path.join(TMP, "data")
os.environ.pop("CLIPPY_NO_TELEMETRY", None)
os.environ.pop("DO_NOT_TRACK", None)
os.environ.pop("CLIPPY_GA_MEASUREMENT_ID", None)
os.environ.pop("CLIPPY_GA_API_SECRET", None)

from clippy import __version__, config, settings, storage, telemetry  # noqa: E402

failures = []


def check(cond, msg):
    print(("ok   " if cond else "FAIL ") + msg)
    if not cond:
        failures.append(msg)


assert str(config.DATA_DIR).startswith(TMP), "test must not touch real data"
config.ensure_dirs()

# The build ships a real GA4 property; blank it so the test starts unconfigured.
telemetry.MEASUREMENT_ID = ""
telemetry.API_SECRET = ""

sent = []
telemetry._post = lambda payload, debug=False, timeout=8.0: (sent.append(payload) or b"")

# 1. No GA property in the build: nothing counted, nothing sent.
check(not telemetry.configured(), "off while no property is configured")
telemetry.count("panel_opens")
check(not telemetry.USAGE_PATH.exists(), "no counting while unconfigured")
check(telemetry.maybe_report() is False and not sent, "no report while unconfigured")

# 2. Configured and on by default.
os.environ["CLIPPY_GA_MEASUREMENT_ID"] = "G-TEST"
os.environ["CLIPPY_GA_API_SECRET"] = "secret"
check(settings.get("usage_stats") is True, "usage stats on by default")
check(telemetry.enabled(), "enabled once configured")

storage.add_text("SECRET-CLIPBOARD-CONTENT")
for _ in range(3):
    telemetry.count("panel_opens")
telemetry.count("pastes")
telemetry.count("not_a_counter")
check(telemetry._read_counts() == {"panel_opens": 3, "pastes": 1}, "counters add up")

# 3. First report is the install event, carries counts, resets counters.
check(telemetry.maybe_report() is True, "first report sent")
p = sent[-1]
ev = p["events"][0]
check(ev["name"] == "clippy_install", "first event is clippy_install")
check(ev["params"]["panel_opens"] == 3 and ev["params"]["pastes"] == 1, "counts in report")
check(ev["params"]["clips_text"] == 1, "history counts in report")
check(p["client_id"] == settings.get("install_id") != "", "install id made and used")
check(p["client_id"] != (config.DEVICE_ID_PATH.read_text().strip()
                         if config.DEVICE_ID_PATH.exists() else None),
      "install id is not the sync device id")
check(telemetry._read_counts() == {"panel_opens": 0, "pastes": 0}, "counters reset after send")
check(p["user_properties"]["app_version"]["value"] == __version__, "version reported")

import json  # noqa: E402
blob = json.dumps(p)
check("SECRET-CLIPBOARD-CONTENT" not in blob, "no clipboard content in payload")
check(all(len(k) <= 24 and len(str(v["value"])) <= 36
          for k, v in p["user_properties"].items()), "user properties within GA4 limits")
check(len(p["user_properties"]) <= 25 and len(ev["params"]) <= 25, "within GA4 count limits")

# 4. Once a day.
n = len(sent)
check(telemetry.maybe_report() is False and len(sent) == n, "second report same day skipped")

# 5. Next day: active; after a version change: update.
settings.set_value("last_usage_report", 0)
telemetry.maybe_report()
check(sent[-1]["events"][0]["name"] == "clippy_active", "next report is clippy_active")
settings.set_value("last_usage_report", 0)
settings.set_value("last_reported_version", "0.0.1")
telemetry.maybe_report()
check(sent[-1]["events"][0]["name"] == "clippy_update", "after upgrade: clippy_update")

# 6. A count made while the request is in flight survives.
settings.set_value("last_usage_report", 0)
telemetry.count("pastes")


def slow_post(payload, debug=False, timeout=8.0):
    telemetry.count("pastes")          # lands mid-request
    sent.append(payload)
    return b""


telemetry._post = slow_post
telemetry.maybe_report()
check(telemetry._read_counts()["pastes"] == 1, "in-flight count kept for next report")

# 7. A failed send retries next tick and keeps counters.
telemetry._post = lambda payload, debug=False, timeout=8.0: None
settings.set_value("last_usage_report", 0)
check(telemetry.maybe_report() is False, "failed send reports False")
check(settings.get("last_usage_report") == 0, "failed send does not burn the day")
check(telemetry._read_counts()["pastes"] == 1, "failed send keeps counters")
telemetry._post = lambda payload, debug=False, timeout=8.0: (sent.append(payload) or b"")

# 8. Turning it off forgets the install and stops everything.
old_id = settings.get("install_id")
telemetry.set_enabled(False)
check(not telemetry.enabled(), "off after the switch")
check(settings.get("install_id") == "", "install id dropped")
check(not telemetry.USAGE_PATH.exists(), "pending counters dropped")
n = len(sent)
telemetry.count("pastes")
check(telemetry.maybe_report() is False and len(sent) == n, "nothing sent when off")

# 9. Back on: a new, unlinked install.
settings.set_value("usage_stats", True)
telemetry.maybe_report()
check(sent[-1]["events"][0]["name"] == "clippy_install"
      and sent[-1]["client_id"] != old_id, "re-enabling starts a new install id")

# 10. Environment opt-outs win over the setting.
for var in ("CLIPPY_NO_TELEMETRY", "DO_NOT_TRACK"):
    os.environ[var] = "1"
    check(not telemetry.enabled(), f"{var}=1 disables")
    del os.environ[var]

# 11. `clippy stats show` does not create an id.
settings.set_value("install_id", "")
shown = telemetry.build_payload(make_id=False)
check(settings.get("install_id") == "" and shown["client_id"].startswith("<"),
      "show does not create an install id")

print()
if failures:
    print(f"{len(failures)} FAILED")
    sys.exit(1)
print("all telemetry checks passed")
