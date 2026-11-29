#!/usr/bin/env python3
"""Run the overlay's checks: python3 tests/run.py [-v]

Neither needs Arc running, and nothing is shown on screen or saved.
- test_tracker.py: the map tracker against saved frames of Arc's map.
- test_data.py: prefs recovery, store fallbacks, auth headers, tile back-off (no network).
- test_app.py: the real app under another D-Bus name, every panel rebuilt from
  your cached data, then asked to quit the way the watcher does.
"""
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
ok = True

print("== tracker", flush=True)
ok &= subprocess.run([sys.executable, os.path.join(HERE, "test_tracker.py"), *sys.argv[1:]]).returncode == 0

print("== data", flush=True)
ok &= subprocess.run([sys.executable, os.path.join(HERE, "test_data.py")]).returncode == 0

print("== app", flush=True)
p = subprocess.Popen([sys.executable, os.path.join(HERE, "test_app.py")], stdout=subprocess.PIPE, text=True)
verdict = None
for line in p.stdout:
    print(line, end="", flush=True)
    if line.startswith("APP "):
        verdict = line.strip() == "APP OK"
        break
if verdict is None:
    print("FAIL the app test ended without a verdict")
    ok = False
else:
    ok &= verdict
    from arc_overlay import app
    app.APP_ID = "io.github.dec0y1.ArcRaidersOverlayTest"
    try:
        answered = app.remote("quit")
        print("PASS" if answered else "FAIL", "remote quit is answered without an error")
        ok &= answered
    except Exception as e:
        print("FAIL remote quit raised:", e)
        ok = False
    t = time.time()
    while p.poll() is None and time.time() - t < 5:
        time.sleep(0.05)
    gone = p.poll() is not None
    print("PASS" if gone else "FAIL", "the app exits after it")
    ok &= gone
if p.poll() is None:
    p.kill()
print("\nALL OK" if ok else "\nFAILED")
sys.exit(0 if ok else 1)
