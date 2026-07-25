#!/usr/bin/env python3
"""Drive textDocument/semanticTokens/full against kinglet-lsp and validate
expected token classifications.

Case directory layout:
    main.kl        - source document
    expected.json  - {"tokens": [{"line": int, "col": int, "type": str}, ...]}

Positions are 0-based. Token types use the server's legend names.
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
    body_header = ("Content-Length: " + str(len(body)) + chr(13) + chr(10) + chr(13) + chr(10)).encode("utf-8")
    stream.write(body_header + body)
    stream.flush()


def request(proc, req_id: int, method: str, params: dict) -> dict:
    write_message(proc.stdin, {"jsonrpc": "2.0", "id": req_id, "method": method, "params": params})
    while True:
        message = read_message(proc.stdout)
        if message.get("id") == req_id:
            if "error" in message:
                raise RuntimeError(f"{method} failed: {message['error']}")
            return message["result"]


def notify(proc, method: str, params: dict) -> None:
    write_message(proc.stdin, {"jsonrpc": "2.0", "method": method, "params": params})


def decode_tokens(data: list[int], legend: list[str]) -> list[dict]:
    tokens: list[dict] = []
    line = 0
    col = 0
    for i in range(0, len(data), 5):
        delta_line, delta_start, length, token_type, modifiers = data[i : i + 5]
        line += delta_line
        col = col + delta_start if delta_line == 0 else delta_start
        tokens.append(
            {
                "line": line,
                "col": col,
                "length": length,
                "type": legend[token_type],
                "modifiers": modifiers,
            }
        )
    return tokens


def main() -> int:
    if len(sys.argv) != 3:
        print(f"usage: {sys.argv[0]} <kinglet-lsp> <case-dir>", file=sys.stderr)
        return 2

    lsp_path = Path(sys.argv[1])
    case_dir = Path(sys.argv[2])
    source_path = (case_dir / "main.kl").resolve()
    expected = json.loads((case_dir / "expected.json").read_text(encoding="utf-8"))
    source = source_path.read_text(encoding="utf-8")
    uri = source_path.as_uri()

    proc = subprocess.Popen(
        [str(lsp_path)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE
    )
    assert proc.stdin and proc.stdout

    try:
        init = request(proc, 1, "initialize", {"processId": None, "rootUri": None, "capabilities": {}})
        legend = init["capabilities"]["semanticTokensProvider"]["legend"]["tokenTypes"]
        notify(proc, "initialized", {})
        notify(
            proc,
            "textDocument/didOpen",
            {
                "textDocument": {
                    "uri": uri,
                    "languageId": "kinglet",
                    "version": 1,
                    "text": source,
                }
            },
        )
        result = request(proc, 2, "textDocument/semanticTokens/full", {"textDocument": {"uri": uri}})
    finally:
        try:
            request(proc, 99, "shutdown", None)
        except Exception:
            pass
        notify(proc, "exit", {})
        proc.terminate()
        proc.wait(timeout=5)

    actual = decode_tokens(result.get("data", []), legend)
    by_pos = {(token["line"], token["col"]): token for token in actual}

    failures = 0
    for want in expected.get("tokens", []):
        key = (want["line"], want["col"])
        token = by_pos.get(key)
        if token is None:
            print(f"FAIL: no semantic token at line {want['line']}, col {want['col']}", file=sys.stderr)
            failures += 1
            continue
        if token["type"] != want["type"]:
            print(
                f"FAIL: token at line {want['line']}, col {want['col']} is {token['type']!r}, "
                f"expected {want['type']!r}",
                file=sys.stderr,
            )
            failures += 1

    if failures:
        print("actual tokens:", json.dumps(actual, ensure_ascii=False, indent=2), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        raise SystemExit(1)
