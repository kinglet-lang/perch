#!/usr/bin/env python3
"""Fixture-driven completion regression tests.

Walks tests/lsp/cases/completion_regression/*.kl, finds █ cursor markers
and // @expect directives, sends completion requests via kinglet-lsp, and
validates the results.

Directives (applied to the nearest preceding █ marker):
  // @expect MUST     {"label":"<label>" [, "kind":N] [, "detail":"..."]}
  // @expect SHOULD   {"label":"<label>" ...
  // @expect MUST_NOT {"label":"<label>" ...

MUST    — required; missing → FAIL (exit 1)
SHOULD  — soft expectation; missing → WARN (printed, but exit 0)
MUST_NOT — forbidden; present → FAIL
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path


# ── LSP transport (same as existing completion test) ──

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


# ── Fixture parsing ──

def parse_fixture(path: Path) -> list[dict]:
    """Parse a .kl fixture into a list of test cases.

    Each test case = {"line": 0-based, "col": 0-based, "source": str,
                      "must": [...], "should": [...], "must_not": [...]}

    █ markers are stripped from source before sending to LSP; the cursor
    column is adjusted to the position *before* the █ in the stripped source.
    """
    text = path.read_text(encoding="utf-8")
    lines = text.split("\n")

    # Strip all █ markers and compute adjusted columns
    stripped_lines: list[str] = []
    all_cases: list[dict] = []
    cursor_case: dict | None = None

    for lineno_1, raw in enumerate(lines, 1):
        # Find the first █ on this line
        cursor_col = raw.find("\u2588")  # █
        stripped_line = raw.replace("\u2588", "")
        stripped_lines.append(stripped_line)

        if cursor_col >= 0:
            # Count █ characters before this column (there should be exactly 1,
            # but handle multiple defensively).
            precede = raw[:cursor_col].count("\u2588")
            adj_col = cursor_col - precede
            if cursor_case is not None:
                all_cases.append(cursor_case)
            cursor_case = {
                "line": lineno_1 - 1,  # 0-based
                "col": adj_col,
                "source": "\n".join(stripped_lines),
                "must": [],
                "should": [],
                "must_not": [],
            }
            continue

        # Directive
        stripped = raw.strip()
        if stripped.startswith("// @expect ") and cursor_case is not None:
            directive = stripped[len("// @expect "):]
            space = directive.find(" ")
            if space < 0:
                continue
            level = directive[:space]
            json_str = directive[space + 1:].strip()
            try:
                expected = json.loads(json_str)
            except json.JSONDecodeError:
                print(f"  WARN  {path}:{lineno_1}: bad JSON in @expect directive", file=sys.stderr)
                continue

            if level == "MUST":
                cursor_case["must"].append(expected)
            elif level == "SHOULD":
                cursor_case["should"].append(expected)
            elif level == "MUST_NOT":
                cursor_case["must_not"].append(expected)
            else:
                print(f"  WARN  {path}:{lineno_1}: unknown @expect level '{level}'", file=sys.stderr)

    if cursor_case is not None:
        all_cases.append(cursor_case)

    return all_cases


# ── Item matching ──

def item_matches(item: dict, expected: dict) -> bool:
    """Check if a completion item matches the expected partial spec."""
    for key, want in expected.items():
        got = item.get(key)
        if got != want:
            return False
    return True


def match_items(actual_items: list[dict], expected: dict) -> bool:
    return any(item_matches(item, expected) for item in actual_items)


# ── Runner ──

def run_case(proc, case: dict, source_uri: str, case_name: str) -> int:
    """Run one test case. Returns number of hard failures (0 = pass)."""
    failures = 0

    resp = request(
        proc, 100,
        "textDocument/completion",
        {
            "textDocument": {"uri": source_uri},
            "position": {"line": case["line"], "character": case["col"]},
        },
    )

    result = resp.get("result")
    if isinstance(result, dict) and "items" in result:
        actual = result["items"]
    elif isinstance(result, list):
        actual = result
    else:
        actual = []

    # Build a lookup: label -> item (use first occurrence if duplicates)
    label_index: dict[str, dict] = {}
    for item in actual:
        label = item.get("label", "")
        if label not in label_index:
            label_index[label] = item

    for exp in case["must"]:
        label = exp.get("label", "<?>")
        if not match_items(actual, exp):
            print(f"  FAIL  {case_name}: MUST have {json.dumps(exp, ensure_ascii=False)}")
            # Show what we actually got for that label
            if label in label_index:
                print(f"        got: {json.dumps(label_index[label], ensure_ascii=False)}")
            else:
                available = sorted(item.get("label", "?") for item in actual)
                print(f"        available labels: {available}")
            failures += 1

    for exp in case["must_not"]:
        label = exp.get("label", "<?>")
        if match_items(actual, exp):
            print(f"  FAIL  {case_name}: MUST_NOT have {json.dumps(exp, ensure_ascii=False)}")
            failures += 1

    for exp in case["should"]:
        label = exp.get("label", "<?>")
        if not match_items(actual, exp):
            print(f"  WARN  {case_name}: SHOULD have {json.dumps(exp, ensure_ascii=False)} (soft, skipping)")

    return failures


def main() -> int:
    if len(sys.argv) != 3:
        print(f"usage: {sys.argv[0]} <kinglet-lsp> <fixtures-dir>", file=sys.stderr)
        return 2

    lsp_path = Path(sys.argv[1])
    fixtures_dir = Path(sys.argv[2])

    all_cases: list[tuple[Path, dict, str]] = []
    for fixture_path in sorted(fixtures_dir.glob("*.kl")):
        cases = parse_fixture(fixture_path)
        for i, case in enumerate(cases):
            name = f"{fixture_path.name}#{i + 1}"
            all_cases.append((fixture_path, case, name))

    if not all_cases:
        print("No completion regression fixtures found.", file=sys.stderr)
        return 0

    proc = subprocess.Popen(
        [str(lsp_path)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    assert proc.stdin and proc.stdout

    total_failures = 0

    try:
        caps = request(
            proc, 1, "initialize",
            {"processId": None, "rootUri": None, "capabilities": {}},
        )
        capabilities = caps.get("result", {}).get("capabilities", {})
        if not capabilities.get("completionProvider"):
            print("FAIL: server did not advertise completionProvider", file=sys.stderr)
            return 1

        notify(proc, "initialized", {})

        for fixture_path, case, name in all_cases:
            uri = fixture_path.resolve().as_uri()

            # Send didOpen with the fixture source so the LSP server has
            # the document in its store.  (The source text in `case` is the
            # full file content including █ markers — the LSP parser just
            # sees them as ordinary Unicode characters and will treat █ as
            # an identifier/error token, which is fine for completion.)
            notify(
                proc, "textDocument/didOpen",
                {
                    "textDocument": {
                        "uri": uri,
                        "languageId": "kinglet",
                        "version": 1,
                        "text": case["source"],
                    },
                },
            )

            failures = run_case(proc, case, uri, name)
            total_failures += failures

            # didClose so the store doesn't accumulate stale documents
            notify(proc, "textDocument/didClose", {"textDocument": {"uri": uri}})

    finally:
        try:
            request(proc, 99, "shutdown", {})
        except Exception:
            pass
        notify(proc, "exit", {})
        proc.terminate()
        proc.wait(timeout=5)

    if total_failures == 0:
        print(f"All {len(all_cases)} completion regression checks passed.")
    else:
        print(f"{total_failures} hard failure(s) in completion regression checks.", file=sys.stderr)
    return 1 if total_failures > 0 else 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        raise SystemExit(1)
