"""目的: Noesis の知識の「PC の写し」（app/knowledge/noesis_replica.py・計画 N3）の試験。Noesis との通信（hub_link.call）は模擬で、本物の Noesis には触れない。

根拠: 2026-11-30 利用者「推論 PC は LLM 利用のためメモリや SSD 容量は基本使わず、データは QNAP に置きたい。ただし二重管理のため、PC にもデータを保管する
選択肢を ON/OFF で切り替えられたり、よく使うデータベースを選択して保管できるように」（docs/PLAN-integrated-knowledge.md 1.6.2）。
守ること:
- 既定は切で、何も写さず Noesis へも問い合わせない。選んだ分野だけ追いつく。
- reset（Noesis の作り直し）で取り直し、削除は墓標で消す。1 ページごとに cursor を保存する。
- 大きさの上限を超えたら、使っていない分野から外す（LRU）。N 日使わない分野も外す。
- 守る資料（金庫）は、選ぶまで写さない・確認が要る・連携の鍵に vault が無ければ選べない・写しは暗号化・読めるのはローカル LLM の道だけ。
- 切にすると写しが消える（確認つき）。
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from app.knowledge import noesis_replica as nr
from app.knowledge import protection
from app.news import hub_link


class FakeHub:
    """Noesis の /knowledge/shards と /changes の模擬。"""

    def __init__(self):
        self.vault_permitted = True
        self.shards = {"general": {"label": "一般", "vault": False}, "papers": {"label": "論文", "vault": False}, "ideas_vault": {"label": "アイデア", "vault": True}}
        self.log: dict[str, list[dict]] = {s: [] for s in self.shards}
        self.calls: list[tuple] = []
        self.down = False
        self.reset_once = False

    def add(self, shard, doc_id, title, body="本文"):
        self.log[shard].append({"seq": len(self.log[shard]) + 1, "kind": "docs", "id": doc_id, "op": "upsert", "data": {"id": doc_id, "title": title, "body": body}})

    def delete(self, shard, doc_id):
        self.log[shard].append({"seq": len(self.log[shard]) + 1, "kind": "docs", "id": doc_id, "op": "delete", "data": None})

    def call(self, method, path, params=None, **_kw):
        self.calls.append((path, dict(params or {})))
        if self.down:
            raise hub_link.HubError("届きません", 0)
        if path == "/knowledge/shards":
            vis = params.get("include_vault") == "true"
            rows = [{"id": k, **v, "state": "resident", "docs": len(self.log[k]), "latest_seq": len(self.log[k]), "index_bytes": 1000, "body_bytes": 2000}
                    for k, v in self.shards.items() if vis or not v["vault"]]
            return {"shards": rows, "vault_permitted": self.vault_permitted}
        assert path == "/changes"
        shard, cursor, limit = params["shard"], params["cursor"], params["limit"]
        if self.shards[shard]["vault"] and (not self.vault_permitted or params.get("include_vault") != "true"):
            raise hub_link.HubError("守る資料を読む権限がありません", 403)
        log = self.log[shard]
        latest = len(log)
        if self.reset_once and cursor > 0:
            self.reset_once = False
            return {"shard": shard, "cursor": cursor, "latest": latest, "has_more": False, "reset": True, "changes": []}
        rows = [c for c in log if c["seq"] > cursor]
        page = rows[:limit]
        return {"shard": shard, "cursor": page[-1]["seq"] if page else cursor, "latest": latest, "has_more": len(rows) > limit, "reset": cursor > latest, "changes": page}


@pytest.fixture()
def hub(tmp_path, monkeypatch):
    fake = FakeHub()
    monkeypatch.setattr(nr, "_root", lambda: tmp_path / "noesis-replica")
    monkeypatch.setattr(hub_link, "call", fake.call)
    monkeypatch.setattr(hub_link, "ready", lambda state=None: True)
    nr._last_try["sync"] = 0.0
    return fake


def enable(shards, **kw):
    return nr.configure({"enabled": True, "shards": shards, **kw}, confirm_vault=[s for s in shards if s.endswith("_vault")])


def test_default_off_writes_nothing(hub, tmp_path):
    assert nr.load_config()["enabled"] is False
    assert nr.sync_all()["skipped"] == "disabled"
    assert hub.calls == []
    assert not (tmp_path / "noesis-replica").exists() or not nr._all_dirs()
    assert nr.diagnose()[0] is True


def test_only_selected_shards_catch_up(hub):
    hub.add("general", 1, "一般 1")
    hub.add("papers", 2, "論文 2")
    enable(["general"])
    got = nr.sync_all()
    assert got["ok"] and nr.readable_shards() == ["general"]
    assert {c[1].get("shard") for c in hub.calls if c[0] == "/changes"} == {"general"}
    assert nr.get_document("general", 1)["title"] == "一般 1"
    with pytest.raises(nr.ReplicaError):
        nr.get_document("papers", 2)


def test_cursor_saved_per_page_and_resumes(hub, monkeypatch):
    monkeypatch.setattr(nr, "LIMIT", 2)
    monkeypatch.setattr(nr, "MAX_PAGES", 1)
    for i in range(5):
        hub.add("general", i + 1, f"t{i}")
    enable(["general"])
    nr.sync_all()
    assert nr.load_state()["shards"]["general"]["cursor"] == 2
    monkeypatch.setattr(nr, "MAX_PAGES", 20)
    nr.sync_all()
    row = nr.status()["shards"][0]
    assert row["docs"] == 5 and row["lag"] == 0 and row["cursor"] == 5


def test_tombstone_deletes_and_idempotent(hub):
    hub.add("general", 1, "a")
    hub.add("general", 2, "b")
    enable(["general"])
    nr.sync_all()
    hub.delete("general", 1)
    nr.sync_all()
    nr.sync_all()
    assert nr.get_document("general", 1) is None and nr.get_document("general", 2)["title"] == "b"


def test_reset_refetches_from_scratch(hub):
    hub.add("general", 1, "old")
    hub.add("general", 2, "old2")
    enable(["general"])
    nr.sync_all()
    hub.log["general"] = []          # Noesis が作り直された
    hub.add("general", 7, "new")
    hub.reset_once = True
    nr.sync_all()
    assert nr.get_document("general", 1) is None and nr.get_document("general", 7)["title"] == "new"


def test_over_limit_evicts_least_recently_used(hub):
    for shard in ("general", "papers"):
        for i in range(30):
            hub.add(shard, i + 1, f"{shard}{i}", body="x" * 2000)
    enable(["general", "papers"])
    nr.sync_all()
    sizes = {r["id"]: r["bytes"] for r in nr.status()["shards"]}
    nr.get_document("general", 1)         # general を使う → papers が古い
    st = nr.load_state()
    st["shards"]["papers"]["selected_at"] = "2026-01-01T00:00:00Z"
    nr._write_json(nr._root() / "state.json", st)
    conf = nr.load_config()
    conf["max_gb"] = (sizes["general"] + sizes["papers"] / 2) / nr.GB      # papers を外せば収まる
    nr._save_config(conf)
    nr.sync_all()
    assert nr.load_config()["shards"] == ["general"]
    assert "papers" not in nr._all_dirs()
    assert nr.status()["evicted"][-1]["shard"] == "papers"


def test_unused_days_evicts(hub):
    hub.add("general", 1, "a")
    enable(["general"], evict_days=7)
    nr.sync_all()
    old = (datetime.now(timezone.utc) - timedelta(days=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
    st = nr.load_state()
    st["shards"]["general"].update(selected_at=old, last_used_at="")
    nr._write_json(nr._root() / "state.json", st)
    assert nr.enforce_limits() == ["general"]


def test_vault_not_copied_until_selected_and_needs_confirmation(hub):
    hub.add("ideas_vault", 1, "秘密のアイデア")
    enable(["general"])
    nr.sync_all()
    assert "ideas_vault" not in nr._all_dirs()
    with pytest.raises(nr.ReplicaError) as exc:
        nr.configure({"shards": ["general", "ideas_vault"]}, confirm_vault=[])
    assert exc.value.status == 409
    assert "ideas_vault" not in nr.load_config()["shards"]


def test_vault_needs_link_vault_permission(hub):
    hub.vault_permitted = False
    with pytest.raises(nr.ReplicaError) as exc:
        nr.configure({"enabled": True, "shards": ["ideas_vault"]}, confirm_vault=["ideas_vault"])
    assert exc.value.status == 403
    assert nr.load_config()["enabled"] is False


def test_vault_replica_is_encrypted_and_local_llm_only(hub, monkeypatch):
    hub.add("ideas_vault", 1, "秘密のアイデア", body="新規の発明の中身")
    enable(["ideas_vault"])
    assert nr.sync_all()["ok"]
    assert any(c[1].get("include_vault") == "true" for c in hub.calls if c[0] == "/changes")
    raw = b"".join(p.read_bytes() for p in (nr._root() / "ideas_vault").glob("replica.sqlite3*"))
    assert "秘密のアイデア".encode() not in raw and "発明".encode() not in raw
    conn = sqlite3.connect(nr._root() / "ideas_vault" / "replica.sqlite3")
    assert not conn.execute("SELECT payload FROM docs").fetchone()[0].startswith("{")
    conn.close()
    with pytest.raises(protection.ProtectedLocalOnly):
        nr.get_document("ideas_vault", 1)                       # 接続先を名乗らない
    monkeypatch.setattr("app.knowledge.access_gate.is_local_endpoint", lambda url, model: url.startswith("http://127."))
    with pytest.raises(protection.ProtectedLocalOnly):
        nr.get_document("ideas_vault", 1, llm_target=("https://api.example", "cloud:x"))
    assert nr.get_document("ideas_vault", 1, llm_target=("http://127.0.0.1:1/v1", "m"))["title"] == "秘密のアイデア"
    assert nr.diagnose()[0] is True


def test_turn_off_deletes_replica_with_confirmation(hub):
    hub.add("general", 1, "a")
    enable(["general"])
    nr.sync_all()
    with pytest.raises(nr.ReplicaError) as exc:
        nr.configure({"enabled": False})
    assert exc.value.status == 409 and nr._all_dirs()
    out = nr.configure({"enabled": False}, confirm_delete=True)
    assert out["config"]["enabled"] is False and not nr._all_dirs() and out["config"]["shards"] == []


def test_hub_down_keeps_replica_readable(hub):
    hub.add("general", 1, "a")
    enable(["general"])
    nr.sync_all()
    hub.down = True
    got = nr.sync_all()
    assert not got["ok"] and nr.status()["hub"]["reachable"] is False
    assert nr.status()["offline_readable"] == ["general"] and nr.get_document("general", 1)["title"] == "a"


def test_status_exposes_per_shard_health(hub):
    hub.add("general", 1, "a")
    enable(["general"])
    nr.sync_all()
    row = nr.status()["shards"][0]
    assert row["last_ok_at"] and row["docs"] == 1 and row["bytes"] > 0 and row["lag"] == 0 and row["error"] == ""
