#!/usr/bin/env python3
"""Local Harness control plane. No API calls or third-party Python dependencies.

Integrity checks are defense in depth, NOT an OS security boundary.
Only the orchestrator invokes state-changing commands. Evaluator may invoke
server-start/server-status/server-stop through its scoped hook.
"""
import argparse
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import re
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parent.parent
SCORES = ("completeness", "functionality", "ui_design", "code_quality")
SIGNATURE = "APPROVED_BY_EVALUATOR"


class HarnessError(ValueError):
    pass


def require(condition, message):
    if not condition:
        raise HarnessError(message)


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp")
    require(not path.is_symlink() and not temp.is_symlink(), "Refusing symlink output")
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(temp, path)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def contract_ids(data):
    text = data.decode("utf-8")
    ids = re.findall(r"^(AC-\d{2,3}):\s*\S.*$", text, re.MULTILINE)
    require(ids and len(ids) == len(set(ids)), "Contract needs unique AC-XX: criteria")
    require(text.rstrip().splitlines()[-1] == SIGNATURE, "Evaluator signature must be last line")
    require(text.count(SIGNATURE) == 1, "Contract must have exactly one evaluator signature")
    return ids


class Harness:
    def __init__(self, root=ROOT):
        self.root = Path(root).resolve()
        self.home = self.root / ".harness"
        self.board_path = self.home / "sprint_board.json"
        self._children = {}

    def sprint_dir(self, sid):
        require(isinstance(sid, str) and re.fullmatch(r"\d{2}", sid), "Sprint ID must be two digits")
        path = self.home / "sprints" / ("sprint_" + sid)
        require(path.resolve().is_relative_to(self.home.resolve()), "Sprint path escapes Harness")
        return path

    def board(self, allow_empty=False):
        board = read_json(self.board_path)
        require(isinstance(board, dict) and isinstance(board.get("sprints"), list), "Invalid board")
        rows = board["sprints"]
        require((0 if allow_empty else 1) <= len(rows) <= 16, "Board needs 1–16 sprints (0 only before planning)")
        active = 0
        for index, row in enumerate(rows, 1):
            require(isinstance(row, dict), "Sprint must be an object")
            require(row.get("id") == f"{index:02}", "IDs must be sequential 01..16 in dependency order")
            require(isinstance(row.get("feature_name"), str) and row["feature_name"].strip(), "Missing feature_name")
            require(row.get("status") in ("pending", "in_progress", "passed", "failed"), "Invalid sprint status")
            require(type(row.get("attempts")) is int and 0 <= row["attempts"] <= 5, "attempts must be integer 0..5")
            require(row["status"] != "pending" or row["attempts"] == 0, "Pending sprint must have zero attempts")
            require(row["status"] not in ("passed", "failed") or row["attempts"] > 0, "Finished sprint needs an attempt")
            if row["status"] != "pending":
                require(all(x["status"] == "passed" for x in rows[:index - 1]), "Earlier dependency is not passed")
            active += row["status"] == "in_progress"
        require(active <= 1, "At most one sprint may be in_progress")
        return board

    def row(self, board, sid):
        self.sprint_dir(sid)
        rows = [r for r in board["sprints"] if r["id"] == sid]
        require(len(rows) == 1, "Unknown sprint")
        return rows[0]

    def active(self, sid):
        board = self.board()
        row = self.row(board, sid)
        require(row["status"] == "in_progress", "Sprint is not in_progress")
        return board, row

    def activate(self, sid):
        board = self.board()
        row = self.row(board, sid)
        require(row["status"] in ("pending", "failed"), "Only pending/failed sprint may be activated")
        require(not any(r["status"] == "in_progress" for r in board["sprints"]), "Another sprint is active")
        require(all(r["status"] == "passed" for r in board["sprints"][:int(sid) - 1]), "Dependencies not passed")
        require(row["attempts"] < 5, "Five attempts exhausted; stop and report to user")
        self.sprint_dir(sid).mkdir(parents=True, exist_ok=True)
        row["status"] = "in_progress"
        write_json(self.board_path, board)
        return row

    def seal(self, sid):
        self.active(sid)
        folder = self.sprint_dir(sid)
        require(not (folder / ".approved").exists(), "Contract already sealed; cannot overwrite approval")
        data = (folder / "contract.md").read_bytes()
        ids = contract_ids(data)
        approved = folder / ".approved"
        approved.mkdir()
        (approved / "contract.md").write_bytes(data)
        meta = {"sprint_id": sid, "contract_sha256": digest(data), "criteria": ids}
        write_json(approved / "manifest.json", meta)
        return meta

    def verify(self, sid):
        folder = self.sprint_dir(sid)
        approved = folder / ".approved"
        meta = read_json(approved / "manifest.json")
        data = (approved / "contract.md").read_bytes()
        require(digest(data) == meta["contract_sha256"], "APPROVED SNAPSHOT ALTERED: stop; do not trust local recovery")
        require(contract_ids(data) == meta["criteria"], "Approval manifest mismatch")
        live = folder / "contract.md"
        if live.is_symlink() or not live.exists() or live.read_bytes() != data:
            if live.is_symlink():
                live.unlink()
            live.write_bytes(data)
            attempt_path = folder / "attempt.json"
            if attempt_path.exists():
                attempt = read_json(attempt_path)
                attempt.update(contract_violation=True, phase="invalid")
                write_json(attempt_path, attempt)
            raise HarnessError("Contract altered: evaluator original restored; reject this attempt")
        return meta

    def begin(self, sid):
        board, row = self.active(sid)
        folder = self.sprint_dir(sid)
        meta = self.verify(sid)
        previous = folder / "attempt.json"
        if previous.exists():
            require(read_json(previous).get("phase") == "completed", "Previous attempt must be finished first")
        require(row["attempts"] < 5, "Five attempts exhausted; stop and report to user")
        old = folder / "qa_report.json"
        if old.exists():
            archive = folder / "history" / f"attempt_{row['attempts']}.qa_report.json"
            archive.parent.mkdir(parents=True, exist_ok=True)
            require(not archive.exists(), "Refusing to overwrite archived QA report")
            old.rename(archive)
        row["attempts"] += 1
        attempt = {"sprint_id": sid, "attempt": row["attempts"],
                   "contract_sha256": meta["contract_sha256"], "phase": "implementation",
                   "contract_violation": False}
        (folder / "evidence" / f"attempt_{row['attempts']}").mkdir(parents=True, exist_ok=True)
        write_json(previous, attempt)
        write_json(self.board_path, board)
        return attempt

    def after_generator(self, sid):
        _, row = self.active(sid)
        meta = self.verify(sid)
        path = self.sprint_dir(sid) / "attempt.json"
        attempt = read_json(path)
        require(attempt.get("phase") == "implementation" and attempt.get("attempt") == row["attempts"], "No matching implementation attempt")
        require(not attempt.get("contract_violation"), "Contract violation invalidates attempt")
        require(attempt.get("contract_sha256") == meta["contract_sha256"], "Attempt hash mismatch")
        attempt["phase"] = "evaluation"
        write_json(path, attempt)
        return attempt

    def validate_report(self, sid, report):
        _, row = self.active(sid)
        folder = self.sprint_dir(sid)
        meta = self.verify(sid)
        attempt = read_json(folder / "attempt.json")
        require(attempt.get("phase") == "evaluation" and not attempt.get("contract_violation"), "Attempt not eligible for evaluation")
        require(isinstance(report, dict), "QA report must be an object")
        require(report.get("sprint_id") == sid, "QA sprint ID mismatch")
        require(type(report.get("attempt")) is int and report["attempt"] == row["attempts"] == attempt["attempt"], "Stale QA report / attempt mismatch")
        require(report.get("contract_sha256") == meta["contract_sha256"] == attempt["contract_sha256"], "QA contract hash mismatch")
        require(report.get("status") in ("PASSED", "FAILED"), "Invalid QA status")
        scores = report.get("scores", {})
        reasons = report.get("score_reasons", {})
        require(isinstance(scores, dict) and set(scores) == set(SCORES), "Exactly four scores required")
        require(isinstance(reasons, dict) and set(reasons) == set(SCORES), "Explain all four scores")
        require(all(isinstance(reasons[k], str) and reasons[k].strip() for k in SCORES), "Empty score explanation")
        require(all(type(scores[k]) in (int, float) and math.isfinite(scores[k]) and 0 <= scores[k] <= 10 for k in SCORES), "Scores must be finite numbers 0..10, not booleans")
        criteria = report.get("criteria")
        require(isinstance(criteria, list) and all(isinstance(c, dict) for c in criteria), "criteria must be objects")
        ids = [c.get("id") for c in criteria]
        require(len(ids) == len(meta["criteria"]) and sorted(ids) == sorted(meta["criteria"]), "Every contract AC must occur exactly once")
        evidence_dir = (folder / "evidence" / f"attempt_{row['attempts']}").resolve()
        for criterion in criteria:
            require(criterion.get("status") in ("PASSED", "FAILED", "BLOCKED"), "Invalid criterion status")
            require(isinstance(criterion.get("steps"), list) and criterion["steps"] and all(isinstance(x, str) and x.strip() for x in criterion["steps"]), "Criterion needs real test steps")
            require(all(isinstance(criterion.get(k), str) and criterion[k].strip() for k in ("expected", "actual")), "Criterion needs expected/actual")
            evidence = criterion.get("evidence")
            require(isinstance(evidence, list) and all(isinstance(x, str) for x in evidence), "Evidence must be path strings")
            for name in evidence:
                path = (self.root / name).resolve()
                require(path.is_relative_to(evidence_dir) and path.is_file() and path.stat().st_size > 0, "Missing, empty, stale or out-of-scope evidence: " + name)
            require(criterion["status"] != "PASSED" or evidence, "PASSED criterion needs evidence")
        failures = report.get("failure_reasons")
        require(isinstance(failures, list), "failure_reasons must be an array")
        for failure in failures:
            require(isinstance(failure, dict) and failure.get("criterion_id") in meta["criteria"] + ["SYSTEM"], "Invalid failure criterion")
            require(isinstance(failure.get("reason"), str) and failure["reason"].strip(), "Missing failure reason")
            require(isinstance(failure.get("reproduction_steps"), list) and failure["reproduction_steps"] and all(isinstance(x, str) and x.strip() for x in failure["reproduction_steps"]), "Failure needs reproduction steps")
        require(all(type(report.get(k)) is bool for k in ("browser_used", "server_stopped")), "Browser/cleanup flags must be booleans")
        require(all(isinstance(report.get(k), list) for k in ("console_errors", "network_errors")), "Console/network arrays required")
        passed = (all(scores[k] >= 8 for k in SCORES)
                  and all(c["status"] == "PASSED" for c in criteria)
                  and not failures and report["browser_used"] and report["server_stopped"]
                  and not report["console_errors"] and not report["network_errors"])
        require(report["status"] == ("PASSED" if passed else "FAILED"), "QA status contradicts hard gates")
        require(passed or failures, "FAILED report must explain failures")
        require(self.server_status(sid)["stopped"], "Harness server still running: cleanup required")
        return passed

    def finish(self, sid):
        board, row = self.active(sid)
        folder = self.sprint_dir(sid)
        attempt = read_json(folder / "attempt.json")
        require(attempt.get("phase") in ("evaluation", "invalid"), "Finish requires evaluator handoff or invalid attempt")
        report = None
        try:
            report = read_json(folder / "qa_report.json")
            passed = self.validate_report(sid, report)
            failures = report["failure_reasons"]
        except (HarnessError, OSError, ValueError, KeyError, TypeError) as exc:
            passed = False
            failures = [{"criterion_id": "SYSTEM", "reason": "Invalid/missing QA or integrity gate: " + str(exc),
                         "reproduction_steps": ["Read current attempt and QA report", "Run finish for sprint " + sid]}]
        row["status"] = "passed" if passed else "failed"
        attempt["phase"] = "completed"
        # Keep evaluator report untouched; feedback is orchestrator-owned rejection data.
        write_json(folder / "feedback.json", {"status": "PASSED" if passed else "FAILED",
                   "attempt": row["attempts"], "failure_reasons": failures,
                   "scores": report.get("scores") if isinstance(report, dict) else None})
        write_json(folder / "attempt.json", attempt)
        write_json(self.board_path, board)
        return {"sprint_id": sid, "status": row["status"], "attempts": row["attempts"],
                "halt": not passed and row["attempts"] >= 5, "failure_reasons": failures}

    def runtime(self, sid):
        data = read_json(self.sprint_dir(sid) / "runtime.json")
        cwd = Path(data["cwd"]).resolve()
        require(cwd.is_dir() and cwd.is_relative_to(self.root), "Runtime cwd must be a directory inside workspace")
        argv = data.get("argv")
        require(isinstance(argv, list) and argv and all(isinstance(x, str) and x and "\x00" not in x for x in argv), "Runtime argv must be nonempty strings")
        require(type(data.get("port")) is int and 1024 <= data["port"] <= 65535, "Use a non-privileged test port")
        require(isinstance(data.get("ready_path", "/"), str) and data.get("ready_path", "/").startswith("/") and not data.get("ready_path", "/").startswith("//"), "Readiness path must be local")
        timeout = data.get("timeout_seconds", 60)
        require(type(timeout) in (int, float) and math.isfinite(timeout) and 0 < timeout <= 180, "Readiness timeout must be 0..180 seconds")
        return data, cwd

    @staticmethod
    def process_token(pid):
        try:
            # Linux /proc: comm may contain spaces and parentheses.
            fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
            return None if fields[0] == "Z" else fields[19]
        except (OSError, IndexError):
            return None

    @staticmethod
    def port_busy(port):
        with socket.socket() as sock:
            return sock.connect_ex(("127.0.0.1", port)) == 0

    @staticmethod
    def group_live(pgid):
        for path in Path("/proc").glob("[0-9]*/stat"):
            try:
                fields = path.read_text().rsplit(")", 1)[1].split()
                if fields[0] != "Z" and int(fields[2]) == pgid:
                    return True
            except (OSError, ValueError, IndexError):
                continue
        return False

    def server_status(self, sid):
        path = self.sprint_dir(sid) / "server.json"
        if not path.exists():
            return {"stopped": True, "owned": False}
        state = read_json(path)
        live = self.group_live(state["pid"])
        token = self.process_token(state["pid"])
        owned = token is not None and token == state["token"]
        return {"stopped": not live, "owned": owned, "pid": state["pid"], "port": state["port"]}

    def server_stop(self, sid):
        status = self.server_status(sid)
        if status["stopped"]:
            child = self._children.pop(sid, None)
            if child is not None:
                child.wait(timeout=3)
            return status
        require(status["owned"], "Cannot establish server ownership; refuse to kill arbitrary process")
        pid = status["pid"]
        require(os.getpgid(pid) == pid, "Not an owned process group")
        os.killpg(pid, signal.SIGTERM)
        deadline = time.monotonic() + 5
        while self.group_live(pid) and time.monotonic() < deadline:
            time.sleep(0.05)
        if self.group_live(pid):
            os.killpg(pid, signal.SIGKILL)
            deadline = time.monotonic() + 2
            while self.group_live(pid) and time.monotonic() < deadline:
                time.sleep(0.05)
        require(not self.group_live(pid), "Owned server group did not stop")
        child = self._children.pop(sid, None)
        if child is not None:
            child.wait(timeout=3)
        return self.server_status(sid)

    def server_start(self, sid):
        self.active(sid)
        folder = self.sprint_dir(sid)
        attempt = read_json(folder / "attempt.json")
        require(attempt.get("phase") == "evaluation", "Server start requires evaluation phase")
        self.verify(sid)
        config, cwd = self.runtime(sid)
        self.server_stop(sid)
        require(not self.port_busy(config["port"]), "Test port occupied by unowned process: select another port, do not kill it")
        log_path = folder / f"server-attempt_{attempt['attempt']}.log"
        with log_path.open("ab") as log:
            process = subprocess.Popen(config["argv"], cwd=str(cwd), stdin=subprocess.DEVNULL,
                                       stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
        self._children[sid] = process
        token = self.process_token(process.pid)
        write_json(folder / "server.json", {"pid": process.pid, "token": token,
                   "port": config["port"], "attempt": attempt["attempt"]})
        url = f"http://127.0.0.1:{config['port']}" + config.get("ready_path", "/")
        deadline = time.monotonic() + config.get("timeout_seconds", 60)
        # Do not send local readiness probes through an ambient HTTP proxy or follow external redirects.
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, newurl):
                return None
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
        try:
            while time.monotonic() < deadline:
                require(process.poll() is None, "Dev server exited early; inspect log")
                try:
                    with opener.open(url, timeout=1) as response:
                        if 200 <= response.status < 400:
                            return {"ready": True, "url": url, "pid": process.pid, "log": str(log_path)}
                except urllib.error.HTTPError as exc:
                    if 300 <= exc.code < 400:
                        return {"ready": True, "url": url, "pid": process.pid, "log": str(log_path)}
                except (urllib.error.URLError, TimeoutError, OSError):
                    pass
                time.sleep(0.1)
            raise HarnessError("Readiness timeout; inspect server log")
        except BaseException:
            self.server_stop(sid)
            process.wait(timeout=3)
            raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("validate-board", "activate", "seal", "verify", "begin", "after-generator", "finish", "server-start", "server-status", "server-stop"))
    parser.add_argument("sprint_id", nargs="?")
    args = parser.parse_args()
    h = Harness()
    h.home.mkdir(parents=True, exist_ok=True)
    try:
        with (h.home / ".control.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            if args.command == "validate-board":
                result = h.board(allow_empty=True)
            else:
                require(args.sprint_id is not None, "Sprint ID required")
                method = getattr(h, args.command.replace("-", "_"))
                result = method(args.sprint_id)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (HarnessError, OSError, ValueError, KeyError, TypeError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
