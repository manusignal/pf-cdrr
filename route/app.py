"""ManuRouter. A local, revisioned KiCad repair review workspace."""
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
import shutil
import sqlite3
import sys
import tempfile
from threading import BoundedSemaphore
from urllib.parse import urlsplit, quote

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))
import assistant
import board
import intent
import native
import search

LIMIT = 35 * 1024 * 1024


Settings = assistant.Settings


class Conflict(ValueError):
    pass


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Workspace:
    def __init__(self, path, assistant=None):
        self.path = path
        # The language model that reads written requests. Optional.
        self.settings = Settings(Path(path).parent, assistant)
        self.drafts = {}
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
            # Workspaces created before KiCad project support gain two nullable columns.
            known = {row[1] for row in db.execute("PRAGMA table_info(project)")}
            for column, kind in (("dru", "BLOB"), ("source", "TEXT")):
                if column not in known:
                    db.execute(f"ALTER TABLE project ADD COLUMN {column} {kind}")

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

    def add(self, name, pcb, pro, dru=None, source=None):
        name = Path(name).name
        if not name.endswith(".kicad_pcb") or len(name) > 180:
            raise ValueError("Choose a KiCad board file.")
        if not pcb.lstrip().startswith(b"(kicad_pcb") or not isinstance(json.loads(pro), dict):
            raise ValueError("Invalid KiCad board or project.")
        if dru is not None:
            try:
                dru.decode()
            except UnicodeDecodeError:
                raise ValueError("The custom rule file is not text.") from None
        scene = board.prepare(pcb, pro) if dru is None else board.prepare(pcb, pro, dru)
        with self.db() as db:
            pid = db.execute("INSERT INTO project(name,pro,dru,source) VALUES (?,?,?,?)",
                             (name, pro, dru, json.dumps(source) if source else None)).lastrowid
            rid = db.execute("INSERT INTO revision VALUES(NULL,?,NULL,'original',?,?,NULL,?)",
                             (pid, pcb, json.dumps(scene), now())).lastrowid
            db.execute("UPDATE project SET head=? WHERE id=?", (rid, pid))
            self._event(db, pid, rid, "import")
            return pid

    def open(self, location):
        """Copy a KiCad project into the workspace and remember exactly what was read."""
        if not isinstance(location, str) or not location.strip():
            raise ValueError("Enter the full path of a .kicad_pcb file.")
        path = Path(location.strip()).expanduser()
        if not path.is_absolute() or path.suffix != ".kicad_pcb" or not path.is_file():
            raise ValueError("Enter the full path of a .kicad_pcb file.")
        path = path.resolve()
        files = {}
        for kind in ("kicad_pcb", "kicad_pro", "kicad_dru"):
            part = path.with_suffix("." + kind)
            files[kind] = part.read_bytes() if part.is_file() else None
        if files["kicad_pro"] is None:
            raise ValueError("The matching .kicad_pro file is missing next to the board.")
        if sum(len(data or b"") for data in files.values()) > LIMIT:
            raise ValueError("Select a board and project under 35 MB combined.")
        source = dict(path=str(path), written=None,
                      sha256={kind: data and native.digest(data) for kind, data in files.items()})
        return self.add(path.name, files["kicad_pcb"], files["kicad_pro"], files["kicad_dru"], source)

    def session(self, location):
        """What the KiCad button needs. The project for this exact file, and an approved repair not yet on it."""
        path = str(Path(location).expanduser().resolve()) if isinstance(location, str) else ""
        with self.db() as db:
            for p in db.execute("SELECT * FROM project WHERE source IS NOT NULL ORDER BY id DESC").fetchall():
                source = json.loads(p["source"])
                if source["path"] != path or self._drift(source):
                    continue
                _, head, pending = self._current(db, p["id"])
                first = db.execute("SELECT id FROM revision WHERE pid=? AND parent IS NULL", (p["id"],)).fetchone()[0]
                held = source["written"] or first
                change = None
                if not pending and head["id"] != held:
                    disk = db.execute("SELECT pcb FROM revision WHERE id=?", (held,)).fetchone()[0]
                    change = dict(revision=head["id"], **board.difference(disk, head["pcb"]))
                return dict(id=p["id"], change=change)
        return dict(id=self.open(location), change=None)

    @staticmethod
    def _drift(source):
        """Name the first project file that differs from what ManuRouter last read or wrote."""
        path = Path(source["path"])
        for kind, expected in source["sha256"].items():
            part = path.with_suffix("." + kind)
            found = native.digest(part.read_bytes()) if part.is_file() else None
            if found != expected:
                return part.name
        return None

    def apply(self, pid, version, rid):
        """Write the working board or the original into the KiCad project it came from."""
        if type(version) is not int or type(rid) is not int:
            raise ValueError("A current review is required.")
        with self.db() as db:
            p, head, pending = self._current(db, pid, version)
            if not p["source"]:
                raise ValueError("This board was uploaded. Use Export to save it.")
            if pending:
                raise Conflict("Resolve the pending proposal first.")
            row = db.execute("SELECT * FROM revision WHERE pid=? AND id=?", (pid, rid)).fetchone()
            if not row or (row["parent"] is not None and rid != head["id"]):
                raise Conflict("Only the working board or the original can be written to the project.")
            source = json.loads(p["source"])
            path = Path(source["path"])
            changed = self._drift(source)
            if changed:
                raise Conflict(f"{changed} changed on disk during review. Nothing was written. "
                               "Open the project again to start from the current files.")
            if path.with_name("~" + path.name + ".lck").exists():
                raise Conflict("The board is open in KiCad. Close it there, then write the revision.")
            # Replace in one step so KiCad never reads a partial file.
            with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".route-", delete=False) as staged:
                staged.write(row["pcb"])
                staged.flush()
                os.fsync(staged.fileno())
            try:
                shutil.copymode(path, staged.name)
                os.replace(staged.name, path)
            except OSError:
                Path(staged.name).unlink(missing_ok=True)
                raise
            source["sha256"]["kicad_pcb"] = native.digest(row["pcb"])
            source["written"] = rid
            db.execute("UPDATE project SET source=? WHERE id=?", (json.dumps(source), pid))
            self._event(db, pid, rid, "apply")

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
                    "SELECT id,report,scene FROM revision WHERE pid=? AND parent=? "
                    "AND status IN ('pending','alternative') ORDER BY id", (pid, head["id"])
                ):
                    details = json.loads(row["report"])
                    if "metrics" in details:
                        own = json.loads(row["scene"])
                        # Each candidate carries its own check results and refilled pours.
                        choices.append(dict(rid=row["id"], report=details, checks={
                            key: own[key] for key in ("drc", "native", "fills") if key in own}))
            original = db.execute("SELECT id FROM revision WHERE pid=? AND parent IS NULL", (pid,)).fetchone()[0]
            history = [dict(row) for row in db.execute(
                "SELECT rid,action,at FROM event WHERE pid=? ORDER BY id DESC", (pid,))]
            scene = json.loads(current["scene"])
            report = json.loads(current["report"]) if current["report"] else board.compare(scene, scene, [])
            if current["parent"]:
                parent = db.execute("SELECT scene FROM revision WHERE id=?", (current["parent"],)).fetchone()
                before = json.loads(parent["scene"])
            else:
                before = scene
            prior = dict(before["drc"], native=before.get("native"))
            source = json.loads(p["source"]) if p["source"] else None
            if source:
                source = dict(path=source["path"], written=source["written"], changed=self._drift(source))
        del scene["tracks"], scene["vias"]
        return dict(id=pid, name=p["name"], version=p["version"], head=head["id"], rid=current["id"],
                    source=source, rules=p["dru"] is not None, assistant=bool(self.assistant),
                    original=original, status=current["status"], parent=current["parent"],
                    history=history, layout=scene, report=report, prior=prior, choices=choices)

    @property
    def assistant(self):
        return self.settings.load()

    def try_assistant(self):
        """One small request, to tell the user whether the chosen model can do the job."""
        chosen = self.assistant
        if not chosen:
            raise ValueError("Choose a model first.")
        sample = dict(nets=["CLK", "DATA"], locked=[], open_nets=[], native={}, cu_layers=[[0, "F.Cu"], [2, "B.Cu"]],
                      parts=[["U7", 0, 0, 0, 0]], pads=[["U7", "1", "OTHER", 9 * board.NM, 0, 1, 1, 0, 0, 0, 0, 0, 0, [0], 0]])
        got = intent.draft("Reroute CLK on the bottom layer, stay away from U7 and keep DATA as it is.", sample, **chosen)
        good = (got["ready"], [e["net"] for e in got["editable"]], got["protected"], got["guide"]) == (
            True, ["CLK"], ["DATA"], {"layers": ["B.Cu"], "avoid": ["U7"]})
        return dict(works=good, message="The model understood a test request." if good else
                    "The model answered, but misread a simple test request. Try another model.")

    def draft(self, pid, version, text):
        """Ask the language model for a scope and check it. Changes nothing on the board."""
        if not self.assistant:
            raise ValueError("No language model is configured. Select the nets by hand.")
        with self.db() as db:
            _, base, pending = self._current(db, pid, version)
            if pending:
                raise Conflict("Resolve the pending proposal first.")
        result = intent.draft(text, json.loads(base["scene"]), **self.assistant)
        result["model"] = self.assistant.get("model") or self.assistant["endpoint"]
        token = native.digest(json.dumps([pid, version, result], sort_keys=True).encode())[:24]
        self.drafts[token] = dict(result, pid=pid, version=version)
        return dict(result, token=token)

    def propose(self, pid, version, nets, token=None, guide=None):
        if type(version) is not int or not isinstance(nets, list) or not all(isinstance(n, str) for n in nets):
            raise ValueError("Supply exact net names and a current version.")
        with self.db() as db:
            p, base, pending = self._current(db, pid, version)
            if pending:
                raise Conflict("Resolve the pending proposal first.")
        extra, origin = {}, None
        if guide is not None and not isinstance(guide, dict):
            raise ValueError("The routing guidance is not usable.")
        if token is not None:
            asked = self.drafts.get(token)
            if not asked or (asked["pid"], asked["version"]) != (pid, version):
                raise Conflict("The drafted request is no longer current. Draft it again.")
            if not asked["ready"]:
                raise ValueError("The request still has open questions. Resolve them before routing.")
            kept = sorted(set(nets) & set(asked["protected"]))
            if kept:
                raise ValueError("The request protects " + ", ".join(kept) + ". Remove them or draft again.")
            drafted = {item["net"] for item in asked["editable"]}
            # The report keeps the request, the reason for each net and what the reviewer changed.
            origin = dict({key: asked[key] for key in ("text", "editable", "protected", "objective", "limits",
                                                       "notes", "model")},
                          added_by_reviewer=sorted(set(nets) - drafted), removed_by_reviewer=sorted(drafted - set(nets)))
            extra = dict(limits=asked["limits"] or None, prefer=asked["objective"])
            origin["guide"] = asked.get("guide")
        if guide:
            extra["guide"] = guide
        # No lock while PNS runs. Check the base version again before recording a result.
        pool = search.generate(base["pcb"], p["pro"], json.loads(base["scene"]), sorted(set(nets)), p["dru"], **extra)
        with self.db() as db:
            self._current(db, pid, version)
            for index, (candidate, scene, report) in enumerate(pool):
                if origin:
                    report["request"] = origin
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
            p, head, pending = self._current(db, pid, version)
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
                    if "native" not in data:
                        # Proposed before native checks existed. Verify the stored bytes now.
                        data["native"] = board.native_check(pending["pcb"], p["pro"], p["dru"])
                        db.execute("UPDATE revision SET scene=? WHERE id=?", (json.dumps(data), rid))
                    base = json.loads(head["scene"])
                    if not board.verified(data, report["audit"], base, report.get("requested", report["selected"])):
                        raise ValueError("The candidate failed verification.")
                    diff = board.compare(base, data, report["selected"])
                    if "metrics" in report and (
                        report["metrics"] != search.metrics(diff) or report["baseline"] != search.totals(base)
                        or search.over(report["metrics"], report.get("limits"))
                        or set(report["selected"]) & set(report.get("request", {}).get("protected", []))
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

    def pilot(self):
        """Measurements for a pilot record. Counts and times only, with no names, paths or geometry."""
        boards = []
        with self.db() as db:
            for p in db.execute("SELECT * FROM project ORDER BY id").fetchall():
                first = db.execute("SELECT * FROM revision WHERE pid=? AND parent IS NULL", (p["id"],)).fetchone()
                scene = json.loads(first["scene"])
                found = scene.get("native") or {}
                events = db.execute("SELECT rid,action,at FROM event WHERE pid=? ORDER BY id", (p["id"],)).fetchall()
                when = lambda rid, action: [e["at"] for e in events if e["rid"] == rid and e["action"] == action]
                reviews = {}
                for r in db.execute("SELECT id,parent,status,report FROM revision WHERE pid=? AND parent IS NOT NULL "
                                    "ORDER BY id", (p["id"],)):
                    report = json.loads(r["report"])
                    if "metrics" not in report:
                        continue
                    key = (r["parent"], when(r["id"], "propose")[0])
                    review = reviews.setdefault(key, dict(
                        proposed=key[1], decided=None, decision="pending", candidates=0, editable_nets=len(report["requested"]),
                        attempts=[dict(result=a["result"], seconds=a.get("seconds"), pour_protected=a.get("spokes", False),
                                       nets=len(a["scope"])) for a in report["attempts"]]))
                    review["candidates"] += 1
                    outcome = next((a for a in ("approve", "reject") if when(r["id"], a)), None)
                    if outcome and review["decision"] != "approved":
                        review.update(decision=outcome + "ed" if outcome == "reject" else "approved",
                                      decided=when(r["id"], outcome)[0])
                    if outcome == "approve":
                        m = report["metrics"]
                        review["chosen"] = dict(
                            recommended=report["recommended"], goals=report["goals"], changed_nets=m["nets"],
                            removed_mm=round(m["removed"], 1), length_change_mm=round(m["delta"], 1), via_change=m["vias"],
                            rolled_back=bool(when(r["id"], "rollback")), written_to_project=len(when(r["id"], "apply")))
                for review in reviews.values():
                    if review["decided"]:
                        # Wall clock from proposal to decision. It includes any time the reviewer was away.
                        review["proposal_to_decision_s"] = int((datetime.fromisoformat(review["decided"]) -
                                                                datetime.fromisoformat(review["proposed"])).total_seconds())
                boards.append(dict(
                    board=p["id"], opened=first["created"], from_project=p["source"] is not None,
                    copper_layers=len(scene["cu_layers"]), pads=len(scene["pads"]), nets=len(scene["nets"]),
                    pours=sum(1 for z in scene.get("zones", []) if not z[4]),
                    keepouts=sum(1 for z in scene.get("zones", []) if z[4]),
                    custom_rules=len((found.get("rules") or {}).get("rules", [])),
                    input=dict(errors=found.get("errors"), open_connections=found.get("unconnected"),
                               affected_nets=len(set(found.get("nets", [])) | set(scene.get("open_nets", [])))),
                    originals_restored=len(when(first["id"], "apply")), reviews=list(reviews.values())))
        return dict(format=1, generated=now(), boards=boards)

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
            if kind == "rules" and p["dru"] is not None:
                return f"{stem}-r{rid}.kicad_dru", p["dru"]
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
                rules = data.get("rules")
                pid = store.add(data["name"], base64.b64decode(data["board"], validate=True),
                                base64.b64decode(data["project"], validate=True),
                                base64.b64decode(rules, validate=True) if rules else None)
            elif path == "/api/open":
                pid = store.open(data.get("path"))
            elif path == "/api/assistant":
                kept = store.settings
                if data.get("do") == "save":
                    kept.save(data.get("endpoint"), data.get("model"), data.get("key"))
                elif data.get("do") == "test":
                    return self.send_data(store.try_assistant())
                elif data.get("do") == "find":
                    return self.send_data(assistant.nearby())
                return self.send_data(kept.describe())
            elif path == "/api/session":
                return self.send_data(store.session(data.get("path")))
            elif path == "/api/apply":
                pid = data["id"]
                store.apply(pid, data["version"], data["rid"])
            elif path == "/api/repair":
                pid = data["id"]
                if not self.server.job.acquire(blocking=False):
                    raise Conflict("Another repair is running. Try again shortly.")
                try:
                    store.propose(pid, data["version"], data["nets"], data.get("draft"), data.get("guide"))
                finally:
                    self.server.job.release()
            elif path == "/api/draft":
                return self.send_data(store.draft(data["id"], data["version"], data.get("text")))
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
        m = re.fullmatch(r"/api/board/(\d+)(?:/(\d+)/(board|project|rules|audit))?", path)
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
    ap.add_argument("--demo-eco", action="store_true",
                    help="Build a project copy with a ground pour, a moved component and a clearance rule")
    ap.add_argument("--name", help="Display name for the sample")
    ap.add_argument("--net", action="append", default=[])
    ap.add_argument("--llm-url", default=os.environ.get("ROUTE_LLM_URL"),
                    help="OpenAI-compatible base URL, such as http://127.0.0.1:8080/v1, for drafting a scope "
                         "from a written request. Net and component names are sent there. "
                         "Set ROUTE_LLM_KEY in the environment when the endpoint needs a key")
    ap.add_argument("--llm-model", default=os.environ.get("ROUTE_LLM_MODEL"))
    ap.add_argument("--pilot-report", action="store_true",
                    help="Print counts and times for every review in the workspace, then exit")
    args = ap.parse_args()
    os.umask(0o077)
    args.workspace.mkdir(parents=True, exist_ok=True)
    store = Workspace(args.workspace/"route.sqlite3", args.llm_url and dict(
        endpoint=args.llm_url, model=args.llm_model, key=os.environ.get("ROUTE_LLM_KEY")))
    if args.pilot_report:
        print(json.dumps(store.pilot(), indent=2))
        return
    if args.sample and not store.projects():
        project = args.sample.with_suffix(".kicad_pro").read_bytes()
        if args.demo_eco:
            # A real project directory, so writing a revision and restoring it can be reviewed in KiCad.
            pcb, rules = board.demo_eco(args.sample)
            target = board.stage(args.workspace / "project", Path(args.name or args.sample.name).stem, pcb, project, rules)
            pid = store.open(str(target))
            layout = store.state(pid)["layout"]
            found = layout["native"]
            args.net = sorted(set(layout["open_nets"]) | set(found["nets"]) | set(found["suggested"]))
        else:
            pcb = board.demo_gap(args.sample) if args.demo_gap else args.sample.read_bytes()
            pid = store.add(args.name or args.sample.name, pcb, project)
        if args.net:
            try:
                store.propose(pid, 1, args.net)
            except (ValueError, RuntimeError) as exc:
                print(f"Sample opened without a proposal. {exc}", file=sys.stderr)
    srv = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    srv.workspace = store
    srv.job = BoundedSemaphore(1)
    print(f"ManuRouter · http://127.0.0.1:{srv.server_port}", flush=True)
    with srv:
        try:
            srv.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
