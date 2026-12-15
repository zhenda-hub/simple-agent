"""本地服务 /props 推导：预算按窗口 60%，真名取权重文件名。"""

import io
import json

import config

PROPS = {
    "default_generation_settings": {"n_ctx": 131072},
    "model_path": r"D:\basalt\models\Qwen4-35B-A3B-GSQ-RCO-IQ3_XXS-abliterated.basalt",
}


def _patch_props(monkeypatch, payload=PROPS):
    def urlopen(url, timeout=0):
        assert url.endswith("/props")
        return io.BytesIO(json.dumps(payload).encode())

    monkeypatch.setattr(config, "urlopen", urlopen)


def _local_env(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "local")
    monkeypatch.delenv("CONTEXT_BUDGET", raising=False)
    monkeypatch.delenv("MODEL_LABEL", raising=False)


def test_budget_and_label_from_props(monkeypatch):
    _local_env(monkeypatch)
    _patch_props(monkeypatch)
    cfg = config.load_config("local-vision")
    assert cfg.context_budget == int(131072 * 0.6)
    assert cfg.model_label == "Qwen4-35B-A3B-GSQ-RCO-IQ3_XXS-abliterated"


def test_explicit_budget_wins_and_warns(monkeypatch, capsys):
    _local_env(monkeypatch)
    _patch_props(monkeypatch)
    monkeypatch.setenv("CONTEXT_BUDGET", "150000")
    cfg = config.load_config("local-vision")
    assert cfg.context_budget == 150000
    assert "131072" in capsys.readouterr().err


def test_service_down_falls_back(monkeypatch):
    _local_env(monkeypatch)

    def boom(url, timeout=0):
        raise OSError("connection refused")

    monkeypatch.setattr(config, "urlopen", boom)
    cfg = config.load_config("local-vision")
    assert cfg.context_budget == 24000
    assert cfg.model_label == "local-vision"
