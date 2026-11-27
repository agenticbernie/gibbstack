"""Control-plane regression tests. All mutations use a fresh temporary workspace."""
import copy
import importlib.util
import json
from pathlib import Path
import socket
import sys
import tempfile
import unittest

BASE = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("control_test_subject", BASE / "control.py")
c = importlib.util.module_from_spec(spec)
spec.loader.exec_module(c)
gspec = importlib.util.spec_from_file_location("guard_test_subject", BASE / "guard.py")
g = importlib.util.module_from_spec(gspec)
gspec.loader.exec_module(g)


class HarnessTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="harness-tests-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.h = c.Harness(self.root)
        self.h.home.mkdir()
        c.write_json(self.h.board_path, {"sprints": [
            {"id": "01", "feature_name": "First", "status": "pending", "attempts": 0},
            {"id": "02", "feature_name": "Second", "status": "pending", "attempts": 0}]})
        self.folder = self.h.sprint_dir("01")
        self.contract = b"# Contract\nAC-01: Given input, when submitted, then show result.\nAPPROVED_BY_EVALUATOR\n"
        self.old_guard = (g.h, g.ROOT)
        g.h, g.ROOT = self.h, self.root
        self.addCleanup(self.restore_guard)

    def restore_guard(self):
        g.h, g.ROOT = self.old_guard

    def approved(self):
        self.h.activate("01")
        (self.folder / "contract.md").write_bytes(self.contract)
        return self.h.seal("01")

    def evaluation(self):
        self.approved()
        self.h.begin("01")
        self.h.after_generator("01")

    def report(self, score=8):
        attempt = c.read_json(self.folder / "attempt.json")
        evidence = self.folder / "evidence" / f"attempt_{attempt['attempt']}" / "observations.txt"
        evidence.write_text("Unit-test fixture evidence, not an application E2E result.")
        return {"sprint_id": "01", "attempt": attempt["attempt"], "contract_sha256": c.digest(self.contract),
                "status": "PASSED" if score >= 8 else "FAILED",
                "scores": {k: score for k in c.SCORES}, "score_reasons": {k: "Unit fixture" for k in c.SCORES},
                "criteria": [{"id": "AC-01", "status": "PASSED", "steps": ["Unit fixture"], "expected": "Result", "actual": "Result",
                              "evidence": [str(evidence.relative_to(self.root))]}],
                "failure_reasons": [] if score >= 8 else [{"criterion_id": "SYSTEM", "reason": "Below threshold", "reproduction_steps": ["Inspect scores"]}],
                "browser_used": True, "server_stopped": True, "console_errors": [], "network_errors": []}

    def test_empty_board_only_valid_before_planning(self):
        c.write_json(self.h.board_path, {"sprints": []})
        self.assertEqual(self.h.board(allow_empty=True)["sprints"], [])
        with self.assertRaises(c.HarnessError):
            self.h.board()

    def test_sequential_ids_required(self):
        data = self.h.board()
        data["sprints"][1]["id"] = "03"
        c.write_json(self.h.board_path, data)
        with self.assertRaises(c.HarnessError):
            self.h.board()

    def test_dependencies_block_later_sprints(self):
        with self.assertRaises(c.HarnessError):
            self.h.activate("02")

    def test_only_one_active_sprint(self):
        self.h.activate("01")
        with self.assertRaises(c.HarnessError):
            self.h.activate("02")

    def test_signature_required_before_seal(self):
        self.h.activate("01")
        (self.folder / "contract.md").write_text("AC-01: Draft\n")
        with self.assertRaises(c.HarnessError):
            self.h.seal("01")

    def test_duplicate_contract_ids_rejected(self):
        with self.assertRaises(c.HarnessError):
            c.contract_ids(b"AC-01: One\nAC-01: Two\nAPPROVED_BY_EVALUATOR\n")

    def test_seal_cannot_be_overwritten(self):
        self.approved()
        with self.assertRaises(c.HarnessError):
            self.h.seal("01")

    def test_begin_requires_approval(self):
        self.h.activate("01")
        with self.assertRaises(OSError):
            self.h.begin("01")

    def test_begin_counts_once_and_blocks_duplicate(self):
        self.approved()
        self.assertEqual(self.h.begin("01")["attempt"], 1)
        with self.assertRaises(c.HarnessError):
            self.h.begin("01")

    def test_contract_tampering_restores_original(self):
        self.approved()
        self.h.begin("01")
        (self.folder / "contract.md").write_text("Tampered")
        with self.assertRaises(c.HarnessError):
            self.h.after_generator("01")
        self.assertEqual((self.folder / "contract.md").read_bytes(), self.contract)
        self.assertTrue(c.read_json(self.folder / "attempt.json")["contract_violation"])
        self.assertEqual(self.h.finish("01")["status"], "failed")

    def test_snapshot_tampering_is_not_silently_trusted(self):
        self.approved()
        (self.folder / ".approved" / "contract.md").write_text("Forged")
        with self.assertRaises(c.HarnessError):
            self.h.verify("01")

    def test_evaluation_requires_generator_handoff(self):
        self.approved()
        self.h.begin("01")
        with self.assertRaises(c.HarnessError):
            self.h.validate_report("01", self.report())

    def test_all_scores_at_eight_pass(self):
        self.evaluation()
        c.write_json(self.folder / "qa_report.json", self.report())
        self.assertEqual(self.h.finish("01")["status"], "passed")
        self.assertEqual(self.h.activate("02")["status"], "in_progress")

    def test_one_low_score_fails_no_average_compensation(self):
        self.evaluation()
        report = self.report(7.9)
        report["scores"]["completeness"] = 10
        c.write_json(self.folder / "qa_report.json", report)
        self.assertEqual(self.h.finish("01")["status"], "failed")

    def test_missing_report_becomes_failed_feedback(self):
        self.evaluation()
        self.assertEqual(self.h.finish("01")["status"], "failed")
        self.assertTrue(c.read_json(self.folder / "feedback.json")["failure_reasons"])

    def test_false_pass_status_rejected(self):
        self.evaluation()
        report = self.report(7.9)
        report["status"] = "PASSED"
        with self.assertRaises(c.HarnessError):
            self.h.validate_report("01", report)

    def test_missing_or_duplicate_criterion_rejected(self):
        self.evaluation()
        for criteria in ([], [self.report()["criteria"][0]] * 2):
            report = self.report()
            report["criteria"] = criteria
            with self.assertRaises(c.HarnessError):
                self.h.validate_report("01", report)

    def test_invalid_numeric_scores_rejected(self):
        self.evaluation()
        for value in (True, float("nan"), float("inf"), 11, -1, "8"):
            report = self.report()
            report["scores"]["functionality"] = value
            with self.assertRaises(c.HarnessError):
                self.h.validate_report("01", report)

    def test_stale_attempt_and_wrong_hash_rejected(self):
        self.evaluation()
        for field, value in (("attempt", 0), ("contract_sha256", "bad"), ("sprint_id", "02")):
            report = self.report()
            report[field] = value
            with self.assertRaises(c.HarnessError):
                self.h.validate_report("01", report)

    def test_missing_or_escaped_evidence_rejected(self):
        self.evaluation()
        for evidence in ([], ["CLAUDE.md"], [".harness/sprints/sprint_01/evidence/attempt_1/missing.png"]):
            report = self.report()
            report["criteria"][0]["evidence"] = evidence
            with self.assertRaises(c.HarnessError):
                self.h.validate_report("01", report)

    def test_browser_cleanup_console_network_are_hard_gates(self):
        self.evaluation()
        for field, value in (("browser_used", False), ("server_stopped", False), ("console_errors", ["error"]), ("network_errors", ["500"])):
            report = self.report()
            report[field] = value
            with self.assertRaises(c.HarnessError):
                self.h.validate_report("01", report)

    def test_history_archived_and_attempts_stop_at_five(self):
        self.evaluation()
        for number in range(1, 6):
            if number > 1:
                self.h.activate("01")
                self.h.begin("01")
                self.h.after_generator("01")
                self.assertTrue((self.folder / "history" / f"attempt_{number - 1}.qa_report.json").exists())
                self.assertFalse((self.folder / "qa_report.json").exists())
            c.write_json(self.folder / "qa_report.json", self.report(7))
            result = self.h.finish("01")
            self.assertEqual(result["attempts"], number)
            self.assertEqual(result["halt"], number == 5)
        with self.assertRaises(c.HarnessError):
            self.h.activate("01")

    def test_generator_draft_only_before_approval(self):
        self.h.activate("01")
        g.check("generator", {"tool_name": "Write", "tool_input": {"file_path": str(self.folder / "contract.md"), "content": "AC-01: Draft"}})
        for tool, data in (("Write", {"file_path": str(self.root / "app.js"), "content": "source"}), ("Bash", {"command": "npm install"})):
            with self.assertRaises(Exception):
                g.check("generator", {"tool_name": tool, "tool_input": data})

    def test_generator_cannot_sign_contract(self):
        self.h.activate("01")
        with self.assertRaises(Exception):
            g.check("generator", {"tool_name": "Write", "tool_input": {"file_path": str(self.folder / "contract.md"), "content": self.contract.decode()}})

    def test_generator_can_implement_not_write_board(self):
        self.approved()
        self.h.begin("01")
        g.check("generator", {"tool_name": "Write", "tool_input": {"file_path": str(self.root / "app.js"), "content": "source"}})
        for target in (self.h.board_path, self.root / "CLAUDE.md", self.folder / "contract.md"):
            with self.assertRaises(Exception):
                g.check("generator", {"tool_name": "Write", "tool_input": {"file_path": str(target), "content": "forged"}})

    def test_evaluator_only_writes_qa_and_current_evidence(self):
        self.evaluation()
        g.check("evaluator", {"tool_name": "Write", "tool_input": {"file_path": str(self.folder / "qa_report.json"), "content": "{}"}})
        with self.assertRaises(Exception):
            g.check("evaluator", {"tool_name": "Write", "tool_input": {"file_path": str(self.root / "app.js"), "content": "source"}})

    def test_evaluator_shell_escape_rejected(self):
        self.evaluation()
        allowed = f"python3 -I {self.h.home}/control.py server-start 01"
        g.check("evaluator", {"tool_name": "Bash", "tool_input": {"command": allowed}})
        for command in (allowed + "; touch evil", "npm run dev", "python3 -c 'print(1)'", allowed.replace("01", "02")):
            with self.assertRaises(Exception):
                g.check("evaluator", {"tool_name": "Bash", "tool_input": {"command": command}})

    def test_planner_cannot_overwrite_plan(self):
        with self.assertRaises(Exception):
            g.check("planner", {"tool_name": "Write", "tool_input": {"file_path": str(self.h.home / "spec.md"), "content": "overwrite"}})

    def test_real_server_readiness_and_owned_cleanup(self):
        self.evaluation()
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        (self.root / "index.html").write_text("<h1>Harness fixture</h1>")
        c.write_json(self.folder / "runtime.json", {"cwd": str(self.root), "argv": [sys.executable, "-I", "-m", "http.server", str(port), "--bind", "127.0.0.1"], "port": port, "timeout_seconds": 5})
        self.addCleanup(self.h.server_stop, "01")
        result = self.h.server_start("01")
        self.assertTrue(result["ready"])
        self.assertFalse(self.h.server_status("01")["stopped"])
        self.assertTrue(self.h.server_stop("01")["stopped"])
        self.assertFalse(self.h.port_busy(port))

    def test_unowned_busy_port_is_not_killed(self):
        self.evaluation()
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            sock.listen()
            port = sock.getsockname()[1]
            c.write_json(self.folder / "runtime.json", {"cwd": str(self.root), "argv": [sys.executable, "-V"], "port": port})
            with self.assertRaises(c.HarnessError):
                self.h.server_start("01")
            self.assertTrue(self.h.port_busy(port))


if __name__ == "__main__":
    unittest.main()
