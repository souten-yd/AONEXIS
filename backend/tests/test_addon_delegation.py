"""目的: Add-on が別の Add-on の機能を Job の中から呼ぶ口（委譲）が、宣言・許可・利用者の権限・1 段・上限・local_only を守ること。
評価: 正しい宣言と許可で相手が呼ばれ、主体は Job の持ち主の利用者になる。宣言なし・許可なし・宣言が増えて未許可・相手が無効・Job なし・他人の Job・他の Add-on の Job・終わった Job・権限なし・2 段目・上限超え・呼んだ後の無効化・取り消しは閉じる。local_only の印が相手と相手の作る Job に渡り、監査が両側に残る（本文は残さない）。呼ぶ側が相手の成果物（asset）を受け取る口は、同じ Job の委譲の結果に現れた asset だけを返し、別の Job・出ていない asset・許可の取り消し・終わった Job・他の Add-on の資格は閉じる。
対象: feature:addons, file:backend/app/addon_runtime/delegate.py, file:backend/app/addons/registry.py
"""
from __future__ import annotations

import json
import time
import uuid
from copy import deepcopy

import httpx
import pytest

from tests.conftest import CSRF_HEADERS
from tests.test_addon_contract import addon_manifest
from tests.test_addon_runtime_resources_jobs import headers, runtime_api

__all__ = ["runtime_api"]

BASE = "/api/v1/addon-runtime"


def _manifest(addon_id: str, port: int, *, delegations=None, contributions=None) -> dict:
    value = deepcopy(addon_manifest())
    value["id"] = addon_id
    value["name"] = addon_id
    value["runtime"]["base_url"] = f"http://127.0.0.1:{port}"
    value["host_capabilities"] = ["jobs.write", "files.pick"]
    value["contributions"] = contributions or {"commands": [], "agent_tools": []}
    value["delegations"] = delegations or []
    return value


CALLER_DELEGATIONS = [
    {"addon": "target-addon", "kind": "commands", "contribution": "cast", "reason": "声を作ります"},
    {"addon": "target-addon", "kind": "agent_tools", "contribution": "batch", "reason": "音声をまとめて作ります"},
    {"addon": "target-addon", "kind": "commands", "contribution": "admin-cast", "reason": "管理者用の声"},
]
TARGET_CONTRIBUTIONS = {
    "commands": [
        {"id": "cast", "label": "Cast", "endpoint": "/commands/cast"},
        {"id": "admin-cast", "label": "Admin cast", "endpoint": "/commands/admin", "permission": "settings.manage"},
        {"id": "undeclared", "label": "Undeclared", "endpoint": "/commands/undeclared"},
    ],
    "agent_tools": [{"id": "batch", "label": "Batch", "endpoint": "/agent/batch", "schema_path": "/schemas/batch"}],
}


class Env:
    def __init__(self, client, registry, tokens, user_id, monkeypatch):
        self.client, self.registry, self.tokens, self.user_id = client, registry, tokens, user_id
        self.seen: list[httpx.Request] = []
        self.on_target = None  # 呼び出し中に何かする

        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/schemas/batch":
                return httpx.Response(200, json={
                    "type": "object", "required": ["text"], "properties": {"text": {"type": "string"}},
                    "additionalProperties": False,
                })
            self.seen.append(request)
            if self.on_target is not None:
                self.on_target(request)
            if request.url.path.startswith("/addon/v1/assets/"):
                return httpx.Response(200, content=b"RIFFfake-wav-bytes")
            if request.url.path == "/agent/batch":
                return httpx.Response(200, json={"items": [{"index": 0, "asset_id": "asset:abc-1", "status": "succeeded"}]})
            return httpx.Response(200, json={"ok": True, "path": request.url.path})

        from app.addons import execution
        monkeypatch.setattr(
            execution, "_client",
            lambda timeout: httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=timeout, follow_redirects=False),
        )
        execution.reset_for_tests()
        from app.addon_runtime import delegate
        delegate.reset_for_tests()

    def install(self, manifest: dict, *, enable=True, approved=None, caps=None):
        assert self.client.post("/api/v1/addons", json=manifest, headers=CSRF_HEADERS).status_code == 201
        if enable:
            body: dict = {"granted_capabilities": caps if caps is not None else manifest["host_capabilities"]}
            if approved is not None:
                body["approved_delegations"] = approved
            response = self.client.post(f"/api/v1/addons/{manifest['id']}/enable", json=body, headers=CSRF_HEADERS)
            assert response.status_code == 200, response.text
            return response.json()

    def job(self, addon_id="caller-addon", *, user_id=None, local_only=False):
        token = self.tokens.issue(addon_id, subject=str(user_id or self.user_id), kind="service",
                                  actor_user_id=user_id or self.user_id)
        response = self.client.post(f"{BASE}/{addon_id}/jobs", json={"title": "novel to voice", "local_only": local_only},
                                   headers=headers(token, addon_id))
        assert response.status_code == 201, response.text
        body = response.json()
        return body["job"]["id"], body["access_token"]

    def delegate(self, token, job_id, target="target-addon", kind="commands", contribution="cast", *,
                 addon_id="caller-addon", **extra):
        body = {"job_id": job_id, "input": {"text": "hello"}, **extra}
        return self.client.post(f"{BASE}/{addon_id}/delegate/{target}/{kind}/{contribution}", json=body,
                                headers=headers(token, addon_id))

    def audit(self, action):
        return [item for item in self.client.get("/api/v1/audit").json() if item["action"] == action]


@pytest.fixture()
def env(runtime_api, monkeypatch):
    client, registry, tokens, _broker, user_id = runtime_api
    e = Env(client, registry, tokens, user_id, monkeypatch)
    e.install(_manifest("target-addon", 9141, contributions=TARGET_CONTRIBUTIONS))
    approved = [f"target-addon:{d['kind']}:{d['contribution']}" for d in CALLER_DELEGATIONS]
    e.install(_manifest("caller-addon", 9140, delegations=CALLER_DELEGATIONS), approved=approved)
    return e


def _limited_user():
    from app.database import SessionLocal
    from app.models import Role, User

    with SessionLocal() as db:
        role = Role(name=f"deleg-{uuid.uuid4().hex[:6]}", permissions_json=json.dumps(["apps.view"]))
        db.add(role)
        db.commit()
        user = User(username=f"deleg-{uuid.uuid4().hex[:6]}", password_hash="x", role_id=role.id)
        db.add(user)
        db.commit()
        return user.id


def _code(response) -> str:
    return response.json()["detail"]["code"]


# ---- 正の試験 ----

def test_delegation_calls_target_as_job_owner_and_audits_both_sides_without_body(env):
    job_id, token = env.job()
    response = env.delegate(token, job_id)
    assert response.status_code == 200, response.text
    assert response.json()["result"]["ok"] is True
    call = env.seen[-1]
    assert call.url.path == "/commands/cast"
    assert call.headers["x-control-deck-addon-id"] == "target-addon"
    assert call.headers["x-control-deck-delegated-by"] == "caller-addon"
    claims = env.tokens.verify(call.headers["authorization"].split()[1], addon_id="target-addon", kind="service")
    assert claims["actor_user_id"] == env.user_id
    assert claims["delegated_by"] == "caller-addon"
    assert claims["sub"] == f"delegated:caller-addon:{job_id}"
    assert "local_only" not in claims
    sent = json.loads(call.content)
    assert sent["correlation"]["delegated_by"] == "caller-addon" and sent["correlation"]["job_id"] == job_id

    out = env.audit("addon.delegate")
    inn = env.audit("addon.delegated_in")
    assert out and inn
    for entry in (out[0], inn[0]):
        meta = entry["metadata"]
        assert meta["caller"] == "caller-addon" and meta["target"] == "target-addon"
        assert meta["kind"] == "commands" and meta["contribution_id"] == "cast"
        assert meta["user_id"] == env.user_id and meta["job_id"] == job_id and meta["result_code"] == "ok"
        assert "hello" not in json.dumps(entry)
    assert out[0]["username"] == "addon:caller-addon" and inn[0]["username"] == "addon:target-addon"


def test_agent_tool_delegation_validates_input_schema(env):
    job_id, token = env.job()
    ok = env.delegate(token, job_id, kind="agent_tools", contribution="batch")
    assert ok.status_code == 200, ok.text
    assert env.seen[-1].url.path == "/agent/batch"
    bad = env.client.post(
        f"{BASE}/caller-addon/delegate/target-addon/agent_tools/batch",
        json={"job_id": job_id, "input": {"text": 3}}, headers=headers(token, "caller-addon"))
    assert bad.status_code == 422 and _code(bad) == "schema_validation_failed"


def test_limited_user_job_runs_as_that_user(env):
    uid = _limited_user()
    job_id, token = env.job(user_id=uid)
    assert env.delegate(token, job_id).status_code == 200
    claims = env.tokens.verify(env.seen[-1].headers["authorization"].split()[1], addon_id="target-addon", kind="service")
    assert claims["actor_user_id"] == uid


# ---- 負の試験 ----

def test_undeclared_target_contribution_is_closed(env):
    job_id, token = env.job()
    response = env.delegate(token, job_id, contribution="undeclared")
    assert response.status_code == 403 and _code(response) == "delegation_not_declared"
    assert not env.seen
    failed = env.audit("addon.delegate")
    assert failed[0]["result"] == "failure" and failed[0]["metadata"]["result_code"] == "delegation_not_declared"


def test_declared_but_not_approved_is_closed(env):
    env.install(_manifest("caller-two", 9142, delegations=[CALLER_DELEGATIONS[0]]), approved=[])
    job_id, token = env.job("caller-two")
    response = env.delegate(token, job_id, addon_id="caller-two")
    assert response.status_code == 403 and _code(response) == "delegation_not_approved"
    assert not env.seen


def test_enable_without_approvals_field_approves_nothing(env):
    env.install(_manifest("caller-three", 9143, delegations=[CALLER_DELEGATIONS[0]]))
    status = env.client.get("/api/v1/addons/caller-three").json()
    assert status["approved_delegations"] == [] and status["pending_delegations"] == ["target-addon:commands:cast"]


def test_update_that_adds_a_declaration_keeps_old_open_and_new_closed(env):
    updated = _manifest("caller-addon", 9140, delegations=CALLER_DELEGATIONS + [
        {"addon": "target-addon", "kind": "quick_actions", "contribution": "new", "reason": "新しい"}])
    assert env.client.post("/api/v1/addons", json=updated, headers=CSRF_HEADERS).status_code == 201
    status = env.client.get("/api/v1/addons/caller-addon").json()
    assert status["pending_delegations"] == ["target-addon:quick_actions:new"]
    job_id, token = env.job()
    assert env.delegate(token, job_id).status_code == 200
    denied = env.delegate(token, job_id, kind="quick_actions", contribution="new")
    assert denied.status_code == 403 and _code(denied) == "delegation_not_approved"


def test_update_that_drops_a_declaration_drops_its_approval(env):
    reduced = _manifest("caller-addon", 9140, delegations=CALLER_DELEGATIONS[:1])
    assert env.client.post("/api/v1/addons", json=reduced, headers=CSRF_HEADERS).status_code == 201
    status = env.client.get("/api/v1/addons/caller-addon").json()
    assert status["approved_delegations"] == ["target-addon:commands:cast"]
    restored = _manifest("caller-addon", 9140, delegations=CALLER_DELEGATIONS)
    assert env.client.post("/api/v1/addons", json=restored, headers=CSRF_HEADERS).status_code == 201
    assert env.client.get("/api/v1/addons/caller-addon").json()["approved_delegations"] == ["target-addon:commands:cast"]


def test_revoking_approval_closes_the_door_and_undeclared_key_is_refused(env):
    job_id, token = env.job()
    assert env.delegate(token, job_id).status_code == 200
    revoked = env.client.put("/api/v1/addons/caller-addon/delegations", json={"approved": []}, headers=CSRF_HEADERS)
    assert revoked.status_code == 200 and revoked.json()["approved_delegations"] == []
    assert _code(env.delegate(token, job_id)) == "delegation_not_approved"
    bogus = env.client.put("/api/v1/addons/caller-addon/delegations",
                           json={"approved": ["target-addon:commands:undeclared"]}, headers=CSRF_HEADERS)
    assert bogus.status_code == 422
    assert env.audit("addon.delegations.set")


def test_disabled_target_is_closed(env):
    env.registry.set_enabled("target-addon", False)
    job_id, token = env.job()
    response = env.delegate(token, job_id)
    assert response.status_code == 409 and _code(response) == "addon_disabled"
    assert not env.seen


def test_disabled_caller_cannot_delegate(env):
    job_id, token = env.job()
    env.registry.set_enabled("caller-addon", False)
    assert env.delegate(token, job_id).status_code == 409


def test_job_id_is_required_and_unknown_job_is_refused(env):
    _job, token = env.job()
    missing = env.client.post(f"{BASE}/caller-addon/delegate/target-addon/commands/cast",
                              json={"input": {}}, headers=headers(token, "caller-addon"))
    assert missing.status_code == 422
    assert env.delegate(token, "doesnotexist1").status_code == 404
    assert not env.seen


def test_other_users_job_is_refused(env):
    other = _limited_user()
    job_id, _tok = env.job(user_id=other)
    admin_token = env.tokens.issue("caller-addon", subject=str(env.user_id), kind="service")
    response = env.delegate(admin_token, job_id)
    assert response.status_code == 403
    job_token = env.tokens.issue("caller-addon", subject=f"job:{job_id}", kind="service")
    other_job, _ = env.job()
    assert env.delegate(job_token, other_job).status_code == 403
    assert not env.seen


def test_other_addons_job_is_refused(env):
    foreign_id, _foreign_token = env.job("target-addon")
    token = env.tokens.issue("caller-addon", subject=str(env.user_id), kind="service")
    response = env.delegate(token, foreign_id)
    assert response.status_code == 404
    assert not env.seen


def test_finished_job_is_refused(env):
    job_id, token = env.job()
    done = env.client.patch(f"{BASE}/caller-addon/jobs/{job_id}", json={"phase": "complete", "status": "succeeded"},
                            headers=headers(token, "caller-addon"))
    assert done.status_code == 200
    response = env.delegate(token, job_id)
    assert response.status_code == 409
    assert not env.seen


def test_user_without_permission_is_refused_even_if_declared_and_approved(env):
    uid = _limited_user()
    job_id, token = env.job(user_id=uid)
    response = env.delegate(token, job_id, contribution="admin-cast")
    assert response.status_code == 403 and _code(response) == "delegation_permission_denied"
    assert not env.seen
    admin_job, admin_token = env.job()
    assert env.delegate(admin_token, admin_job, contribution="admin-cast").status_code == 200


def test_inactive_job_owner_is_refused(env):
    from app.database import SessionLocal
    from app.models import User

    uid = _limited_user()
    job_id, token = env.job(user_id=uid)
    with SessionLocal() as db:
        db.get(User, uid).is_active = False
        db.commit()
    response = env.delegate(token, job_id)
    assert response.status_code == 403 and _code(response) == "delegation_user_unavailable"


def test_second_level_delegation_is_refused_even_through_a_new_job(env):
    # 相手（target）も呼ぶ側として宣言・許可済みにして、深さの制限だけが効くことを確かめる。
    env.install(
        _manifest("target-addon", 9141, contributions=TARGET_CONTRIBUTIONS, delegations=[
            {"addon": "caller-addon", "kind": "commands", "contribution": "cast", "reason": "戻す"}]),
        approved=["caller-addon:commands:cast"])
    env.install(_manifest("caller-addon", 9140, delegations=CALLER_DELEGATIONS,
                          contributions={"commands": [{"id": "cast", "label": "C", "endpoint": "/c"}]}),
                approved=[f"target-addon:{d['kind']}:{d['contribution']}" for d in CALLER_DELEGATIONS])
    job_id, token = env.job()
    assert env.delegate(token, job_id).status_code == 200
    delegated_token = env.seen[-1].headers["authorization"].split()[1]
    # 相手が委譲された資格のまま、自分の Job を作り、その Job の資格から委譲を試みる。
    direct = env.delegate(delegated_token, job_id, target="caller-addon", contribution="cast", addon_id="target-addon")
    assert direct.status_code == 403 and _code(direct) == "delegation_depth_exceeded"
    created = env.client.post(f"{BASE}/target-addon/jobs", json={"title": "child"},
                              headers=headers(delegated_token, "target-addon"))
    assert created.status_code == 201, created.text
    child_id, child_token = created.json()["job"]["id"], created.json()["access_token"]
    claims = env.tokens.verify(child_token, addon_id="target-addon", kind="service")
    assert claims["delegated_by"] == "caller-addon"
    again = env.delegate(child_token, child_id, target="caller-addon", contribution="cast", addon_id="target-addon")
    assert again.status_code == 403 and _code(again) == "delegation_depth_exceeded"
    # 資格の印が無い（作り直した）資格でも、Job 自体が委譲で作られた印を持つので断る。
    bare = env.tokens.issue("target-addon", subject=f"job:{child_id}", kind="service")
    bare_try = env.delegate(bare, child_id, target="caller-addon", contribution="cast", addon_id="target-addon")
    assert bare_try.status_code == 403 and _code(bare_try) == "delegation_depth_exceeded"
    # 更新した資格にも印は残る。
    refreshed = env.client.post(f"{BASE}/target-addon/jobs/{child_id}/credential/refresh",
                                headers=headers(child_token, "target-addon"))
    assert env.tokens.verify(refreshed.json()["access_token"], addon_id="target-addon", kind="service")["delegated_by"] == "caller-addon"


def test_rate_limit_per_addon_per_minute(env, monkeypatch):
    from app.addons import execution

    monkeypatch.setattr(execution, "DELEGATION_RATE_PER_MINUTE", 2)
    job_id, token = env.job()
    assert env.delegate(token, job_id).status_code == 200
    assert env.delegate(token, job_id).status_code == 200
    limited = env.delegate(token, job_id)
    assert limited.status_code == 429 and _code(limited) == "delegation_rate_limited"
    assert len(env.seen) == 2


def test_local_only_job_marks_target_call_and_what_target_creates(env):
    job_id, token = env.job(local_only=True)
    assert env.delegate(token, job_id).status_code == 200
    call = env.seen[-1]
    assert call.headers["x-control-deck-local-only"] == "1"
    claims = env.tokens.verify(call.headers["authorization"].split()[1], addon_id="target-addon", kind="service")
    assert claims["local_only"] is True
    assert json.loads(call.content)["correlation"]["local_only"] is True
    created = env.client.post(f"{BASE}/target-addon/jobs", json={"title": "child"},
                              headers=headers(call.headers["authorization"].split()[1], "target-addon"))
    child_claims = env.tokens.verify(created.json()["access_token"], addon_id="target-addon", kind="service")
    assert child_claims["local_only"] is True
    from app.jobs import service as jobs
    assert jobs.get(created.json()["job"]["id"]).local_only is True


def test_local_only_flag_in_request_is_sticky_for_the_job(env):
    job_id, token = env.job()
    assert env.delegate(token, job_id, local_only=True).status_code == 200
    assert env.seen[-1].headers["x-control-deck-local-only"] == "1"
    # 次の呼び出しで下ろそうとしても、Job の印が残る。
    assert env.delegate(token, job_id, local_only=False).status_code == 200
    assert env.seen[-1].headers["x-control-deck-local-only"] == "1"


def test_target_disabled_during_call_fails_closed(env):
    env.on_target = lambda request: env.registry.set_enabled("target-addon", False)
    job_id, token = env.job()
    response = env.delegate(token, job_id)
    assert response.status_code == 409 and _code(response) == "addon_disabled"
    assert env.audit("addon.delegate")[0]["result"] == "failure"


def test_approval_revoked_during_call_fails_closed(env):
    env.on_target = lambda request: env.registry.set_approved_delegations("caller-addon", [])
    job_id, token = env.job()
    response = env.delegate(token, job_id)
    assert response.status_code == 409 and _code(response) == "delegation_revoked"


def test_oversize_input_is_refused_like_invoke(env):
    job_id, token = env.job()
    response = env.client.post(
        f"{BASE}/caller-addon/delegate/target-addon/commands/cast",
        json={"job_id": job_id, "input": {"text": "x" * (1024 * 1024 + 10)}}, headers=headers(token, "caller-addon"))
    assert response.status_code == 413 and _code(response) == "request_too_large"


def test_invalid_kind_and_unknown_fields_are_refused(env):
    job_id, token = env.job()
    assert env.delegate(token, job_id, kind="context_actions").status_code in {404, 422}
    extra = env.client.post(f"{BASE}/caller-addon/delegate/target-addon/commands/cast",
                            json={"job_id": job_id, "input": {}, "as_user": 1}, headers=headers(token, "caller-addon"))
    assert extra.status_code == 422


def test_token_of_another_addon_cannot_use_the_door(env):
    job_id, _token = env.job()
    target_token = env.tokens.issue("target-addon", subject=str(env.user_id), kind="service")
    response = env.client.post(f"{BASE}/caller-addon/delegate/target-addon/commands/cast",
                               json={"job_id": job_id}, headers=headers(target_token, "caller-addon"))
    assert response.status_code == 401


def test_url_caller_must_match_the_credential(env):
    """目的: URL の呼ぶ側の Add-on と資格の Add-on が食い違う呼び出しを断る（資格だけを信じるが、食い違いは誤りか細工として閉じる）。
    根拠: 2026-12-18 Opus のレビュー（URL の addon_id が使われずに無視されていた）。"""
    job_id, token = env.job()
    response = env.client.post(f"{BASE}/target-addon/delegate/target-addon/commands/cast",
                               json={"job_id": job_id, "input": {}}, headers=headers(token, "caller-addon"))
    assert response.status_code == 403, response.text


# ---- ファイルの受け渡し ----

def _grant(monkeypatch, tmp_path, addon_id: str, user_id: int, *, expires_in=3600) -> str:
    from app.addon_runtime import grants

    monkeypatch.setattr(grants, "data_dir", lambda: tmp_path / "grant-data")
    gid = str(uuid.uuid4())
    now = time.time()
    path = tmp_path / "voice.wav"
    path.write_bytes(b"RIFF")
    grants._atomic_json(grants._root("addon-grants") / f"{gid}.json", {
        "id": gid, "addon_id": addon_id, "owner_user_id": user_id, "kind": "read", "path": str(path),
        "name": "voice.wav", "size": 4, "device": 1, "inode": 1, "mtime_ns": 1,
        "created_at": now, "expires_at": now + expires_in,
    })
    return f"grant:{gid}"


def test_grant_is_rewritten_for_target_with_short_lifetime(env, monkeypatch, tmp_path):
    from app.addon_runtime import grants

    gid = _grant(monkeypatch, tmp_path, "caller-addon", env.user_id)
    job_id, token = env.job()
    response = env.delegate(token, job_id, grant_ids=[gid])
    assert response.status_code == 200, response.text
    delegated_token = env.seen[-1].headers["authorization"].split()[1]
    claims = env.tokens.verify(delegated_token, addon_id="target-addon", kind="service")
    assert len(claims["grant_ids"]) == 1 and claims["grant_ids"][0] != gid
    derived = grants._read(grants._root("addon-grants") / f"{claims['grant_ids'][0].removeprefix('grant:')}.json")
    assert derived["addon_id"] == "target-addon" and derived["owner_user_id"] == env.user_id
    assert derived["expires_at"] - time.time() <= grants.DELEGATED_GRANT_TTL_SECONDS + 1
    assert derived["delegated_from"]["job_id"] == job_id


def test_foreign_expired_or_other_users_grant_is_refused(env, monkeypatch, tmp_path):
    job_id, token = env.job()
    foreign = _grant(monkeypatch, tmp_path, "target-addon", env.user_id)
    expired = _grant(monkeypatch, tmp_path, "caller-addon", env.user_id, expires_in=-5)
    others = _grant(monkeypatch, tmp_path, "caller-addon", env.user_id + 999)
    for gid in (foreign, expired, others, f"grant:{uuid.uuid4()}"):
        response = env.delegate(token, job_id, grant_ids=[gid])
        assert response.status_code == 403 and _code(response) == "delegation_grant_denied"
    assert not env.seen


# ---- 成果物（asset）の受け取り ----

def _fetch(env, token, job_id, asset="asset:abc-1", target="target-addon", addon_id="caller-addon"):
    return env.client.get(f"{BASE}/{addon_id}/delegate/{target}/assets/{asset}/content", params={"job_id": job_id},
                          headers=headers(token, addon_id))


@pytest.fixture()
def asset_env(runtime_api, monkeypatch):
    """相手が sonic-forge。呼ぶ側 caller-addon が agent_tools の batch を宣言・許可している。"""
    client, registry, tokens, _broker, user_id = runtime_api
    e = Env(client, registry, tokens, user_id, monkeypatch)
    e.install(_manifest("sonic-forge", 9140, contributions=TARGET_CONTRIBUTIONS))
    declared = [{"addon": "sonic-forge", "kind": "agent_tools", "contribution": "batch", "reason": "音声を作ります"}]
    e.install(_manifest("caller-addon", 9150, delegations=declared), approved=["sonic-forge:agent_tools:batch"])
    return e


def _produce(e, token, job_id):
    response = e.delegate(token, job_id, target="sonic-forge", kind="agent_tools", contribution="batch")
    assert response.status_code == 200, response.text


def test_asset_made_by_the_delegation_is_received_through_the_host(asset_env):
    e = asset_env
    job_id, token = e.job(local_only=True)
    _produce(e, token, job_id)
    got = _fetch(e, token, job_id, target="sonic-forge")
    assert got.status_code == 200, got.text
    assert got.content == b"RIFFfake-wav-bytes"
    assert e.seen[-1].url.path == "/addon/v1/assets/asset:abc-1/content"
    claims = e.tokens.verify(e.seen[-1].headers["authorization"].split()[1], addon_id="sonic-forge", kind="service")
    assert claims["actor_user_id"] == e.user_id and claims["sub"] == f"delegated:caller-addon:{job_id}"
    ok = [x for x in e.audit("addon.delegate.asset") if x["result"] == "success"]
    assert ok and ok[0]["metadata"]["bytes"] == len(b"RIFFfake-wav-bytes")
    assert "RIFF" not in json.dumps(ok[0])


def test_asset_not_made_by_this_jobs_delegation_is_closed(asset_env):
    e = asset_env
    job_id, token = e.job()
    _produce(e, token, job_id)
    other_job, other_token = e.job()
    for job, tok, asset in ((job_id, token, "asset:other"), (other_job, other_token, "asset:abc-1")):
        before = len(e.seen)
        got = _fetch(e, tok, job, asset=asset, target="sonic-forge")
        assert got.status_code == 404 and _code(got) == "asset_not_delegated"
        assert len(e.seen) == before


def test_asset_fetch_needs_a_live_job_approval_and_a_known_target(asset_env):
    e = asset_env
    job_id, token = e.job()
    _produce(e, token, job_id)
    assert _fetch(e, token, "no-such-job", target="sonic-forge").status_code == 404
    assert _fetch(e, token, job_id, target="media-forge").status_code in (403, 404)  # 宣言も許可も無い相手
    e.client.put("/api/v1/addons/caller-addon/delegations", json={"approved": []}, headers=CSRF_HEADERS)
    got = _fetch(e, token, job_id, target="sonic-forge")
    assert got.status_code == 403 and _code(got) == "delegation_not_approved"
    e.client.put("/api/v1/addons/caller-addon/delegations", json={"approved": ["sonic-forge:agent_tools:batch"]},
                 headers=CSRF_HEADERS)
    e.client.post(f"{BASE}/caller-addon/jobs/{job_id}", headers=headers(token, "caller-addon"))
    from app.jobs import service as jobs
    jobs.update_external(jobs.get(job_id), addon_id="caller-addon", phase="done", completed=None, total=None,
                         message=None, wait_reason=None, terminal_status="succeeded", result=None, error=None)
    assert _fetch(e, token, job_id, target="sonic-forge").status_code == 409  # 終わった Job は受け取れない


def test_asset_fetch_is_refused_for_unsupported_target_and_other_addons_token(asset_env):
    e = asset_env
    job_id, token = e.job()
    _produce(e, token, job_id)
    other = e.tokens.issue("sonic-forge", subject=str(e.user_id), kind="service", actor_user_id=e.user_id)
    got = e.client.get(f"{BASE}/caller-addon/delegate/sonic-forge/assets/asset:abc-1/content",
                       params={"job_id": job_id}, headers=headers(other, "sonic-forge"))
    assert got.status_code in (401, 403)
    bad = _fetch(e, token, job_id, asset="asset:../x", target="sonic-forge")
    assert bad.status_code in (404, 422)


# ---- manifest ----

def test_manifest_rejects_self_duplicate_and_bad_kind():
    from pydantic import ValidationError
    from app.addons.schema import parse_manifest

    base = _manifest("solo", 9150)
    for delegations in (
        [{"addon": "solo", "kind": "commands", "contribution": "a", "reason": "x"}],
        [CALLER_DELEGATIONS[0], CALLER_DELEGATIONS[0]],
        [{"addon": "other", "kind": "context_actions", "contribution": "a", "reason": "x"}],
        [{"addon": "other", "kind": "commands", "contribution": "a", "reason": ""}],
    ):
        with pytest.raises((ValidationError, ValueError)):
            parse_manifest({**base, "delegations": delegations})
    assert parse_manifest(base).manifest.delegations == []
