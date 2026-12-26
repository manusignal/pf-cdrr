"""ManuSignal Route. A local, revisioned KiCad repair review workspace."""
from __future__ import annotations

import argparse
import base64
from contextlib import contextmanager
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
from threading import BoundedSemaphore
from urllib.parse import urlsplit, quote

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))
import board
import search


class Conflict(ValueError):
    pass


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Workspace:
    def __init__(self, path):
        self.path = path
        with self.db() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS project(
                    id INTEGER PRIMARY KEY, name TEXT, pro BLOB, head INTEGER, version INTEGER DEFAULT 0);
                CREATE TABLE IF NOT EXISTS revision(
                    id INTEGER PRIMARY KEY, pid INTEGER, parent INTEGER, status TEXT,
                    pcb BLOB, scene TEXT, report TEXT, created TEXT);
                CREATE UNIQUE INDEX IF NOT EXISTS one_pending ON revision(pid) WHERE status='pending';
                CREATE TABLE IF NOT EXISTS event(
                    id INTEGER PRIMARY KEY, pid INTEGER, rid INTEGER, action TEXT, at TEXT);
            """)

    @contextmanager
    def db(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            with db:
                db.execute("BEGIN IMMEDIATE")
                yield db
        finally:
            db.close()

    def projects(self):
        with self.db() as db:
            return [dict(r) for r in db.execute("SELECT id, name FROM project ORDER BY id DESC")]

    def add(self, name, pcb, pro):
        name = Path(name).name
        if not name.endswith(".kicad_pcb") or len(name) > 180:
            raise ValueError("Choose a KiCad board file.")
        if not pcb.lstrip().startswith(b"(kicad_pcb") or not isinstance(json.loads(pro), dict):
            raise ValueError("Invalid KiCad board or project.")
        scene = board.prepare(pcb, pro)
        with self.db() as db:
            pid = db.execute("INSERT INTO project(name,pro) VALUES (?,?)", (name, pro)).lastrowid
            rid = db.execute("INSERT INTO revision VALUES(NULL,?,NULL,'original',?,?,NULL,?)",
                             (pid, pcb, json.dumps(scene), now())).lastrowid
            db.execute("UPDATE project SET head=? WHERE id=?", (rid, pid))
            self._event(db, pid, rid, "import")
            return pid

    @staticmethod
    def _event(db, pid, rid, action):
        db.execute("INSERT INTO event(pid,rid,action,at) VALUES(?,?,?,?)", (pid, rid, action, now()))
        db.execute("UPDATE project SET version=version+1 WHERE id=?", (pid,))

    @staticmethod
    def _current(db, pid, version=None):
        p = db.execute("SELECT * FROM project WHERE id=?", (pid,)).fetchone()
        if not p:
            raise ValueError("Board not found.")
        if version is not None and p["version"] != version:
            raise Conflict("The board changed in another window. Review the latest version.")
        head = db.execute("SELECT * FROM revision WHERE id=?", (p["head"],)).fetchone()
        pending = db.execute("SELECT * FROM revision WHERE pid=? AND status='pending'", (pid,)).fetchone()
        return p, head, pending

    def state(self, pid):
        with self.db() as db:
            p, head, pending = self._current(db, pid)
            current = pending or head
            choices = []
            if pending:
                for row in db.execute(
                    "SELECT id,report FROM revision WHERE pid=? AND parent=? "
                    "AND status IN ('pending','alternative') ORDER BY id", (pid, head["id"])
                ):
                    details = json.loads(row["report"])
                    if "metrics" in details:
                        choices.append(dict(rid=row["id"], report=details))
            original = db.execute("SELECT id FROM revision WHERE pid=? AND parent IS NULL", (pid,)).fetchone()[0]
            history = [dict(row) for row in db.execute(
                "SELECT rid,action,at FROM event WHERE pid=? ORDER BY id DESC", (pid,))]
            scene = json.loads(current["scene"])
            report = json.loads(current["report"]) if current["report"] else board.compare(scene, scene, [])
            if current["parent"]:
                parent = db.execute("SELECT scene FROM revision WHERE id=?", (current["parent"],)).fetchone()
                prior = json.loads(parent["scene"])["drc"]
            else:
                prior = scene["drc"]
        del scene["tracks"], scene["vias"]
        return dict(id=pid, name=p["name"], version=p["version"], head=head["id"], rid=current["id"],
                    original=original, status=current["status"], parent=current["parent"],
                    history=history, layout=scene, report=report, prior=prior, choices=choices)

    def propose(self, pid, version, nets):
        if type(version) is not int or not isinstance(nets, list) or not all(isinstance(n, str) for n in nets):
            raise ValueError("Supply exact net names and a current version.")
        with self.db() as db:
            p, base, pending = self._current(db, pid, version)
            if pending:
                raise Conflict("Resolve the pending proposal first.")
        # No lock while PNS runs. Check the base version again before recording a result.
        pool = search.generate(base["pcb"], p["pro"], json.loads(base["scene"]), sorted(set(nets)))
        with self.db() as db:
            self._current(db, pid, version)
            for index, (candidate, scene, report) in enumerate(pool):
                status = "alternative" if index else "pending"
                rid = db.execute("INSERT INTO revision VALUES(NULL,?,?,?,?,?,?,?)",
                                 (pid, base["id"], status, candidate, json.dumps(scene),
                                  json.dumps(report), now())).lastrowid
                if index == 0:
                    self._event(db, pid, rid, "propose")
                else:
                    db.execute("INSERT INTO event(pid,rid,action,at) VALUES(?,?,?,?)",
                               (pid, rid, "propose", now()))

    def decide(self, pid, version, rid, action):
        if type(version) is not int or type(rid) is not int:
            raise ValueError("A current review is required.")
        with self.db() as db:
            _, head, pending = self._current(db, pid, version)
            if action == "rollback":
                if pending or head["id"] != rid or head["parent"] is None:
                    raise Conflict("Only the latest approved repair can be rolled back.")
                new_head, status = head["parent"], "rolled_back"
            elif action in ("approve", "reject"):
                pending = db.execute(
                    "SELECT * FROM revision WHERE pid=? AND id=? AND parent=? "
                    "AND status IN ('pending','alternative')", (pid, rid, head["id"])).fetchone()
                if not pending:
                    raise Conflict("This proposal is no longer current.")
                if action == "approve":
                    data = json.loads(pending["scene"])
                    report = json.loads(pending["report"])
                    if not board.verified(data, report["audit"]):
                        raise ValueError("The candidate failed verification.")
                    base = json.loads(head["scene"])
                    diff = board.compare(base, data, report["selected"])
                    if "metrics" in report and (
                        report["metrics"] != search.metrics(diff) or report["baseline"] != search.totals(base)
                        or not set(report["selected"]) <= set(report["requested"])
                    ):
                        raise ValueError("The candidate metrics or scope no longer match.")
                    if not diff["changes"] or any(report.get(k) != v for k, v in diff.items()):
                        raise ValueError("The reviewed change set no longer matches.")
                    new_head, status = rid, "approved"
                else:
                    new_head, status = head["id"], "rejected"
            else:
                raise ValueError("Unknown action.")
            if action != "rollback":
                # All siblings are one review. A stale alternative can never become head later.
                siblings = db.execute(
                    "SELECT id FROM revision WHERE pid=? AND parent=? AND id!=? "
                    "AND status IN ('pending','alternative')", (pid, head["id"], rid)).fetchall()
                dismissal = "not_selected" if action == "approve" else "rejected"
                for sibling in siblings:
                    db.execute("UPDATE revision SET status=? WHERE id=?", (dismissal, sibling["id"]))
                    db.execute("INSERT INTO event(pid,rid,action,at) VALUES(?,?,?,?)",
                               (pid, sibling["id"], "not_selected" if action == "approve" else "reject", now()))
            db.execute("UPDATE revision SET status=? WHERE id=?", (status, rid))
            db.execute("UPDATE project SET head=? WHERE id=?", (new_head, pid))
            self._event(db, pid, rid, action)

    def download(self, pid, rid, kind):
        with self.db() as db:
            p, head, pending = self._current(db, pid)
            r = db.execute("SELECT * FROM revision WHERE pid=? AND id=?", (pid, rid)).fetchone()
            if not r:
                raise ValueError("Revision not found.")
            stem = Path(p["name"]).stem
            if kind == "audit":
                info = dict(board=p["name"], revision=rid, parent=r["parent"], status=r["status"],
                            created=r["created"], drc=json.loads(r["scene"])["drc"],
                            report=json.loads(r["report"] or "{}"),
                            decisions=[dict(row) for row in db.execute(
                                "SELECT at,action FROM event WHERE rid=? ORDER BY id", (rid,))])
                return f"{stem}-r{rid}.json", json.dumps(info, indent=2).encode()
            if r["parent"] and rid != head["id"]:
                raise Conflict("Only the original and current working board are available for export.")
            if kind == "board":
                return f"{stem}-r{rid}.kicad_pcb", r["pcb"]
            if kind == "project":
                return f"{stem}-r{rid}.kicad_pro", p["pro"]
            raise ValueError("Unknown export type.")


class Handler(BaseHTTPRequestHandler):
    def send_data(self, data, mime="application/json", status=200, name=None):
        raw = data if isinstance(data, bytes) else json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'")
        self.send_header("Cache-Control", "no-store")
        if name:
            self.send_header("Content-Disposition", "attachment; filename*=UTF-8''" + quote(name))
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def handle_request(self, post):
        host = self.headers.get("Host")
        if host not in (f"127.0.0.1:{self.server.server_port}", f"localhost:{self.server.server_port}"):
            return self.send_error(403)
        store = self.server.workspace
        path = urlsplit(self.path).path
        if post:
            if self.headers.get("Origin") != "http://" + host or self.headers.get_content_type() != "application/json":
                return self.send_error(403)
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 48 * 1024 * 1024:
                raise ValueError("Select a board and project under 35 MB combined.")
            data = json.loads(self.rfile.read(size))
            if path == "/api/import":
                pid = store.add(data["name"], base64.b64decode(data["board"], validate=True),
                                base64.b64decode(data["project"], validate=True))
            elif path == "/api/repair":
                pid = data["id"]
                if not self.server.job.acquire(blocking=False):
                    raise Conflict("Another repair is running. Try again shortly.")
                try:
                    store.propose(pid, data["version"], data["nets"])
                finally:
                    self.server.job.release()
            elif path == "/api/decision":
                pid = data["id"]
                store.decide(pid, data["version"], data["rid"], data["action"])
            else:
                return self.send_error(404)
            return self.send_data(store.state(pid))
        static = {"/": ("index.html", "text/html; charset=utf-8"), "/route.css": ("route.css", "text/css"),
                  "/route.js": ("route.js", "text/javascript"),
                  "/compare.js": ("compare.js", "text/javascript")}
        if path in static:
            file, mime = static[path]
            return self.send_data((HERE/file).read_bytes(), mime)
        if path == "/api/projects":
            return self.send_data(store.projects())
        m = re.fullmatch(r"/api/board/(\d+)(?:/(\d+)/(board|project|audit))?", path)
        if not m:
            return self.send_error(404)
        pid, rev, kind = m.groups()
        if not rev:
            return self.send_data(store.state(int(pid)))
        name, raw = store.download(int(pid), int(rev), kind)
        return self.send_data(raw, "application/octet-stream", name=name)

    def dispatch(self, post):
        try:
            self.handle_request(post)
        except Conflict as exc:
            self.send_data({"error": str(exc)}, status=409)
        except (ValueError, RuntimeError, KeyError, TypeError) as exc:
            message = (str(exc) or "Invalid input.").splitlines()[-1][:270]
            if "Candidate failed" in message or "PNS could not" in message:
                message = "Repair did not pass all checks. Try a wider editable selection. No changes applied."
            self.send_data({"error": message}, status=400)
        except Exception as exc:
            self.log_error("%s", exc)
            self.send_data({"error": "Local repair failed. Check the server log. The original is preserved."}, status=500)

    def do_GET(self):
        self.dispatch(False)

    def do_POST(self):
        self.dispatch(True)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--port", type=int, default=8740)
    ap.add_argument("--workspace", type=Path, default=HERE.parent/".route-data")
    ap.add_argument("--sample", type=Path, help="Optional routed board to import into an empty workspace")
    ap.add_argument("--demo-gap", action="store_true", help="Remove /TCK in a temporary demo copy")
    ap.add_argument("--name", help="Display name for the sample")
    ap.add_argument("--net", action="append", default=[])
    args = ap.parse_args()
    os.umask(0o077)
    args.workspace.mkdir(parents=True, exist_ok=True)
    store = Workspace(args.workspace/"route.sqlite3")
    if args.sample and not store.projects():
        pcb = board.demo_gap(args.sample) if args.demo_gap else args.sample.read_bytes()
        pid = store.add(args.name or args.sample.name, pcb,
                        args.sample.with_suffix(".kicad_pro").read_bytes())
        if args.net:
            try:
                store.propose(pid, 1, args.net)
            except (ValueError, RuntimeError) as exc:
                print(f"Sample opened without a proposal. {exc}", file=sys.stderr)
    srv = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    srv.workspace = store
    srv.job = BoundedSemaphore(1)
    print(f"ManuSignal Route · http://127.0.0.1:{srv.server_port}", flush=True)
    with srv:
        try:
            srv.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
