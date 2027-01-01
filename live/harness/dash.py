"""`harness dashboard`: a page on 127.0.0.1 that polls every 2 s. The server exits after 30 idle minutes."""
import json
import os
import subprocess
import sys
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import harness as h
import stats
import tracker

PORT = int(os.environ.get("HARNESS_DASH_PORT", 8765))
URL = f"http://127.0.0.1:{PORT}/"
PAGE = Path(__file__).with_name("dashboard.html")
IDLE, SLOW = 30 * 60, 60  # seconds: shut down after, refresh quota and Docker every
slow = {"quota": None, "docker": [], "engines": {}, "quota_at": None}
last_seen = time.time()


def collect_slow():
    """Quota and Docker need other programs, so they are read in the background."""
    claude = [("claude", a) for a in (h.accounts("claude") or {}).get("accounts", [])]
    codex = [("codex", a) for a in h.codex_accounts()]
    agy = {"label": "Antigravity", "active": True, "limits": h.agy_limits()}
    quota = []
    for provider, a in claude + codex + [("agy", agy)]:
        windows = [{"name": lim.get("label", ""), "used": round(lim["percent"] * 100), "resets": lim.get("resetsAt")}
                   for lim in a.get("limits") or [] if isinstance(lim.get("percent"), (int, float))]
        quota.append({"provider": provider, "label": a.get("label", "?"), "active": bool(a.get("active")),
                      "windows": windows})
    free = lambda a: (h.used_percent(a) or 0) < h.THRESHOLD
    slow.update(quota=quota, docker=h.docker_items(), quota_at=time.time(), engines={
        "worker": h.pick_engine(dry_run=True)[0],
        "verifier": "agy" if free(agy) else "claude"})


def keep_collecting():
    while True:
        try:
            collect_slow()
        except Exception as e:  # keep serving the last good numbers
            print(f"dashboard: {e}", file=sys.stderr)
        time.sleep(SLOW)


def task_rows():
    out = []
    for path in sorted((h.STATE / "tasks").glob("*/task.json")):
        record = h.read_json(path, None)
        if not isinstance(record, dict) or not record.get("task_id"):
            continue
        phase = str(record.get("phase") or "")
        work = record.get("workspace") if isinstance(record.get("workspace"), dict) else {}
        out.append({"id": tracker.clip(record["task_id"], 40), "lane": tracker.clip(record.get("lane") or "", 16),
                    "phase": tracker.clip(phase, 20), "owner": tracker.clip(record.get("owner") or "", 20),
                    "revision": tracker.clip(work.get("revision") or "", 12),
                    "updated_at": record.get("updated_at"), "active": phase in stats.ACTIVE_PHASES,
                    "blocked": phase == "blocked"})
    return out


def snapshot():
    dead = {s["id"] for _, s in h.dead_sessions()}
    sessions = [{"id": s["id"][:8], "cwd": s.get("cwd"), "alive": s["id"] not in dead}
                for s in (h.read_json(f, None) for f in h.SESSIONS.glob("*.json")) if s]
    rows = h.ledger_rows()
    by_lane = stats.aggregate(rows, group_by="lane")
    return {"app": "harness", "now": time.time(), **slow, "runs": tracker.listing(), "sessions": sessions,
            "gate": not (h.STATE / "gate-off").exists(), "overnight": h.overnight_active(),
            "workers": h.summary(rows), "ledger": rows[-20:][::-1], "tasks": task_rows(),
            "metrics": {"policy_version": by_lane["policy_version"], "threshold": by_lane["threshold"],
                        "overall": by_lane["overall"], "by_lane": by_lane["groups"],
                        "by_model": stats.aggregate(rows, group_by="model")["groups"],
                        "by_provider": stats.aggregate(rows, group_by="provider")["groups"],
                        "suggestions": stats.suggest(rows)}}


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        global last_seen
        # Refuse other Host names, so a web page cannot read this through DNS rebinding.
        if self.headers.get("Host") not in (f"127.0.0.1:{PORT}", f"localhost:{PORT}"):
            return self.send_error(403)
        if self.path == "/":
            body, kind = PAGE.read_bytes(), "text/html; charset=utf-8"
        elif self.path == "/data":
            body, kind = json.dumps(snapshot(), ensure_ascii=False).encode(), "application/json"
        else:
            return self.send_error(404)
        last_seen = time.time()
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def serve():
    server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    threading.Thread(target=keep_collecting, daemon=True).start()

    def watch_idle():
        while time.time() - last_seen < IDLE:
            time.sleep(30)
        server.shutdown()

    threading.Thread(target=watch_idle, daemon=True).start()
    server.serve_forever()


def running():
    try:
        with urllib.request.urlopen(URL + "data", timeout=2) as reply:
            return json.load(reply).get("app") == "harness"
    except (OSError, ValueError):
        return False


def command(argv):
    if "--serve" in argv:
        serve()
        return 0
    if not running():
        subprocess.Popen([sys.executable, str(Path(__file__).with_name("harness.py")), "dashboard", "--serve"],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True)
        for _ in range(50):
            time.sleep(0.1)
            if running():
                break
        else:
            print(f"Không mở được dashboard: cổng {PORT} đang bị chương trình khác dùng?", file=sys.stderr)
            return 1
    print(URL)
    if "--no-open" not in argv:
        subprocess.Popen(["xdg-open", URL], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return 0
