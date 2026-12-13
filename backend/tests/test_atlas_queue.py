"""目的: 手元の本を Atlas の処理へ流す台帳と係（knowledge/atlas_queue.py・atlas_store.py・atlas_cli.py）の試験。LLM・埋め込みは模擬。

守ること:
- **区分の引き継ぎ**: 手元の本（機密・local_only）は手元の LLM だけで処理し、結果は文書の meta.atlas に置く。**Noesis へは何も送らない**（hub_link.call を呼ばない。呼べば落ちる）。
  利用条件で AI に入力できない（prohibited）本は台帳へ入れない（日本語の理由）。
- 選別が include 以外（hold・exclude）の本は選別で止まる（P2・P3 を作らない）。人が include にすると続く。
- 段の版: 済んだ段の版が今と同じなら飛ばし、版が違う段から後ろだけを作り直す（backfill をもう一度流しても何も積まない）。
- backfill は既存の文書を積み、--dry-run は積まずに数える。台帳は「再起動」（メモリを捨てる）で続きから。CLI の status が 1 冊ごとの測定（A で落ちた数・B の印）を見せる。
根拠: 計画 §11.1・§11.3、利用者「区分を引き継ぐ・backfill・済んだ段は版で飛ばす・測る口」（2026-12-11）。
"""
from __future__ import annotations

import asyncio
import json
import shutil
import time

import pytest

from app.config import data_dir

POLICY = {"protected": True, "sensitivity": "confidential", "ai_use": "local_only", "local_llm": True, "cloud_llm": "no", "kind": "book", "shard": "general"}
NG_POLICY = {"protected": True, "sensitivity": "confidential", "ai_use": "prohibited", "local_llm": False, "cloud_llm": "no", "kind": "standard", "shard": "standards"}
BODY = "\n\n".join(f"第{n}章 熱の伝わり方\n" + "熱は温度の高い所から低い所へ伝わる。この現象を熱伝導という。フーリエの法則では熱流束は温度勾配に比例する。" * 4 for n in range(1, 4))


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    from app.knowledge import atlas_llm, atlas_store, storage, store
    from app.news import hub_link

    shutil.rmtree(data_dir() / "knowledge", ignore_errors=True)
    storage.config_path().unlink(missing_ok=True)
    storage._cache = None
    store._schema_ready.clear()
    atlas_store.reset_memory()
    monkeypatch.setattr(atlas_llm, "_last_busy", None)

    def forbidden(*a, **kw):
        raise AssertionError("手元の本の処理が Noesis を呼んだ（区分の引き継ぎの違反）")
    monkeypatch.setattr(hub_link, "call", forbidden)
    yield
    atlas_store.reset_memory()


class FakeLlm:
    def __init__(self, monkeypatch, verdict="include", fields=("熱",)):
        from app.knowledge import atlas_llm

        self.prompts: list[str] = []
        self.verdict, self.fields = verdict, list(fields)

        async def ask(system, user, *, max_tokens=2048, model="", meter=None, temperature=0.1):
            self.prompts.append(user)
            if "取り込むかどうかの判定" in user:
                out = json.dumps({"summary": "熱伝導の本。", "verdict": self.verdict, "reason": "原理", "kinds": ["原理"], "fields": self.fields}, ensure_ascii=False)
            else:
                out = json.dumps({"items": [{"concept": "熱伝導", "kind": "definition", "text": "熱が温度の高い所から低い所へ伝わる現象。", "quote": "この現象を熱伝導という", "chunk": 0},
                                            {"concept": "嘘", "kind": "principle", "text": "x", "quote": "本文にない文", "chunk": 0}]}, ensure_ascii=False)
            if meter is not None:
                meter.llm(len(user), len(out))
            return out

        monkeypatch.setattr(atlas_llm, "ask", ask)


def _doc(policy=POLICY, ext="b1", body=BODY, title="熱の本", meta=None) -> str:
    from app.knowledge import store

    if store.find_collection("books") is None:
        store.create_collection("books", shard="general", kind="book")
    m = {"policy": policy, "book": {"year": 1998, "authors": ["某"]}}
    m.update(meta or {})
    d = store.add_document("books", [store.NewChunk(body[:200])], ext_id=ext, body=body, title=title, meta=m, ai_use=policy["ai_use"])
    return f"general:{d['doc_id']}"


def _run_all():
    from app.knowledge import atlas_queue

    async def go():
        while await atlas_queue.process_next():
            pass

    asyncio.run(go())


def test_local_book_runs_all_stages_into_meta_and_never_calls_noesis(monkeypatch):
    from app.knowledge import atlas_queue, atlas_store, atlas_worker, documents

    llm = FakeLlm(monkeypatch)
    ref = _doc()
    q = atlas_queue.enqueue(ref)
    assert q["state"] == "queued" and q["stages_todo"] == ["triage", "p2", "p3"]
    item = atlas_store.get(ref)
    assert item["source"] == "local" and item["ai_use"] == "local_only" and item["sensitivity"] == "confidential"          # 区分を引き継ぐ
    _run_all()
    doc = documents.get_document(ref)
    at = doc["meta"]["atlas"]
    assert at["triage"]["verdict"] == "include" and at["stages"] == atlas_worker.versions()
    assert at["p2"]["chunks"] >= 1 and at["extract"]["as_of"] == 1998 and at["extract"]["a_failed"] >= 1
    claims = at["claims"]
    assert [c["concept"] for c in claims] == ["熱伝導"] and claims[0]["status"] == "unverified" and claims[0]["quote"] == "この現象を熱伝導という" and claims[0]["as_of"] == 1998
    assert at["mentions"][0]["concept"] == "熱伝導" and at["mentions"][0]["review_status"] == "pending"
    done = atlas_store.get(ref)
    assert done["state"] == "done" and done["metrics"]["claims"] == 1 and done["metrics"]["a_failed"] >= 1
    assert done["metrics"]["stage"]["triage"]["calls"] == 1 and done["metrics"]["stage"]["p3"]["calls"] >= 1
    assert any("1998 年" in p and "時点の記述" in p for p in llm.prompts)
    assert doc["ai_use"] == "local_only" and documents.document_text(ref) == BODY          # 原文は変わらない


def test_prohibited_book_is_refused_with_a_reason():
    from app.knowledge import atlas_queue

    ref = _doc(NG_POLICY, ext="s1")
    with pytest.raises(atlas_queue.QueueError) as exc:
        atlas_queue.enqueue(ref)
    assert "利用条件" in str(exc.value) and exc.value.status == 422


def test_hold_stops_at_triage_and_include_continues(monkeypatch):
    from app.knowledge import atlas_queue, atlas_store, documents

    FakeLlm(monkeypatch, verdict="hold")
    ref = _doc()
    atlas_queue.enqueue(ref)
    _run_all()
    at = documents.get_document(ref)["meta"]["atlas"]
    assert at["triage"]["verdict"] == "hold" and "p2" not in at and "claims" not in at          # 重い段を作らない
    assert atlas_store.get(ref)["state"] == "done" and "選別: hold" in atlas_store.get(ref)["note"]
    atlas_queue.include(ref)
    _run_all()
    at = documents.get_document(ref)["meta"]["atlas"]
    assert at["triage"]["basis"] == "manual" and at["claims"] and atlas_store.get(ref)["state"] == "done"


def test_out_of_focus_book_is_held_even_if_llm_says_include(monkeypatch):
    from app.knowledge import atlas_queue, documents

    FakeLlm(monkeypatch, verdict="include", fields=())
    ref = _doc()
    atlas_queue.enqueue(ref)
    _run_all()
    tri = documents.get_document(ref)["meta"]["atlas"]["triage"]
    assert tri["verdict"] == "hold" and "重点" in tri["reason"]


def test_title_rule_holds_without_llm(monkeypatch):
    from app.knowledge import atlas_queue, documents

    llm = FakeLlm(monkeypatch)
    ref = _doc(title="某電機會社沿革史")
    atlas_queue.enqueue(ref)
    _run_all()
    assert documents.get_document(ref)["meta"]["atlas"]["triage"]["basis"] == "rule" and llm.prompts == []


def test_stage_versions_skip_done_stages_and_rebuild_from_the_stale_one(monkeypatch):
    from app.knowledge import atlas_queue, atlas_store, atlas_worker, documents

    llm = FakeLlm(monkeypatch)
    ref = _doc()
    atlas_queue.enqueue(ref)
    _run_all()
    n = len(llm.prompts)
    again = atlas_queue.enqueue(ref)
    assert again["stages_todo"] == [] and again["state"] == "done"                     # 版が同じなら積まない
    assert atlas_queue.backfill()["up_to_date"] == 1
    cur = atlas_worker.versions()
    monkeypatch.setattr(atlas_worker, "versions", lambda: {**cur, "p3": "ex9r1"})        # 知識の抽出の版が上がった
    again = atlas_queue.enqueue(ref)
    assert again["stages_todo"] == ["p3"]                                               # 選別・P2 は飛ばし P3 だけ
    _run_all()
    after = len(llm.prompts) - n
    assert after >= 1 and not any("取り込むかどうかの判定" in p for p in llm.prompts[n:])
    assert documents.get_document(ref)["meta"]["atlas"]["stages"]["p3"] == "ex9r1"
    assert atlas_store.get(ref)["state"] == "done"


def test_backfill_counts_and_dry_run(monkeypatch):
    from app.knowledge import atlas_queue, atlas_store

    FakeLlm(monkeypatch)
    a, b = _doc(ext="a"), _doc(ext="b")
    _doc(NG_POLICY, ext="c")
    dry = atlas_queue.backfill(dry_run=True)
    assert dry["documents"] == 3 and dry["queued"] == 2 and dry["refused"] == 1 and atlas_store.items() == []
    real = atlas_queue.backfill(kind="book")
    assert real["queued"] == 2 and {i["key"] for i in atlas_store.items(states=("queued",))} == {a, b}
    assert atlas_queue.backfill()["already"] == 2
    assert atlas_queue.backfill(collection="no-such")["documents"] == 0


def test_restart_resumes_running_items_and_pause_resume(monkeypatch):
    from app.knowledge import atlas_queue, atlas_store

    FakeLlm(monkeypatch)
    ref = _doc()
    atlas_queue.enqueue(ref)
    atlas_store.upsert(ref, state="running")
    atlas_store.reset_memory()                                           # サーバーの再起動
    assert atlas_queue.recover_on_start() == 1 and atlas_store.get(ref)["state"] == "queued"
    atlas_queue.pause(ref)
    asyncio.run(atlas_queue.process_next())
    assert atlas_store.get(ref)["state"] == "paused"                     # 一時停止は回さない
    atlas_queue.resume(ref)
    _run_all()
    assert atlas_store.get(ref)["state"] == "done"


def test_busy_foreground_puts_the_book_back_to_waiting(monkeypatch):
    from app.knowledge import atlas_llm, atlas_queue, atlas_store

    llm = FakeLlm(monkeypatch)
    monkeypatch.setattr(atlas_queue, "IDLE_WAIT", 0.0)
    monkeypatch.setattr(atlas_llm, "others_active", lambda: 1)
    ref = _doc()
    atlas_queue.enqueue(ref)
    asyncio.run(atlas_queue.process_next())
    item = atlas_store.get(ref)
    assert item["state"] == "queued" and "前景" in item["note"] and llm.prompts == []


def test_cli_status_shows_per_book_measurements(monkeypatch, capsys):
    from app.knowledge import atlas_cli, atlas_queue

    FakeLlm(monkeypatch)
    ref = _doc()
    atlas_queue.enqueue(ref)
    _run_all()
    st = atlas_cli.status()
    assert st["books"] == 1 and st["by_state"] == {"done": 1} and st["totals"]["claims"] == 1 and st["totals"]["a_failed"] >= 1
    text = atlas_cli.format_status(st)
    assert ref in text and "A落" in text and "B印" in text
    assert atlas_cli.main(["status"]) == 0 and ref in capsys.readouterr().out
    assert atlas_cli.main(["backfill", "--dry-run"]) == 0
    assert json.loads(capsys.readouterr().out.split("\n（")[0])["up_to_date"] == 1


def test_ledger_survives_in_the_file_and_is_reread_when_another_process_changes_it():
    from app.knowledge import atlas_store

    atlas_store.upsert("general:9", source="local", title="x", state="queued")
    path = atlas_store._path()  # noqa: SLF001
    data = json.loads(path.read_text("utf-8"))
    data["items"]["general:9"]["title"] = "別のプロセスが書いた"
    import os
    path.write_text(json.dumps(data), "utf-8")
    os.utime(path, ns=(path.stat().st_atime_ns, path.stat().st_mtime_ns + 5_000_000))
    assert atlas_store.get("general:9")["title"] == "別のプロセスが書いた"


def test_queue_loop_sleeps_when_idle_and_wakes_when_a_book_is_queued(monkeypatch):
    """根拠: 待ちが無くても 5 秒ごとに台帳を見ていた（空回り）。待ちが無いときは眠り、足されたとき（別スレッドからでも）起こす。"""
    import threading

    from app.knowledge import atlas_queue

    FakeLlm(monkeypatch)
    monkeypatch.setenv("CONTROL_DECK_ATLAS_LOOP", "1")      # 試験の既定は係を起こさない（0）。ここでは起こして確かめる
    monkeypatch.setattr(atlas_queue, "RESCAN_SECONDS", 1.5)
    seen = []
    real = atlas_queue.process_next

    async def counted():
        seen.append(time.monotonic())
        return await real()
    monkeypatch.setattr(atlas_queue, "process_next", counted)
    ref = _doc()

    async def go():
        task = asyncio.create_task(atlas_queue.queue_loop())
        await asyncio.sleep(0.1)
        assert len(seen) == 1                                          # 起動で 1 回見て、あとは眠る
        await asyncio.sleep(0.5)
        assert len(seen) == 1                                          # 待ちが無いあいだは台帳を見ない
        await asyncio.sleep(1.4)
        assert len(seen) == 2                                          # 見回りの間隔（RESCAN_SECONDS）で 1 回だけ見る
        before = len(seen)
        await asyncio.to_thread(atlas_queue.enqueue, ref)              # 別スレッド（API の処理）から足す
        for _ in range(100):
            await asyncio.sleep(0.05)
            if atlas_store.get(ref)["state"] == "done":
                break
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        return before

    from app.knowledge import atlas_store

    before = asyncio.run(go())
    assert atlas_store.get(ref)["state"] == "done" and len(seen) > before     # 足されてすぐ（見回りを待たず）処理された
    assert atlas_queue._wake is None and atlas_queue._wake_loop is None       # 係が終わったら知らせの口は閉じる
