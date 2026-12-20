import sys, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).parents[1] / "src"))
from mcp_doctor.cli import Finding, static_checks

def levels(cfg):
    f = []; static_checks("s", cfg, f); return [(x.level, x.msg) for x in f]

def test_missing_command():
    assert any(l == "error" and "not found on PATH" in m
               for l, m in levels({"command": "no-such-binary-xyz"}))

def test_placeholder_env_not_leaked():
    f = []; static_checks("s", {"command": "npx", "args": ["-y", "x"],
                                "env": {"K": "YOUR_SECRET_HERE"}}, f)
    assert any(x.level == "error" for x in f)
    assert all("YOUR_SECRET" not in x.msg for x in f)

def test_npx_without_yes_warns():
    assert any("without -y" in m for _, m in levels({"command": "npx", "args": ["x"]}))

def test_remote_ok():
    assert levels({"url": "https://example.com/mcp"})[0][0] == "ok"
