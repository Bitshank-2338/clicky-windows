import asyncio
import json
import os
import pathlib
import shutil

import aiohttp
import pytest


def test_malformed_model_requests_fail_as_validation_errors_not_ui_exceptions():
    from browser_bridge import BrowserBridge, validate_request
    epoch = '12345678-1234-1234-1234-123456789012'
    bridge = BrowserBridge()
    for operation in ([], {}, None, 7, True):
        with pytest.raises(ValueError):
            validate_request(operation, {})
        with pytest.raises(ValueError):
            bridge.describe_request({'operation': operation})
    for key in ([], {}, None, 7, True):
        request = {'operation': 'press', 'tabId': 7, 'epoch': epoch, 'ref': 0, 'key': key}
        with pytest.raises(ValueError):
            bridge.describe_request(request)
    for amount in (float('nan'), float('inf'), float('-inf')):
        with pytest.raises(ValueError):
            validate_request('scroll', {'tabId': 7, 'epoch': epoch, 'amount': amount})


def test_compact_observation_keeps_relevant_original_ref_and_valid_bounded_json():
    import json
    from browser_bridge import compact_browser_result
    elements = [{'ref': i, 'label': 'Ordinary button ' + str(i), 'role': 'button',
                 'fingerprint': 'unused' * 1000} for i in range(150)]
    elements[-1]['label'] = 'Export report'
    result = {'done': True, 'snapshot': {'tabId': 7, 'epoch': 'current', 'title': 'Fixture',
        'url': 'https://example.test/', 'text': 'page content ' * 10000, 'elements': elements}}
    compact = compact_browser_result(result, 'Export the report')
    encoded = json.dumps(compact, ensure_ascii=False)
    assert len(encoded) <= 6000
    decoded = json.loads(encoded)
    assert decoded['done']
    assert decoded['snapshot']['epoch'] == 'current'
    assert decoded['snapshot']['elements'][0]['ref'] == 149
    assert 'fingerprint' not in encoded
    assert len(decoded['snapshot']['elements']) <= 16
    elements[-1]['label'] = 'OK'
    assert compact_browser_result(result, 'Click OK')['snapshot']['elements'][0]['ref'] == 149
    long_value = 'option-id-' * 20
    result['snapshot']['elements'] = [{'ref': 42, 'role': 'select', 'label': 'Choice',
                                      'options': [{'label': 'Long identifier', 'value': long_value}]}]
    assert compact_browser_result(result)['snapshot']['elements'][0]['options'][0]['value'] == long_value
    assert compact_browser_result([{'id': 7, 'title': 'Fixture', 'url': 'https://example.test/'}])['tabs'][0]['id'] == 7


def test_browser_review_uses_observed_page_and_control_and_refuses_old_preview():
    from browser_bridge import BrowserBridge
    bridge = BrowserBridge()
    epoch = '12345678-1234-1234-1234-123456789012'
    bridge._snapshots[7] = {'tabId': 7, 'epoch': epoch, 'title': 'Fixture',
        'url': 'http://127.0.0.1/fixture', 'elements': [{'ref': 2, 'label': 'Save', 'role': 'button'}]}
    request = {'operation': 'click', 'tabId': 7, 'epoch': epoch, 'ref': 2}
    preview = bridge.describe_request(request)
    assert 'Fixture' in preview and 'http://127.0.0.1/fixture' in preview and 'Save' in preview
    assert 'epoch' not in preview and 'tabId' not in preview
    request['epoch'] = '12345678-1234-1234-1234-123456789013'
    with pytest.raises(ValueError, match='changed'):
        bridge.describe_request(request)
    bridge.cancel_all()
    assert not bridge._snapshots


def test_browser_request_schema_is_strict_and_zero_ids_are_valid():
    from browser_bridge import validate_request
    assert validate_request("snapshot", {}) == {}
    assert validate_request("click", {"tabId": 0, "epoch": "12345678-1234-1234-1234-123456789012", "ref": 0})["ref"] == 0
    with pytest.raises(ValueError):
        validate_request("click", {"tabId": 0, "epoch": "12345678-1234-1234-1234-123456789012", "ref": 0, "url": "https://bad"})
    with pytest.raises(ValueError):
        validate_request("fill", {"tabId": True, "epoch": "12345678-1234-1234-1234-123456789012", "ref": 0, "text": "ok"})
    with pytest.raises(ValueError):
        validate_request("open", {"url": "file:///secret"})


def test_upload_grants_snapshot_approved_bytes_and_are_one_use():
    from browser_bridge import BrowserBridge
    root = pathlib.Path.cwd() / ("browser-upload-" + os.urandom(6).hex())
    root.mkdir()
    file_path = root / "chosen.txt"
    approved = b"user selected bytes"
    file_path.write_bytes(approved)
    bridge = BrowserBridge()
    backup = root.with_name(root.name + "-original")
    target = root.with_name(root.name + "-target")
    try:
        token = bridge.grant_upload([file_path])
        assert len(token) == 64
        staging = bridge._upload_grants[token]["directory"]
        staged_file = pathlib.Path(bridge._upload_grants[token]["paths"][0])
        assert staged_file.name == file_path.name
        assert staged_file.read_bytes() == approved
        assert str(file_path.resolve()) not in bridge._upload_grants[token]["paths"]
        with pytest.raises(ValueError):
            bridge.grant_upload(["relative.txt"])
        with pytest.raises(ValueError):
            bridge.grant_upload([root])
        root.rename(backup)
        target.mkdir()
        (target / file_path.name).write_bytes(b"replacement bytes")
        try:
            os.symlink(target, root, target_is_directory=True)
        except OSError:
            root.mkdir()
            (root / file_path.name).write_bytes(b"replacement bytes")
        async def consume_once():
            class Socket:
                closed = False
                def __init__(self): self.sent = []
                async def send_json(self, message): self.sent.append(message)
            socket = bridge.socket = Socket()
            task = asyncio.create_task(bridge.command("upload", tabId=0, epoch="12345678-1234-1234-1234-123456789012", ref=0, file_grant=token))
            while not socket.sent:
                await asyncio.sleep(0)
            request = socket.sent[0]
            sent_file = pathlib.Path(request["paths"][0])
            assert sent_file.name == file_path.name
            assert sent_file.read_bytes() == approved
            assert str(file_path) not in request["paths"]
            assert "file_grant" not in request
            bridge.pending[request["id"]].set_result({"id": request["id"], "result": {"done": True}})
            await task
            assert staging.exists()
            await asyncio.sleep(0.02)
            assert sent_file.read_bytes() == approved  # delayed page-side reads still work
            with pytest.raises(ValueError):
                await bridge.command("upload", tabId=0, epoch="12345678-1234-1234-1234-123456789012", ref=0, file_grant=token)
        asyncio.run(consume_once())
        assert bridge.clear_uploads() == ()
        assert not staging.exists()
    finally:
        if root.is_symlink():
            root.unlink(missing_ok=True)
        else:
            shutil.rmtree(root, ignore_errors=True)
        shutil.rmtree(backup, ignore_errors=True)
        shutil.rmtree(target, ignore_errors=True)
        bridge.cancel_all()


def test_browser_bridge_rejects_unknown_reply_and_cancels_pending_on_disconnect():
    from browser_bridge import BrowserBridge, pairing_token
    async def scenario():
        bridge = BrowserBridge()
        source_root = pathlib.Path.cwd() / ("browser-disconnect-" + os.urandom(6).hex())
        source_root.mkdir()
        source = source_root / "disconnect.txt"
        source.write_text("approved", encoding="utf-8")
        grant = bridge.grant_upload([source])
        staged_dir = bridge._upload_grants[grant]["directory"]
        origin = "chrome-extension://abcdefghijklmnopabcdefghijklmnop"
        from storage import set_credential
        set_credential("browser_extension_origin", origin)
        await bridge.start(port=0)
        url = f"http://127.0.0.1:{bridge.port}/bridge"
        try:
            async with aiohttp.ClientSession() as client:
                ws = await client.ws_connect(url, headers={"Origin": origin})
                await ws.send_json({"token": pairing_token()})
                assert (await ws.receive_json())["connected"] is True
                upload_task = asyncio.create_task(bridge.command("upload", tabId=0,
                    epoch="12345678-1234-1234-1234-123456789012", ref=0, file_grant=grant))
                upload_request = await ws.receive_json()
                attached_path = pathlib.Path(upload_request["paths"][0])
                await ws.send_json({"id": upload_request["id"], "result": {"done": True}})
                await upload_task
                assert attached_path.exists() and attached_path.read_text(encoding="utf-8") == "approved"
                task = asyncio.create_task(bridge.command("snapshot"))
                request = await ws.receive_json()
                await ws.send_json({"id": "f" * 32, "result": "reserved id"})
                assert not task.done()
                await ws.close()
                with pytest.raises(ConnectionError):
                    await task
                for _ in range(100):
                    if not staged_dir.exists():
                        break
                    await asyncio.sleep(0.01)
                assert not staged_dir.exists()
        finally:
            await bridge.close()
            shutil.rmtree(source_root, ignore_errors=True)
    asyncio.run(scenario())


def test_bridge_timeout_and_cancel_do_not_replay_requests():
    from browser_bridge import BrowserBridge
    async def scenario():
        bridge = BrowserBridge()
        class Socket:
            closed = False
            def __init__(self): self.sent = []
            async def send_json(self, message): self.sent.append(message)
        socket = bridge.socket = Socket()
        task = asyncio.create_task(bridge.command("snapshot"))
        while not socket.sent:
            await asyncio.sleep(0)
        assert len(socket.sent) == 1
        bridge.cancel_all()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert len(socket.sent) == 1
        assert bridge.pending == {}
    asyncio.run(scenario())


def test_upload_snapshots_are_removed_on_expiry_timeout_and_cancel(monkeypatch):
    import browser_bridge
    from browser_bridge import BrowserBridge

    source_root = pathlib.Path.cwd() / ("browser-cleanup-" + os.urandom(6).hex())
    source_root.mkdir()
    source = source_root / "approved.txt"
    source.write_bytes(b"approved")
    bridge = BrowserBridge()
    monkeypatch.setattr(browser_bridge, "UPLOAD_GRANT_SECONDS", 0.05)

    expired = bridge.grant_upload([source])
    expired_dir = bridge._upload_grants[expired]["directory"]
    async def wait_for_expiry():
        await asyncio.sleep(0.12)
    asyncio.run(wait_for_expiry())
    assert expired not in bridge._upload_grants
    assert not expired_dir.exists()

    monkeypatch.setattr(browser_bridge, "UPLOAD_GRANT_SECONDS", 120)
    token = bridge.grant_upload([source])
    timeout_dir = bridge._upload_grants[token]["directory"]
    class Socket:
        closed = False
        def __init__(self): self.sent = []
        async def send_json(self, message): self.sent.append(message)

    original_wait_for = browser_bridge.asyncio.wait_for
    async def short_wait(awaitable, timeout):
        return await original_wait_for(awaitable, 0.001)
    monkeypatch.setattr(browser_bridge.asyncio, "wait_for", short_wait)
    async def time_out():
        bridge.socket = Socket()
        with pytest.raises(asyncio.TimeoutError):
            await bridge.command("upload", tabId=0, epoch="12345678-1234-1234-1234-123456789012", ref=0, file_grant=token)
    asyncio.run(time_out())
    assert timeout_dir.exists()  # the request was dispatched; its attachment outcome is uncertain
    bridge.clear_uploads()
    assert not timeout_dir.exists()

    monkeypatch.setattr(browser_bridge.asyncio, "wait_for", original_wait_for)
    token = bridge.grant_upload([source])
    cancel_dir = bridge._upload_grants[token]["directory"]
    async def cancel_request():
        bridge.socket = Socket()
        task = asyncio.create_task(bridge.command("upload", tabId=0, epoch="12345678-1234-1234-1234-123456789012", ref=0, file_grant=token))
        while not bridge.socket.sent:
            await asyncio.sleep(0)
        bridge.cancel_all()
        with pytest.raises(asyncio.CancelledError):
            await task
    asyncio.run(cancel_request())
    assert cancel_dir.exists()
    bridge.clear_uploads()
    assert not cancel_dir.exists()

    unused = bridge.grant_upload([source])
    unused_dir = bridge._upload_grants[unused]["directory"]
    async def cancel_before_send():
        bridge.socket = Socket()
        lock = bridge._locks.setdefault(0, asyncio.Lock())
        await lock.acquire()
        task = asyncio.create_task(bridge.command("upload", tabId=0, epoch="12345678-1234-1234-1234-123456789012", ref=0, file_grant=unused))
        await asyncio.sleep(0)
        bridge.cancel_all()
        lock.release()
        with pytest.raises(asyncio.CancelledError):
            await task
    asyncio.run(cancel_before_send())
    assert not unused_dir.exists()
    bridge.cancel_all()
    shutil.rmtree(source_root, ignore_errors=True)


def test_attached_upload_storage_is_bounded_and_cleanup_refuses_outside_paths(monkeypatch):
    import browser_bridge
    from browser_bridge import BrowserBridge

    source_root = pathlib.Path.cwd() / ("browser-safe-cleanup-" + os.urandom(6).hex())
    source_root.mkdir()
    source = source_root / "approved.txt"
    source.write_bytes(b"approved")
    outside = source_root / "keep.txt"
    outside.write_bytes(b"must survive")
    bridge = BrowserBridge()
    monkeypatch.setattr(browser_bridge, "MAX_STAGED_UPLOAD_BYTES", 10)
    try:
        token = bridge.grant_upload([source])
        staged_dir = bridge._upload_grants[token]["directory"]
        with pytest.raises(ValueError, match="200 MB staging limit"):
            bridge.grant_upload([source])
        assert outside.read_bytes() == b"must survive"
        bridge._upload_grants[token]["directory"] = outside
        errors = bridge.clear_uploads()
        assert errors and "keep.txt" not in "".join(errors)
        assert outside.read_bytes() == b"must survive"
        assert bridge.upload_cleanup_errors == errors
    finally:
        bridge.clear_uploads()
        bridge._remove_upload_directory(staged_dir)
        shutil.rmtree(source_root, ignore_errors=True)


def test_cancel_all_prevents_waiting_tab_action_from_being_sent():
    from browser_bridge import BrowserBridge
    async def scenario():
        bridge = BrowserBridge()
        class Socket:
            closed = False
            def __init__(self): self.sent = []
            async def send_json(self, message): self.sent.append(message)
        socket = bridge.socket = Socket()
        lock = bridge._locks.setdefault(0, asyncio.Lock())
        await lock.acquire()
        task = asyncio.create_task(bridge.command("click", tabId=0, epoch="12345678-1234-1234-1234-123456789012", ref=0))
        await asyncio.sleep(0)
        assert not bridge.pending
        bridge.cancel_all()
        lock.release()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert socket.sent == []
        assert bridge.pending == {}
    asyncio.run(scenario())


def test_disconnect_then_reconnect_never_sends_queued_request_to_new_socket():
    from browser_bridge import BrowserBridge, pairing_token
    from storage import set_credential
    async def scenario():
        origin = "chrome-extension://abcdefghijklmnopabcdefghijklmnop"
        set_credential("browser_extension_origin", origin)
        bridge = BrowserBridge()
        await bridge.start(port=0)
        url = f"http://127.0.0.1:{bridge.port}/bridge"
        lock = bridge._locks.setdefault(0, asyncio.Lock())
        try:
            async with aiohttp.ClientSession() as client:
                first = await client.ws_connect(url, headers={"Origin": origin})
                await first.send_json({"token": pairing_token()})
                assert (await first.receive_json())["connected"]
                await lock.acquire()
                task = asyncio.create_task(bridge.command("snapshot", tabId=0))
                await asyncio.sleep(0)
                await first.close()
                for _ in range(100):
                    if bridge.socket is None:
                        break
                    await asyncio.sleep(0.01)
                second = await client.ws_connect(url, headers={"Origin": origin})
                await second.send_json({"token": pairing_token()})
                assert (await second.receive_json())["connected"]
                lock.release()
                with pytest.raises(asyncio.CancelledError):
                    await task
                with pytest.raises(asyncio.TimeoutError):
                    await asyncio.wait_for(second.receive(), 0.1)
                await second.close()
        finally:
            if lock.locked():
                lock.release()
            await bridge.close()
    asyncio.run(scenario())
