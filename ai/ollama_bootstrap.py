"""
Ollama bootstrap utilities.

Most users who hit "Clicky listens but won't answer" don't have Ollama
installed (or installed it without pulling a model). This module:

  • Detects whether Ollama is running     → is_ollama_running()
  • Lists installed models                → list_installed_models()
  • Detects whether a model is pulled     → is_model_installed(name)
  • Streams a pull with a progress cb    → pull_model(name, on_progress)
  • Downloads the official Ollama setup   → download_ollama_installer(dest)
  • Launches the official Ollama setup    → run_ollama_installer(path)

Everything is sync httpx so it's safe to call from any thread.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Callable, List, Optional
from urllib.parse import urlsplit, urlunsplit

import httpx

from config import cfg


OLLAMA_DOWNLOAD_URL = "https://ollama.com/download/OllamaSetup.exe"


def normalize_ollama_host(host: str) -> str:
    """Return a validated Ollama base URL; bare host:port means local HTTP."""
    value = (host or "").strip()
    if not value:
        raise ValueError("Ollama host is empty. Set OLLAMA_HOST to a host URL.")
    if "://" not in value:
        value = "http://" + value
    try:
        parsed = urlsplit(value)
        port = parsed.port  # Force validation of malformed ports.
    except ValueError as exc:
        raise ValueError("Ollama host must be a valid http:// or https:// URL.") from exc
    if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
        raise ValueError("Ollama host must be a valid http:// or https:// URL.")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("Ollama host cannot contain credentials, a query, or a fragment.")
    netloc = parsed.hostname
    if ":" in netloc:
        netloc = f"[{netloc}]"
    if port is not None:
        netloc += f":{port}"
    return urlunsplit((parsed.scheme.lower(), netloc, parsed.path.rstrip("/"), "", ""))


def _is_local_ollama_host(host: str) -> bool:
    name = (urlsplit(normalize_ollama_host(host)).hostname or "").lower()
    return name == "localhost" or name.endswith(".localhost") or name in {"127.0.0.1", "::1"}

# Default models we recommend for the free tier. Kept small so the
# download finishes in a reasonable time on a typical home connection.
# Imported rather than repeated: config and the setup wizard once disagreed on
# the default model, and that mismatch is how users ended up on a model that
# could not load.
from ai.ollama_models_registry import (   # noqa: E402
    DEFAULT_TEXT_MODEL, DEFAULT_VISION_MODEL,
)


# ─── Detection ────────────────────────────────────────────────────────────────

def is_ollama_running(timeout: float = 1.5) -> bool:
    """Return True if the Ollama HTTP server is reachable."""
    try:
        base = normalize_ollama_host(cfg.ollama_host)
    except ValueError:
        return False
    try:
        r = httpx.get(f"{base}/api/tags", timeout=timeout)
        return r.status_code == 200
    except Exception:
        return False


def find_ollama_binary() -> Optional[Path]:
    """Locate ollama.exe — PATH first, then the standard install locations.

    Ollama's Windows installer does not always add itself to the PATH of an
    already-running process, so a PATH-only check reported "not installed" for
    users who plainly had it. That misdetection is what made setup re-download
    and re-run the ~700 MB installer on machines that needed neither.
    """
    on_path = shutil.which("ollama")
    if on_path:
        return Path(on_path)

    candidates = []
    for env_var in ("LOCALAPPDATA", "PROGRAMFILES", "PROGRAMW6432"):
        base = os.environ.get(env_var)
        if not base:
            continue
        candidates.append(Path(base) / "Programs" / "Ollama" / "ollama.exe")
        candidates.append(Path(base) / "Ollama" / "ollama.exe")

    for c in candidates:
        try:
            if c.is_file():
                return c
        except OSError:
            continue
    return None


def is_ollama_installed() -> bool:
    """Return True if the ollama binary exists anywhere (server may be off)."""
    return find_ollama_binary() is not None


def start_ollama_server() -> bool:
    """Start the local Ollama server in the background. True if we launched it.

    Prefers `ollama app.exe` (the tray app, which supervises the server) and
    falls back to `ollama serve`. Detached + windowless so no console flashes
    up behind Clicky.
    """
    exe = find_ollama_binary()
    if exe is None:
        return False

    app_exe = exe.with_name("ollama app.exe")
    cmd = [str(app_exe)] if app_exe.is_file() else [str(exe), "serve"]

    # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP — outlives Clicky and never
    # shows a console window.
    creationflags = 0x00000008 | 0x00000200 | 0x08000000
    try:
        subprocess.Popen(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
            creationflags=creationflags,
            close_fds=True,
        )
        return True
    except Exception:
        return False


def ensure_ollama_running(timeout: float = 25.0) -> bool:
    """Get Ollama serving, without downloading anything if it's already here.

    Order: already up → start the installed copy and wait → give up (the
    caller then offers the installer). Returns True once the server answers.
    """
    if is_ollama_running():
        return True
    try:
        if not _is_local_ollama_host(cfg.ollama_host):
            return False
    except ValueError:
        return False
    if not is_ollama_installed():
        return False
    if not start_ollama_server():
        return False
    return wait_for_ollama_server(timeout=timeout)


def list_installed_models() -> List[str]:
    """Return the list of model tags installed locally. Empty list if Ollama is off."""
    try:
        base = normalize_ollama_host(cfg.ollama_host)
    except ValueError:
        return []
    try:
        r = httpx.get(f"{base}/api/tags", timeout=3.0)
        r.raise_for_status()
        data = r.json()
        return [m.get("name", "") for m in data.get("models", []) if m.get("name")]
    except Exception:
        return []


def is_model_installed(name: str) -> bool:
    """Check whether a specific Ollama model tag (e.g. 'llama3.2:3b') is pulled."""
    if not name:
        return False
    installed = list_installed_models()
    # Ollama returns tags like 'llama3.2:3b'. Match by exact tag *or* base name
    # so callers can pass either 'llama3.2' or 'llama3.2:3b'.
    if name in installed:
        return True
    base = name.split(":", 1)[0]
    return any(m.split(":", 1)[0] == base for m in installed)


# ─── Pull a model with progress ───────────────────────────────────────────────

def pull_model(
    name: str,
    on_progress: Optional[Callable[[str, float], None]] = None,
    timeout: float = 1800.0,
) -> bool:
    """
    Pull an Ollama model, streaming progress.

    on_progress(status, percent) is called as the pull progresses.
        status:  human-readable string (e.g. "downloading manifest")
        percent: 0.0–100.0 (or 0.0 if unknown)

    Returns True when the pull finishes successfully.
    """
    try:
        base = normalize_ollama_host(cfg.ollama_host)
    except ValueError:
        return False
    payload = {"name": name, "stream": True}

    try:
        with httpx.stream(
            "POST", f"{base}/api/pull", json=payload, timeout=timeout
        ) as resp:
            resp.raise_for_status()
            for line in resp.iter_lines():
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except Exception:
                    continue

                status = msg.get("status", "")
                total = msg.get("total")
                done = msg.get("completed")
                pct = 0.0
                if total and done:
                    try:
                        pct = (float(done) / float(total)) * 100.0
                    except Exception:
                        pct = 0.0

                if on_progress:
                    try:
                        on_progress(status, pct)
                    except Exception:
                        pass

                if status == "success":
                    return True
        return True
    except Exception as e:
        if on_progress:
            on_progress(f"error: {e}", 0.0)
        return False


# ─── Installer download / run ─────────────────────────────────────────────────

def _default_installer_path() -> Path:
    base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    d = Path(base) / "Clicky" / "downloads"
    d.mkdir(parents=True, exist_ok=True)
    return d / "OllamaSetup.exe"


def download_ollama_installer(
    dest: Optional[Path] = None,
    on_progress: Optional[Callable[[float], None]] = None,
) -> Path:
    """Download the official Ollama installer. Returns the local path on success."""
    target = Path(dest) if dest else _default_installer_path()
    tmp = target.with_suffix(target.suffix + ".part")

    with httpx.stream("GET", OLLAMA_DOWNLOAD_URL, timeout=120.0, follow_redirects=True) as r:
        r.raise_for_status()
        total = int(r.headers.get("content-length", "0"))
        downloaded = 0
        with open(tmp, "wb") as f:
            for chunk in r.iter_bytes(chunk_size=64 * 1024):
                f.write(chunk)
                downloaded += len(chunk)
                if on_progress and total:
                    try:
                        on_progress((downloaded / total) * 100.0)
                    except Exception:
                        pass

    tmp.replace(target)
    return target


def run_ollama_installer(path: Path, silent: bool = False) -> int:
    """
    Launch the Ollama installer. Returns the process exit code.

    If silent=True we use Ollama's silent install flag (/SILENT). The official
    Ollama installer is an Inno Setup wizard so it accepts the standard flags.
    """
    args: List[str] = [str(path)]
    if silent:
        args.append("/SILENT")
    proc = subprocess.run(args, shell=False)
    return proc.returncode


def wait_for_ollama_server(timeout: float = 60.0, poll_interval: float = 1.0) -> bool:
    """Block until the Ollama server is reachable, or timeout."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        if is_ollama_running():
            return True
        time.sleep(poll_interval)
    return False


# ─── CLI usage: `python -m ai.ollama_bootstrap status|install|pull <model>` ───

def _cli():
    args = sys.argv[1:]
    if not args:
        print("Usage: python -m ai.ollama_bootstrap [status|install|pull <model>|diag]")
        return

    cmd = args[0].lower()

    if cmd == "status":
        print(f"Ollama binary on PATH:  {is_ollama_installed()}")
        print(f"Ollama server running:  {is_ollama_running()}")
        if is_ollama_running():
            models = list_installed_models()
            print(f"Installed models ({len(models)}):")
            for m in models:
                print(f"  • {m}")
        return

    if cmd == "install":
        print("Downloading Ollama installer…")
        p = download_ollama_installer(on_progress=lambda pct: print(f"  {pct:.0f}%", end="\r"))
        print(f"\nDownloaded to {p}")
        print("Launching installer (you'll see a UAC prompt)…")
        rc = run_ollama_installer(p)
        print(f"Installer exited with code {rc}")
        print("Waiting for Ollama to come online…")
        if wait_for_ollama_server(timeout=60):
            print("Ollama is running.")
        else:
            print("Timed out waiting for Ollama. Reboot or start it from the Start menu.")
        return

    if cmd == "pull":
        if len(args) < 2:
            print("pull needs a model name, e.g.:  python -m ai.ollama_bootstrap pull llama3.2:3b")
            return
        name = args[1]
        print(f"Pulling {name}…")
        ok = pull_model(name, on_progress=lambda s, p: print(f"  {s} {p:.0f}%", end="\r"))
        print()
        print("Done." if ok else "Pull failed.")
        return

    if cmd == "diag":
        print("─── Clicky Ollama diagnostics ───")
        print(f"Configured host:          {cfg.ollama_host}")
        print(f"Configured text model:    {cfg.ollama_text_model}")
        print(f"Configured vision model:  {cfg.ollama_vision_model}")
        print(f"Binary on PATH:           {is_ollama_installed()}")
        print(f"Server reachable:         {is_ollama_running()}")
        if is_ollama_running():
            models = list_installed_models()
            print(f"Installed models:         {models or '(none)'}")
            print(f"Text model present:       {is_model_installed(cfg.ollama_text_model)}")
            print(f"Vision model present:     {is_model_installed(cfg.ollama_vision_model)}")
        return

    print(f"Unknown command: {cmd}")


if __name__ == "__main__":
    _cli()
