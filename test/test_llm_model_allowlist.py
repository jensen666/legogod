# -*- coding: utf-8 -*-
"""模型允许清单（LEGOGOD_ALLOWED_MODELS）测试：配置化解析、默认不限制、拒绝提示。

不发起真实网络调用；只验证清单解析与请求前置拒绝。
"""
import pytest

from legogod import llm


@pytest.fixture
def isolated_env(monkeypatch):
    """隔离真实 .env 与外部环境变量，避免宿主机配置影响用例。"""
    for key in ("LEGOGOD_ALLOWED_MODELS", "LEGOGOD_BASE_URL", "LEGOGOD_API_KEY",
                "LEGOGOD_MODEL"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(llm, "_load_env", lambda *a, **k: None)


def test_unset_allowlist_does_not_restrict(isolated_env):
    assert llm.allowed_models() == ()
    assert llm.model_allowed("any-model") is True
    assert llm.model_allowed("") is True


def test_allowlist_parsed_from_env_comma_variants(isolated_env, monkeypatch):
    monkeypatch.setenv("LEGOGOD_ALLOWED_MODELS", " model-a, model-b，model-c ")
    assert llm.allowed_models() == ("model-a", "model-b", "model-c")
    assert llm.model_allowed("model-a") is True
    assert llm.model_allowed("model-b") is True
    assert llm.model_allowed("model-z") is False
    assert llm.model_allowed("") is False


def test_allowlist_rejects_before_network(isolated_env, monkeypatch):
    monkeypatch.setenv("LEGOGOD_ALLOWED_MODELS", "model-a")
    monkeypatch.setattr(llm, "config", lambda: {
        "base_url": "https://example.test/v1", "api_key": "test-key", "model": "model-a"})

    def _must_not_call(*args, **kwargs):  # pragma: no cover - 命中即失败
        raise AssertionError("未在允许清单内的模型不得发起网络请求")

    monkeypatch.setattr(llm.urllib.request, "urlopen", _must_not_call)
    with pytest.raises(RuntimeError) as ei:
        llm.chat([{"role": "user", "content": "hi"}], verbose=False, model="model-z")
    assert "LEGOGOD_ALLOWED_MODELS" in str(ei.value)
    assert "model-z" in str(ei.value)
