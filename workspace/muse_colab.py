"""Manage the Windows bridge and discover an existing Firefox Colab runtime."""

from __future__ import annotations

import base64
import ctypes
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from ctypes import wintypes
from pathlib import Path
from queue import Empty, Queue
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, Request, build_opener

from muse_dsh import ALIAS, parse_launch_url, prepare_dsh
from muse_transport import Bridge, HOST, OPENCODE_KEY, PORT, Relay, WORKFLOW

ROOT = Path(__file__).resolve().parents[1]
COLAB_EXE = ROOT / "venv" / "Scripts" / "colab.exe"
APP_DIR = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "MuseColab"
NOTEBOOK_URL = ""
RENDEZVOUS = "muse-manual-ready.json"
STATUS_FILE = "status.json"
OPENCODE_CONFIG = Path.home() / ".config" / "opencode" / "opencode.json"
RECONNECT_GRACE_SECONDS = 600
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
SESSION_PATTERN = re.compile(r"^\[([^\]]+)\]\s+([^\s|]+)\s+\|\s+Hardware:", re.MULTILINE)
ENDPOINT_PATTERN = re.compile(r"[a-zA-Z0-9._-]{1,256}")
LOOPBACK = build_opener(ProxyHandler({}))


class Cancelled(Exception):
    pass


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def write_json(path: Path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        json.dump(value, stream, indent=2, ensure_ascii=False)
        stream.write("\n")
    try:
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def sync_opencode_context(context: int, config_path: Path = OPENCODE_CONFIG) -> bool:
    """Keep OpenCode's colab-muse limit matched to the live GPU context (T4/L4/A100)."""
    if not isinstance(context, int) or context < 4096 or not config_path.is_file():
        return False
    try:
        cfg = read_json(config_path)
        model = cfg["provider"]["colab-muse"]["models"][ALIAS]
        if not isinstance(model, dict):
            return False
        limit = model.setdefault("limit", {})
        target_output = min(8192, max(2048, context // 4))
        if limit.get("context") == context and limit.get("output") == target_output:
            return False
        limit["context"] = context
        limit["output"] = target_output
        write_json(config_path, cfg)
        return True
    except (OSError, ValueError, KeyError, TypeError):
        return False


def validate_settings(notebook_url: str) -> dict:
    notebook_url = notebook_url.strip() or NOTEBOOK_URL
    parts = urlsplit(notebook_url)
    if (parts.scheme != "https" or parts.netloc != "colab.research.google.com"
            or not re.fullmatch(r"/(?:drive|github|notebooks)/[^/].*", parts.path)
            or re.search(r"[\s\x00-\x1f]", notebook_url)):
        raise ValueError("Enter a valid HTTPS Colab notebook URL.")
    return {"notebook_url": notebook_url}


def firefox_path() -> Path:
    candidate = shutil.which("firefox.exe")
    if candidate:
        return Path(candidate)
    for key in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
        if directory := os.environ.get(key):
            executable = Path(directory) / "Mozilla Firefox" / "firefox.exe"
            if executable.is_file():
                return executable
    raise RuntimeError("Mozilla Firefox was not found.")


def open_firefox(executable: Path, url: str):
    subprocess.Popen([str(executable), "-new-tab", url], close_fds=True, creationflags=CREATE_NO_WINDOW)


def open_t3():
    """Bring forward the existing desktop app. Start it only if there is no instance."""
    folder = Path(os.environ["LOCALAPPDATA"]) / "Programs" / "t3code"
    user = ctypes.WinDLL("user32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    user.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
    user.SetForegroundWindow.argtypes = (wintypes.HWND,)
    user.IsIconic.argtypes = (wintypes.HWND,)
    user.IsWindowVisible.argtypes = (wintypes.HWND,)
    user.ShowWindowAsync.argtypes = (wintypes.HWND, ctypes.c_int)
    kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel.QueryFullProcessImageNameW.argtypes = (
        wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)
    )
    callback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user.EnumWindows.argtypes = (callback, wintypes.LPARAM)
    windows = []

    @callback
    def find_window(handle, _):
        if not user.IsWindowVisible(handle):
            return True
        pid = wintypes.DWORD()
        user.GetWindowThreadProcessId(handle, ctypes.byref(pid))
        process = kernel.OpenProcess(0x1000, False, pid)
        if process:
            try:
                buffer = ctypes.create_unicode_buffer(32768)
                length = wintypes.DWORD(len(buffer))
                if kernel.QueryFullProcessImageNameW(process, 0, buffer, ctypes.byref(length)):
                    path = Path(buffer.value)
                    if path.name.lower() in {"t3 code.exe", "t3 code (beta).exe"}:
                        windows.append(handle)
            finally:
                kernel.CloseHandle(process)
        return not windows

    user.EnumWindows(find_window, 0)
    if windows:
        if user.IsIconic(windows[0]):
            user.ShowWindowAsync(windows[0], 9)
        if not user.SetForegroundWindow(windows[0]):
            raise RuntimeError("Windows kept T3 Code in the background. Select its taskbar button.")
        return
    for name in ("T3 Code.exe", "T3 Code (Beta).exe"):
        executable = folder / name
        if executable.is_file():
            subprocess.Popen([str(executable)], close_fds=True)
            return
    raise RuntimeError("The T3 Code desktop app could not be found.")


def stop_owned_process(process):
    if process is None or process.poll() is not None:
        return
    if os.name == "nt":
        try:
            subprocess.run(["taskkill.exe", "/PID", str(process.pid), "/T", "/F"],
                           capture_output=True, timeout=10, creationflags=CREATE_NO_WINDOW)
        except (OSError, subprocess.TimeoutExpired):
            pass
    if process.poll() is None:
        process.kill()
    process.wait(timeout=5)


def discover_manifests():
    """Read a single private, known filename through Colab CLI's runtime connection."""
    from colab_cli import contents
    from colab_cli.common import State
    from colab_cli.state import SessionState
    from requests import RequestException

    contents.REQUEST_TIMEOUT = (3, 5)
    discovered = []
    for assignment in State().client.list_assignments():
        endpoint = assignment.endpoint
        if not ENDPOINT_PATTERN.fullmatch(endpoint):
            continue
        info = assignment.runtime_proxy_info
        session = SessionState(name="muse-discovery", endpoint=endpoint, url=info.url, token=info.token)
        client = contents.ContentsClient(session)
        result = None
        for candidate in (f"content/{RENDEZVOUS}", RENDEZVOUS):
            try:
                result = client.list_dir(candidate)
                break
            except (FileNotFoundError, RequestException, ValueError):
                continue
        if not isinstance(result, dict):
            continue
        try:
            value = result.get("content")
            if not isinstance(value, str) or len(value) > 8192:
                continue
            if result.get("format") == "base64":
                value = base64.b64decode(value)
            elif result.get("format") != "text":
                continue
            manifest = json.loads(value)
            if isinstance(manifest, dict) and manifest.get("workflow") == WORKFLOW:
                discovered.append({"endpoint": endpoint, "manifest": manifest})
        except (ValueError, OSError):
            continue
    return discovered


class ColabCLI:
    def __init__(self, app_dir: Path):
        self.base = [str(COLAB_EXE), "--config", str(app_dir / "colab-sessions.json")]
        self.environment = os.environ | {
            "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1", "NO_COLOR": "1",
            "COLAB_CLI_REQUEST_TIMEOUT": "12", "COLAB_CLI_ASSIGN_RETRIES": "0",
        }

    def run(self, argv, timeout=25):
        return subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace",
                              env=self.environment, timeout=timeout, creationflags=CREATE_NO_WINDOW)

    def call(self, arguments):
        return self.run([*self.base, *arguments])

    def quota(self):
        result = self.call(["usage"])
        balance = re.search(r"^Current balance:\s*([\d.]+) compute units", result.stdout, re.M)
        count = re.search(r"^Active assignments:\s*(\d+)\s*$", result.stdout, re.M)
        if result.returncode or not balance or not count:
            raise RuntimeError("Colab quota is unavailable. Check account sign-in and retry.")
        return float(balance[1]), int(count[1])

    def assignments(self):
        result = self.call(["sessions"])
        endpoints = [endpoint for _, endpoint in SESSION_PATTERN.findall(result.stdout)
                     if ENDPOINT_PATTERN.fullmatch(endpoint)]
        if result.returncode or (not endpoints and "No active sessions found on server." not in result.stdout):
            raise RuntimeError("Colab didn't return a verifiable runtime list.")
        return endpoints

    def discover(self):
        result = self.run([str(COLAB_EXE.with_name("python.exe")), "-B", __file__, "--discover"], 25)
        if result.returncode:
            return []
        try:
            return json.loads(result.stdout)
        except ValueError:
            return []


class Lifecycle:
    def __init__(self, notify, app_dir: Path = APP_DIR):
        self.notify = notify
        self.directory = app_dir
        self.directory.mkdir(parents=True, exist_ok=True)
        self.journal = app_dir / "owned-run.json"
        self.status_path = app_dir / STATUS_FILE
        self.cli = ColabCLI(app_dir)
        self.relay = self.bridge = self.harness = self.chat_url = self.browser = None
        self.cancel = threading.Event()
        self.hard_stop = False
        self.harness_requested = threading.Event()
        self.pairing = Queue(maxsize=1)
        self._last_meta = {}

    def request_stop(self, *, hard=True):
        self.hard_stop |= hard
        self.cancel.set()

    def request_harness(self):
        self.harness_requested.set()

    def submit_pairing(self, address):
        parts = urlsplit(address.strip())
        if parts.path not in ("", "/") or parts.query:
            raise ValueError("Enter the tunnel origin or the notebook's pairing link.")
        origin = f"{parts.scheme}://{parts.netloc}"
        if not re.fullmatch(r"https://[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.trycloudflare\.com", origin):
            raise ValueError("Enter a valid HTTPS trycloudflare.com tunnel URL.")
        relay = None
        if parts.fragment:
            match = re.fullmatch(r"muse=([a-f0-9]{32})\.([A-Za-z0-9_-]{32,128})", parts.fragment)
            if not match:
                raise ValueError("The notebook's pairing link is incomplete.")
            relay = Relay(dict(version=1, workflow=WORKFLOW, origin=origin, run_id=match[1],
                               bearer=match[2]), match[1])
        try:
            self.pairing.get_nowait()
        except Empty:
            pass
        self.pairing.put_nowait((origin, relay))

    def wait(self, seconds=0):
        if self.cancel.wait(seconds):
            raise Cancelled()

    def set_state(self, state, detail="", **extra):
        payload = {"state": state, "detail": detail, **extra}
        self.write_status(state, detail, **extra)
        self.notify(payload)

    def write_status(self, state, detail="", **extra):
        """Persist non-secret telemetry so recovery tools don't need screenshots."""
        meta = self._last_meta
        vision = self.bridge.vision_enabled if self.bridge else None
        stripped = self.bridge.stripped_images if self.bridge else 0
        record = {
            "state": state,
            "detail": detail,
            "reconnecting": bool(extra.get("reconnecting")),
            "fallback": bool(extra.get("fallback")),
            "gpu": meta.get("gpu"),
            "quant": meta.get("quant"),
            "context": meta.get("context"),
            "tok_s": meta.get("tok_s"),
            "vision": vision,
            "stripped_images": stripped,
            "pid": os.getpid(),
            "updated_at": round(time.time(), 1),
        }
        try:
            write_json(self.status_path, record)
        except OSError:
            pass

    @staticmethod
    def safe_error(error):
        if isinstance(error, (RuntimeError, ValueError)):
            detail = str(error).splitlines()[0][:230] if str(error) else ""
            if detail and "https://" not in detail and "Bearer " not in detail:
                return detail
        return "Couldn't complete the Colab connection. Check Firefox and retry."

    def _discover_single(self, origin=None):
        """Return (endpoint, relay) if exactly one matching manifest is active."""
        try:
            entries = self.cli.discover()
        except subprocess.SubprocessError:
            return None, 0
        matches = []
        for entry in entries:
            try:
                manifest = entry["manifest"]
                relay = Relay(manifest, manifest["run_id"])
                if not origin or relay.origin == origin:
                    matches.append((entry["endpoint"], relay))
            except (KeyError, TypeError, ValueError):
                continue
        if len(matches) == 1:
            return matches[0], 1
        return None, len(matches)

    def _bind_bridge(self):
        try:
            self.bridge = Bridge()
        except OSError as error:
            raise RuntimeError(f"Port {PORT} is already in use. Close its app and retry ON.") from error

    def _verify_local_models(self):
        check = Request(f"http://{HOST}:{PORT}/v1/models", headers={"Authorization": f"Bearer {OPENCODE_KEY}"})
        with LOOPBACK.open(check, timeout=30) as response:
            models = json.loads(response.read(65536))
        if [model.get("id") for model in models.get("data", [])] != [ALIAS]:
            raise RuntimeError("The tunnel did not return the Muse model alias.")
        self.bridge.set_vision_from_models(models)

    def _run_connected(self):
        metadata = self.wait_ready()
        self._last_meta = metadata
        self.bridge.relay = self.relay
        self._verify_local_models()
        sync_opencode_context(metadata["context"])
        self.set_online(metadata, refresh=True)
        self.follow(metadata["context"])

    def startup_recover(self):
        """Re-attach to an already-live Muse Colab runtime on launcher startup; otherwise clean up."""
        failure = ""
        try:
            self.browser = firefox_path()
            match, _ = self._discover_single()
            if match:
                endpoint, relay = match
                try:
                    metadata = relay.health()
                except (OSError, ValueError):
                    metadata = None
                if metadata and metadata.get("stage") in ("ready", "loading"):
                    self.relay = relay
                    write_json(self.journal, {"endpoint": endpoint})
                    self._bind_bridge()
                    self._run_connected()
                    return
        except Cancelled:
            pass
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
            failure = self.safe_error(error)
        finally:
            self.stop(failure)

    def start(self, settings):
        failure = ""
        try:
            self.browser = firefox_path()
            self._bind_bridge()
            self.wait()
            # Reuse an already-running Colab Muse runtime instead of opening a duplicate tab.
            match, _ = self._discover_single()
            if match:
                endpoint, relay = match
                try:
                    metadata = relay.health()
                except (OSError, ValueError):
                    metadata = None
                if metadata and metadata.get("stage") in ("ready", "loading"):
                    self.relay = relay
                    write_json(self.journal, {"endpoint": endpoint})
                    self._run_connected()
                    return
            open_firefox(self.browser, settings["notebook_url"])
            self.set_state("Waiting for Colab", "In Firefox, click Connect and Run all.")
            self.find_relay()
            self._run_connected()
        except Cancelled:
            pass
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
            failure = self.safe_error(error)
        finally:
            self.stop(failure)

    def find_relay(self):
        origin, pasted = None, None
        while True:
            self.wait()
            try:
                origin, pasted = self.pairing.get_nowait()
            except Empty:
                pass
            if pasted:
                try:
                    pasted.health()
                except (OSError, ValueError):
                    self.set_state("Waiting for Colab", "Pairing link is unreachable. Checking Colab again.")
                else:
                    self.relay = pasted
                    return
            match, count = self._discover_single(origin)
            if match:
                endpoint, self.relay = match
                write_json(self.journal, {"endpoint": endpoint})
                return
            if count > 1:
                self.set_state("Waiting for Colab", "Multiple Muse runtimes found. Paste the intended tunnel URL.")
            elif origin:
                self.set_state("Waiting for Colab", "Waiting for private pairing details for that tunnel.")
            self.wait(3)

    def wait_ready(self):
        self.set_state("Loading Model", "Checking the Colab tunnel…")
        deadline = time.monotonic() + 1800
        while time.monotonic() < deadline:
            self.wait()
            try:
                metadata = self.relay.health()
            except OSError:
                self.wait(4)
                continue
            if metadata["stage"] == "ready":
                return metadata
            if metadata["stage"] != "loading":
                raise RuntimeError(metadata.get("error") or "Colab stopped loading Muse.")
            if metadata.get("gpu"):
                self.set_state("Loading Model", self.status_label(metadata), fallback=metadata.get("fallback_warning"))
            self.wait(4)
        raise RuntimeError("Muse didn't finish loading within 30 minutes.")

    @staticmethod
    def status_label(metadata):
        label = f"{metadata['gpu']} · {metadata['quant']}"
        if metadata.get("fallback_warning"):
            label += " · Low VRAM fallback"
        speed = metadata.get("tok_s")
        if type(speed) in {int, float} and math.isfinite(speed) and speed > 0:
            label += f" · {speed:.1f} tok/s"
        return label

    def set_online(self, metadata, **extra):
        self.set_state("Online", self.status_label(metadata), fallback=metadata.get("fallback_warning"), **extra)

    def follow(self, context):
        errors = 0
        first_error_at = None
        while True:
            if errors:
                delay = min(10, 4 + errors)
            else:
                delay = 1 if self.harness_requested.is_set() else 4
            self.wait(delay)
            if self.harness_requested.is_set():
                self.harness_requested.clear()
                try:
                    self.open_harness(context)
                except (OSError, RuntimeError, subprocess.SubprocessError):
                    self.notify({"backup_error": "DeepSeek Harness could not open. T3 Code is available."})
            try:
                metadata = self.relay.health()
            except (OSError, ValueError):
                now = time.monotonic()
                if first_error_at is None:
                    first_error_at = now
                errors += 1
                elapsed = int(now - first_error_at)
                # Periodically re-discover in case the Colab tunnel URL refreshed.
                if errors % 5 == 0:
                    match, _ = self._discover_single()
                    if match:
                        endpoint, refreshed = match
                        try:
                            refreshed_meta = refreshed.health()
                        except (OSError, ValueError):
                            refreshed_meta = None
                        if refreshed_meta and refreshed_meta.get("stage") == "ready":
                            self.relay = refreshed
                            self.bridge.relay = refreshed
                            write_json(self.journal, {"endpoint": endpoint})
                            self._last_meta = refreshed_meta
                            sync_opencode_context(refreshed_meta["context"])
                            errors = 0
                            first_error_at = None
                            self.set_online(refreshed_meta)
                            continue
                remaining = max(0, RECONNECT_GRACE_SECONDS - elapsed)
                self.set_state(
                    "Online",
                    f"Reconnecting to Colab tunnel… ({remaining}s left before disconnect)",
                    reconnecting=True,
                )
                if elapsed >= RECONNECT_GRACE_SECONDS:
                    raise RuntimeError("The Colab tunnel disconnected. Click ON to reconnect.")
                continue
            if metadata["stage"] != "ready":
                raise RuntimeError(metadata.get("error") or "Colab is no longer serving Muse.")
            errors = 0
            first_error_at = None
            self._last_meta = metadata
            self.set_online(metadata)

    def open_harness(self, context):
        if self.harness is not None and self.harness.poll() is None and self.chat_url:
            open_firefox(self.browser, self.chat_url)
            return
        argv, env = prepare_dsh(context, self.directory)
        self.harness = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                        stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                                        errors="replace", env=env, creationflags=CREATE_NO_WINDOW, cwd=ROOT)
        launch = Queue()

        def capture(process):
            with process.stdout:
                for line in process.stdout:
                    if url := parse_launch_url(line):
                        launch.put(url)

        threading.Thread(target=capture, args=(self.harness,), daemon=True).start()
        deadline = time.monotonic() + 40
        while self.harness.poll() is None and time.monotonic() < deadline:
            self.wait()
            try:
                self.chat_url = launch.get(timeout=0.3)
            except Empty:
                continue
            open_firefox(self.browser, self.chat_url)
            return
        stop_owned_process(self.harness)
        raise RuntimeError("DeepSeek Harness did not start.")

    def stop(self, failure=""):
        self.set_state("Shutting Down", "Releasing Colab and closing the local connection…")
        acknowledged = bool(self.relay and self.relay.shutdown())
        self.relay = self.chat_url = None
        errors = []
        if self.bridge:
            try:
                self.bridge.close()
                self.bridge = None
            except OSError as error:
                errors.append(error)
        if self.harness:
            try:
                stop_owned_process(self.harness)
                self.harness = None
            except (OSError, subprocess.SubprocessError) as error:
                errors.append(error)
        try:
            self.release(acknowledged)
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
            self.set_state("Shutting Down", self.safe_error(error), retry=True, refresh=True)
        else:
            if errors:
                self.set_state("Shutting Down", "Local cleanup failed. Click OFF to retry.", retry=True, refresh=True)
            else:
                self.set_state("Offline", failure, refresh=True)

    def release(self, acknowledged):
        owned = read_json(self.journal).get("endpoint") if self.journal.is_file() else None
        if not self.hard_stop and not owned:
            return
        if acknowledged:
            time.sleep(2)
        for _ in range(3):
            current = self.cli.assignments()
            targets = current if self.hard_stop else [endpoint for endpoint in current if endpoint == owned]
            if not targets and (not self.hard_stop or self.cli.quota()[1] == 0):
                self.journal.unlink(missing_ok=True)
                return
            for endpoint in targets:
                self.cli.call(["stop", "-s", endpoint])
            time.sleep(2)
        current = self.cli.assignments()
        if (self.hard_stop and (current or self.cli.quota()[1])) or (not self.hard_stop and owned in current):
            raise RuntimeError("Colab still has an active runtime. Click OFF to retry.")
        self.journal.unlink(missing_ok=True)


if __name__ == "__main__" and sys.argv[1:] == ["--discover"]:
    try:
        print(json.dumps(discover_manifests()))
    except Exception:
        sys.exit(1)
