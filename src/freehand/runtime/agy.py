# not Bend: Freehand stdlib CLI and version decoding; eligibility comes from agy_policy.
"""Google Antigravity CLI (`agy acp`) owns the login. Pure stdlib ACP transport."""
from __future__ import annotations

import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

try:
    from . import agy_policy, copilot
except ImportError:
    import agy_policy, copilot

INSTALL = "Install Google Antigravity CLI (`agy`) 1.6.4 or newer and sign in with `agy login`."
CONFIG_ERROR = "Antigravity uses `agy login`, not an API key, gateway, request overrides or max_output_tokens."
API_BASE = "https://antigravity.google"
DEFAULT_MODELS = ["gemini-4-neon", "gemini-helium", "gemini-4-carbon", "gemini-4-hydrogen"]
DEFAULT_EFFORTS: dict[str, list[str]] = {
    "gemini-4-neon": ["low", "medium", "high", "xhigh"],
    "gemini-helium": ["low", "medium", "high", "xhigh"],
    "gemini-4-carbon": ["low", "medium", "high"],
    "gemini-4-hydrogen": ["low", "medium", "high", "xhigh"],
    "gemini-pro-orchestrator-neon": [],
    "gemini-pro-orchestrator": [],
}


def find_cli() -> str | None:
    explicit = os.environ.get("FREEHAND_AGY_BIN")
    if explicit and Path(explicit).is_file() and os.access(explicit, os.X_OK):
        return explicit
    found = shutil.which("agy")
    if found:
        return found
    for candidate in (
        Path.home() / ".local/bin/agy",
        Path("/opt/homebrew/bin/agy"),
        Path("/usr/local/bin/agy"),
    ):
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return None


def supported(version: object) -> bool:
    # agy --version and initialize.agentInfo.version both return a release triple.
    if not isinstance(version, str):
        return False
    match = re.fullmatch(r"v?([0-9]{1,9})\.([0-9]{1,9})\.([0-9]{1,9})", version.strip())
    return bool(match and agy_policy.supported(*(int(n) for n in match.groups())))


def cli_env(cli: str) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items()
           if k not in ("GEMINI_API_KEY", "GOOGLE_API_KEY", "GOOGLE_GENAI_USE_VERTEXAI")}
    env["FREEHAND_AGY_BIN"] = cli
    env.setdefault("AGY_CLI_AUTO_COMPACT_OVERRIDE", "99%")
    return env


def cli_problem(cli: str) -> str | None:
    try:
        out = subprocess.run([cli, "--version"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, timeout=5, check=True, env=cli_env(cli))
        if supported(out.stdout.decode("ascii")):
            return None
    except (OSError, subprocess.SubprocessError, UnicodeError):
        pass
    return "Could not verify agy --version. " + INSTALL


def valid(cfg: dict, base: str = API_BASE, *, internal: bool = False) -> bool:
    cap = cfg.get("max_output_tokens")
    return (
        cfg.get("auth") in (None, "auto")
        and not cfg.get("api_key_env")
        and not cfg.get("gateway")
        and not cfg.get("request_extra")
        and agy_policy.cap(base == API_BASE, internal, cap is None, type(cap) is int and cap > 0)
        and (cfg.get("api_base") or base).rstrip("/") == base
    )


def problem(cfg: dict) -> str | None:
    if not valid(cfg):
        return CONFIG_ERROR
    cli = find_cli()
    return cli_problem(cli) if cli else INSTALL


class Bridge(copilot.Bridge):
    module = "freehand.acp_bridge"
    label = "Antigravity"
    install = INSTALL
    supports_interrupt = True
    default_error_status = 502
    idle_seconds = 600
    antigravity = True

    def account_identity(self) -> None:
        return None  # `agy` manages its own OAuth credential store.

    def launch(self) -> tuple[str, dict[str, str]]:
        cli = find_cli()
        if not cli:
            raise copilot.CopilotError(INSTALL)
        issue = cli_problem(cli)
        if issue:
            raise copilot.CopilotError(issue)
        return sys.executable, cli_env(cli)


_efforts: dict[str, list[str]] = {}


def efforts(model: str) -> list[str]:
    if model in _efforts:
        return list(_efforts[model])
    for suffix in ("-low", "-medium", "-high", "-xhigh"):
        if model.endswith(suffix):
            base = model[:-len(suffix)]
            if base in _efforts:
                return list(_efforts[base])
            if base in DEFAULT_EFFORTS:
                return list(DEFAULT_EFFORTS[base])
    if model in DEFAULT_EFFORTS:
        return list(DEFAULT_EFFORTS[model])
    return ["low", "medium", "high", "xhigh"]


def models() -> list[str]:
    bridge = Bridge()
    try:
        records = bridge.request("models", timeout=45)
        for row in records:
            levels = row.get("efforts")
            if isinstance(levels, list):
                supported = [k for k in ("low", "medium", "high", "xhigh") if k in levels]
                _efforts[row["slug"]] = _efforts[row["alias"]] = supported
        return list(dict.fromkeys(row["slug"] for row in records))
    finally:
        bridge.close()
