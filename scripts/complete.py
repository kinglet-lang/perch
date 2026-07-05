#!/usr/bin/env python3
"""Query completion items at a specific cursor position via kinglet-lsp.

Usage: python3 complete.py <kinglet-lsp> <file.kl> <line>:<col>
                                    or <file.nest> for nest completion
Example:
  python3 complete.py out/Default/kinglet-lsp main.kl 10:5
  python3 complete.py out/Default/kinglet-lsp kinglet.nest 5:12
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path


def read_message(stream) -> dict:
    headers: dict[str, str] = {}
    while True:
        line = stream.readline()
        if not line:
            raise EOFError("LSP server closed stdout")
        line = line.decode("utf-8").strip()
        if not line:
            break
        name, value = line.split(":", 1)
        headers[name.strip().lower()] = value.strip()
    length = int(headers["content-length"])
    body = stream.read(length)
    if not body:
        raise EOFError("empty LSP message body")
    return json.loads(body.decode("utf-8"))


def write_message(stream, payload: dict) -> None:
    body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    header = f"Content-Length: {len(body)}\r\n\r\n".encode("utf-8")
    stream.write(header + body)
    stream.flush()


def request(proc, req_id: int, method: str, params: dict) -> dict:
    write_message(
        proc.stdin,
        {"jsonrpc": "2.0", "id": req_id, "method": method, "params": params},
    )
    while True:
        message = read_message(proc.stdout)
        if message.get("id") == req_id:
            return message


def notify(proc, method: str, params: dict) -> None:
    write_message(proc.stdin, {"jsonrpc": "2.0", "method": method, "params": params})


def main() -> int:
    if len(sys.argv) != 4:
        print(f"usage: {sys.argv[0]} <kinglet-lsp> <file> <line>:<col>", file=sys.stderr)
        return 2

    lsp_path = Path(sys.argv[1])
    file_path = Path(sys.argv[2])
    line_col = sys.argv[3]
    line_str, _, col_str = line_col.partition(":")
    line = int(line_str) - 1  # LSP uses 0-based lines
    col = int(col_str)

    source = file_path.read_text(encoding="utf-8")
    uri = file_path.resolve().as_uri()

    proc = subprocess.Popen(
        [str(lsp_path)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    assert proc.stdin and proc.stdout

    try:
        caps = request(
            proc, 1, "initialize",
            {"processId": None, "rootUri": None, "capabilities": {}},
        )

        notify(proc, "initialized", {})

        notify(
            proc, "textDocument/didOpen",
            {"textDocument": {"uri": uri, "languageId": "kinglet", "version": 1, "text": source}},
        )

        resp = request(
            proc, 2, "textDocument/completion",
            {"textDocument": {"uri": uri}, "position": {"line": line, "character": col}},
        )
    finally:
        try:
            request(proc, 3, "shutdown", {})
        except Exception:
            pass
        notify(proc, "exit", {})
        proc.terminate()
        proc.wait(timeout=5)

    result = resp.get("result")
    if not result:
        err = resp.get("error", {})
        print(json.dumps({"error": err}, indent=2, ensure_ascii=False))
        return 1

    if isinstance(result, dict) and "items" in result:
        items = result["items"]
    elif isinstance(result, list):
        items = result
    else:
        items = []

    for item in items:
        item.pop("data", None)
        item.pop("sortText", None)
        item.pop("filterText", None)
        item.pop("command", None)
        item.pop("textEdit", None)

    print(json.dumps(items, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        raise SystemExit(1)
