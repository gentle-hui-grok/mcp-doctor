"""mcp-doctor — why won't my MCP server start?

Your client says "failed to connect" and nothing else. mcp-doctor reads
the same configs your client does (Claude Code/Desktop, Cursor, VS Code),
checks each server statically (command on PATH? env placeholders left
unfilled? arg paths that don't exist? duplicate definitions?), then
actually starts it, performs the MCP initialize handshake, captures
stderr, and tells you the specific reason it died — with the fix.

Zero dependencies. Env values are never printed.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import select
import shutil
import subprocess
import sys
import time
from pathlib import Path

PROTOCOL_VERSIONS = ["2025-03-26", "2025-06-18", "2024-11-05"]
PLACEHOLDER = re.compile(
    r"(YOUR[_-]|XXX+|<[^>]+>|\$\{[^}]+\}|placeholder|changeme|example\.com)",
    re.I)


def config_paths() -> list[Path]:
    home = Path.home()
    return [
        home / ".claude.json",
        home / ".config/Claude/claude_desktop_config.json",
        home / "Library/Application Support/Claude/claude_desktop_config.json",
        home / ".cursor/mcp.json",
        Path(".mcp.json"), Path(".cursor/mcp.json"), Path(".vscode/mcp.json"),
    ]


class Finding:
    def __init__(self, level: str, server: str, msg: str, fix: str = ""):
        self.level, self.server, self.msg, self.fix = level, server, msg, fix

    def as_dict(self):
        return {"level": self.level, "server": self.server,
                "message": self.msg, "fix": self.fix}


def load_configs(extra: list[str], findings: list[Finding]):
    """Return {name: (cfg, source_path)}; surface parse errors, don't hide."""
    servers: dict[str, tuple[dict, Path]] = {}
    seen: dict[str, tuple[dict, Path]] = {}
    for p in config_paths() + [Path(e) for e in extra]:
        if not p.is_file():
            if str(p) in extra:
                findings.append(Finding("error", "-", f"config not found: {p}"))
            continue
        raw = p.read_bytes()
        if raw.startswith(b"\xef\xbb\xbf"):
            findings.append(Finding(
                "warn", "-", f"{p} starts with a UTF-8 BOM",
                "some clients fail to parse BOM-prefixed JSON; re-save as plain UTF-8"))
            raw = raw[3:]
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as e:
            hint = ""
            text = raw.decode(errors="ignore")
            if re.search(r",\s*[}\]]", text):
                hint = "looks like a trailing comma — JSON does not allow them"
            elif "//" in text or "/*" in text:
                hint = "looks like JSON comments — plain JSON does not allow them"
            findings.append(Finding(
                "error", "-",
                f"{p} is not valid JSON (line {e.lineno}, col {e.colno}: {e.msg})",
                hint or "fix the JSON; your client silently ignores this whole file"))
            continue
        entries = {}
        for key in ("mcpServers", "servers"):
            entries.update(data.get(key) or {})
        for proj in (data.get("projects") or {}).values():
            entries.update(proj.get("mcpServers") or {})
        for name, cfg in entries.items():
            if name in seen and seen[name][0] != cfg:
                findings.append(Finding(
                    "warn", name,
                    f"defined differently in {seen[name][1]} and {p}",
                    "clients pick one unpredictably; delete the stale definition"))
            seen.setdefault(name, (cfg, p))
            servers.setdefault(name, (cfg, p))
    return servers


def static_checks(name: str, cfg: dict, findings: list[Finding]) -> None:
    if not isinstance(cfg, dict):
        findings.append(Finding("error", name, "server entry is not an object"))
        return
    url = cfg.get("url") or cfg.get("serverUrl")
    cmd = cfg.get("command")
    if url and not cmd:
        if not re.match(r"https?://", str(url)):
            findings.append(Finding("error", name, f"remote url looks wrong: {url}",
                                    "expected http:// or https://"))
        else:
            findings.append(Finding("ok", name, f"remote server ({url}) — "
                                    "static checks only, not probed"))
        return
    if not cmd:
        findings.append(Finding(
            "error", name, "no \"command\" and no \"url\"",
            "stdio servers need command+args; remote servers need url"))
        return
    if "/" in cmd or "\\" in cmd:
        if not Path(cmd).expanduser().exists():
            findings.append(Finding("error", name, f"command path does not exist: {cmd}"))
        elif not os.access(Path(cmd).expanduser(), os.X_OK):
            findings.append(Finding("error", name, f"command is not executable: {cmd}",
                                    f"chmod +x {cmd}"))
    elif not shutil.which(cmd):
        findings.append(Finding(
            "error", name, f"command not found on PATH: {cmd}",
            "GUI clients often get a minimal PATH — use the absolute path "
            f"(run `which {cmd}` in your terminal)"))
    args = cfg.get("args") or []
    if not isinstance(args, list):
        findings.append(Finding("error", name, "\"args\" must be a list of strings"))
        args = []
    base = Path(cmd).name.lower()
    if base in ("npx", "bunx", "pnpm") and "-y" not in args and "--yes" not in args:
        findings.append(Finding(
            "warn", name, f"{base} without -y may prompt to install and hang the handshake",
            f"add \"-y\" as the first arg"))
    if base.startswith("python") and "-u" not in args:
        findings.append(Finding(
            "warn", name, "python without -u buffers stdout; handshake can stall",
            "add \"-u\" before the script path"))
    for a in args:
        if not isinstance(a, str):
            findings.append(Finding("error", name, f"non-string arg: {a!r}"))
            continue
        if PLACEHOLDER.search(a):
            findings.append(Finding("error", name,
                                    f"arg still contains a placeholder: {a}",
                                    "replace it with the real value"))
        elif a.startswith(("/", "~/")) and not Path(a).expanduser().exists():
            findings.append(Finding("warn", name, f"arg path does not exist: {a}"))
    for key, val in (cfg.get("env") or {}).items():
        val = str(val)
        m = re.fullmatch(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}", val)
        if m and m.group(1) not in os.environ:
            findings.append(Finding(
                "error", name, f"env {key} references ${{{m.group(1)}}} which is not set",
                "set it in your shell profile or inline the value"))
        elif PLACEHOLDER.search(val):
            findings.append(Finding(
                "error", name, f"env {key} still contains a placeholder value",
                "paste the real credential (value not shown)"))
        elif val == "":
            findings.append(Finding("warn", name, f"env {key} is empty"))


STDERR_HINTS = [
    (r"ModuleNotFoundError|No module named", "a Python dependency is missing — install it into the interpreter named in \"command\""),
    (r"Cannot find module|MODULE_NOT_FOUND", "a Node dependency is missing — run npm install in the server directory, or check the script path"),
    (r"EACCES|Permission denied", "permission denied — check file permissions / try the absolute path"),
    (r"ENOENT|No such file", "a file the server needs does not exist — check arg paths"),
    (r"EADDRINUSE|address already in use", "the port is already taken — another copy may be running"),
    (r"\b401\b|Unauthorized|invalid.*(api.?key|token)", "authentication failed — check the API key in \"env\""),
    (r"SyntaxError", "the server code has a syntax error (see stderr)"),
    (r"command not found", "a sub-command the server shells out to is missing from PATH"),
]


def live_check(name: str, cfg: dict, timeout: int,
               findings: list[Finding]) -> None:
    cmd = cfg.get("command")
    if not cmd:
        return
    env = {**os.environ, **{k: str(v) for k, v in (cfg.get("env") or {}).items()}}
    started = time.time()
    try:
        proc = subprocess.Popen([cmd, *(cfg.get("args") or [])],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True, env=env)
    except OSError as e:
        findings.append(Finding("error", name, f"cannot start: {e}"))
        return
    noise: list[str] = []
    try:
        deadline = started + timeout

        def send(obj):
            proc.stdin.write(json.dumps(obj) + "\n"); proc.stdin.flush()

        def recv(want_id):
            while time.time() < deadline:
                if proc.poll() is not None:
                    return None
                ready, _, _ = select.select(
                    [proc.stdout], [], [], min(0.5, max(0, deadline - time.time())))
                if not ready:
                    continue
                line = proc.stdout.readline()
                if not line:
                    return None
                try:
                    msg = json.loads(line)
                except json.JSONDecodeError:
                    noise.append(line.strip()[:100])
                    continue
                if msg.get("id") == want_id:
                    return msg
            return None

        init = None
        for version in PROTOCOL_VERSIONS:
            send({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
                "protocolVersion": version, "capabilities": {},
                "clientInfo": {"name": "mcp-doctor", "version": "0.1.0"}}})
            init = recv(1)
            if init is None or "error" not in init:
                break
            if proc.poll() is not None:
                break
        elapsed = time.time() - started
        if init is None:
            if proc.poll() is not None:
                err = proc.stderr.read() or ""
                findings.append(Finding(
                    "error", name,
                    f"exited during startup (code {proc.returncode})"))
                for pattern, hint in STDERR_HINTS:
                    if re.search(pattern, err, re.I):
                        findings.append(Finding("error", name, hint))
                        break
                tail = [ln for ln in err.strip().splitlines() if ln.strip()][-3:]
                for ln in tail:
                    findings.append(Finding("info", name, f"stderr: {ln[:160]}"))
            else:
                findings.append(Finding(
                    "error", name,
                    f"no initialize response within {timeout}s (process still running)",
                    "it may be waiting for input, downloading (npx), or logging "
                    "to stdout instead of stderr"))
        elif "error" in init:
            err = init["error"] or {}
            findings.append(Finding(
                "error", name,
                f"initialize rejected: {err.get('message', err)}",
                "protocol version mismatch — update the server or your client"))
        else:
            result = init.get("result") or {}
            proto = result.get("protocolVersion", "?")
            send({"jsonrpc": "2.0", "method": "notifications/initialized"})
            send({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
            msg = recv(2)
            if msg is None or "error" in (msg or {}):
                findings.append(Finding(
                    "warn", name,
                    "handshake ok but tools/list failed — client will show no tools"))
            else:
                tools = (msg.get("result") or {}).get("tools") or []
                level = "ok" if tools else "warn"
                findings.append(Finding(
                    level, name,
                    f"healthy: handshake ok (protocol {proto}), "
                    f"{len(tools)} tools, started in {elapsed:.1f}s"
                    + ("" if tools else " — but zero tools; check server config/flags")))
                if elapsed > 10:
                    findings.append(Finding(
                        "warn", name, f"slow startup ({elapsed:.0f}s) — clients may time out"))
        if noise:
            findings.append(Finding(
                "warn", name,
                f"server wrote non-JSON to stdout ({noise[0]!r}…)",
                "stdout is the protocol channel; logs must go to stderr — "
                "many clients fail the connection on this"))
    finally:
        proc.kill()


def main() -> None:
    ap = argparse.ArgumentParser(
        prog="mcp-doctor",
        description="Diagnose why your MCP servers won't start")
    ap.add_argument("--config", action="append", default=[],
                    help="extra MCP config file (repeatable)")
    ap.add_argument("--server", help="only check this server name")
    ap.add_argument("--no-live", action="store_true",
                    help="static checks only; don't start servers")
    ap.add_argument("--timeout", type=int, default=15,
                    help="seconds to wait for each handshake (default 15)")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    findings: list[Finding] = []
    servers = load_configs(args.config, findings)
    if args.server:
        servers = {k: v for k, v in servers.items() if k == args.server}
    if not servers and not findings:
        print("No MCP servers found in known config locations.\n"
              "Pass --config path/to/mcp.json to check a specific file.")
        return
    for name, (cfg, _src) in sorted(servers.items()):
        static_checks(name, cfg, findings)
        if not args.no_live:
            live_check(name, cfg, args.timeout, findings)

    errors = sum(f.level == "error" for f in findings)
    warns = sum(f.level == "warn" for f in findings)
    if args.json:
        print(json.dumps({"servers": sorted(servers), "errors": errors,
                          "warnings": warns,
                          "findings": [f.as_dict() for f in findings]},
                         indent=2))
    else:
        icon = {"ok": "✓", "warn": "⚠", "error": "✗", "info": "·"}
        current = None
        for f in findings:
            if f.server != current:
                current = f.server
                print(f"\n{current}" if current != "-" else "\nconfig files")
            print(f"  {icon[f.level]} {f.msg}")
            if f.fix:
                print(f"      fix: {f.fix}")
        print(f"\n{len(servers)} server(s): {errors} error(s), {warns} warning(s)")
    sys.exit(1 if errors else 0)


if __name__ == "__main__":
    main()
