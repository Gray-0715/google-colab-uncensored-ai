"""Build and launch this app's isolated DeepSeek Harness web profile."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

ALIAS = "muse-glimmer-1.5"
PROVIDER = "muse-colab"
API_KEY_ENV = "MUSE_COLAB_LOCAL_API_KEY"
PLACEHOLDER = "muse-colab-local"
WEB_PORT = 3000
BASE_URL = "http://127.0.0.1:8080/v1"
SETTINGS_MARKER = "# Managed by the Muse Colab launcher.\n"
CONTEXTS = {16384, 32768, 65536, 131072}
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def dsh_command() -> tuple[list[str], dict[str, str]]:
    """Prefer the installed desktop runtime, without a shell wrapper."""
    environment = os.environ.copy()
    local = Path(os.environ["LOCALAPPDATA"])
    desktop = local / "Programs" / "DeepSeek Harness"
    electron = desktop / "DeepSeek Harness.exe"
    resources = desktop / "resources"
    if electron.is_file() and (resources / "app.asar").is_file():
        script = resources / "app.asar/dsh/node_modules/@deepseek-ai/dsh-desktop-host/lib/cli.js"
        environment["ELECTRON_RUN_AS_NODE"] = "1"
        return [str(electron), "--expose-internals", str(script)], environment

    node = shutil.which("node")
    dsh = shutil.which("dsh")
    if node and dsh:
        node_version = subprocess.run(
            [node, "--version"], capture_output=True, text=True, timeout=10,
            creationflags=CREATE_NO_WINDOW, check=True,
        ).stdout.strip()
        if int(node_version.lstrip("v").split(".")[0]) >= 22:
            return [dsh], environment
    raise RuntimeError("DeepSeek Harness is missing. Install the official Windows app or dsh with Node 22 or newer.")


def verify_dsh() -> str:
    """Confirm an executable Harness is available before allocating a VM."""
    command, environment = dsh_command()
    result = subprocess.run(
        [*command, "--version"], env=environment, capture_output=True,
        text=True, timeout=20, creationflags=CREATE_NO_WINDOW,
    )
    version = result.stdout.strip()
    if result.returncode or not re.fullmatch(r"v?\d+\.\d+\.\d+(?:[-+][\w.-]+)?", version):
        raise RuntimeError("The installed DeepSeek Harness CLI did not return its version.")
    return version


def settings_text(context: int) -> str:
    if context not in CONTEXTS:
        raise ValueError(f"Unsupported Muse context size: {context}")
    patch = [
        {"id": "llm-deepseek", "disabled": True},
        {"id": "llm-deepseek-account", "disabled": True},
        {"id": "session-title-llm", "disabled": True},
        {"id": "agent-default-model", "config": {"provider": PROVIDER, "model": ALIAS}},
        {"id": "llm-pi-ai", "config": {"providers": {PROVIDER: {
            "displayName": "Muse Glimmer 1.5",
            "api": "openai-completions",
            "baseURL": BASE_URL,
            "apiKeyEnv": API_KEY_ENV,
            "reasoning": "high",
            "compat": {"maxTokensField": "max_tokens"},
            "models": [{
                "id": ALIAS,
                "name": "Muse Glimmer 1.5",
                "contextWindow": context,
                "maxTokens": 8192,
                "input": ["text"],
                "reasoningEfforts": {"high": "high"},
            }],
        }}}},
    ]
    return SETTINGS_MARKER + json.dumps(patch, indent=2) + "\n"


def write_settings(context: int, app_state_dir: Path) -> Path:
    """Write the explicit YAML overlay without modifying another user's profile."""
    text = settings_text(context)
    settings = Path.home() / ".dsh" / "settings.yaml"
    if settings.is_file() and not settings.read_text(encoding="utf-8-sig").startswith(SETTINGS_MARKER):
        settings = app_state_dir / "settings.yaml"
    settings.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=settings.parent, delete=False,
    ) as stream:
        stream.write(text)
        temporary = Path(stream.name)
    try:
        temporary.replace(settings)
    finally:
        temporary.unlink(missing_ok=True)
    return settings


def prepare_dsh(context: int, app_state_dir: Path) -> tuple[list[str], dict[str, str]]:
    """Return the argv and environment for this run's local Harness process."""
    command, environment = dsh_command()
    settings = write_settings(context, app_state_dir)
    environment.update({
        "DSH_HOME": str(app_state_dir.resolve() / "dsh"),
        API_KEY_ENV: PLACEHOLDER,
        "NO_PROXY": "127.0.0.1,localhost," + environment.get("NO_PROXY", ""),
    })
    return [*command, "web", "--patch", str(settings.resolve()), "--host", "127.0.0.1",
            "--port", str(WEB_PORT), "--no-open"], environment


def parse_launch_url(line: str) -> str | None:
    """Extract the credentialed loopback URL from dsh stdout. Keep it in memory."""
    for match in re.finditer(r"http://127\.0\.0\.1:3000/[^\s\x1b\]>)\"']*", line):
        url = match.group(0)
        parts = urlsplit(url)
        if parts.path == "/" and (parts.query or parts.fragment):
            return url
    return None
