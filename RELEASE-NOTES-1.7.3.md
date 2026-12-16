# Clicky 1.7.3 for Windows

Download Setup-Clicky.exe for Windows 10 or 11 x64. The installer is unsigned. Compare its SHA-256 hash with SHA256SUMS.txt before running it.

## Changes

- The cursor companion now renders separately on each monitor to prevent drift when Windows scaling differs (#26).
- Clicky can use your own OpenAI-compatible chat server (#27). Under API Keys, enter its base URL, exact model ID and optional server key. Move any third-party key from OPENAI_API_KEY to OPENAI_CUSTOM_API_KEY. Official OpenAI speech uses the official key.
- OpenAI and ElevenLabs voice synthesis can fall back to Windows speech (#28). The installer preserves microphone audio without the experimental noise filter. Floating speech captions are gone.
- A busy browser port retries in the background. Local Ollama startup no longer blocks the request loop, and cached Faster Whisper models load offline (#31).
- Changing the talk shortcut keeps Esc and unrelated keyboard hooks working (#20).
- Sketch adds on-screen drawing tools. Drive checks desktop controls before acting on reviewed plans. Browser Link users should reload the bundled extension and pair it again.

## Verification

The regression suite covers simulated mixed-DPI displays, provider failures and shortcut changes. Physical monitor layouts, speaker configurations and third-party server compatibility can vary. If a problem persists, please include the version, Windows settings and steps to reproduce in your report. Never include API keys.
