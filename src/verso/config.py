"""User configuration.

Precedence for API keys: environment variable, then the config file.
The config file never needs to hold a key; env vars are the recommended path.
"""

from __future__ import annotations

import json
import os
import sys
import tomllib
from pathlib import Path

from pydantic import BaseModel, model_validator

PROVIDERS = ("anthropic", "openai", "ollama")

# Each provider keeps its own model id so switching providers never sends an
# Anthropic model name to OpenAI (or vice versa).
MODEL_FIELDS: dict[str, str] = {
    "anthropic": "anthropic_model",
    "openai": "openai_model",
    "ollama": "ollama_model",
}


class Config(BaseModel):
    provider: str = "anthropic"
    # Legacy single-model key. Migrated into the configured provider's own
    # field on load, so existing config files keep working.
    model: str | None = None
    anthropic_model: str | None = None
    openai_model: str | None = None
    # Maximum output tokens a single request may ask for. Callers budget their
    # own request length and clamp it to this value.
    max_tokens: int = 8192
    # Sampling temperature. None keeps each provider's own default.
    temperature: float | None = None
    words_per_chapter: int = 1500
    ollama_host: str = "http://127.0.0.1:11434"
    ollama_model: str | None = None
    # Explicit context window for Ollama. None derives one that fits the
    # prompt plus the requested output.
    ollama_num_ctx: int | None = None
    anthropic_api_key: str | None = None
    openai_api_key: str | None = None

    @model_validator(mode="before")
    @classmethod
    def _migrate_legacy_model(cls, data: object) -> object:
        if not isinstance(data, dict):
            return data
        legacy = data.get("model")
        if not legacy:
            return data
        provider = str(data.get("provider") or "anthropic").strip().lower()
        field = MODEL_FIELDS.get(provider)
        if field:
            return {**data, field: data.get(field) or legacy, "model": None}
        return data


def model_for(config: Config, provider: str) -> str | None:
    """The model id configured for a provider, with the legacy fallback."""
    field = MODEL_FIELDS.get(provider.strip().lower())
    if field is None:
        return config.model
    return getattr(config, field) or config.model


def config_dir() -> Path:
    override = os.environ.get("VERSO_CONFIG_DIR")
    if override:
        return Path(override).expanduser()
    if os.name == "nt" and (appdata := os.environ.get("APPDATA")):
        return Path(appdata) / "verso"
    return Path.home() / ".config" / "verso"


def config_path() -> Path:
    return config_dir() / "config.toml"


_WARNED_CONFIG_ERRORS: set[Path] = set()


def load_config() -> Config:
    path = config_path()
    if not path.is_file():
        return Config()
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        if path not in _WARNED_CONFIG_ERRORS:
            _WARNED_CONFIG_ERRORS.add(path)
            print(
                f"Warning: could not read {path}: {exc}. Using defaults.",
                file=sys.stderr,
            )
        return Config()
    return Config.model_validate(data)


def save_config(config: Config) -> Path:
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = ["# Verso configuration. See `verso config show`.", ""]
    for name, value in config.model_dump().items():
        if value is None:
            continue
        lines.append(f"{name} = {_toml_value(value)}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    if os.name != "nt":
        # The file can hold API keys; keep it private to the current user.
        try:
            path.chmod(0o600)
        except OSError:
            pass
    return path


def _toml_value(value: object) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    # json.dumps produces a valid TOML basic string for our flat values.
    return json.dumps(str(value))


def anthropic_api_key(config: Config) -> str | None:
    return os.environ.get("ANTHROPIC_API_KEY") or config.anthropic_api_key


def openai_api_key(config: Config) -> str | None:
    return os.environ.get("OPENAI_API_KEY") or config.openai_api_key
