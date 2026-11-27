#!/usr/bin/env python3
"""Smoke-test the configured Playwright MCP through stdio against a local fixture.

This proves browser infrastructure only, never passes a product sprint.
No Claude API calls; no personal or project data sent to external services.
"""
import http.server
import json
import os
from pathlib import Path
import queue
import re
import signal
import subprocess
import sys
import tempfile
import threading
import time

ROOT = Path(__file__).resolve().parent.parent
HTML = b'''<!doctype html><html lang="en"><meta charset="utf-8"><title>Harness smoke fixture</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<body><main><h1>Harness smoke fixture</h1><label for="name">Name</label><input id="name">
<button onclick="document.getElementById('result').textContent='Hello, '+document.getElementById('name').value">Submit</button>
<output id="result" aria-live="polite"></output></main></body></html>'''


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/favicon.ico":
            self.send_response(204)
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(HTML)))
        self.end_headers()
        self.wfile.write(HTML)

    def log_message(self, *args):
        pass


class MCP:
    def __init__(self, log):
        config = json.loads((ROOT / ".mcp.json").read_text())["mcpServers"]["playwright"]
        self.process = subprocess.Popen([config["command"], *config["args"]], cwd=ROOT,
                                        stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=log, text=True, bufsize=1, start_new_session=True)
        self.messages = queue.Queue()
        self.sequence = 0
        self.used = []
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        for line in self.process.stdout:
            try:
                self.messages.put(json.loads(line))
            except ValueError:
                continue
        self.messages.put({"closed": True})

    def send(self, value):
        self.process.stdin.write(json.dumps(value) + "\n")
        self.process.stdin.flush()

    def call(self, method, params, timeout=90):
        self.sequence += 1
        rid = self.sequence
        self.send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                message = self.messages.get(timeout=max(0.01, deadline - time.monotonic()))
            except queue.Empty:
                break
            if message.get("closed"):
                raise RuntimeError("MCP exited unexpectedly; inspect smoke stderr")
            if "method" in message and "id" in message:
                if message["method"] == "roots/list":
                    self.send({"jsonrpc": "2.0", "id": message["id"], "result": {"roots": [{"uri": ROOT.as_uri(), "name": "workspace"}]}})
                else:
                    self.send({"jsonrpc": "2.0", "id": message["id"], "error": {"code": -32601, "message": "Unsupported server request"}})
            if message.get("id") == rid and "method" not in message:
                if "error" in message:
                    raise RuntimeError(json.dumps(message["error"]))
                return message["result"]
        raise TimeoutError("MCP timeout: " + method)

    def tool(self, name, arguments):
        self.used.append(name)
        result = self.call("tools/call", {"name": name, "arguments": arguments})
        text = "\n".join(item.get("text", "") for item in result.get("content", []) if item.get("type") == "text")
        if result.get("isError"):
            raise RuntimeError(name + ": " + text)
        return text

    def close(self):
        if self.process.poll() is None:
            os.killpg(self.process.pid, signal.SIGTERM)
            try:
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                os.killpg(self.process.pid, signal.SIGKILL)
                self.process.wait(timeout=5)
        self.process.stdin.close()
        self.process.stdout.close()


def main():
    evidence = ROOT / ".harness" / "evidence"
    evidence.mkdir(parents=True, exist_ok=True)
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    client = None
    result = {"scope": "Infrastructure smoke against local fixture; NOT application acceptance", "status": "FAILED"}
    try:
        with (evidence / "setup-smoke.stderr.log").open("w") as log:
            client = MCP(log)
            initialized = client.call("initialize", {"protocolVersion": "2024-11-05", "capabilities": {"roots": {"listChanged": False}}, "clientInfo": {"name": "harness-smoke", "version": "1.0"}})
            client.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
            tools = client.call("tools/list", {})
            names = {tool["name"] for tool in tools["tools"]}
            needed = {"browser_navigate", "browser_type", "browser_click", "browser_evaluate", "browser_take_screenshot", "browser_console_messages", "browser_network_requests", "browser_close"}
            if not needed.issubset(names):
                raise RuntimeError("Missing MCP tools: " + str(needed - names))
            url = f"http://127.0.0.1:{server.server_port}/"
            snapshot = client.tool("browser_navigate", {"url": url})
            # Some MCP releases return a file link instead of inlining the snapshot.
            link = re.search(r"\[Snapshot\]\(([^)]+)\)", snapshot)
            if link:
                snapshot_path = (ROOT / link.group(1)).resolve()
                if not snapshot_path.is_relative_to(ROOT):
                    raise RuntimeError("Snapshot link escapes workspace")
                snapshot += "\n" + snapshot_path.read_text(encoding="utf-8")
            textbox = re.search(r'textbox "Name" \[ref=([^\]]+)\]', snapshot)
            button = re.search(r'button "Submit" \[ref=([^\]]+)\]', snapshot)
            if not textbox or not button:
                raise RuntimeError("Expected real input/button not found in browser snapshot: " + snapshot)
            type_target = "target" if "target" in next(t for t in tools["tools"] if t["name"] == "browser_type")["inputSchema"]["properties"] else "ref"
            click_target = "target" if "target" in next(t for t in tools["tools"] if t["name"] == "browser_click")["inputSchema"]["properties"] else "ref"
            client.tool("browser_type", {"element": "Name textbox", type_target: textbox.group(1), "text": "Harness"})
            client.tool("browser_click", {"element": "Submit button", click_target: button.group(1)})
            dom = client.tool("browser_evaluate", {"function": "() => { const text = document.getElementById('result').textContent; if (text !== 'Hello, Harness') throw new Error('Unexpected DOM: ' + text); const rect = document.querySelector('button').getBoundingClientRect(); if (rect.width <= 0 || rect.right > innerWidth) throw new Error('Invalid layout'); return 'PASS:real-input-click-dom-layout'; }"})
            if "PASS:real-input-click-dom-layout" not in dom:
                raise RuntimeError("DOM assertion did not return confirmation")
            screenshot = client.tool("browser_take_screenshot", {"type": "png", "filename": ".harness/evidence/setup-smoke.png", "fullPage": True, "scale": "css"})
            console = client.tool("browser_console_messages", {"level": "error", "all": True})
            network = client.tool("browser_network_requests", {"static": True, "all": True})
            (evidence / "setup-console.txt").write_text(console)
            (evidence / "setup-network.txt").write_text(network)
            # Retain raw observations; never infer clean console/network merely from tool success.
            result.update(status="PASSED", protocol_version=initialized.get("protocolVersion"),
                          browser_dom_assertion=dom, screenshot=screenshot, tools_used=list(client.used),
                          console_observation=console, network_observation=network)
            client.tool("browser_close", {})
    except Exception as exc:
        result["status"] = "FAILED"
        result["error"] = str(exc)
    finally:
        if client is not None:
            client.close()
        server.shutdown()
        server.server_close()
    (evidence / "setup-smoke.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["status"] == "PASSED" else 1


if __name__ == "__main__":
    sys.exit(main())
