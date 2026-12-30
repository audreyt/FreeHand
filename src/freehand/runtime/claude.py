# not Bend: locate the official CLI and launch the Claude SDK worker in an isolated environment.
"""Claude Code owns the login. Only the adapter imports Anthropic's optional Agent SDK."""
from __future__ import annotations

import importlib.util
import os
import shutil
import sys

try:
    from . import copilot
except ImportError:
    import copilot

INSTALL = 'Install Claude Code and "freehand-ai[claude-agent]", then run `claude auth login`.'
CONFIG_ERROR = "Claude Agent uses Claude Code sign-in, not an API key, gateway or request overrides."


def valid(cfg: dict) -> bool:
    cap = cfg.get("max_output_tokens")
    return (cfg.get("auth") in (None, "auto") and not cfg.get("api_key_env") and not cfg.get("gateway")
            and not cfg.get("request_extra") and (cap is None or (type(cap) is int and cap > 0))
            and (cfg.get("api_base") or "https://claude.ai").rstrip("/") == "https://claude.ai")


def _worker_path() -> str | None:
    """Prefer the installed CLI, otherwise expose the SDK's own binary only to its worker."""
    path = os.environ.get("PATH", os.defpath)
    if shutil.which("claude", path=path):
        return path
    sdk = importlib.util.find_spec("claude_agent_sdk")
    if sdk and sdk.origin:
        bundle = os.path.join(os.path.dirname(sdk.origin), "_bundled")
        if shutil.which("claude", path=bundle):
            return bundle + os.pathsep + path
    return None


def problem(cfg: dict) -> str | None:
    if not valid(cfg):
        return CONFIG_ERROR
    if importlib.util.find_spec("claude_agent_sdk") is None or _worker_path() is None:
        return INSTALL
    return None


class Bridge(copilot.Bridge):
    module = "freehand.claude_bridge"
    label = "Claude Agent"
    install = INSTALL
    supports_interrupt = True
    default_error_status = 502
    idle_seconds = 600  # Long shell commands can keep an MCP result pending between model requests.

    def account_identity(self) -> None:
        return None  # No Freehand credential or login cache to watch.

    def launch(self) -> tuple[str, dict[str, str]]:
        if problem({}):
            raise copilot.CopilotError(INSTALL)
        env = {k: v for k, v in os.environ.items() if not k.startswith(("ANTHROPIC_", "CLAUDE_CODE_USE_",
                                                                      "CLAUDE_CODE_OAUTH_TOKEN"))}
        path = _worker_path()
        if path is not None:
            env["PATH"] = path
        return sys.executable, env


_efforts: dict[str, list[str]] = {}


def efforts(model: str) -> list[str]:
    return list(_efforts.get(model, ["low", "medium", "high", "xhigh", "max"]))


def models() -> list[str]:
    bridge = Bridge()
    try:
        records = bridge.request("models", timeout=30)
        for row in records:
            levels = row.get("efforts")
            if isinstance(levels, list):
                supported = [k for k in ("low", "medium", "high", "xhigh", "max") if k in levels]
                _efforts[row["slug"]] = _efforts[row["alias"]] = supported
        return list(dict.fromkeys(row["slug"] for row in records))
    finally:
        bridge.close()
