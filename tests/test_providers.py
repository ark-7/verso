import types

import pytest

import verso.providers.ollama as ollama
from verso.config import Config, save_config
from verso.providers import get_provider
from verso.providers.base import GenerationRequest, ProviderError
from verso.providers.ollama import (
    OllamaProvider,
    _describe_http_error,
    _is_cloud_model,
    list_cloud_models,
    list_local_models,
)

AUTH_ERROR = (
    "Could not resolve authentication method. Expected one of api_key, auth_token, "
    "or credentials to be set. Or for the `Authorization` header to be explicitly "
    "omitted"
)


class _BrokenStream:
    def __init__(self, error):
        self.error = error

    def __enter__(self):
        raise self.error

    def __exit__(self, *exc_info):
        return False


class _BrokenMessages:
    def __init__(self, error):
        self.error = error

    def stream(self, **kwargs):
        return _BrokenStream(self.error)


class _BrokenClient:
    def __init__(self, error):
        self.messages = _BrokenMessages(error)


def _provider(error):
    pytest.importorskip("anthropic")
    from verso.providers.anthropic import AnthropicProvider

    provider = AnthropicProvider(config=Config())
    provider._client = _BrokenClient(error)
    return provider


def test_anthropic_missing_credentials_is_explained(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_AUTH_TOKEN", raising=False)
    provider = _provider(TypeError(AUTH_ERROR))

    with pytest.raises(ProviderError, match="ANTHROPIC_API_KEY"):
        list(provider.stream(GenerationRequest(prompt="Once upon a time.")))


def test_other_type_errors_are_not_masked():
    provider = _provider(TypeError("unexpected keyword argument 'nope'"))

    with pytest.raises(TypeError, match="unexpected keyword"):
        list(provider.stream(GenerationRequest(prompt="Once upon a time.")))


def test_openai_streams_chunks_and_sends_expected_params(monkeypatch):
    pytest.importorskip("openai")
    from verso.providers.openai import OpenAIProvider

    calls = {}

    class _Completions:
        def create(self, **kwargs):
            calls.update(kwargs)

            def chunks():
                yield types.SimpleNamespace(
                    choices=[
                        types.SimpleNamespace(
                            delta=types.SimpleNamespace(content="Once ")
                        )
                    ]
                )
                yield types.SimpleNamespace(
                    choices=[
                        types.SimpleNamespace(
                            delta=types.SimpleNamespace(content="upon")
                        )
                    ]
                )
                yield types.SimpleNamespace(choices=[])

            return chunks()

    class _Client:
        def __init__(self):
            self.chat = types.SimpleNamespace(completions=_Completions())

    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    provider = OpenAIProvider(config=Config(openai_api_key="test-key"))
    provider._client = _Client()

    text = provider.complete(
        GenerationRequest(
            prompt="Go.", system="You write.", max_tokens=64
        )
    )

    assert text == "Once upon"
    assert calls["model"] == provider.model
    assert calls["max_completion_tokens"] == 64
    assert calls["stream"] is True
    assert calls["messages"] == [
        {"role": "system", "content": "You write."},
        {"role": "user", "content": "Go."},
    ]


def test_openai_missing_key_is_explained(monkeypatch):
    pytest.importorskip("openai")
    from verso.providers.openai import OpenAIProvider

    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    with pytest.raises(ProviderError, match="OPENAI_API_KEY"):
        OpenAIProvider(config=Config())


def test_anthropic_streams_and_marks_the_system_prompt_as_cached(monkeypatch):
    pytest.importorskip("anthropic")
    from verso.providers.anthropic import AnthropicProvider

    calls = {}

    class _Stream:
        def __enter__(self):
            return self

        def __exit__(self, *exc_info):
            return False

        @property
        def text_stream(self):
            return iter(["Once ", "upon"])

    class _Messages:
        def stream(self, **kwargs):
            calls.update(kwargs)
            return _Stream()

    class _Client:
        messages = _Messages()

    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    provider = AnthropicProvider(config=Config(anthropic_api_key="test-key"))
    provider._client = _Client()

    text = provider.complete(
        GenerationRequest(
            prompt="Go.",
            system="You write.",
            max_tokens=64,
            model="claude-test",
        )
    )

    assert text == "Once upon"
    assert calls["model"] == "claude-test"
    assert calls["max_tokens"] == 64
    assert calls["messages"] == [{"role": "user", "content": "Go."}]
    assert calls["system"] == [
        {
            "type": "text",
            "text": "You write.",
            "cache_control": {"type": "ephemeral"},
        }
    ]


def test_ollama_uses_an_installed_model_when_none_is_configured(monkeypatch):
    monkeypatch.setattr(
        OllamaProvider, "_installed_models", lambda self: ["gemma4:e4b"]
    )

    assert OllamaProvider().model == "gemma4:e4b"


def test_ollama_falls_back_to_its_default_when_unreachable(monkeypatch):
    monkeypatch.setattr(OllamaProvider, "_installed_models", lambda self: None)

    assert OllamaProvider().model == "llama3.1"


def test_ollama_explains_an_uninstalled_configured_model(monkeypatch):
    monkeypatch.setattr(
        OllamaProvider, "_installed_models", lambda self: ["gemma4:e4b"]
    )
    provider = OllamaProvider(model="llama3.1")

    with pytest.raises(ProviderError, match="gemma4:e4b"):
        list(provider.stream(GenerationRequest(prompt="Once upon a time.")))


def test_ollama_memory_errors_suggest_a_smaller_model():
    message = _describe_http_error(
        500,
        '{"error":"model requires more system memory (6.7 GiB) than is '
        'available (3.1 GiB)"}',
    )

    assert "smaller model" in message


def test_ollama_cloud_auth_errors_mention_signin():
    message = _describe_http_error(401, '{"error":"unauthorized"}')

    assert "ollama signin" in message


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("gemma4:cloud", True),
        ("gpt-oss:120b-cloud", True),
        ("gemma4:e4b", False),
        ("mistral-large-4", False),
    ],
)
def test_cloud_model_detection(name, expected):
    assert _is_cloud_model(name) is expected


def test_cloud_model_skips_local_validation(monkeypatch):
    monkeypatch.setattr(OllamaProvider, "_installed_models", lambda self: [])
    provider = OllamaProvider(model="gemma4:cloud")

    assert provider._resolve_model() == "gemma4:cloud"


def test_list_cloud_models_filters_and_dedupes(monkeypatch):
    entries = [
        {"name": "gemma4:31b", "capabilities": ["completion", "vision"]},
        {"name": "gemma4", "capabilities": ["completion"]},
        {"name": "clef:27b", "capabilities": ["decision", "vision"]},
        {"name": "mistral-large-4", "capabilities": ["completion", "tools"]},
    ]
    monkeypatch.setattr(ollama, "_fetch_tags", lambda url, *, timeout: entries)

    models = list_cloud_models()

    assert [model.name for model in models] == [
        "gemma4:cloud",
        "mistral-large-4:cloud",
    ]
    assert all(model.cloud for model in models)


def test_list_local_models_reports_details(monkeypatch):
    entries = [
        {
            "name": "gemma4:e4b",
            "size": 9_600_000_000,
            "details": {"parameter_size": "8.0B"},
        }
    ]
    monkeypatch.setattr(ollama, "_fetch_tags", lambda url, *, timeout: entries)

    models = list_local_models()

    assert len(models) == 1
    assert models[0].name == "gemma4:e4b"
    assert models[0].parameter_size == "8.0B"
    assert models[0].cloud is False


def test_list_local_models_returns_none_when_unreachable(monkeypatch):
    monkeypatch.setattr(ollama, "_fetch_tags", lambda url, *, timeout: None)

    assert list_local_models() is None


def test_ollama_model_setting_takes_precedence_for_ollama_only(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("VERSO_CONFIG_DIR", str(tmp_path))
    save_config(
        Config(
            provider="ollama",
            model="generic-model",
            ollama_model="gemma4:cloud",
        )
    )

    provider = get_provider()

    assert provider.model == "gemma4:cloud"


def test_generic_model_still_applies_to_ollama(tmp_path, monkeypatch):
    monkeypatch.setenv("VERSO_CONFIG_DIR", str(tmp_path))
    save_config(Config(provider="ollama", model="gemma4:e4b"))

    provider = get_provider()

    assert provider.model == "gemma4:e4b"


def test_legacy_model_key_migrates_to_the_configured_provider(tmp_path, monkeypatch):
    monkeypatch.setenv("VERSO_CONFIG_DIR", str(tmp_path))
    (tmp_path / "config.toml").write_text(
        'provider = "openai"\nmodel = "gpt-4o"\n', encoding="utf-8"
    )

    from verso.config import load_config, model_for

    config = load_config()

    assert config.openai_model == "gpt-4o"
    assert config.model is None
    assert model_for(config, "openai") == "gpt-4o"
    assert model_for(config, "anthropic") is None


def test_provider_models_are_kept_separate():
    from verso.config import model_for

    config = Config(provider="anthropic", anthropic_model="claude-opus-5-5")

    assert model_for(config, "anthropic") == "claude-opus-5-5"
    assert model_for(config, "openai") is None
    assert model_for(config, "ollama") is None


class _FakeOllamaStream:
    status_code = 200
    text = ""

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False

    def read(self):
        return b""

    def iter_lines(self):
        yield '{"message": {"content": "Hi"}}'


def _capture_ollama_payload(monkeypatch):
    captured = {}

    def fake_stream(method, url, json=None, timeout=None):
        captured.update(json)
        return _FakeOllamaStream()

    monkeypatch.setattr(ollama.httpx, "stream", fake_stream)
    monkeypatch.setattr(OllamaProvider, "_installed_models", lambda self: ["m"])
    return captured


def test_ollama_payload_derives_a_context_window_and_uses_temperature(monkeypatch):
    captured = _capture_ollama_payload(monkeypatch)
    provider = OllamaProvider(model="m", config=Config(temperature=0.3))

    text = provider.complete(
        GenerationRequest(prompt="Hello", system="System.", max_tokens=512)
    )

    assert text == "Hi"
    options = captured["options"]
    assert options["temperature"] == 0.3
    assert options["num_ctx"] == 4096


def test_ollama_context_window_grows_with_a_long_prompt(monkeypatch):
    captured = _capture_ollama_payload(monkeypatch)
    provider = OllamaProvider(model="m", config=Config())

    provider.complete(
        GenerationRequest(prompt="x" * 60_000, max_tokens=2000)
    )

    options = captured["options"]
    assert options["temperature"] == 0.8  # provider default when unset
    assert options["num_ctx"] >= 17_000
    assert options["num_ctx"] % 2048 == 0


def test_ollama_context_window_can_be_overridden(monkeypatch):
    captured = _capture_ollama_payload(monkeypatch)
    provider = OllamaProvider(model="m", config=Config(ollama_num_ctx=8192))

    provider.complete(GenerationRequest(prompt="Hello", max_tokens=512))

    assert captured["options"]["num_ctx"] == 8192
