"""Radiance・Sly-Radiance の登録・起動・停止の入口が、同じ 1 つの仕事（models_mgmt/router.py の _ContainerRuntime）を通ること。

目的: 2 組の入口（/models/radiance/instances… と /models/sly-radiance/instances…）は前は中身を書き写していた。1 つに寄せても、
応答・失敗の番号・監査の名前・モデルのパスの検査が前と同じであること。
根拠: 2026-12-23 ルートの整理（docs/route-consolidation.md 9 節）。
対象: file:backend/app/models_mgmt/router.py, api:GET /api/v1/models/radiance/instances, api:GET /api/v1/models/sly-radiance/instances
評価: ランタイムの部品を差し替え、起動・取得はしない。登録の無い別名は 404、ランタイムの例外は 422、別名の変更は 422。
"""
from __future__ import annotations

import pytest
from sqlalchemy import select

from tests.conftest import CSRF_HEADERS


@pytest.mark.parametrize("path,name,error,keys", [
    ("radiance", "radiance", "RadianceError", ("model_path",)),
    ("sly-radiance", "sly_radiance", "SlyRadianceError", ("model_path", "drafter_path")),
])
def test_both_runtimes_share_one_job_behind_their_routes(admin_client, monkeypatch, path, name, error, keys):
    import importlib

    from app.database import SessionLocal
    from app.models import AuditLog
    from app.models_mgmt import router as models_router

    module = importlib.import_module(f"app.models_mgmt.{name}")
    saved: dict[str, dict] = {}
    checked: list[tuple[str, ...]] = []

    def save(alias, *, replace=False, **values):
        if replace and alias not in saved:
            raise KeyError(alias)
        if values["model_path"] == "/bad":
            raise getattr(module, error)("置き場が違います")
        saved[alias] = values
        return {"alias": alias}

    def get(alias):
        return {"alias": alias, **saved[alias]}

    monkeypatch.setattr(module, "installed", lambda: True)
    monkeypatch.setattr(module, "runtime_status", lambda: {"installed": True})
    monkeypatch.setattr(module, "list_instances", lambda: [{"alias": a} for a in saved])
    monkeypatch.setattr(module, "get_instance", get)
    monkeypatch.setattr(module, "save_instance", save)
    monkeypatch.setattr(module, "stop_instance", lambda alias: (alias in saved, "止められません"))
    monkeypatch.setattr(module, "delete_instance", lambda alias: {"deleted": saved.pop(alias)["model_path"]})
    monkeypatch.setattr(module, "log_tail", lambda alias, lines: f"{alias}:{lines}")
    monkeypatch.setattr(models_router, "_enforce_new_selection", lambda values, *, existing=None, keys=("model_path",): checked.append(keys))
    titles: list[str] = []
    monkeypatch.setattr(models_router.jobs, "create", lambda kind, title, run, **kw: titles.append(f"{kind}|{title}") or type("J", (), {"id": "j1"})())

    base = f"/api/v1/models/{path}/instances"
    body = {"alias": "one", "model_path": "/m"}

    def post(url, json=None):
        return admin_client.post(url, json=json or {}, headers=CSRF_HEADERS)

    assert post(base, body).status_code == 201
    assert post(base, {**body, "model_path": "/bad"}).status_code == 422
    assert admin_client.get(base).json() == {"runtime": {"installed": True}, "instances": [{"alias": "one"}]}
    assert admin_client.put(f"{base}/one", json=body, headers=CSRF_HEADERS).status_code == 200
    assert admin_client.put(f"{base}/two", json=body, headers=CSRF_HEADERS).status_code == 422                       # 別名は変えられない
    assert admin_client.put(f"{base}/two", json={**body, "alias": "two"}, headers=CSRF_HEADERS).status_code == 404   # 登録が無い
    assert set(checked) == {keys}
    assert post(f"{base}/one/start-jobs").json() == {"job_id": "j1"} and post(f"{base}/two/start-jobs").status_code == 404
    label = "Sly-Radiance" if name == "sly_radiance" else "Radiance"
    assert titles == [f"model.{name}.start|{label}起動: one"]
    assert admin_client.get(f"{base}/one/log").json() == {"alias": "one", "log": "one:80"}
    assert admin_client.get(f"{base}/two/log").status_code == 404
    assert post(f"{base}/one/stop").json() == {"alias": "one", "loaded": False} and post(f"{base}/two/stop").status_code == 422
    assert post(f"{base}/one/delete").json() == {"deleted": "/m"} and post(f"{base}/one/delete").status_code == 404
    with SessionLocal() as db:
        actions = set(db.execute(select(AuditLog.action).where(AuditLog.action.like(f"{name}.%"))).scalars())
    assert actions == {f"{name}.{a}" for a in ("instance_create", "instance_update", "start", "stop", "instance_delete")}
