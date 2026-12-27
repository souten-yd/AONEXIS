"""推論ノード・内部の宛先（base_url）の検証 models_mgmt/nodes.validate_base_url。

目的: ローカルとみなされた宛先へ、守るデータの LLM 呼び出しが向かう。宛先を外部の URL に書き換えられると守るデータが
外へ出るので、loopback か管理者が許した LAN の宛先だけを受ける。
根拠: 2026-11-29 全体の監査 §2.5。この検査は Ollama の宛先の検査（ollama.py）として作られ、Ollama の撤去（2026-12-19）で
推論ノードの登録（nodes.normalize_url）が使う 1 か所として models_mgmt/nodes.py へ移した。検査の規則を変えず、同じ試験で固定する。
対象: feature:models, file:backend/app/models_mgmt/nodes.py
"""
import pytest

from app.models_mgmt import nodes


@pytest.fixture()
def lan_hosts(monkeypatch):
    import app.config as config

    real = config.get_config

    def patched():
        cfg = real()
        cfg.egress.lan_allowed_hosts = ["192.168.68.0/24", "gpu-box.lan"]
        return cfg

    monkeypatch.setattr(config, "get_config", patched)


@pytest.mark.parametrize("url", ["http://127.0.0.1:8080", "http://localhost:8080/", "http://[::1]:8080"])
def test_loopback_is_accepted(url):
    assert nodes.validate_base_url(url)


@pytest.mark.parametrize("url", [
    "https://api.example.com", "http://8.8.8.8:8080", "http://192.168.68.5:8080",   # 許可していない LAN
    "http://user:pw@127.0.0.1:8080", "http://127.0.0.1:8080/v1", "ftp://127.0.0.1", "127.0.0.1:8080",
    "http://127.0.0.1.evil.com:8080", "http://169.254.169.254", "http://0.0.0.0:8080", "",
])
def test_external_and_odd_urls_are_rejected(url):
    with pytest.raises(ValueError):
        nodes.validate_base_url(url)


def test_lan_only_when_admin_allowed(lan_hosts):
    assert nodes.validate_base_url("http://192.168.68.5:8080")
    assert nodes.validate_base_url("http://gpu-box.lan:8080")
    for bad in ("http://192.168.1.5:8080", "http://other.lan:8080", "http://8.8.8.8:8080"):
        with pytest.raises(ValueError):
            nodes.validate_base_url(bad)


def test_normalize_url_goes_through_the_same_check():
    assert nodes.normalize_url("http://127.0.0.1:8080") == "http://127.0.0.1:8080/v1"
    with pytest.raises(ValueError):
        nodes.normalize_url("https://evil.example.com/v1")


def test_only_the_gateway_path_of_another_aonexis_is_accepted():
    """目的: 推論 PC の AONEXIS のゲートウェイを直に登録できる。評価: その道だけを通し、ほかの道・外の宛先は今までどおり断る。
    対象: nodes.normalize_url。根拠: 道の付いた宛先を全部断っていて、画面が案内する base_url をそのまま登録できなかった（2026-12-28）。"""
    assert nodes.normalize_url("http://127.0.0.1:8765/api/v1/llm/v1") == nodes.normalize_url("http://127.0.0.1:8765/api/v1/llm/") == "http://127.0.0.1:8765/api/v1/llm/v1"
    for bad in ("http://127.0.0.1:8765/api/v1", "http://127.0.0.1:8765/x/api/v1/llm/v1", "https://evil.example.com/api/v1/llm/v1", "http://127.0.0.1:8765/api/v1/llm/v1?x=1"):
        with pytest.raises(ValueError):
            nodes.normalize_url(bad)
