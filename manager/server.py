"""Credit manager: a local web page to manage assets_data.json.

Run:  python manager/server.py
"""
import argparse
import json
import os
import shutil
import subprocess
import threading
import time
import webbrowser
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import core
import kitsu

ROOT = Path(__file__).resolve().parent.parent
UI = Path(__file__).resolve().parent / "ui" / "index.html"
KEEP_BACKUPS = 50

# The report is the existing calculator, built from its own source and never changed here.
CALCULATOR = ROOT / "ui" / "calculator"
REPORT = Path(__file__).resolve().parent / "report"
REPORT_TYPES = {".html": "text/html", ".js": "text/javascript", ".css": "text/css", ".svg": "image/svg+xml"}
report_lock = threading.Lock()


def build_report():
    """Build the calculator if its source changed since the last build."""
    with report_lock:
        sources = [CALCULATOR / "index.html", CALCULATOR / "package.json", CALCULATOR / "vite.config.js",
                   *(p for p in (CALCULATOR / "src").rglob("*") if p.is_file())]
        built = REPORT / "index.html"
        if built.exists() and built.stat().st_mtime >= max(p.stat().st_mtime for p in sources):
            return
        npm = shutil.which("npm")
        if not npm:
            raise core.CreditError("The report needs Node.js installed on this computer")
        steps = [] if (CALCULATOR / "node_modules").exists() else [[npm, "ci"]]
        steps.append([npm, "run", "build", "--", "--base=./", f"--outDir={REPORT}", "--emptyOutDir"])
        for step in steps:
            done = subprocess.run(step, cwd=CALCULATOR, capture_output=True, text=True,
                                  encoding="utf-8", errors="replace")
            if done.returncode:
                raise core.CreditError("The report could not be built: " + (done.stderr or done.stdout)[-400:])


class Store:
    def __init__(self, data_file, state_file, backup_dir, env_file=kitsu.ENV_FILE):
        self.data_file, self.state_file = Path(data_file), Path(state_file)
        self.backup_dir, self.env_file = Path(backup_dir), Path(env_file)
        self.login_file = self.state_file.with_name("login.json")
        self.session = None  # login typed in the page
        self.lock = threading.RLock()
        self.sync_error = None
        self.last_attempt = 0

    def read(self):
        data = json.loads(self.data_file.read_text(encoding="utf-8-sig"))
        state = core.new_state()
        if self.state_file.exists():
            state.update(json.loads(self.state_file.read_text(encoding="utf-8")))
        return data, state

    def backup(self):
        target = self.backup_dir / datetime.now().strftime("%Y-%m-%d_%H%M%S_%f")
        target.mkdir(parents=True)
        for file in (self.data_file, self.state_file):
            if file.exists():
                shutil.copy2(file, target / file.name)
        for old in sorted(p for p in self.backup_dir.iterdir() if p.is_dir())[:-KEEP_BACKUPS]:
            shutil.rmtree(old)

    @staticmethod
    def write(file, content, newline):
        temp = file.with_name(file.name + ".tmp")
        with open(temp, "w", encoding="utf-8", newline=newline) as f:
            json.dump(content, f, indent=4, ensure_ascii=False)
            f.write("\n")
        os.replace(temp, file)

    def change(self, action, dry=False):
        with self.lock:
            data, state = self.read()
            new_data, new_state, changes = core.run(data, state, action)
            if not dry and (new_data != data or new_state != state):
                if new_data != data:
                    self.backup()
                    newline = "\r\n" if b"\r\n" in self.data_file.read_bytes() else "\n"
                    self.write(self.data_file, new_data, newline)
                self.write(self.state_file, new_state, "\n")
            return changes

    def config(self):
        if self.session is None:
            self.session = kitsu.read_login(self.login_file)
        return self.session or kitsu.load_config(self.env_file)

    def client(self):
        return kitsu.Kitsu(self.config())

    def login(self, body):
        config = {"KITSU_URL": str(body.get("url") or "").strip(), "KITSU_TOKEN": "",
                  "KITSU_EMAIL": str(body.get("email") or "").strip(),
                  "KITSU_PASSWORD": str(body.get("password") or "")}
        if not kitsu.is_configured(config) or not config["KITSU_URL"].startswith(("http://", "https://")):
            raise kitsu.KitsuError("Enter the Kitsu address, email and password")
        role = kitsu.Kitsu(config).role
        self.login_file.unlink(missing_ok=True)
        if body.get("remember"):
            kitsu.save_login(self.login_file, config)
        self.session, self.sync_error = config, None
        return {"role": role}

    def logout(self):
        self.login_file.unlink(missing_ok=True)
        self.session = None
        return {}

    def sync(self, dry=False):
        projects = self.read()[1]["settings"]["projects"]
        if not projects:
            raise kitsu.KitsuError("Choose at least one Kitsu production first")
        fetched = self.client().tasks(projects)

        def action(data, state):
            core.merge_tasks(data, state, fetched)
            state["lastSync"] = datetime.now().isoformat(timespec="seconds")

        return self.change(action, dry)

    def view(self):
        with self.lock:
            data, state = self.read()
        names, grouped = core.group_tasks(data, state)
        credited = {p for people in data.values() for p, v in people.items() if v}
        people = sorted({p for t in state["tasks"].values() for p in t["people"]})
        assets = sorted({t["asset"] for t in state["tasks"].values()})
        config = self.config()
        return {
            "data": data,
            "entries": state["entries"],
            "linked": sorted(grouped),
            "rules": state["rules"],
            "departments": state["departments"],
            "suffixes": sorted({d["suffix"] for d in state["departments"].values()}
                               | {r["department"] for r in state["rules"]}
                               | {s for _, s in core.KNOWN_SUFFIXES}),
            "people": [{"kitsu": p, "json": names.person(p), "new": names.person(p) not in credited}
                       for p in people],
            "assets": [{"kitsu": a, "json": names.asset(a)} for a in assets],
            "settings": state["settings"],
            "lastSync": state["lastSync"],
            "syncError": self.sync_error,
            "configured": kitsu.is_configured(config),
            "kitsuUrl": config["KITSU_URL"],
            "account": config["KITSU_EMAIL"],
            "canLogout": self.session is not None,
        }

    def auto_sync_forever(self):
        while True:
            time.sleep(15)
            try:
                settings = self.read()[1]["settings"]
                due = time.time() - self.last_attempt >= settings["minutes"] * 60
                if settings["autoSync"] and due:
                    self.last_attempt = time.time()
                    self.sync()
                    self.sync_error = None
            except Exception as error:  # keep the loop alive and show it in the page
                self.sync_error = str(error)


def make_handler(store, port):
    hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}

    class Handler(BaseHTTPRequestHandler):
        def report(self):
            name = self.path.split("?")[0].removeprefix("/report/") or "index.html"
            if name == "assets_data.json":  # always the live credits, not the built copy
                return self.reply(200, store.data_file.read_bytes())
            file = (REPORT / name).resolve()
            if not file.is_relative_to(REPORT) or not file.is_file() or file.suffix not in REPORT_TYPES:
                return self.reply(404, {"error": "Not found"})
            self.reply(200, file.read_bytes(), REPORT_TYPES[file.suffix])

        def reply(self, code, body, kind="application/json"):
            payload = body if isinstance(body, bytes) else json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", kind + "; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(payload)

        def allowed(self):
            # Other websites open in the browser must not be able to reach this server.
            origin = self.headers.get("Origin")
            if self.headers.get("Host") in hosts and (
                    origin is None or origin.removeprefix("http://") in hosts):
                return True
            self.reply(403, {"error": "Forbidden"})
            return False

        def guarded(self, action):
            try:
                self.reply(200, action())
            except (core.CreditError, kitsu.KitsuError) as error:
                self.reply(400, {"error": str(error)})
            except json.JSONDecodeError as error:
                self.reply(400, {"error": f"A JSON file is not valid, nothing was changed: {error}"})
            except Exception as error:
                self.log_error("%r", error)
                self.reply(500, {"error": f"Unexpected error: {error}"})

        def do_GET(self):
            if not self.allowed():
                return
            if self.path == "/":
                self.reply(200, UI.read_bytes(), "text/html")
            elif self.path == "/api/state":
                self.guarded(store.view)
            elif self.path == "/api/projects":
                self.guarded(lambda: store.client().projects())
            elif self.path.startswith("/report/"):
                self.report()
            else:
                self.reply(404, {"error": "Not found"})

        def do_POST(self):
            if not self.allowed():
                return
            if self.headers.get("Content-Type", "").split(";")[0] != "application/json":
                return self.reply(415, {"error": "JSON only"})
            raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))

            def action():
                body = json.loads(raw or b"{}")
                if self.path == "/api/login":
                    return store.login(body)
                if self.path == "/api/report":
                    build_report()
                    return {}
                if self.path == "/api/logout":
                    return store.logout()
                dry = bool(body.get("dry"))
                if self.path == "/api/sync":
                    changes = store.sync(dry)
                    store.sync_error = None
                elif self.path == "/api/op":
                    changes = store.change(lambda d, s: core.apply_op(d, s, body), dry)
                else:
                    raise core.CreditError("Unknown address")
                return {"changes": changes}

            self.guarded(action)

        def log_message(self, *args):
            pass

    return Handler


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=5180)
    parser.add_argument("--data", default=ROOT / "ui/calculator/public/assets_data.json")
    parser.add_argument("--state", default=ROOT / "manager/state.json")
    parser.add_argument("--backups", default=ROOT / "backups/auto")
    parser.add_argument("--env", default=kitsu.ENV_FILE)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    store = Store(args.data, args.state, args.backups, args.env)
    server = ThreadingHTTPServer(("127.0.0.1", args.port), make_handler(store, args.port))
    threading.Thread(target=store.auto_sync_forever, daemon=True).start()
    url = f"http://localhost:{args.port}"
    print(f"Credit manager: {url}  (Ctrl+C to stop)", flush=True)
    if not args.no_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
