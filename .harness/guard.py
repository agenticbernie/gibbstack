#!/usr/bin/env python3
"""Agent-scoped PreToolUse guard. Exit 2 denies; never treats shell filters as an OS sandbox."""
import importlib.util
import json
from pathlib import Path
import shlex
import sys

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("harness_control", ROOT / ".harness" / "control.py")
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
h = module.Harness(ROOT)


def check(role, payload):
    tool = payload.get("tool_name")
    data = payload.get("tool_input", {})
    if role == "planner":
        module.require(tool == "Write", "Planner write hook received unexpected tool")
        target = Path(data["file_path"]).resolve()
        module.require(target in (h.home / "spec.md", h.board_path), "Planner may write only spec.md and sprint_board.json")
        module.require(not h.board(allow_empty=True)["sprints"], "Existing plan cannot be overwritten")
        if target == h.board_path:
            board = json.loads(data["content"])
            rows = board.get("sprints")
            module.require(isinstance(rows, list) and 1 <= len(rows) <= 16, "Plan requires 1–16 sprints")
            for index, row in enumerate(rows, 1):
                module.require(isinstance(row, dict) and row.get("id") == f"{index:02}" and
                               isinstance(row.get("feature_name"), str) and row["feature_name"].strip() and
                               row.get("status") == "pending" and type(row.get("attempts")) is int and row["attempts"] == 0,
                               "Planner must create dependency-ordered pending sprints with zero attempts")
        return

    module.require(role in ("generator", "evaluator"), "Unknown role")
    board = h.board()
    active = [row for row in board["sprints"] if row["status"] == "in_progress"]
    module.require(len(active) == 1, "Exactly one in_progress sprint required")
    row = active[0]
    folder = h.sprint_dir(row["id"])
    contract = folder / "contract.md"
    sealed = folder / ".approved" / "manifest.json"

    if tool in ("Write", "Edit"):
        supplied = Path(data["file_path"])
        module.require(supplied.is_absolute(), "Use absolute write paths")
        target = supplied.resolve()
        module.require(target.is_relative_to(ROOT), "Write outside Harness workspace denied")
        if target == contract:
            module.require(not sealed.exists(), "Approved contract is immutable")
            if role == "generator":
                module.require(tool == "Write" and not contract.exists(), "Generator may only write the initial draft")
                module.require(module.SIGNATURE not in data.get("content", ""), "Generator cannot sign approval")
            return
        if role == "evaluator":
            module.require(sealed.exists(), "Evaluator needs a sealed contract before QA output")
            attempt = module.read_json(folder / "attempt.json")
            module.require(attempt.get("phase") == "evaluation", "Not an evaluation attempt")
            evidence = folder / "evidence" / f"attempt_{row['attempts']}"
            module.require(tool == "Write" and (target == folder / "qa_report.json" or target.is_relative_to(evidence)),
                           "Evaluator may only write current QA report and evidence, never source")
            return
        protected = (h.home, ROOT / ".claude", ROOT / ".git")
        module.require(not any(target.is_relative_to(path) for path in protected), "Generator cannot modify control-plane files")
        module.require(target not in (ROOT / "CLAUDE.md", ROOT / "AGENTS.md", ROOT / ".mcp.json"), "Protected root instruction/config file")
    elif tool == "Bash":
        if role == "evaluator":
            argv = shlex.split(data.get("command", ""))
            prefix = ["python3", "-I", str(h.home / "control.py")]
            module.require(len(argv) == 5 and argv[:3] == prefix and
                           argv[3] in ("server-start", "server-status", "server-stop") and argv[4] == row["id"],
                           "Evaluator Bash restricted to owned-server lifecycle helper; use Read for source review")
            attempt = module.read_json(folder / "attempt.json")
            module.require(attempt.get("phase") == "evaluation", "Evaluator server commands require evaluation phase")
            return
    else:
        raise module.HarnessError("Unexpected guarded tool")

    # Generator implementation mutations (including Bash) require a signed,
    # sealed contract AND an attempt explicitly started by the orchestrator.
    module.require(sealed.exists(), "No implementation before evaluator approval and seal")
    approval = module.read_json(sealed)
    module.require(module.digest(contract.read_bytes()) == approval["contract_sha256"], "Contract integrity failed; return to orchestrator")
    attempt = module.read_json(folder / "attempt.json")
    module.require(attempt.get("phase") == "implementation" and attempt.get("attempt") == row["attempts"]
                   and not attempt.get("contract_violation"), "No eligible implementation attempt")
    # Arbitrary Bash and dependency scripts remain capable of indirect writes.
    # The orchestrator's post-generator seal check is required; use OS isolation
    # for hostile code. Do not advertise this hook as an absolute security wall.


def main():
    try:
        module.require(len(sys.argv) == 2, "Expected role")
        check(sys.argv[1], json.load(sys.stdin))
        return 0
    except Exception as exc:
        print("Harness guard denied: " + str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
