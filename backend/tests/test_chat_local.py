"""目的: 管理済みモデルと実際の待受サービスが一致した場合だけ保護資料を使う。
根拠: ループバックや登録先の名目だけでは、別サービスへの外送を防げない。
"""
from types import SimpleNamespace

import psutil

from app.models_mgmt import local_llm, runtime_provider
from app.models_mgmt import ai_gateway
from app.security import chat_local


def test_wire_id_is_checked_against_the_actual_managed_instance(monkeypatch):
    base = "http://127.0.0.1:8151/v1"
    calls = []
    monkeypatch.setattr(local_llm, "list_instances", lambda **kw: [
        {"alias": "qwen-strata", "runtime": "strata", "port": 8151, "base_url": base}])
    monkeypatch.setattr(ai_gateway, "require_local_target", lambda target: calls.append(target.model))
    monkeypatch.setattr(runtime_provider, "provider_for_base_url", lambda _: SimpleNamespace(kind="strata"))
    assert chat_local._unit_for(base, "strata") == "control-deck-strata-qwen-strata.service"
    assert calls == ["qwen-strata"]
    assert chat_local._unit_for(base, "cloud:qwen") is None
    assert chat_local._unit_for("http://127.0.0.1:8111/v1", "strata") is None
    assert chat_local._unit_for("https://outside.example", "strata") is None


def test_no_wildcard_port_or_other_unit_may_use_the_registered_listener(monkeypatch):
    monkeypatch.setattr(chat_local, "_unit_for", lambda *a: "control-deck-qwen.service")
    conn = SimpleNamespace(status=psutil.CONN_LISTEN, laddr=SimpleNamespace(port=8151), pid=55)
    monkeypatch.setattr(psutil, "net_connections", lambda *_: [conn])
    monkeypatch.setattr(chat_local.Path, "read_text", lambda *_: "0::/user.slice/control-deck-qwen.service")
    assert chat_local.serving("http://127.0.0.1:8151", "strata")
    monkeypatch.setattr(chat_local.Path, "read_text", lambda *_: "0::/user.slice/control-deck-qwen.service-fake")
    assert not chat_local.serving("http://127.0.0.1:8151", "strata")
    conn.pid = None
    assert not chat_local.serving("http://127.0.0.1:8151", "strata")
