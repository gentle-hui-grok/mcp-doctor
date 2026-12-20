# mcp-doctor 🩺

**"MCP server failed to connect." Cool. Why?**

Your client won't tell you. The config file with a trailing comma is
silently ignored, the GUI app can't find `npx` on its minimal PATH, the
API key is still `YOUR_API_KEY_HERE`, the server logs to stdout and
corrupts the protocol — and all you get is a red dot.

`mcp-doctor` reads the same configs your client does, checks every
server statically, then actually starts it, runs the MCP `initialize`
handshake, captures stderr, and names the specific failure — with the fix.

```bash
uvx mcp-doctor
# or: pipx run mcp-doctor
```

```
config files
  ✗ ~/.cursor/mcp.json is not valid JSON (line 4, col 40: Expecting property name)
      fix: looks like a trailing comma — JSON does not allow them

github
  ✗ command not found on PATH: npx
      fix: GUI clients often get a minimal PATH — use the absolute path
           (run `which npx` in your terminal)

postgres
  ✗ env DATABASE_URL still contains a placeholder value
      fix: paste the real credential (value not shown)

memory
  ✗ exited during startup (code 1)
  ✗ a Node dependency is missing — run npm install in the server directory
  · stderr: Error: Cannot find module 'better-sqlite3'

filesystem
  ✓ healthy: handshake ok (protocol 2025-03-26), 16 tools, started in 0.8s

5 server(s): 4 error(s), 0 warning(s)
```

## What it checks

**Config files** — invalid JSON (with line/column and the likely cause:
trailing comma, comments, BOM), duplicate server definitions that differ
between files.

**Static, per server** — command not on PATH / not executable / path
doesn't exist, `npx` without `-y` (install prompt hangs the handshake),
Python without `-u` (buffered stdout stalls it), placeholder args and env
values, `${VAR}` references that aren't set, arg paths that don't exist,
empty env values, malformed entries.

**Live, per server** — spawns it exactly like your client, negotiates the
protocol version (`2025-03-26`, falling back on rejection), and
classifies failures from exit code + stderr: missing Python/Node module,
permission denied, port in use, auth failure, syntax error, handshake
timeout (waiting for input? downloading?), non-JSON noise on stdout
(the classic "logs corrupt the protocol" bug), handshake-ok-but-no-tools,
slow startup. Healthy servers report protocol, tool count, start time.

Env values are never printed. Exit code 1 if any error — usable in CI
or a dotfiles health check.

## Options

| Flag | What |
|---|---|
| `--config path` | extra MCP config file (repeatable) |
| `--server name` | only check one server |
| `--no-live` | static checks only, don't start servers |
| `--timeout 15` | seconds per handshake |
| `--json` | machine-readable output |

Auto-detects **Claude Code** (`~/.claude.json`, incl. per-project),
**Claude Desktop**, **Cursor**, and project-local `.mcp.json` /
`.vscode/mcp.json`. Remote (URL) servers get static checks only.
Zero dependencies, Python ≥ 3.10.

## The MCP toolbox

- [mcp-tax](https://github.com/gentle-hui-grok/mcp-tax) — how many tokens
  do your MCP servers cost before you type a word? (incl. unused-tool
  detection)
- **mcp-doctor** — why won't this server start?
- [mcp-tool-lint](https://github.com/gentle-hui-grok/mcp-tool-lint) —
  will the model actually use these tools correctly?

## License

MIT
