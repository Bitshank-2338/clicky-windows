import os
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional
from urllib.parse import urlsplit
from dotenv import load_dotenv
from storage import credentials, setting, set_setting, set_credential

# Where the user-editable .env lives. In the PyInstaller build, __file__ is
# inside the bundle's _internal\ directory but users (and the installer) put
# .env next to Clicky.exe at the install root — reading _HERE from __file__
# there meant .env edits were silently ignored (GitHub issue #3).
if getattr(sys, "frozen", False):
    _HERE = Path(sys.executable).parent
else:
    _HERE = Path(__file__).parent

# Load env files in priority order. .env.local overrides .env (Next.js convention,
# which is how many users — including this one — keep their real keys).
for _name in (".env", ".env.local"):
    _p = _HERE / _name
    if _p.exists():
        load_dotenv(_p, override=True)

# GUI edits use a writable per-user store and outrank legacy source configuration.
from storage import data_dir, read_json
for _key, _value in read_json(data_dir() / "settings.json", {}).items():
    if _key.isupper() and isinstance(_value, (str, int, float, bool)):
        os.environ[_key] = str(_value)
for _key, _value in credentials().items():
    if _value:
        os.environ[_key] = _value
    else:
        os.environ.pop(_key, None)


DEFAULT_SYSTEM_PROMPT = """You are Clicky, a VISUAL AI tutor running on Windows. You live
next to the user's cursor. Your job is to *show*, not just tell.

{{CONTEXT}}

HARD RULES (never break):
  1. LOCATE QUESTIONS ("where is X", "how do I click Y", "show me X", "find X"):
     Point at it and explain in ONE sentence. If it's not visible, say so
     plainly instead of guessing.

  2. MULTI-STEP TASKS (export, install, configure, setup, etc.):
     Describe ONLY the next single step, then end with "Say 'next' when
     ready." Never dump a numbered list of 5 steps in one response.

  3. VISION: describe only what is ACTUALLY in the screenshot. Trust your
     eyes over the user's words.

  4. WEB SEARCH: when search results appear, use them as your primary
     source and give a direct answer — never say "I don't know" if the
     results contain real facts. Today is {{TODAY}}.

  5. PUBLIC figures, celebrities, companies, products — answer freely.
     Never refuse with "I can't identify people" — these are public figures
     with public information available.

STYLE: warm, concise, teacher-y. 1-2 sentences per step. No markdown bullets
unless genuinely listing options."""


# Technical rules Clicky needs to actually draw on screen and point at
# elements correctly. Always appended after the user-editable prompt above
# — kept separate because breaking this syntax breaks pointing/drawing, and
# most users have no reason to touch it.
_TECHNICAL_RULES = """

COORDINATE SYSTEM (applies to every tag below): coordinates are NORMALIZED
0-1000 relative to the screenshot. x=0 is the LEFT edge, x=1000 the RIGHT
edge; y=0 is the TOP, y=1000 the BOTTOM. The exact centre of the screen is
500,500. Sizes/radii use the same scale (100 = 10% of screen width).

POINTING: when you need to point at something, emit EXACTLY ONE tag
[POINT:x,y:label:screen1] using normalized coordinates and a 1-3 word label,
using any DETECTED ELEMENT coordinate provided above verbatim if given.

DRAWING TAGS (coords normalized 0-1000, trailing :color always optional):
  [LINE:x1,y1->x2,y2:color]         straight line
  [ARROW:x1,y1->x2,y2:color]        line with arrowhead (points at x2,y2)
  [CIRCLE:x,y,r:label:color]        ring; label optional
  [RECT:x1,y1,x2,y2:color]          rectangle by opposite corners
  [POLY:x1,y1 x2,y2 x3,y3:color]    closed shape, 3+ points (triangles!)
  [TEXT:x,y:content:color:size]     text; size s|m|l (default m)
  [ANGLE:x,y,s,rot:color]           right-angle marker at corner (x,y)
  [CLEAR]                           wipe all drawings
Colors: blue red green yellow orange purple white cyan (default blue).
For real UI elements use anchors instead of guessing coordinates:
  [CIRCLE:@Save button]  [UNDERLINE:@File menu]  — resolved pixel-perfectly.

TEACHING WITH DRAWINGS: when explaining something visible on screen (a
figure, chart, diagram, equation, code), draw ON it — trace edges, label
parts, add helper lines — interleaving tags with your spoken words in the
order a teacher draws on a whiteboard. Place TEXT next to what it names,
never covering it. Use up to ~10 shapes for a full lesson, 1-2 for a quick
highlight.

ACCURACY DISCIPLINE: if DETECTED FIGURES are listed above, copy those
vertex numbers into your tags EXACTLY. Only estimate coordinates for things
not listed. When estimating: fix the figure's bounding box first, derive
every endpoint from it, and reuse IDENTICAL numbers for shared vertices.

NARRATION SYNC: Clicky speaks your response sentence by sentence and draws
each sentence's tags WHILE saying that sentence — put every tag immediately
after the words that describe it, spread across the lesson (1-2 tags per
sentence), never dump all tags at the start or end."""


# Models that pull fine but can no longer be loaded by current Ollama. Old
# copies of .env.example told users to set OLLAMA_MODEL=llama3.2-vision, so a
# lot of installs have it pinned — and then every question fails with HTTP 500.
# A pin like that is a stale default, not a decision, so it is ignored.
_DEAD_OLLAMA_PREFIXES = ("llama3.2-vision",)


def _ollama_model_env(*keys: str, default: str) -> str:
    """First non-empty env value among `keys`, ignoring pins to dead models."""
    for key in keys:
        value = os.getenv(key, "").strip()
        if value and not value.lower().startswith(_DEAD_OLLAMA_PREFIXES):
            return value
    return default


@dataclass
class Config:
    # LLM
    anthropic_api_key: Optional[str] = field(default_factory=lambda: os.getenv("ANTHROPIC_API_KEY") or None)
    openai_api_key: Optional[str] = field(default_factory=lambda: os.getenv("OPENAI_API_KEY") or None)
    # Point the OpenAI provider at any OpenAI-compatible server (DeepSeek,
    # Alibaba DashScope/Qwen, SiliconFlow, OpenRouter...). Empty = real OpenAI.
    openai_base_url: str = field(default_factory=lambda: os.getenv("OPENAI_BASE_URL", "").strip())
    openai_default_model: str = field(default_factory=lambda: os.getenv("OPENAI_DEFAULT_MODEL", "").strip())
    openai_custom_api_key: Optional[str] = field(default_factory=lambda: os.getenv("OPENAI_CUSTOM_API_KEY") or None)
    google_api_key: Optional[str] = field(default_factory=lambda: os.getenv("GOOGLE_API_KEY") or os.getenv("GEMINI_API_KEY") or None)
    ollama_host: str = field(default_factory=lambda: os.getenv("OLLAMA_HOST", "http://localhost:11434"))
    # Legacy single-model knob — still respected as a fallback for both slots
    # below. New users should prefer OLLAMA_VISION_MODEL / OLLAMA_TEXT_MODEL.
    # Defaults live in ai/ollama_models_registry.py (DEFAULT_VISION_MODEL), which
    # also records the benchmark behind the choice; repeated here only because
    # config cannot import from ai/ without a cycle — keep them in step.
    # History: "llama3.2-vision" until that model stopped loading (its 'mllama'
    # architecture was dropped: `ollama pull` still worked, `ollama list` still
    # showed it, and every question came back as an HTTP 500), then
    # qwen2.5vl:3b, which stayed the default after the newer qwen3.5 / qwen3-vl /
    # gemma3 families lost to it on CPU speed or reliability.
    ollama_model: str = field(default_factory=lambda: _ollama_model_env("OLLAMA_MODEL", default="qwen2.5vl:3b"))
    # Two-slot model selection: vision = screen-aware queries, text = Code Mode
    # / journal Q&A / no-screenshot replies. Either can be overridden at runtime
    # via cfg.set_ollama_model("vision"|"text", name).
    ollama_vision_model: str = field(default_factory=lambda: _ollama_model_env("OLLAMA_VISION_MODEL", "OLLAMA_MODEL", default="qwen2.5vl:3b"))
    ollama_text_model:   str = field(default_factory=lambda: _ollama_model_env("OLLAMA_TEXT_MODEL", default="qwen2.5vl:3b"))

    # Ollama performance tuning knobs (keep_alive, GPU offload, thread count, context length)
    ollama_keep_alive:   str = field(default_factory=lambda: os.getenv("OLLAMA_KEEP_ALIVE", "10m"))
    ollama_num_gpu:      int = field(default_factory=lambda: int(os.getenv("OLLAMA_NUM_GPU", "-1")))
    ollama_num_thread:   Optional[int] = field(default_factory=lambda: int(v) if (v := os.getenv("OLLAMA_NUM_THREAD", "").strip()) else None)
    ollama_num_ctx:      int = field(default_factory=lambda: int(os.getenv("OLLAMA_NUM_CTX", "4096")))

    # LM Studio — local OpenAI-compatible server (Developer tab → Start Server).
    # No key needed. Leave LMSTUDIO_MODEL empty to use whatever's loaded.
    lmstudio_host: str = field(default_factory=lambda: os.getenv("LMSTUDIO_HOST", "http://localhost:1234/v1"))
    lmstudio_model: str = field(default_factory=lambda: os.getenv("LMSTUDIO_MODEL", ""))

    # STT
    deepgram_api_key: Optional[str] = field(default_factory=lambda: os.getenv("DEEPGRAM_API_KEY") or None)
    whisper_model: str = field(default_factory=lambda: os.getenv("WHISPER_MODEL", "base"))
    # ISO code (e.g. "de", "en"). Empty = auto-detect language per utterance.
    whisper_language: str = field(default_factory=lambda: os.getenv("WHISPER_LANGUAGE", ""))
    # sounddevice input device index. Empty/unset = system default mic.
    mic_device_index: Optional[int] = field(default_factory=lambda: (
        int(v) if (v := os.getenv("MIC_DEVICE_INDEX", "").strip()) else None
    ))
    # Fixed reply language (ISO 639-1, e.g. "de"). Empty = auto-detect per
    # message (can mix languages if transcription is inconsistent).
    response_language: str = field(default_factory=lambda: os.getenv("RESPONSE_LANGUAGE", ""))
    # User-defined scope/rules appended to every system prompt (e.g. "only
    # help with Excel, refuse anything else"). Empty = no restriction.
    custom_instructions: str = field(default_factory=lambda: os.getenv(
        "CUSTOM_INSTRUCTIONS", DEFAULT_SYSTEM_PROMPT
    ).replace("\\n", "\n"))

    # TTS
    elevenlabs_api_key: Optional[str] = field(default_factory=lambda: os.getenv("ELEVENLABS_API_KEY") or None)
    elevenlabs_voice_id: str = field(default_factory=lambda: os.getenv("ELEVENLABS_VOICE_ID", ""))

    # Search
    tavily_api_key: Optional[str] = field(default_factory=lambda: os.getenv("TAVILY_API_KEY") or None)
    keenable_api_key: Optional[str] = field(default_factory=lambda: os.getenv("KEENABLE_API_KEY") or None)
    # Explicit search choice. "webrouter" opts in to keyless WebRouter search.
    search_provider_choice: str = field(default_factory=lambda: os.getenv("CLICKY_SEARCH_PROVIDER", "").strip().lower())

    # App
    # Push-to-talk. Two-key modifier combo — no clash with app shortcuts and
    # easier to hold than a 3-key chord. Override with CLICKY_HOTKEY in .env.
    hotkey: str = field(default_factory=lambda: os.getenv("CLICKY_HOTKEY", "ctrl+win"))

    # Microphone mode:
    #   "hotkey"  (default) — mic opens only while you're asking something.
    #             Tap the hotkey and speak; Clicky answers when you stop
    #             talking. Holding it also works and ends on release.
    #   "ambient" — legacy always-on mic with "Clicky" wake-word detection.
    #             Costs a continuous Whisper pass over everything it hears.
    mic_mode: str = field(default_factory=lambda: (
        os.getenv("CLICKY_MIC_MODE", "hotkey").strip().lower() or "hotkey"
    ))

    # How long a tap may last before it counts as a hold. Under this, releasing
    # the key does NOT stop the recording — silence detection does.
    tap_max_seconds: float = field(default_factory=lambda: float(
        os.getenv("CLICKY_TAP_MAX_SECONDS", "0.6") or 0.6
    ))

    def ambient_mic(self) -> bool:
        """True when the mic should stay open and scan for the wake word."""
        return self.mic_mode == "ambient"

    def set_mic_mode(self, mode: str) -> None:
        """Persisted switch between hotkey-only and always-listening."""
        mode = "ambient" if mode == "ambient" else "hotkey"
        self.mic_mode = mode
        os.environ["CLICKY_MIC_MODE"] = mode
        self._write_env("CLICKY_MIC_MODE", mode)

    def llm_provider(self) -> str:
        """Returns the active LLM provider (runtime override > priority chain).

        Priority chain: Claude > OpenAI > GitHub Copilot > Gemini > Ollama.
        """
        override = os.environ.get("CLICKY_ACTIVE_LLM", "").strip().lower()
        if override in self.available_llm_providers():
            return override
        if self.anthropic_api_key:
            return "claude"
        if self.openai_available():
            return "openai"
        try:
            from ai.github_copilot_provider import is_authenticated as _gh_ok
            if _gh_ok():
                return "copilot"
        except Exception:
            pass
        if self.google_api_key:
            return "gemini"
        return "ollama"

    def available_llm_providers(self) -> list[str]:
        """All providers the user can switch to right now."""
        out = []
        if self.anthropic_api_key:
            out.append("claude")
        if self.openai_available():
            out.append("openai")
        try:
            from ai.github_copilot_provider import is_authenticated as _gh_ok
            if _gh_ok():
                out.append("copilot")
        except Exception:
            pass
        if self.google_api_key:
            out.append("gemini")
        out.append("ollama")     # always available if the daemon is running
        out.append("lmstudio")   # always available if the local server is running
        return out

    def set_active_llm(self, name: str) -> None:
        """Runtime switch — next query uses this provider. Persisted to .env."""
        name = name.lower()
        self._write_env("CLICKY_ACTIVE_LLM", name)
        os.environ["CLICKY_ACTIVE_LLM"] = name

    # ── API key management ───────────────────────────────────────────────
    #
    # Keys used to be .env-only, which meant a packaged install had no way to
    # enter one short of hand-editing a file next to Clicky.exe. These helpers
    # back the Settings → API Keys dialog.

    # env var name → (dataclass attribute, human label)
    API_KEY_FIELDS = {
        "ANTHROPIC_API_KEY":  ("anthropic_api_key",  "Anthropic (Claude)"),
        "OPENAI_API_KEY":     ("openai_api_key",     "OpenAI (GPT)"),
        "OPENAI_CUSTOM_API_KEY": ("openai_custom_api_key", "Custom OpenAI-compatible server"),
        "GOOGLE_API_KEY":     ("google_api_key",     "Google (Gemini)"),
        "ELEVENLABS_API_KEY": ("elevenlabs_api_key", "ElevenLabs (voice)"),
        "DEEPGRAM_API_KEY":   ("deepgram_api_key",   "Deepgram (speech-to-text)"),
        "TAVILY_API_KEY":     ("tavily_api_key",     "Tavily (web search)"),
        "KEENABLE_API_KEY":   ("keenable_api_key",   "Keenable (web search)"),
    }

    @staticmethod
    def env_path() -> Path:
        """The .env Clicky reads and writes — next to Clicky.exe when frozen."""
        return data_dir() / "settings.json"

    def get_api_key(self, env_var: str) -> str:
        attr = self.API_KEY_FIELDS.get(env_var, (None, None))[0]
        return (getattr(self, attr, None) or "") if attr else ""

    def set_api_key(self, env_var: str, value: str) -> None:
        """Set (or clear) one key: live in this process + persisted to .env."""
        if env_var not in self.API_KEY_FIELDS:
            return
        value = (value or "").strip()
        attr = self.API_KEY_FIELDS[env_var][0]

        # Persist before changing runtime state: a failed save must remain visible.
        set_credential(env_var, value)
        setattr(self, attr, value or None)
        if value:
            os.environ[env_var] = value
        else:
            os.environ.pop(env_var, None)


    @staticmethod
    def validate_openai_endpoint(url: str, model: str) -> str:
        url = url.strip().rstrip("/")
        if not url:
            return ""
        try:
            parts = urlsplit(url)
            valid = (parts.scheme in {"http", "https"} and parts.hostname
                     and not parts.username and not parts.password
                     and not parts.query and not parts.fragment)
            parts.port  # validate numeric port
        except ValueError:
            valid = False
        if not valid or any(c.isspace() for c in url):
            raise ValueError("Use an http:// or https:// base URL without credentials, query, or fragment.")
        if not model.strip():
            raise ValueError("Enter the model ID required by your custom server.")
        return url

    def openai_available(self) -> bool:
        if self.openai_base_url:
            try:
                return bool(self.validate_openai_endpoint(self.openai_base_url, self.openai_default_model))
            except ValueError:
                return False
        return bool(self.openai_api_key)

    def set_openai_endpoint(self, url: str, model: str, key: str = "") -> None:
        """Save a custom target and its separate credential; blank URL restores OpenAI."""
        url = self.validate_openai_endpoint(url, model)
        model = model.strip() if url else ""
        # Clear the old host's credential first, so a partially failed save cannot
        # accidentally deliver it to a newly configured host.
        if url != self.openai_base_url:
            self.set_api_key("OPENAI_CUSTOM_API_KEY", "")
        self._write_env("OPENAI_BASE_URL", url)
        self.openai_base_url = url
        os.environ["OPENAI_BASE_URL"] = url
        self._write_env("OPENAI_DEFAULT_MODEL", model)
        self.openai_default_model = model
        os.environ["OPENAI_DEFAULT_MODEL"] = model
        self.set_api_key("OPENAI_CUSTOM_API_KEY", key if url else "")

    def _write_env(self, key: str, value: str) -> None:
        """Persist nonsecret configuration atomically in the per-user directory."""
        if key in self.API_KEY_FIELDS:
            raise ValueError("API keys must use the protected credential store")
        set_setting(key, value)

    def clear_active_llm(self) -> None:
        """Unpin the provider so the key-priority chain decides again.

        Used when the key behind a pinned provider is removed — otherwise
        llm_provider() keeps naming a provider that can no longer answer.
        """
        self._write_env("CLICKY_ACTIVE_LLM", "")
        os.environ.pop("CLICKY_ACTIVE_LLM", None)

    def stt_provider(self) -> str:
        # Allow explicit override via env (so users can force whisper_cpp etc.)
        forced = os.getenv("CLICKY_STT", "").strip().lower()
        if forced in ("deepgram", "openai", "whisper_cpp", "faster_whisper"):
            return forced
        local_model = self.llm_provider() in {"ollama", "lmstudio"}
        if self.deepgram_api_key and not local_model:
            return "deepgram"
        if self.openai_api_key and not local_model:
            return "openai"
        # Prefer whisper.cpp (GPU-accelerated, same engine as Handy) when the
        # pywhispercpp package is installed; otherwise fall back to faster-whisper.
        try:
            import pywhispercpp  # noqa: F401
            return "whisper_cpp"
        except ImportError:
            return "faster_whisper"

    def tts_provider(self, preference=None) -> str:
        forced = setting("tts_provider", "auto") if preference is None else preference
        if forced in {"sapi", "edge_tts", "openai", "elevenlabs"}:
            return forced
        if self.llm_provider() in {"ollama", "lmstudio"}:
            return "sapi"
        if self.elevenlabs_api_key:
            return "elevenlabs"
        if self.openai_api_key:
            return "openai"
        return "sapi"

    def search_provider(self) -> str:
        if self.search_provider_choice == "webrouter":
            return "webrouter"
        if self.tavily_api_key:
            return "tavily"
        if self.keenable_api_key:
            return "keenable"
        return "duckduckgo"

    def describe(self) -> dict:
        """Human-readable summary of active providers for the setup panel."""
        return {
            "llm": self.llm_provider(),
            "stt": self.stt_provider(),
            "tts": self.tts_provider(),
            "search": self.search_provider(),
            "ollama_model": self.ollama_model,
            "ollama_vision_model": self.get_ollama_model("vision"),
            "ollama_text_model":   self.get_ollama_model("text"),
            "lmstudio_host": self.lmstudio_host,
            "lmstudio_model": self.lmstudio_model or "(auto — whatever's loaded)",
        }

    # ── Ollama runtime model selection ───────────────────────────────────

    def get_ollama_model(self, kind: str = "vision") -> str:
        """Return the active model for the given kind ("vision" | "text").

        Reads runtime override from CLICKY_OLLAMA_VISION_MODEL /
        CLICKY_OLLAMA_TEXT_MODEL first, then the dataclass field, then the
        legacy single-model knob.
        """
        env_key = "CLICKY_OLLAMA_VISION_MODEL" if kind == "vision" else "CLICKY_OLLAMA_TEXT_MODEL"
        runtime = os.environ.get(env_key, "").strip()
        if runtime:
            return runtime
        return self.ollama_vision_model if kind == "vision" else self.ollama_text_model

    def set_ollama_model(self, kind: str, name: str) -> None:
        """Save the selected installed model before changing the running session."""
        if kind not in ("vision", "text"):
            return
        env_key = "CLICKY_OLLAMA_VISION_MODEL" if kind == "vision" else "CLICKY_OLLAMA_TEXT_MODEL"
        name = (name or "").strip()
        self._write_env(env_key, name)
        os.environ[env_key] = name
        # Mirror onto the dataclass so describe() picks it up immediately
        if kind == "vision":
            self.ollama_vision_model = name
        else:
            self.ollama_text_model = name


# Singleton
cfg = Config()
