"""Small Windows focus helpers shared by dictation and Drive."""
import ctypes
import os
from ctypes import wintypes


def foreground():
    user = ctypes.WinDLL("user32", use_last_error=True)
    user.GetForegroundWindow.restype = wintypes.HWND
    user.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    hwnd = user.GetForegroundWindow()
    pid = wintypes.DWORD()
    user.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    text = ctypes.create_unicode_buffer(4096)
    user.GetWindowTextW(hwnd, text, len(text))
    rect = wintypes.RECT()
    user.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user.GetWindowRect(hwnd, ctypes.byref(rect))
    return {"hwnd": hwnd, "pid": pid.value, "title": text.value,
            "point": ((rect.left + rect.right) // 2, (rect.top + rect.bottom) // 2)}


def restore(context):
    user = ctypes.WinDLL("user32", use_last_error=True)
    user.IsWindow.argtypes = [wintypes.HWND]
    user.SetForegroundWindow.argtypes = [wintypes.HWND]
    if not user.IsWindow(context["hwnd"]):
        raise OSError("The original window is no longer open")
    user.SetForegroundWindow(context["hwnd"])
    if foreground()["hwnd"] != context["hwnd"]:
        raise OSError("Select the original app and try again; Windows did not allow focus to change")


def query_target(previous):
    """Return the current app, restoring it from Clicky's composer when needed."""
    current = foreground()
    if current.get('pid') == os.getpid():
        if not previous or not previous.get('hwnd') or previous.get('pid') == os.getpid():
            raise OSError('Select the app you want Clicky to use, then ask again.')
        restore(previous)
        current = foreground()
        if (current.get('hwnd'), current.get('pid')) != (previous.get('hwnd'), previous.get('pid')):
            raise OSError('The target app changed. Select it and ask again.')
    return current


def focused_control_identity():
    """Return UIA identity and edit-safety properties for the focused control."""
    import uiautomation as auto

    control = auto.GetFocusedControl()
    if control is None:
        raise RuntimeError("No focused UI Automation control")
    runtime_id = tuple(control.GetRuntimeId())
    if not runtime_id:
        raise RuntimeError("The focused control has no stable UI Automation identity")
    try:
        readonly = bool(control.GetValuePattern().IsReadOnly)
    except Exception:
        # Many DocumentControl editors do not expose ValuePattern. Preserve
        # their normal keyboard input path when read-only state is unavailable.
        readonly = False
    return {
        "runtime_id": runtime_id,
        "type": control.ControlTypeName,
        "password": bool(control.GetPropertyValue(30019)),
        "enabled": bool(control.GetPropertyValue(30010)),
        "readonly": readonly,
    }


def capture_dictation_target():
    """Snapshot the foreground window and focused UIA field on this thread."""
    context = foreground()
    try:
        import uiautomation as auto
        with auto.UIAutomationInitializerInThread():
            field = focused_control_identity()
        current = foreground()
        if (current.get("hwnd") != context.get("hwnd")
                or current.get("pid") != context.get("pid")):
            raise RuntimeError("The foreground window changed while capturing the focused field")
        context["field"] = field
    except Exception as exc:
        # Recording can still proceed; insertion will fail closed to copy UI.
        context["field_error"] = str(exc)
    return context


def verify_dictation_target(context, is_sensitive):
    """Fail closed unless the original window and exact editable field remain focused."""
    current = foreground()
    if (current.get("hwnd") != context.get("hwnd")
            or current.get("pid") != context.get("pid")
            or is_sensitive(current.get("title", ""))):
        raise ValueError("The destination changed or may be private")
    expected = context.get("field")
    if not expected or context.get("field_error"):
        raise ValueError("The original focused field could not be verified")
    if (expected.get("type") not in {"EditControl", "DocumentControl"}
            or expected.get("password") or not expected.get("enabled")
            or expected.get("readonly")):
        raise ValueError("The original focused field is not safe for dictation")
    import uiautomation as auto
    with auto.UIAutomationInitializerInThread():
        field = focused_control_identity()
    if (field["runtime_id"] != tuple(expected.get("runtime_id", ()))
            or field["type"] != expected.get("type")
            or field["type"] not in {"EditControl", "DocumentControl"}
            or field["password"] or not field["enabled"] or field["readonly"]):
        raise ValueError("The original editable field is no longer focused")
    # UIA calls can yield while another app takes focus. Check again immediately
    # before keyboard input is sent by the caller.
    current = foreground()
    if (current.get("hwnd") != context.get("hwnd")
            or current.get("pid") != context.get("pid")
            or is_sensitive(current.get("title", ""))):
        raise ValueError("The destination changed or may be private")
    return True


class DictationStopped(ValueError):
    def __init__(self, cause, remaining):
        super().__init__(str(cause))
        self.remaining = remaining


def type_dictation(text, context, is_sensitive, keyboard, cancelled):
    """Recheck the original field before every injected character."""
    for index, character in enumerate(text):
        try:
            if cancelled():
                raise ValueError("Dictation was stopped")
            verify_dictation_target(context, is_sensitive)
            keyboard.type(character)
        except Exception as exc:
            raise DictationStopped(exc, text[index:]) from exc
