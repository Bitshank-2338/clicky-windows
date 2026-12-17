# Clicky Windows issue review, 17 December 2026

This review covers the fixes included in [Clicky 1.7.3](https://github.com/Bitshank-2338/clicky-windows/releases/tag/v1.7.3).

| GitHub report | Behavior in this checkout | Verification and limits |
| --- | --- | --- |
| [#31 Startup and connection failures](https://github.com/Bitshank-2338/clicky-windows/issues/31) | The browser bridge retries an occupied port in the background. Local Ollama startup runs off the request loop. Faster Whisper checks the cache before downloading. | Tested a real port conflict and recovery. Simulated Ollama startup and an unavailable model download. A permanently occupied port still prevents browser control. |
| [#28 Silent voice replies](https://github.com/Bitshank-2338/clicky-windows/issues/28) | If OpenAI or ElevenLabs synthesis fails, Clicky tries Windows speech. It avoids repeating a reply after playback has started. | Simulated synthesis and playback failures. Speaker output on the reporter's system remains unverified. |
| [#27 Custom chat server](https://github.com/Bitshank-2338/clicky-windows/issues/27) | API Keys accepts a base URL, model ID and separate optional credential. Official OpenAI speech stays on the official endpoint. | Tested dialog validation, key reset and SDK requests against a mock transport. Check the server's streaming and image support before using screen prompts. |
| [#26 Mixed display scaling](https://github.com/Bitshank-2338/clicky-windows/issues/26) | The existing per-display overlay renders in each screen's own coordinate system. | Tested 100% and 125% rendering offscreen and ran the native Windows overlay check. A physical two-screen reproduction remains outstanding. |
| [#20 Shortcut cleanup](https://github.com/Bitshank-2338/clicky-windows/issues/20) | Each shortcut releases its own hook. Failed replacement keeps the previous binding. | Tested repeat start and stop, held-key release, registration retry and Esc ownership with simulated hooks. |

Previously closed reports reviewed for context included #24, #21, #15, #6, #5, #4, #3, #2 and #1.
