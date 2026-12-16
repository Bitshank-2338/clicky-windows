# Clicky Browser Link

1. Keep Clicky running. Open **Settings → Connections → Browser**.
2. Open your Chromium browser's Extensions page, enable Developer mode, choose **Load unpacked**, and select this folder. For an existing install, reload the extension and accept its updated permissions.
3. Copy Clicky's pairing code into the extension popup and connect. The bridge runs on this PC only.
4. Return to your page and ask Clicky for a browser task. Review each proposed action. You can also request a snapshot in Connections and enter arguments from its result.

An element action uses the exact `tabId`, `epoch` and `ref` returned by the latest snapshot. After each action, use the new snapshot. Never reuse an old epoch. `select` takes `value`; `check` takes a boolean `checked`; `fill` takes single-line `text`. `press` supports Enter and Tab. Upload asks you to choose and review files inside Clicky; do not enter filesystem paths into a model request.

The debugger permission enables native key input and setting files on an approved file input. Attachment is limited to the action's tab and detached afterward. Browser policy or another debugger may prevent attachment. Sensitive fields, incognito tabs and internal browser pages are excluded. Pairing does not authorize actions by itself.

Stopping Clicky cancels pending waits and future steps. A browser action already dispatched may have taken effect; inspect the returned page before trying again. Clicky does not retry it automatically.
