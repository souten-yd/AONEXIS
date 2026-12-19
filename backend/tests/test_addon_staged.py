"""目的: Add-on が Host の Job の中で自分の小さなデータ（参照音声）を預け、その Job の委譲先だけが読める短命の grant を受け取る口が、範囲に閉じること。
評価: 預けられるのはその Job の資格を持つ本人だけ（利用者の資格・委譲された実行・別の Job は不可）。委譲で入力の元の grant id が相手向けの写しに置き換わり、相手が中身を読める。別の Job・別の Add-on・承認外の相手・期限切れ・Job の終了後は読めず、実体は消える。大きさ・種類・中身の食い違い・件数の上限で断る。監査に残り、中身は監査にもログにも出ない。再起動の掃除と診断の数が働く。
対象: feature:addons, api:PUT /api/v1/addon-runtime/{addon_id}/jobs/{job_id}/staged, file:backend/app/addon_runtime/grants.py, file:backend/app/addon_runtime/delegate.py
根拠: 2026-12-19 TaleForge の CV スタジオが参照音声を SonicForge の sonic.voice.create（clone）へ渡す道が無かった（TF-I10）。
"""
from __future__ import annotations

import json
import logging
import time

import pytest

from tests.test_addon_delegation import BASE, Env, env, _code  # noqa: F401
from tests.test_addon_runtime_resources_jobs import headers, runtime_api  # noqa: F401

WAV = b"RIFF\x24\x00\x00\x00WAVEfmt " + b"SECRET-PCM-BYTES" * 8
GRANT_URL = BASE + "/{addon}/grants/{grant}/content"


@pytest.fixture(autouse=True)
def _grant_data(monkeypatch, tmp_path):
    from app.addon_runtime import grants

    monkeypatch.setattr(grants, "data_dir", lambda: tmp_path / "staged-data")
    grants._staged_jobs.clear()
    grants._last_sweep = 0.0


def put(env, token, job_id, body=WAV, ctype="audio/wav", addon="caller-addon"):
    return env.client.put(f"{BASE}/{addon}/jobs/{job_id}/staged", content=body,
                          headers={**headers(token, addon), "Content-Type": ctype})


def staged(env, token, job_id):
    response = put(env, token, job_id)
    assert response.status_code == 201, response.text
    return response.json()["grant_id"]


def test_stage_delegate_and_target_reads_content_only_via_swapped_grant(env):
    job_id, token = env.job()
    gid = staged(env, token, job_id)
    response = env.delegate(token, job_id, grant_ids=[gid], input={"reference_grant": gid, "nested": [gid]})
    assert response.status_code == 200, response.text
    sent = json.loads(env.seen[-1].content)
    swapped = sent["input"]["reference_grant"] if "input" in sent else sent["reference_grant"]
    assert swapped != gid
    target_token = env.seen[-1].headers["authorization"].split()[1]
    got = env.client.get(GRANT_URL.format(addon="target-addon", grant=swapped),
                         headers=headers(target_token, "target-addon"))
    assert got.status_code == 200 and got.content == WAV
    # 元の id は相手の資格では読めない
    assert env.client.get(GRANT_URL.format(addon="target-addon", grant=gid),
                          headers=headers(target_token, "target-addon")).status_code == 404
    for action in ("addon.runtime.staged.put", "addon.runtime.staged.delegate", "addon.runtime.file.grant.read"):
        assert env.audit(action), action
    assert "SECRET" not in json.dumps(env.client.get("/api/v1/audit").json())


def test_only_the_job_key_owner_can_stage(env):
    job_id, token = env.job()
    user_token = env.tokens.issue("caller-addon", subject=str(env.user_id), kind="service", actor_user_id=env.user_id)
    assert put(env, user_token, job_id).status_code == 403
    other_job, other_token = env.job()
    assert put(env, other_token, job_id).status_code == 403  # 別の Job の鍵
    delegated = env.tokens.issue("caller-addon", subject=f"job:{job_id}", kind="service",
                                 actor_user_id=env.user_id, delegated_by="x")
    assert put(env, delegated, job_id).status_code == 403
    assert put(env, token, job_id).status_code == 201


def test_other_job_and_other_addon_cannot_read_or_delegate(env):
    job_id, token = env.job()
    gid = staged(env, token, job_id)
    other_job, other_token = env.job()
    read = env.client.get(GRANT_URL.format(addon="caller-addon", grant=gid), headers=headers(other_token, "caller-addon"))
    assert read.status_code == 404
    denied = env.delegate(other_token, other_job, grant_ids=[gid])
    assert denied.status_code == 403 and _code(denied) == "delegation_grant_denied"
    foreign_job, foreign_token = env.job("target-addon")
    assert env.client.get(GRANT_URL.format(addon="target-addon", grant=gid),
                          headers=headers(foreign_token, "target-addon")).status_code == 404


def test_unapproved_target_gets_nothing(env):
    job_id, token = env.job()
    gid = staged(env, token, job_id)
    response = env.delegate(token, job_id, contribution="undeclared", grant_ids=[gid])
    assert response.status_code == 403 and not env.seen


def test_expired_is_unreadable_and_swept(env):
    from app.addon_runtime import grants

    job_id, token = env.job()
    gid = staged(env, token, job_id)
    path, value = grants._staged_metas()[0]
    value["expires_at"] = time.time() - 1
    grants._atomic_json(path, value)
    read = env.client.get(GRANT_URL.format(addon="caller-addon", grant=gid), headers=headers(token, "caller-addon"))
    assert read.status_code == 404
    assert grants.purge_staged() == 1
    assert not list(grants._root("addon-staged").glob("*")) and not grants._staged_metas()


def test_job_end_removes_data_and_grant(env):
    from app.addon_runtime import grants

    job_id, token = env.job()
    gid = staged(env, token, job_id)
    assert env.delegate(token, job_id, grant_ids=[gid]).status_code == 200
    assert grants.staged_stats()["count"] == 1
    end = env.client.patch(f"{BASE}/caller-addon/jobs/{job_id}", json={"phase": "done", "status": "succeeded"},
                           headers=headers(token, "caller-addon"))
    assert end.status_code == 200, end.text
    assert not list(grants._root("addon-staged").glob("*")) and not grants._staged_metas()
    assert env.audit("addon.runtime.staged.purge")
    assert grants.staged_stats() == {"count": 0, "bytes": 0, "stale": 0}


def test_startup_sweep_removes_leftovers_of_dead_jobs(env):
    from app.addon_runtime import grants

    job_id, token = env.job()
    staged(env, token, job_id)
    from app.jobs import service as jobs
    jobs._jobs.pop(job_id)  # 再起動で Job が消えた状態
    assert grants.staged_stats()["stale"] == 1
    assert grants.sweep_staged(force=True) == 1
    assert grants.staged_stats()["count"] == 0


def test_limits_type_sniff_and_count(env, monkeypatch):
    from app.addon_runtime import grants

    job_id, token = env.job()
    assert put(env, token, job_id, ctype="text/plain").status_code == 415
    assert put(env, token, job_id, ctype="application/octet-stream").status_code == 415
    assert put(env, token, job_id, body=b"not a wav at all", ctype="audio/wav").status_code == 422
    assert put(env, token, job_id, body=b"", ctype="audio/wav").status_code == 422
    monkeypatch.setattr(grants, "STAGED_MAX_BYTES", 32)
    assert put(env, token, job_id, body=WAV).status_code == 413
    monkeypatch.setattr(grants, "STAGED_MAX_BYTES", 50 * 1024 * 1024)
    assert not list(grants._root("addon-staged").glob("*"))  # 失敗は残さない
    for _ in range(grants.STAGED_MAX_PER_JOB):
        assert put(env, token, job_id).status_code == 201
    assert put(env, token, job_id).status_code == 422


def test_ttl_is_thirty_minutes_and_content_not_in_logs(env, caplog):
    caplog.set_level(logging.DEBUG)
    job_id, token = env.job()
    meta = put(env, token, job_id).json()
    assert 0 < meta["expires_at"] - time.time() <= 30 * 60 + 1
    assert "SECRET" not in caplog.text and "staged-data" not in meta.__repr__()


def test_delete_by_owner(env):
    from app.addon_runtime import grants

    job_id, token = env.job()
    gid = staged(env, token, job_id)
    assert env.client.delete(f"{BASE}/caller-addon/jobs/{job_id}/staged/{gid}",
                             headers=headers(token, "caller-addon")).status_code == 200
    assert grants.staged_stats()["count"] == 0


def test_selftest_reports_leftovers(env):
    from app.diagnostics import selftest
    from app.jobs import service as jobs

    job_id, token = env.job()
    staged(env, token, job_id)
    assert selftest._addon_staged()[0] is True
    jobs._jobs.pop(job_id)
    status, detail = selftest._addon_staged()
    assert status == "warn" and "1 件" in detail


def test_probe_for_the_route_is_refused_without_404(env):
    """Add-on が口の有無を確かめる方法を固定する（404 は「この ControlDeck に口が無い」の意味に使われる）。

    TaleForge 0.2.2 の CvService は、Job を開かずに `PUT …/jobs/probe/staged`（空の本文・中継の鍵）を送り、
    404/405 なら「口が無い」、それ以外なら「ある」と判定する。資格の検査を Job の検索より先に行う順序が
    変わって 404 を返すようになると、新しい ControlDeck でも参照音声の道が閉じる。
    """
    user_token = env.tokens.issue("caller-addon", subject=str(env.user_id), kind="service", actor_user_id=env.user_id)
    response = put(env, user_token, "probe", body=b"")
    assert response.status_code not in (404, 405), response.status_code
    assert response.status_code in (401, 403)
