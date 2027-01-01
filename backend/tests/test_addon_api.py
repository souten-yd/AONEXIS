"""目的: Add-on の API（導入・有効化・無効化・実効一覧・SSE）が、認証・CSRF を要し、公開の meta へ漏らさないこと。
評価: 導入→有効化→実効一覧の ETag→無効化と監査が通る。不正な manifest は fail-closed。CSRF なし・未認証は拒否。実効一覧の SSE は切断後すぐ終わり、共有スレッドを占有しない。
対象: feature:addons, file:backend/app/addons/router.py
"""
from __future__ import annotations

import asyncio
import json
from copy import deepcopy

import pytest

from tests.conftest import CSRF_HEADERS
from tests.test_addon_contract import addon_manifest


@pytest.fixture()
def addon_api(admin_client, monkeypatch, tmp_path):
    from app.addons import health, registry
    from app.addons.schema import AddonHealthReport

    monkeypatch.setattr(registry, "data_dir", lambda: tmp_path / "addon-api-data")
    registry.reset_runtime_state_for_tests()
    health.reset_for_tests()

    async def healthy(addon_id: str, client=None):
        return registry.update_health(addon_id, AddonHealthReport.model_validate({
            "status": "healthy", "contract_version": "2.0",
        }))

    monkeypatch.setattr(health, "recheck", healthy)
    return admin_client, registry


def test_addon_api_requires_auth_and_does_not_leak_from_public_meta(client, addon_api):
    admin_client, _registry = addon_api
    admin_client.cookies.clear()
    assert admin_client.get("/api/v1/addons/effective").status_code == 401
    meta = admin_client.get("/api/v1/meta")
    assert meta.status_code == 200
    assert "addons" not in meta.json()


def test_addon_api_install_enable_effective_etag_disable_and_audit(addon_api, monkeypatch):
    client, registry = addon_api
    from app.addons import router
    canceled_owners: list[str] = []

    async def cancel_waiting_owner(owner: str):
        canceled_owners.append(owner)
        return {"requests": 1, "leases": 0}

    monkeypatch.setattr(router.resource_broker, "cancel_waiting_owner", cancel_waiting_owner)
    value = deepcopy(addon_manifest())
    value["contributions"]["commands"][0]["hint"] = "future presentation"
    installed = client.post("/api/v1/addons", json=value, headers=CSRF_HEADERS)
    assert installed.status_code == 201, installed.text
    assert installed.json()["state"] == "installed_disabled"
    assert installed.json()["warnings"] == [
        "contributions.commands[0].hint: このhostでは未対応の表示fieldを無視しました"
    ]

    enabled = client.post("/api/v1/addons/fake-addon/enable", headers=CSRF_HEADERS)
    assert enabled.status_code == 200, enabled.text
    assert enabled.json()["state"] == "healthy"

    effective = client.get("/api/v1/addons/effective")
    assert effective.status_code == 200
    assert effective.json()["addons"][0]["id"] == "fake-addon"
    assert effective.headers["etag"] == effective.json()["etag"]
    cached = client.get("/api/v1/addons/effective", headers={"If-None-Match": effective.headers["etag"]})
    assert cached.status_code == 304 and cached.content == b""

    registry.record_activity("fake-addon", "host.context.get", "success", {"field_count": 2})
    activity = client.get("/api/v1/addons/fake-addon/activity")
    assert activity.status_code == 200
    assert activity.json()[0]["method"] == "host.context.get"
    assert activity.json()[0]["metadata"] == {"field_count": 2}

    async def observe_grace():
        assert router.DISABLE_GRACE_SECONDS == 2.0
        pending = registry.status("fake-addon")
        assert pending["state"] == "disable_pending"
        assert registry.effective_for_permissions({"apps.view"})["addons"][0]["state"] == "disable_pending"

    monkeypatch.setattr(router, "_wait_for_disable_grace", observe_grace)
    disabled = client.post("/api/v1/addons/fake-addon/disable", headers=CSRF_HEADERS)
    assert disabled.status_code == 200
    assert canceled_owners == ["addon:fake-addon"]
    assert client.get("/api/v1/addons/effective").json()["addons"] == []

    audits = client.get("/api/v1/audit").json()
    assert any(item["action"] == "addon.install" and item["resource_id"] == "fake-addon" for item in audits)
    assert any(item["action"] == "addon.enable" and item["resource_id"] == "fake-addon" for item in audits)
    assert any(item["action"] == "addon.disable" and item["resource_id"] == "fake-addon" for item in audits)


def test_addon_api_recheck_disabled_and_invalid_manifest_fail_closed(addon_api):
    client, _registry = addon_api
    invalid = addon_manifest()
    invalid["contributions"]["arbitrary_python"] = []
    assert client.post("/api/v1/addons", json=invalid, headers=CSRF_HEADERS).status_code == 422

    assert client.post("/api/v1/addons", json=addon_manifest(), headers=CSRF_HEADERS).status_code == 201
    recheck = client.post("/api/v1/addons/fake-addon/recheck", headers=CSRF_HEADERS)
    assert recheck.status_code == 409


def test_addon_api_rejects_csrf(addon_api):
    client, _registry = addon_api
    assert client.post("/api/v1/addons", json=addon_manifest()).status_code == 403


def test_effective_event_stream_emits_revision_and_user_specific_etag(addon_api):
    _client, registry = addon_api
    from app.addons.router import _effective_event_stream

    class ConnectedRequest:
        async def is_disconnected(self):
            return False

    async def first_event():
        stream = _effective_event_stream(ConnectedRequest(), {"apps.view"})
        try:
            return await anext(stream)
        finally:
            await stream.aclose()

    event = asyncio.run(first_event())
    assert event.startswith("event: addons.effective.changed\ndata: ")
    payload = json.loads(event.split("data: ", 1)[1])
    assert payload["revision"] == registry.revision()
    assert payload["etag"] == registry.effective_for_permissions({"apps.view"})["etag"]


def test_effective_event_stream_ends_quickly_after_disconnect_without_parking_a_thread(addon_api, monkeypatch):
    """切断された SSE はすぐ終わり、変化待ちでスレッドを占有しない。

    以前は wait_for_revision を to_thread で最大 25 秒待ち、再読み込みが続くと共有のスレッドが
    埋まって、to_thread を使う他の API（容量・Job 一覧など）が止まった。"""
    import time

    from app.addons import registry as addon_registry
    from app.addons import router as addon_router

    monkeypatch.setattr(addon_router, "EVENT_STREAM_POLL_SECONDS", 0.01)

    def must_not_wait(*_args, **_kwargs):  # 古い待ち方へ戻ったら落とす
        raise AssertionError("wait_for_revision をスレッドで待ってはいけない")

    monkeypatch.setattr(addon_registry, "wait_for_revision", must_not_wait)

    class Request:
        calls = 0

        async def is_disconnected(self):
            Request.calls += 1
            return Request.calls > 2

    async def drain():
        events = []
        async for event in addon_router._effective_event_stream(Request(), {"apps.view"}):
            events.append(event)
        return events

    started = time.monotonic()
    events = asyncio.run(drain())
    assert len(events) == 1 and time.monotonic() - started < 2.0


def test_disable_and_delete_also_settle_the_resident_service(addon_api, monkeypatch):
    """目的: 「拡張機能」の面と Add-on 自身の画面の無効化（POST /addons/<id>/disable）・削除（DELETE /addons/<id>）・有効化が、
    止まっては困る常駐を合わせる 1 か所（features.registry の withdraw_addon・remove_addon・addon_enabled）を通ること。
    常駐を止められなかったら、成功と返さず 409 で理由を伝えること。
    根拠: 2027-01-01 別の組の評価。この 2 つの口は登録だけを変え、常駐は動いたまま・ログイン時の起動にも残ったままだった。
    評価: 1 か所の関数を差し替えて、呼ばれた順と、登録が実際に変わったことを見る（常駐そのものの動きは test_feature_keep_running.py）。"""
    from app.features import registry as features
    from app.features import release_bundle

    client, registry = addon_api
    assert client.post("/api/v1/addons", json=addon_manifest(), headers=CSRF_HEADERS).status_code == 201
    seen: list[tuple] = []
    stops = [True]

    def withdraw(addon_id, change):
        result = change()
        seen.append(("withdraw", addon_id, registry.status(addon_id)["enabled"]))
        if not stops[0]:
            raise release_bundle.ReleaseBundleError("feature service failed to stop: busy")
        return result

    monkeypatch.setattr(features, "withdraw_addon", withdraw)
    monkeypatch.setattr(features, "addon_enabled", lambda addon_id, before: seen.append(("enabled", addon_id, before)))
    assert client.post("/api/v1/addons/fake-addon/enable", headers=CSRF_HEADERS).status_code == 200
    assert client.post("/api/v1/addons/fake-addon/disable", headers=CSRF_HEADERS).status_code == 200
    assert seen == [("enabled", "fake-addon", False), ("withdraw", "fake-addon", False)]
    assert client.post("/api/v1/addons/fake-addon/enable", headers=CSRF_HEADERS).status_code == 200
    stops[0] = False
    refused = client.post("/api/v1/addons/fake-addon/disable", headers=CSRF_HEADERS)
    assert refused.status_code == 409 and "常駐を止められませんでした" in refused.json()["detail"]
    removed: list[str] = []
    monkeypatch.setattr(features, "remove_addon", lambda addon_id: removed.append(addon_id) or registry.uninstall(addon_id))
    assert client.delete("/api/v1/addons/fake-addon", headers=CSRF_HEADERS).status_code == 200
    assert removed == ["fake-addon"]
