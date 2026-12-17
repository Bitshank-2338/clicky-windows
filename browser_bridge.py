"""Paired loopback bridge to Clicky's Chromium extension."""
import asyncio
import json
import logging
import os
import pathlib
import re
import secrets
import shutil
import stat
import tempfile
import threading
import time
import uuid

from aiohttp import web, WSMsgType
from storage import credentials, data_dir, set_credential

PORT = 43129
MAX_REPLY = 1_000_000
MAX_UPLOAD_BYTES = 50 * 1024 * 1024
MAX_STAGED_UPLOAD_BYTES = 200 * 1024 * 1024
UPLOAD_GRANT_SECONDS = 120
_log = logging.getLogger(__name__)
_ORIGIN = re.compile(r"^chrome-extension://[a-p]{32}$")
_FIELDS = {
    "snapshot": {"tabId"}, "tabs": set(), "open": {"url"}, "back": {"tabId", "epoch"},
    "click": {"tabId", "epoch", "ref"}, "fill": {"tabId", "epoch", "ref", "text"},
    "press": {"tabId", "epoch", "ref", "key"}, "scroll": {"tabId", "epoch", "amount"},
    "extract": {"tabId", "epoch", "ref"}, "check": {"tabId", "epoch", "ref", "checked"},
    "select": {"tabId", "epoch", "ref", "value"}, "upload": {"tabId", "epoch", "ref", "file_grant"},
}
_REQUIRED = {name: fields for name, fields in _FIELDS.items()}
_REQUIRED["snapshot"] = set()
BROWSER_PROMPT = """Send one approved action at a time in a fenced `clicky-browser` JSON block, for example:
```clicky-browser
{\"operation\":\"snapshot\"}
```
Use `tabs` to choose among visible ordinary pages. `open` needs `url`; `snapshot` may take `tabId`; `back` needs `tabId,epoch`; `click` and `extract` need `tabId,epoch,ref`; `fill` also needs one-line `text` (max 2000 chars); `press` needs `key` (`Enter`, `Tab`, or `Escape`); `scroll` needs `amount` (within +/-1000); `check` needs boolean `checked`; `select` needs string `value` from that ref's listed options; `upload` needs `tabId,epoch,ref` only, then the user picks and confirms files in Clicky. Each approval is limited to 50 MB, with at most 200 MB staged or attached in total. Uploaded snapshots remain available until the paired browser disconnects or Clicky closes; clearing them early can break a page input still using a file. Use fresh refs from the latest snapshot, never guess coordinates or repeat a timed-out side effect; request a new snapshot if its outcome is uncertain. Action responses include a fresh snapshot for the next proposal. Never access passwords, authentication, payment, password-manager, security, incognito, or private-protocol pages."""


def compact_browser_result(result, query='', budget=6000):
    """Keep complete references and valid JSON within a small model's context."""
    if isinstance(result, list):
        tabs = [{key: value[:160] if isinstance(value, str) else value
                 for key, value in row.items() if key in {'id', 'title', 'url'}}
                for row in result[:16] if isinstance(row, dict)]
        return {'tabs': tabs}
    if not isinstance(result, dict):
        return {'text': str(result)[:1200]}
    source = result.get('snapshot', result)
    if not isinstance(source, dict) or 'epoch' not in source:
        return {key: value[:1200] if isinstance(value, str) else value
                for key, value in result.items() if key in {'done', 'text', 'checked'}}
    terms = set(re.findall(r'\w{2,}', query.casefold())) - {
        'the', 'this', 'that', 'please', 'click', 'browser', 'page', 'with', 'from',
        'to', 'on', 'at', 'an', 'of', 'is', 'it', 'me', 'do'}
    def score(element):
        label = str(element.get('label', '')).casefold()
        return sum((2 if term == label else 1) for term in terms if term in label)
    elements = sorted(source.get('elements', []), key=score, reverse=True)[:16]
    snapshot = {key: source[key] for key in ('tabId', 'epoch') if key in source}
    snapshot.update(title=str(source.get('title', ''))[:120], url=str(source.get('url', ''))[:512],
                    text=str(source.get('text', ''))[:1200], elements=[])
    for element in elements:
        row = {key: value[:96] if isinstance(value, str) else value
               for key, value in element.items() if key in {'ref', 'role', 'label', 'type', 'checked', 'disabled'}}
        if isinstance(element.get('options'), list):
            row['options'] = [{key: value if key == 'value' else value[:64] if isinstance(value, str) else value
                              for key, value in option.items() if key in {'label', 'value', 'selected'}}
                             for option in element['options'][:4]]
        snapshot['elements'].append(row)
    output = {'snapshot': snapshot} if 'snapshot' in result else snapshot
    if 'snapshot' in result:
        output.update({key: value[:1200] if isinstance(value, str) else value
                       for key, value in result.items() if key in {'done', 'text', 'checked'}})
    while len(json.dumps(output, ensure_ascii=False)) > budget and snapshot['elements']:
        snapshot['elements'].pop()
    if len(json.dumps(output, ensure_ascii=False)) > budget:
        snapshot['text'] = snapshot['text'][:400]
    return output


def pairing_token():
    token = credentials().get("browser_pairing")
    if not token:
        token = secrets.token_urlsafe(32)
        set_credential("browser_pairing", token)
    return token


def _is_reparse(info):
    return bool(getattr(info, "st_file_attributes", 0) & 0x400)


def _check_path_components(path):
    """Reject links/reparse points in the chosen path before and after opening."""
    current = pathlib.Path(path.anchor)
    for part in path.parts[1:]:
        current = current / part
        info = current.lstat()
        if current.is_symlink() or _is_reparse(info):
            raise ValueError("Upload files cannot use links or reparse points")


def _open_snapshot_source(path):
    if os.name != "nt":
        return path.open("rb")
    import ctypes
    import msvcrt
    from ctypes import wintypes

    create_file = ctypes.WinDLL("kernel32", use_last_error=True).CreateFileW
    create_file.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                            wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
    create_file.restype = wintypes.HANDLE
    # Open the leaf itself (not its reparse target) and deny new write/delete handles during the copy.
    handle = create_file(str(path), 0x80000000, 0x1, None, 3, 0x00200000 | 0x08000000, None)
    if handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        fd = msvcrt.open_osfhandle(int(handle), os.O_RDONLY | os.O_BINARY)
    except Exception:
        ctypes.WinDLL("kernel32", use_last_error=True).CloseHandle(handle)
        raise
    return os.fdopen(fd, "rb")


def _copy_upload_snapshot(source_path, destination, remaining_bytes):
    if not source_path.is_absolute() or len(source_path.drive) != 2 or source_path.drive[1] != ":":
        raise ValueError("Upload files must use absolute paths")
    try:
        _check_path_components(source_path)
        resolved = source_path.resolve(strict=True)
        _check_path_components(resolved)
    except OSError as exc:
        raise ValueError("Choose an existing regular file") from exc
    if not resolved.is_file():
        raise ValueError("Choose an existing regular file")
    private_parts = {"appdata", ".ssh", ".gnupg", "user data", "profiles", "login data", "windows", "system32"}
    parts = {part.casefold() for part in resolved.parts}
    if parts & private_parts or any(part.startswith("chrome") and part.endswith("profile") for part in parts):
        raise ValueError("That private or system file location is not allowed")

    try:
        with _open_snapshot_source(resolved) as stream, destination.open("xb") as staged:
            before = os.fstat(stream.fileno())
            if not stat.S_ISREG(before.st_mode) or _is_reparse(before):
                raise ValueError("Choose an existing regular file")
            if before.st_size > remaining_bytes:
                raise ValueError("Uploads are limited to 50 MB total")
            copied = 0
            while copied < before.st_size:
                chunk = stream.read(min(1024 * 1024, before.st_size - copied))
                if not chunk:
                    break
                staged.write(chunk)
                copied += len(chunk)
            if copied != before.st_size or stream.read(1):
                raise ValueError("The selected file changed while it was being approved")
            after = os.fstat(stream.fileno())
            if (before.st_size, before.st_mtime_ns, before.st_ino, before.st_dev) != (
                    after.st_size, after.st_mtime_ns, after.st_ino, after.st_dev):
                raise ValueError("The selected file changed while it was being approved")
        _check_path_components(source_path)
        current_path = source_path.resolve(strict=True)
        current = current_path.stat()
        if (current_path != resolved or current.st_size != before.st_size
                or current.st_mtime_ns != before.st_mtime_ns
                or current.st_ino != before.st_ino or current.st_dev != before.st_dev):
            raise ValueError("The selected file changed while it was being approved")
        return before.st_size
    except ValueError:
        destination.unlink(missing_ok=True)
        raise
    except OSError as exc:
        destination.unlink(missing_ok=True)
        raise ValueError("Could not safely snapshot the selected file") from exc


def validate_request(operation, arguments):
    if not isinstance(operation, str) or operation not in _FIELDS or not isinstance(arguments, dict):
        raise ValueError("Unknown browser operation")
    if set(arguments) - _FIELDS[operation]:
        raise ValueError("Unexpected browser argument")
    required = _REQUIRED[operation]
    if not required.issubset(arguments):
        raise ValueError("Missing browser argument")
    tab_id = arguments.get("tabId")
    if "tabId" in arguments and (type(tab_id) is not int or tab_id < 0):
        raise ValueError("Invalid browser tab")
    if "epoch" in arguments and (not isinstance(arguments["epoch"], str) or not re.fullmatch(r"[a-f0-9-]{36}", arguments["epoch"])):
        raise ValueError("Invalid page snapshot")
    if "ref" in arguments and (type(arguments["ref"]) is not int or not 0 <= arguments["ref"] < 150):
        raise ValueError("Invalid page reference")
    if operation == "open":
        from urllib.parse import urlsplit
        url = arguments["url"]
        if not isinstance(url, str) or len(url) > 2048 or urlsplit(url).scheme.lower() not in {"http", "https"} or not urlsplit(url).hostname:
            raise ValueError("Only http and https pages can be opened")
    elif operation == "fill":
        if not isinstance(arguments["text"], str) or len(arguments["text"]) > 2000 or any(c in arguments["text"] for c in "\r\n\0"):
            raise ValueError("Use at most 2000 characters on one line")
    elif operation == "press" and (not isinstance(arguments['key'], str) or arguments["key"] not in {"Enter", "Tab", "Escape"}):
        raise ValueError("Unsupported browser key")
    elif operation == "select" and (not isinstance(arguments["value"], str) or len(arguments["value"]) > 500):
        raise ValueError("Invalid option value")
    elif operation == "scroll" and (type(arguments["amount"]) not in {int, float} or not -1000 <= arguments["amount"] <= 1000):
        raise ValueError("Scroll is limited to 1000 pixels")
    elif operation == "check" and type(arguments["checked"]) is not bool:
        raise ValueError("Invalid checkbox state")
    elif operation == "upload" and (not isinstance(arguments["file_grant"], str) or len(arguments["file_grant"]) != 64):
        raise ValueError("Choose files in Clicky before uploading")
    return arguments


class BrowserBridge:
    def __init__(self):
        self.socket = None
        self.pending = {}
        self.runner = None
        self._locks = {}
        self._upload_grants = {}
        self._upload_lock = threading.RLock()
        self._grant_lock = threading.Lock()
        self._active_upload_dirs = {}
        self._retained_upload_dirs = {}
        self._upload_cleanup_errors = []
        self._generation = 0
        self._snapshots = {}

    def describe_request(self, request):
        """Render the actual observed destination, without exposing protocol refs."""
        if not isinstance(request, dict):
            raise ValueError('Use a browser request object')
        operation = request.get('operation')
        if not isinstance(operation, str) or operation not in _FIELDS:
            raise ValueError('Unknown browser operation')
        arguments = {key: value for key, value in request.items() if key != 'operation'}
        if operation == 'upload':
            if set(arguments) != {'tabId', 'epoch', 'ref'}:
                raise ValueError('Choose upload files in Clicky, not in the request')
            arguments['file_grant'] = '0' * 64  # Schema check only; never issued as a real grant.
        validate_request(operation, arguments)
        def one_line(value):
            return ' '.join(str(value).split())
        lines = ['Browser action: ' + operation.replace('_', ' ').capitalize()]
        if operation == 'open':
            lines.append('Address: ' + one_line(request.get('url', '')))
        elif 'epoch' in request or 'ref' in request:
            snapshot = self._snapshots.get(request.get('tabId'))
            if not snapshot or snapshot.get('epoch') != request.get('epoch'):
                raise ValueError('This page preview changed. Request a fresh snapshot first.')
            lines.extend(['Page: ' + one_line(snapshot.get('title', '')), 'Address: ' + one_line(snapshot.get('url', ''))])
            if 'ref' in request:
                element = next((e for e in snapshot.get('elements', []) if e.get('ref') == request['ref']), None)
                if element is None:
                    raise ValueError('The requested control is not in the current page preview.')
                lines.append('Control: ' + one_line(element.get('label') or element.get('role') or 'Unlabelled control'))
        for field, label in [('text', 'Text to enter'), ('key', 'Key'), ('value', 'Option'), ('checked', 'Checked'), ('amount', 'Scroll amount')]:
            if field in request:
                lines.append(label + ': ' + json.dumps(request[field], ensure_ascii=False))
        return '\n'.join(lines)

    def grant_upload(self, paths):
        """Snapshot explicitly picked bytes into a private, one-use grant."""
        with self._grant_lock:
            return self._grant_upload(paths)

    def _grant_upload(self, paths):
        if not isinstance(paths, (list, tuple)) or not 1 <= len(paths) <= 10:
            raise ValueError("Choose between one and ten files")
        self._purge_expired_uploads()
        root = data_dir() / "browser-uploads"
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        root_info = root.lstat()
        if root.is_symlink() or _is_reparse(root_info) or not root.is_dir():
            raise ValueError("Could not safely prepare approved uploads")
        staging = pathlib.Path(tempfile.mkdtemp(prefix="grant-", dir=root))
        staged_paths = []
        total_size = 0
        grant = None
        try:
            for index, raw in enumerate(paths):
                if not isinstance(raw, (str, os.PathLike)):
                    raise ValueError("Invalid upload file")
                path = pathlib.Path(raw)
                folder = staging / str(index)
                folder.mkdir()
                staged = folder / path.name
                total_size += _copy_upload_snapshot(path, staged, MAX_UPLOAD_BYTES - total_size)
                staged_paths.append(str(staged))
            grant = secrets.token_hex(32)
            record = {"expires": time.monotonic() + UPLOAD_GRANT_SECONDS,
                      "paths": tuple(staged_paths), "directory": staging, "size": total_size,
                      "timer": None, "dispatched": False}
            timer = threading.Timer(UPLOAD_GRANT_SECONDS, self._expire_upload_grant, (grant,))
            timer.daemon = True
            record["timer"] = timer
            with self._upload_lock:
                staged_bytes = sum(item["size"] for item in self._upload_grants.values())
                staged_bytes += sum(item["size"] for item in self._active_upload_dirs.values())
                staged_bytes += sum(item["size"] for item in self._retained_upload_dirs.values())
                if staged_bytes + total_size > MAX_STAGED_UPLOAD_BYTES:
                    raise ValueError("Pending or attached browser uploads reached the 200 MB staging limit; clear them after removing those page files.")
                self._upload_grants[grant] = record
            timer.start()
        except Exception:
            if grant is not None:
                with self._upload_lock:
                    self._upload_grants.pop(grant, None)
            self._remove_upload_directory(staging)
            raise
        return grant

    def _cleanup_upload_record(self, record):
        record["timer"].cancel()
        return self._remove_upload_directory(record["directory"])

    def _record_cleanup_error(self):
        message = "Could not remove a temporary browser upload snapshot; close Clicky to retry."
        if message not in self._upload_cleanup_errors:
            self._upload_cleanup_errors.append(message)
            del self._upload_cleanup_errors[:-10]
            _log.warning(message)

    def _remove_upload_directory(self, directory):
        """Remove only a verified direct child of the dedicated staging root."""
        try:
            root_path = data_dir() / "browser-uploads"
            root_info = root_path.lstat()
            if root_path.is_symlink() or _is_reparse(root_info) or not root_path.is_dir():
                raise OSError("staging root changed")
            root = root_path.resolve(strict=True)
            candidate = pathlib.Path(directory)
            if not candidate.is_absolute() or candidate.parent.resolve(strict=True) != root:
                raise OSError("staging path escaped its root")
            info = candidate.lstat()
            if candidate.is_symlink() or _is_reparse(info) or not stat.S_ISDIR(info.st_mode):
                raise OSError("staging path is not a regular directory")
            resolved = candidate.resolve(strict=True)
            if resolved.parent != root:
                raise OSError("staging path escaped its root")
            shutil.rmtree(resolved)
            return True
        except FileNotFoundError:
            candidate = pathlib.Path(directory)
            if candidate.exists() or candidate.is_symlink():
                self._record_cleanup_error()
                return False
            return True
        except (OSError, RuntimeError):
            self._record_cleanup_error()
            return False

    def _expire_upload_grant(self, token):
        with self._upload_lock:
            record = self._upload_grants.pop(token, None)
        if record:
            self._cleanup_upload_record(record)

    def _purge_expired_uploads(self):
        now = time.monotonic()
        with self._upload_lock:
            expired = [(token, record) for token, record in self._upload_grants.items()
                       if record["expires"] <= now]
            for token, _ in expired:
                self._upload_grants.pop(token, None)
        for _, record in expired:
            self._cleanup_upload_record(record)

    def _release_active_upload(self, directory):
        with self._upload_lock:
            record = self._active_upload_dirs.pop(directory, None)
        if record:
            self._cleanup_upload_record(record)

    def _retain_active_upload(self, directory):
        with self._upload_lock:
            record = self._active_upload_dirs.pop(directory, None)
            if record:
                self._retained_upload_dirs[directory] = record
        return record is not None

    @property
    def upload_cleanup_errors(self):
        return tuple(self._upload_cleanup_errors)

    def clear_uploads(self):
        """Explicitly remove pending and attached snapshots; attached page inputs may stop reading."""
        return self._clear_uploads()

    def _clear_uploads(self):
        with self._upload_lock:
            records = list(self._upload_grants.values()) + list(self._active_upload_dirs.values()) + list(self._retained_upload_dirs.values())
            self._upload_grants.clear()
            self._active_upload_dirs.clear()
            self._retained_upload_dirs.clear()
        errors = []
        for record in records:
            if not self._cleanup_upload_record(record):
                errors.append(self._upload_cleanup_errors[-1])
        return tuple(dict.fromkeys(errors))

    async def start(self, port=PORT):
        app = web.Application(client_max_size=MAX_REPLY)
        app.router.add_get('/bridge', self.connect)
        self.runner = web.AppRunner(app)
        await self.runner.setup()
        try:
            site = web.TCPSite(self.runner, '127.0.0.1', port)
            await site.start()
            self.port = site._server.sockets[0].getsockname()[1]
        except Exception:
            await self.runner.cleanup()
            self.runner = None
            raise

    async def connect(self, request):
        origin = request.headers.get('Origin', '')
        if not _ORIGIN.fullmatch(origin):
            raise web.HTTPForbidden(text='Use the paired Clicky extension')
        socket = web.WebSocketResponse(max_msg_size=MAX_REPLY, heartbeat=20)
        await socket.prepare(request)
        try:
            hello = await asyncio.wait_for(socket.receive_json(), timeout=5)
            if not isinstance(hello, dict) or set(hello) != {"token"} or not secrets.compare_digest(str(hello.get('token', '')), pairing_token()):
                await socket.close(code=1008, message=b'Pairing token rejected')
                return socket
            known_origin = credentials().get("browser_extension_origin")
            if known_origin and not secrets.compare_digest(known_origin, origin):
                await socket.close(code=1008, message=b'Extension origin rejected')
                return socket
            if self.socket and not self.socket.closed:
                await socket.close(code=1008, message=b'Another browser is connected')
                return socket
            if not known_origin:
                set_credential("browser_extension_origin", origin)
            self.socket = socket
            await socket.send_json({'connected': True})
            async for message in socket:
                if message.type != WSMsgType.TEXT:
                    continue
                try:
                    response = json.loads(message.data)
                except (ValueError, TypeError):
                    continue
                if not isinstance(response, dict) or set(response) - {"id", "result", "error"} or ("result" in response) == ("error" in response):
                    continue
                ident = response.get('id')
                if not isinstance(ident, str) or ident not in self.pending:
                    continue
                future = self.pending[ident]
                if not future.done():
                    future.set_result(response)
        except (ValueError, asyncio.TimeoutError):
            await socket.close(code=1008)
        finally:
            if self.socket is socket:
                self.socket = None
                self._generation += 1
                self._clear_uploads()
                self._snapshots.clear()
                for future in self.pending.values():
                    if not future.done():
                        future.set_exception(ConnectionError('Clicky browser disconnected'))
        return socket

    async def command(self, operation, **arguments):
        arguments = validate_request(operation, arguments)
        generation = self._generation
        if not self.socket or self.socket.closed:
            raise ConnectionError('Connect the Clicky browser extension first')
        lock = self._locks.setdefault(arguments.get("tabId", -1), asyncio.Lock())
        async with lock:
            if generation != self._generation:
                raise asyncio.CancelledError()
            if not self.socket or self.socket.closed:
                raise ConnectionError('Clicky browser disconnected')
            ident = uuid.uuid4().hex
            future = asyncio.get_running_loop().create_future()
            self.pending[ident] = future
            active_upload = None
            upload_dispatched = False
            upload_failed = False
            retain_upload = False
            try:
                request = {'id': ident, 'operation': operation, **arguments}
                if operation == "upload":
                    with self._upload_lock:
                        grant = self._upload_grants.pop(arguments["file_grant"], None)
                        if grant and grant["expires"] > time.monotonic():
                            grant["timer"].cancel()
                            active_upload = grant["directory"]
                            self._active_upload_dirs[active_upload] = grant
                    if not grant or grant["expires"] <= time.monotonic():
                        if grant:
                            self._cleanup_upload_record(grant)
                        raise ValueError("The file approval expired. Choose the files again.")
                    del request["file_grant"]
                    request["paths"] = list(grant["paths"])
                if generation != self._generation:
                    raise asyncio.CancelledError()
                await self.socket.send_json(request)
                if operation == "upload":
                    upload_dispatched = True
                    with self._upload_lock:
                        if active_upload in self._active_upload_dirs:
                            self._active_upload_dirs[active_upload]["dispatched"] = True
                response = await asyncio.wait_for(future, timeout=20)
                if response.get('error'):
                    upload_failed = operation == "upload"
                    raise RuntimeError(str(response['error'])[:500])
                result = response.get('result')
                if len(json.dumps(result, ensure_ascii=False).encode('utf-8')) > MAX_REPLY:
                    raise ValueError('Browser response was too large')
                if operation == "upload" and isinstance(result, dict) and result.get("done") is True:
                    retain_upload = True
                snapshot = result.get('snapshot', result) if isinstance(result, dict) else None
                if isinstance(snapshot, dict) and type(snapshot.get('tabId')) is int and isinstance(snapshot.get('epoch'), str):
                    self._snapshots[snapshot['tabId']] = snapshot
                return result
            finally:
                self.pending.pop(ident, None)
                if active_upload is not None:
                    if retain_upload or (upload_dispatched and not upload_failed):
                        self._retain_active_upload(active_upload)
                    else:
                        self._release_active_upload(active_upload)

    def cancel_all(self):
        self._generation += 1
        with self._upload_lock:
            pending = list(self._upload_grants.values())
            unused_active = []
            for directory, record in list(self._active_upload_dirs.items()):
                if record["dispatched"]:
                    self._retained_upload_dirs[directory] = self._active_upload_dirs.pop(directory)
                else:
                    unused_active.append(self._active_upload_dirs.pop(directory))
            self._upload_grants.clear()
        self._snapshots.clear()
        for future in self.pending.values():
            if not future.done():
                future.cancel()
        errors = []
        for record in pending + unused_active:
            if not self._cleanup_upload_record(record):
                errors.append(self._upload_cleanup_errors[-1])
        return tuple(dict.fromkeys(errors))

    async def stop(self):
        await self.close()

    async def close(self):
        self.cancel_all()
        if self.socket:
            await self.socket.close()
        self.clear_uploads()
        if self.runner:
            await self.runner.cleanup()
        return self.upload_cleanup_errors
