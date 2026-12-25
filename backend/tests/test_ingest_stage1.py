"""取り込みの統廃合 段 1: 区分・保存・AI 利用の判定は入口（knowledge/intake.py）の 1 か所、後の段は方針（meta.policy）に従う。

根拠: 2026-11-29 利用者「ライセンス判定は入口を統合し、その前で判定してから登録。いろんな経路で判定しない」。
棚卸し ~/ControlDeck-評価/2026-11-29-取り込みとRAG構築の道の棚卸し.md（6 章の書き込み時の判定 9 か所・案 A）。
目的は 4 つ。
1. 各入口（API・ノード・会話の添付・特許文献・ニュース・公開データ・一括・作り直し）が intake を通り、方針が文書に付くこと。
2. 判定（区分の決定・公開化の SQL・ai_use の分岐）が入口の外のコードに無いこと（コードの検査）。
3. 後の段（守る資料の判定・埋め込み）が方針の値に従うこと。方針の無い古い文書・列と食い違う方針は従来の推測へ戻る（安全側）。
4. PDF の読みを pdf_ingest へ寄せても結果が劣らないこと（旧 pypdf との語の再現率）。旧 rag の片付けは一致したものだけを動かすこと。
"""
from __future__ import annotations

import asyncio
import io
import re
import shutil
import sqlite3
import zlib
from pathlib import Path

import numpy as np
import pytest

from app.config import data_dir


@pytest.fixture(autouse=True)
def fresh():
    from app.knowledge import storage, store

    shutil.rmtree(data_dir() / "knowledge", ignore_errors=True)
    shutil.rmtree(data_dir() / "rag", ignore_errors=True)
    storage.config_path().unlink(missing_ok=True)
    storage._cache = None
    store._schema_ready.clear()
    yield
    store._schema_ready.clear()


def _no_embed(monkeypatch):
    from app.knowledge import ingest
    from app.workflows import rag

    async def fake_batched(texts, cfg, api_key):
        return [np.ones(4, dtype=np.float32) for _ in texts]

    async def fake_embed(chunks, collection):
        for c in chunks:
            c.vector = np.ones(4, dtype=np.float32)
        return "fake", True

    monkeypatch.setattr(rag, "_embed_batched", fake_batched)
    monkeypatch.setattr(ingest, "_embed", fake_embed)


def _policy(collection: str, doc_id: int) -> dict:
    from app.knowledge import documents, store

    return documents.get_document(f"{store.require_collection(collection).shard}:{doc_id}")["meta"]["policy"]


def test_every_entrance_goes_through_intake_and_gets_a_policy(monkeypatch):
    """目的: 入口ごとに種類が intake へ渡り、区分・AI 利用・守るかが方針として文書に付く。
    根拠: 棚卸し 6 章。経路ごとに区分を決めていたため、更新漏れが穴になりうる。"""
    from app.knowledge import ingest, intake, store
    from app.news import rag as news_rag
    from app.workflows import rag

    _no_embed(monkeypatch)
    seen: list[str] = []
    real = intake.admit

    def spy(collection, license_input=None, **kwargs):
        seen.append(kwargs.get("kind", "document"))
        return real(collection, license_input, **kwargs)

    monkeypatch.setattr(intake, "admit", spy)

    # 汎用（画面・API）／ワークフローのノード／会話の添付
    out = asyncio.run(rag.add_document("notes", "一般の資料です。" * 20, "memo"))
    assert _policy("notes", out["doc_id"])["kind"] == "document"
    out = asyncio.run(rag.add_document("wf", "ノードの資料。" * 20, "wf", kind="workflow"))
    assert _policy("wf", out["doc_id"])["kind"] == "workflow"
    out = asyncio.run(rag.add_document("chat-0123456789abcdef", "会話の資料。" * 20, "att", kind="conversation"))
    pol = _policy("chat-0123456789abcdef", out["doc_id"])
    assert pol["sensitivity"] == "confidential" and pol["kind"] == "conversation" and pol["protected"] is False
    # 特許文献: 既定は機密（守る）。public=True のときだけ公開（同じ 1 回の書き込みで決まる＝後から SQL で書き換えない）
    intake.create_collection("lit", policy_kind="patent_literature", shard="patents", kind="patent")
    secret = asyncio.run(rag.add_document("lit", "自分のアイデアのメモ。" * 20, "idea", kind="patent_literature"))
    published = asyncio.run(rag.add_document("lit", "公開済みの公報。" * 20, "gazette", kind="patent_literature", public=True))
    assert _policy("lit", secret["doc_id"])["protected"] is True
    assert _policy("lit", published["doc_id"])["protected"] is False
    assert _policy("lit", published["doc_id"])["sensitivity"] == "public"
    # テキストの取り込み（ingest）／一括
    asyncio.run(ingest.ingest_text("notes", "別の資料。" * 20, title="t", ext_id="x1"))
    # ニュース（公開）
    item = {"title": "記事", "source": "S", "url": "https://example.invalid/a", "published_at": "2026-11-30", "summary": "要約",
            "topics": [], "kind": "news", "source_key": "rss:s", "gist": ""}
    asyncio.run(news_rag.ingest_items([item], {}))
    doc = store.list_documents("news")[0]
    assert doc["sensitivity"] == "public" and _policy("news", doc["id"])["kind"] == "news"
    assert {"document", "workflow", "conversation", "patent_literature", "news"} <= set(seen)


def test_bulk_import_clamps_public_rows_in_a_confidential_collection_via_intake(tmp_path, monkeypatch):
    """目的: 機密の資料集へ public の行を入れても機密のまま（入口の規則）。allow_public を明示したときだけ公開。件数は sensitivity_kept。"""
    from app.knowledge import bulk, store

    _no_embed(monkeypatch)
    store.create_collection("bulk-conf")
    path = tmp_path / "rows.ndjson"
    path.write_text('{"title":"a","text":"本文あ","sensitivity":"public"}\n{"title":"b","text":"本文い"}\n', encoding="utf-8")
    out = asyncio.run(bulk.import_file("bulk-conf", path))
    assert out["imported"] == 2 and out["sensitivity_kept"] == 1
    assert {d["sensitivity"] for d in store.list_documents("bulk-conf")} == {"confidential"}
    store.create_collection("bulk-conf2")
    out = asyncio.run(bulk.import_file("bulk-conf2", path, allow_public=True))
    assert out["sensitivity_kept"] == 0
    assert {d["sensitivity"] for d in store.list_documents("bulk-conf2")} == {"public", "confidential"}


def test_write_refuses_values_not_decided_by_intake():
    """目的: write へ区分・AI 利用を直接渡せない（経路が自前で決めない）。方針の無い入れ物は書けない。"""
    from app.knowledge import intake, store

    store.create_collection("w")
    adm = intake.admit("w")
    with pytest.raises(store.KnowledgeError):
        intake.write(adm, [store.NewChunk("x")], sensitivity="public")
    with pytest.raises(store.KnowledgeError):
        intake.write(adm, [store.NewChunk("x")], ai_use="allowed")
    with pytest.raises(store.KnowledgeError):
        intake.write(intake.Admission(collection="w", shard="general"), [store.NewChunk("x")])
    with pytest.raises(store.KnowledgeError):
        intake.create_collection("pub", policy_kind="document", sensitivity="public")   # 公開の資料集は公開の種類だけが作れる
    assert intake.create_collection("pub2", policy_kind="news", shard="news", kind="news").sensitivity == "public"
    assert intake.create_collection("sec", policy_kind="patent_literature", shard="patents", kind="patent").sensitivity == "confidential"


def test_decisions_do_not_exist_outside_intake():
    """目的: 区分・公開化・AI 利用の分岐が入口の外のコードに無い（コードの検査。判定を経路ごとに書き戻さない）。
    根拠: 利用者の決定「いろんな経路で判定しない」。許す場所: intake.py（決める所）・store.py（値の検証と列の定義）・
    protection.py（方針を読む所）・devdata（開発用の見本）・各 router の入力検証。"""
    app_dir = Path(__file__).resolve().parents[1] / "app"
    banned = {
        r"UPDATE\s+documents\s+SET\s+sensitivity": "文書の区分を SQL で書き換える",
        r"sensitivity\s*=\s*[\"'](?:public|confidential)[\"']": "区分を経路が決める（create_collection／add_document の引数）",
        r"\bai_use\s+in\s+\(\s*[\"'](?:local_only|allowed)": "AI 利用の分岐（入口の方針 Admission.embed_allowed を読む）",
    }
    allowed = {"knowledge/intake.py", "knowledge/store.py", "knowledge/protection.py", "devdata/seed.py",
               "knowledge/standards_license.py",    # ライセンスの判定器そのもの（intake だけが呼ぶ）
               "knowledge/documents.py"}            # 読み出し側の関門（答えを作るモデルへ渡してよいか。入口の値を読むだけ）
    found = []
    for path in app_dir.rglob("*.py"):
        rel = path.relative_to(app_dir).as_posix()
        if rel in allowed or not (rel.startswith(("knowledge/", "workflows/", "news/", "patents/", "web_collector/"))):
            continue
        text = path.read_text(encoding="utf-8")
        for pattern, why in banned.items():
            for m in re.finditer(pattern, text):
                line = text[: m.start()].count("\n") + 1
                found.append((rel, line, why))
    assert found == [], found


def test_protection_reads_policy_and_falls_back_to_inference():
    """目的: 守る資料かは方針の値を読む。方針が無い古い文書・列と食い違う方針は、分野・区分からの推測（安全側）。"""
    from app.knowledge import protection

    base = {"shard": "patents", "sensitivity": "confidential", "ai_use": "allowed"}
    assert protection.is_protected_doc(base) is True                                  # 方針なし: 従来の推測
    assert protection.is_protected_doc({**base, "sensitivity": "public"}) is False
    pol = {"v": 1, "protected": False, "sensitivity": "confidential", "ai_use": "allowed"}
    assert protection.is_protected_doc({**base, "policy": pol}) is False              # 方針が優先
    assert protection.is_protected_doc({**base, "policy": '{"v":1,"protected":true,"sensitivity":"confidential","ai_use":"allowed"}',
                                        "shard": "general"}) is True                  # 検索の行は JSON 文字列
    stale = {**pol, "sensitivity": "public"}                                           # 列は confidential に戻った＝古い方針
    assert protection.is_protected_doc({**base, "policy": stale}) is True              # 推測へ戻る（守る側）
    assert protection.is_protected_doc({**base, "ai_use": "local_only", "policy": {**pol, "ai_use": "local_only"}}) is True
    # 列が外へ出すなと言うものは、方針が何と言っても守る
    assert protection.is_protected_doc({"shard": "general", "ai_use": "prohibited",
                                        "policy": {**pol, "ai_use": "prohibited", "protected": False}}) is True


def test_search_rows_carry_policy_and_cloud_search_follows_it(monkeypatch):
    """目的: 検索の行に方針が載り、後段（守る資料の除外）がそれに従う。特許の機密文書は cloud 向けに出ない。"""
    from app.knowledge import intake, store
    from app.workflows import rag

    _no_embed(monkeypatch)
    intake.create_collection("lit", policy_kind="patent_literature", shard="patents", kind="patent")
    asyncio.run(rag.add_document("lit", "機密のインバータの案。" * 10, "idea", kind="patent_literature"))
    asyncio.run(rag.add_document("lit", "公開のインバータの公報。" * 10, "gazette", kind="patent_literature", public=True))
    hits = store.search(["lit"], "インバータ", mode="fulltext", limit=10)
    assert hits and all(h["policy"] for h in hits)
    cloud = store.search_all("インバータ", consumer="cloud", mode="fulltext")
    assert cloud and {h["sensitivity"] for h in cloud} == {"public"}
    assert {h["sensitivity"] for h in store.search_all("インバータ", consumer="local", mode="fulltext")} == {"public", "confidential"}


def test_embedding_follows_prohibited_ai_use(monkeypatch):
    """目的: 利用が prohibited の資料は埋め込み（AI 処理）へ送らない。後の段は方針に従うだけ（自分では判定しない）。"""
    from app.knowledge import ingest, store

    calls = []

    async def spy(chunks, collection):
        calls.append(collection)
        return "m", True

    monkeypatch.setattr(ingest, "_embed", spy)
    store.create_collection("emb")
    asyncio.run(ingest.ingest_text("emb", "禁止の資料。", title="n", ai_use="prohibited", ext_id="p"))
    assert calls == []
    asyncio.run(ingest.ingest_text("emb", "許す資料。", title="o", ext_id="a"))
    assert calls == ["emb"]


# ---- PDF の読みの統一 ----

def _text_pdf(pages: list[str]) -> bytes:
    objs: list = ["<< /Type /Catalog /Pages 2 0 R >>", ""]
    kids = []
    font = len(pages) * 2 + 3
    for i, text in enumerate(pages):
        page_no, content_no = 3 + i * 2, 4 + i * 2
        kids.append(f"{page_no} 0 R")
        lines = "".join(f"BT /F1 12 Tf 40 {760 - 18 * j} Td ({line}) Tj ET\n" for j, line in enumerate(text.split("\n")))
        stream = zlib.compress(lines.encode())
        objs.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 {font} 0 R >> >> "
                    f"/Contents {content_no} 0 R >>")
        objs.append((f"<< /Length {len(stream)} /Filter /FlateDecode >>\nstream\n", stream))
    objs[1] = f"<< /Type /Pages /Kids [{' '.join(kids)}] /Count {len(pages)} >>"
    objs.append("<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    out, offsets = bytearray(b"%PDF-1.4\n"), []
    for n, obj in enumerate(objs, 1):
        offsets.append(len(out))
        if isinstance(obj, tuple):
            out += f"{n} 0 obj\n{obj[0]}".encode() + obj[1] + b"\nendstream\nendobj\n"
        else:
            out += f"{n} 0 obj\n{obj}\nendobj\n".encode()
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    for off in offsets:
        out += f"{off:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)


@pytest.mark.skipif(shutil.which("pdftotext") is None, reason="pdftotext が無い")
def test_chat_attachment_and_web_pdf_use_the_main_parser_and_are_not_worse_than_pypdf():
    """目的: チャット添付の PDF の読みを知識の取り込みと同じ pdf_ingest（Poppler）へ寄せても、結果が劣らない。Web 調査の PDF も劣らない
    （2026-12-25 から pypdfium2 を別プロセスで使い、URL からの取り込みだけが pdf_ingest。戻り値に、読んだ物の名前が付いた）。
    根拠: 棚卸し D3。旧 pypdf との比較（実 PDF 5 本: 語の再現率 0.87〜1.00・差は pypdf の語頭欠落。速さは 2〜3 倍）。"""
    from pypdf import PdfReader

    from app.knowledge import pdf_ingest
    from app.web_collector import fetch
    from app.workflows import pdf_import

    pages = ["Rated voltage is 200 volts.\nHousing material is flame retardant resin.",
             "Electrostatic discharge immunity test.\nContact discharge levels 2 kV 4 kV 6 kV 8 kV."]
    data = _text_pdf(pages)
    old = "\n\n".join(p.extract_text() or "" for p in PdfReader(io.BytesIO(data)).pages)
    text, count = pdf_import.extract(data)
    assert count == 2
    words = lambda t: set(re.findall(r"[A-Za-z]{4,}", t))  # noqa: E731
    assert words(old) <= words(text)                                  # 旧の語はすべて新にもある（劣らない）
    for layout, reader in ((False, "pypdfium2"), (True, "pdftotext")):
        web, used = asyncio.run(fetch._pdf_text(data, 10_000, layout))
        assert used == reader and words(old) <= words(web) and web.count("discharge") == 2
    assert "Housing" in text
    # PDF の読みが pypdf へ戻っていないこと（読みは pdf_ingest の 1 系統）
    app_dir = Path(pdf_ingest.__file__).resolve().parents[1]
    users = [p.relative_to(app_dir).as_posix() for p in app_dir.rglob("*.py") if "import PdfReader" in p.read_text(encoding="utf-8")]
    assert users == []
    # ページ上限・OCR の上限が効く（長い PDF を丸ごと読まない）
    many = _text_pdf([f"Page number {i}" for i in range(30)])
    short, total = asyncio.run(pdf_ingest.extract_text(many, max_pages=5, ocr=False))
    assert total == 5 and "Page number 4" in short and "Page number 5" not in short


# ---- 分割の方式 ----

def test_unused_chunk_strategies_are_removed_and_old_configs_fall_back():
    """目的: 本番の全コレクションが使っていない方式（fixed・sentence・paragraph）を消す。既存の設定は再帰分割として扱う。
    根拠: 本番 general 59 コレクションは全て recursive（読み取りで確認）。markdown は Web・特許文献が使うので残す。"""
    from app.workflows import chunkers, rag

    assert chunkers.STRATEGIES == ["recursive", "markdown", "parent_child"]
    assert rag._merged({"strategy": "fixed"})["strategy"] == "recursive"
    assert rag._merged({"strategy": "markdown"})["strategy"] == "markdown"
    assert [c.text for c in chunkers.chunk("甲。乙。", {"strategy": "sentence"})] == ["甲。乙。"]    # 未知の方式は再帰分割


# ---- 旧 rag/*.db の片付け ----

def _legacy_db(name: str, texts: list[str]) -> Path:
    path = data_dir() / "rag" / f"{name}.db"
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")
    conn.execute("CREATE TABLE documents (id INTEGER PRIMARY KEY, source TEXT, added_at REAL, chunk_count INTEGER, meta TEXT)")
    conn.execute("CREATE TABLE chunks (id INTEGER PRIMARY KEY, doc_id INTEGER, text TEXT, parent TEXT, "
                 "embedding BLOB, dim INTEGER, idx INTEGER)")
    conn.execute("INSERT INTO meta VALUES ('config', '{}')")
    conn.execute("INSERT INTO documents VALUES (1, 'web', 1700000000.0, ?, '{}')", (len(texts),))
    for i, t in enumerate(texts):
        conn.execute("INSERT INTO chunks (doc_id, text, parent, embedding, dim, idx) VALUES (1, ?, NULL, NULL, NULL, ?)", (t, i))
    conn.commit()
    conn.close()
    return path


def test_legacy_cleanup_moves_only_files_that_match_the_migrated_data(tmp_path):
    """目的: 旧 data/rag/*.db は、移行先に同じ断片が全部あるものだけを（消さずに）移す。未移行・不一致は動かさない。
    根拠: 棚卸し D10。本番では利用者の了承の後にだけ実行する（既定は検証だけ）。"""
    from app.knowledge import migrate, store

    ok = _legacy_db("chat-aaaaaaaaaaaaaaaa", ["りんごの話", "みかんの話"])
    bad = _legacy_db("chat-bbbbbbbbbbbbbbbb", ["車の話"])
    pending = _legacy_db("chat-cccccccccccccccc", ["未移行"])
    migrate.import_legacy_collection(ok)
    migrate.import_legacy_collection(bad)
    # 移行先を後から壊す（断片の本文が違う）
    ref = store.require_collection("chat-bbbbbbbbbbbbbbbb")
    conn = store.connect(ref.shard)
    conn.execute("UPDATE chunks SET text='違う' WHERE collection_id=?", (ref.id,))
    conn.commit()
    conn.close()
    dry = migrate.clean_legacy(tmp_path / "backup")
    assert dry["dry_run"] and dry["moved"] == [] and ok.exists() and bad.exists() and pending.exists()
    assert {m["name"] for m in dry["mismatch"]} == {"chat-bbbbbbbbbbbbbbbb", "chat-cccccccccccccccc"}
    done = migrate.clean_legacy(tmp_path / "backup", apply=True)
    assert done["moved"] == ["chat-aaaaaaaaaaaaaaaa"]
    assert not ok.exists() and (tmp_path / "backup" / ok.name).exists()      # 消さずに移した（戻せる）
    assert bad.exists() and pending.exists()
    with pytest.raises(ValueError):
        migrate.clean_legacy(None, apply=True)


def test_standards_are_protected_even_if_the_policy_says_otherwise():
    """規格の分野は、meta の方針が「守らない」と言っていても守る（方針が壊れた・書き換えられたときの二重の守り）。
    根拠: 2026-11-30 Claude のレビュー（判定を入口へ寄せた後も、規格の流出だけは分野で必ず止める）。"""
    from app.knowledge import protection
    doc = {"collection": "standards", "shard": "standards", "sensitivity": "confidential", "ai_use": "allowed",
           "meta": {"policy": {"protected": False, "sensitivity": "confidential", "ai_use": "allowed"}}}
    assert protection.is_protected_doc(doc)
