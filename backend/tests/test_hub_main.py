"""メインの Noesis だけが AONEXIS の LLM を使える（news/hub_main.py）。

目的: (1) 専用の鍵で、どの Noesis かを見分け、メイン以外は chat・embeddings・rerank・モデルの載せ替えのどれも 403
(2) 専用の鍵が無い古い Noesis は、名乗りと接続元の住所で見分ける。中継ぎ越しは住所を信じない
(3) メインは既定で正本について行く（昇格で入れ替わる）。固定もできる。つなぎ先が無ければ今までどおり
(4) AI の設定を変えると、鍵を封じて渡し、URL と行き先を全部のつなぎ先へ配る。鍵の値は保存・応答・記録のどこにも残らない。切れば鍵も使えない
(5) Noesis 以外の要求（会話・OpenCode・名乗らない外部）は、つなぎ先があっても止めない
根拠: 2026-12-23 利用者「LLM を使う Noesis は複数の Noesis があったとしてもメインの Noesis のみとして」。
対象: feature:ai-gateway, api:PUT /api/v1/news/hub/ai, api:PUT /api/v1/news/hub/main, file:backend/app/news/hub_main.py, file:backend/app/models_mgmt/gateway.py
評価: 偽物の Noesis 2 台（正本と写し）。本物の Noesis との往復は、本番の確認と Noesis 側の tests/test_link.py・test_ai_tasks.py が見る。
"""
from __future__ import annotations

import base64

import pytest
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
from fastapi import HTTPException
from starlette.requests import Request

from app.models_mgmt import gateway, llm_tasks
from app.news import hub_link, hub_main, hub_route, settings
from app.security import keystore

CSRF = {"X-Requested-With": "ControlDeck"}
MAIN, OTHER = "http://10.9.0.1:8790", "http://10.9.0.2:8790"


@pytest.fixture(autouse=True)
def _clean():
    """data_dir は試験の間で共通なので、触る設定を前後で消す（ほかの試験に切を残さない）。"""
    paths = [llm_tasks._path(), settings._path(), hub_link._path()]      # noqa: SLF001
    for path in paths:
        path.unlink(missing_ok=True)
    yield
    for path in paths:
        path.unlink(missing_ok=True)


def _link(url: str, role: str, epoch: int) -> dict:
    s = hub_link._empty()      # noqa: SLF001
    s.update(id=hub_link.link_id_of(url), url=url, name="n", token_enc="x", verified=True, role=role, epoch=epoch, cluster_id="c1",
             hub_public_key=base64.b64encode(hub_link._raw_public(X25519PrivateKey.generate())).decode())      # noqa: SLF001
    return s


@pytest.fixture()
def two(monkeypatch):
    """正本（MAIN）と写し（OTHER）。Noesis への呼び出しは記録だけして、決まった答えを返す。"""
    hub_link._save_all([_link(OTHER, "replica", 6), _link(MAIN, "primary", 7)])      # noqa: SLF001
    calls: list[tuple] = []
    ai = {url: {"route": "openrouter", "paused": False, "aonexis": {"base_url": "", "key_set": False, "model": "auto"}, "openrouter": {"model": "m:free", "key_set": True}, "tasks": []} for url in (MAIN, OTHER)}

    def call(method, path, *, link_id=None, json_body=None, **_kw):
        state = hub_link.load(link_id)
        calls.append((state["url"], method, path, json_body))
        mine = ai[state["url"]]
        if path == "/link/secret":
            mine["aonexis"]["key_set"] = True
        if (method, path) == ("PUT", "/link/ai"):
            mine["route"] = json_body.get("route", mine["route"])
            mine["aonexis"]["base_url"] = json_body.get("base_url", mine["aonexis"]["base_url"])
        return mine
    monkeypatch.setattr(hub_link, "call", call)
    monkeypatch.setattr(hub_link, "ui_url_for", lambda url: "http://10.9.0.100:8765")
    return calls


def _request(ip="10.9.0.1", **headers) -> Request:
    return Request({"type": "http", "method": "POST", "path": "/", "client": (ip, 5), "headers": [(k.replace("_", "-").lower().encode(), v.encode()) for k, v in headers.items()]})


def _refused(request) -> str:
    try:
        hub_main.refuse_other(request)
    except HTTPException as exc:
        assert exc.status_code == 403
        return exc.detail
    return ""


def _issue(monkeypatch) -> dict[str, str]:
    """AONEXIS を使う行き先に変えて、相手ごとに渡した鍵（封じる前の値）を覚える。"""
    sent: dict[str, str] = {}
    real = hub_link.seal
    publics = {s["hub_public_key"]: s["url"] for s in hub_link.load_links()}

    def seal(public, name, value):
        assert name == "gateway"
        sent[publics[base64.b64encode(public).decode()]] = value
        return real(public, name, value)
    monkeypatch.setattr(hub_link, "seal", seal)
    hub_main.set_ai({"route": "aonexis_first"})
    return sent


def test_only_the_main_key_passes_every_llm_door(two, monkeypatch, client):
    keys = _issue(monkeypatch)
    assert set(keys) == {MAIN, OTHER} and keys[MAIN] != keys[OTHER]
    doors = [("/chat/completions", {"model": "none", "messages": []}), ("/embeddings", {"model": "none", "input": "x"}), ("/rerank", {"model": "none", "query": "x", "documents": ["y"]}), ("/models/none/load", {})]
    for path, body in doors:
        r = client.post(f"/api/v1/llm/v1{path}", json=body, headers={"Authorization": f"Bearer {keys[OTHER]}"})
        assert r.status_code == 403 and "メインの Noesis だけ" in r.json()["detail"], path
        r = client.post(f"/api/v1/llm/v1{path}", json=body, headers={"Authorization": f"Bearer {keys[MAIN]}"})
        assert r.status_code not in (401, 403), path
    assert client.post("/api/v1/llm/v1/chat/completions", json=doors[0][1], headers={"Authorization": "Bearer " + gateway.KEY_PREFIX + "nwrong"}).status_code in (401, 503)


def test_main_follows_promotion_and_can_be_fixed(two, monkeypatch):
    keys = _issue(monkeypatch)
    hub_link.update(lambda s: s.update(role="primary", epoch=8), hub_link.link_id_of(OTHER))      # 写しが昇格（世代が上）
    assert _refused(_request(authorization=f"Bearer {keys[MAIN]}")) and not _refused(_request(authorization=f"Bearer {keys[OTHER]}"))
    assert hub_main.view()["two_primaries"] is True      # 古い正本もまだ正本を名乗っている
    hub_main.set_main(hub_link.link_id_of(MAIN))
    assert not _refused(_request(authorization=f"Bearer {keys[MAIN]}")) and _refused(_request(authorization=f"Bearer {keys[OTHER]}"))
    hub_link.disconnect(hub_link.link_id_of(MAIN))      # 固定した 1 台を切ったら、自動へ戻る。切った鍵は使えない
    assert hub_main.main_link()["url"] == OTHER and hub_main.link_of_key(keys[MAIN]) is None


def test_old_noesis_without_its_own_key_is_known_by_name_and_address(two):
    named = {"x_llm_usage": "noesis"}
    assert not _refused(_request("10.9.0.1", **named)) and "メインの Noesis だけ" in _refused(_request("10.9.0.2", **named))
    assert "確かめられません" in _refused(_request("10.9.0.77", **named))
    assert "確かめられません" in _refused(_request("10.9.0.1", x_forwarded_for="10.9.0.1", **named))      # 中継ぎ越しの住所は信じない
    assert _refused(_request("10.9.0.2", x_llm_priority="background"))      # 名乗らない版（印だけ）も、写しの機械からなら断る
    assert not _refused(_request("10.9.0.77", x_llm_priority="background"))      # Noesis と言い切れない要求は止めない


def test_local_noesis_is_matched_from_the_same_machine(two):
    hub_link._save_all([_link("http://127.0.0.1:8790", "replica", 6), _link(MAIN, "primary", 7)])      # noqa: SLF001
    hub_route.reset()
    assert _refused(_request("127.0.0.1", x_llm_usage="noesis")) and not _refused(_request("10.9.0.1", x_llm_usage="noesis"))


def test_others_are_never_stopped_and_no_links_changes_nothing(two):
    for head in ({"x_control_deck_client": "assistant"}, {"x_control_deck_client": "opencode"}, {"x_control_deck_client": "news"}, {}):
        assert _refused(_request("10.9.0.2", **head)) == ""
    hub_link._save_all([])      # noqa: SLF001
    assert _refused(_request("10.9.0.2", x_llm_usage="noesis")) == ""


def test_key_is_sealed_and_never_kept(two, monkeypatch, caplog, admin_client):
    keys = _issue(monkeypatch)
    everything = str(two) + caplog.text + str(keystore.read_json(hub_link._path())) + admin_client.get("/api/v1/news/hub/ai").text + admin_client.get("/api/v1/news/hub").text      # noqa: SLF001
    assert all(value not in everything for value in keys.values())
    puts = {url: body for url, method, path, body in two if (method, path) == ("PUT", "/link/ai")}
    assert puts[MAIN] == puts[OTHER] == {"route": "aonexis_first", "base_url": f"http://10.9.0.100:8765{gateway.API_PATH}"}
    two.clear()
    hub_main.set_ai({"tasks": {"prep": True}})      # 作業の入切はメインにだけ・鍵は作り直さない
    assert [(u, m, p) for u, m, p, _ in two if m != "GET"] == [(MAIN, "PUT", "/link/ai")]


def test_api_needs_login_and_checks_values(two, client, admin_client):
    assert admin_client.put("/api/v1/news/hub/ai", json={"route": "everywhere"}, headers=CSRF).status_code == 422
    assert admin_client.put("/api/v1/news/hub/ai", json={"base_url": "http://x"}, headers=CSRF).status_code == 422      # 宛先は画面から渡せない
    assert admin_client.put("/api/v1/news/hub/main", json={"link_id": "n-none"}, headers=CSRF).status_code == 422
    r = admin_client.put("/api/v1/news/hub/main", json={"link_id": hub_link.link_id_of(OTHER)}, headers=CSRF)
    assert r.status_code == 200 and r.json()["main"]["url"] == OTHER


def test_old_noesis_without_the_api_gives_a_clear_reason(two, monkeypatch):
    def call(*_a, **_k):
        raise hub_link.HubError("Not Found", 404)
    monkeypatch.setattr(hub_link, "call", call)
    assert "0.2.35" in hub_main.view()["error"]
    with pytest.raises(hub_link.HubError, match="0.2.35"):
        hub_main.set_ai({"route": "aonexis"})
