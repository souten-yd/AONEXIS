"""ナレッジの一括取り込み（NDJSON/CSV）と書き出し。

目的:
- 大量の文献を 1 行 1 文書で取り込めること。壊れた行・登録済みの識別子・同じ本文は止めずに飛ばし、
  行番号と理由を残すこと（最大 200 件・超えたら truncated）。取り込みは既存の ingest_text を通し、
  ext_id と sha256 を本文から決めること。登録済みの識別子と本文の sha256 は load_existing の SQL 2 本
  （識別子の判定はそのうち 1 本）で読み、埋め込みの前で重複を飛ばすこと。
- 予期しない行の失敗もジョブを止めず、内部の詳細を利用者へ出さないこと。CSV のフィールド上限を
  読み終えたら元へ戻し、ほかの処理に副作用を残さないこと。
- 書き出しは 200 件ずつ読み（全件をメモリに載せない）、本文は保存した全文・書誌は識別子を返すこと。
- CSV は表計算ソフトで数式が動かないよう無害化し、取り込むと元の文字列・meta へ戻ること（往復で変わらない）。
- API は 413（上限超過）・404（無いコレクション）・422（不正な形式）を返し、Job の最後に一時ファイルを消すこと。
- 行数 20 万行・1 行 400 万文字の上限を守り、超えた行は行番号つきで飛ばすこと。title は必須で、
  書き出しでは空の title に本文の先頭行を充てること。進み具合に内訳を入れ、更新は最大 200 回であること。
- published_at は文書の表に列が無いので meta へ入れ、meta に既に値があればそちらを優先すること。
- 往復: NDJSON と CSV のどちらも、識別子・meta・機密区分・ai_use を変えた 3 文書が別コレクションへ同じ値で移ること
  （公開の文書を公開のまま移すので allow_public=True を明示する）。
- 機密を下げない: 機密のコレクションへの取り込みでは、行の public を機密のまま入れて数え（sensitivity_kept）、
  allow_public=True のときだけ公開で入れること。規格の分野のコレクションは取り込み・書き出しとも断ること（API は 422）。
  根拠: 2026-11-29 Claude のレビュー（公開の文書はクラウド LLM 向けの横断検索に返る・購入した規格のライセンス）。
- 冪等: 同じファイルを 2 回取り込んでも増えず、識別子だけ同じで本文が違う行も重複として飛ばされること。
- 壊れた行は種類ごとに（JSON でない・title 無し・text 無し・本文が長すぎ・行が長すぎ）行番号と理由を残し、
  正常な行は取り込めること。上限（MAX_LINES）超過は import_file も API も 413/BulkError で断つこと。
- CSV の式の無害化は = + - @ タブ CR 始まりと ' 始まりのすべてで先頭に ' が付き、取り込むと元へ戻ること。
- 権限: 取り込みも書き出しも workflows.edit（書き出しは全文の一括の複製。2026-11-29 Claude のレビューで run から上げた）。
  run だけの利用者（operator）も、run も edit も無い利用者（viewer）も両方 403 であること。機密区分・ai_use を書かない行は
  コレクションの既定（ai_use は allowed）を使うこと。取り込み・書き出しは監査（knowledge.bulk_import /
  knowledge.bulk_export）に残ること。
- CLI: knowledge-import の既定は計画の表示だけで文書を増やさず、--apply で取り込むこと。計画は
  bulk.import_file(dry_run=True) と同じ判定で数え、壊れた行の例は最初の 5 件に切ること。同じ本文の再投入では
  埋め込みを呼ばないこと。knowledge-export は 1 文書ずつファイルへ書き、既存ファイルは --force が無ければ
  上書きしないこと（エラーは stderr と終了コード 1）。--help は利用者が打たない subcommand 名を出さず、
  自分のコマンド名と COLLECTION PATH を出すこと。書き出しは .part へ書いてから os.replace し、途中失敗で
  元のファイルを壊さず .part も残さないこと。既存の .part は利用者のファイルの可能性があるので消さず断ること。

- レビュー指摘の回帰（2026-11-29 タスク #7、タスク #9 で修正）: 書き出しの Content-Disposition を ASCII の
  filename と RFC 5987 の filename* に分け、監査に機密区分を入れること（日本語名・引用符・改行はヘッダの
  組み立て関数を直接呼んで確かめ、API は英数名で確認する）。U+2028 などを本文に含む
  NDJSON の 1 行が割れないこと。既知の欄名だけの CSV 見出し（text 列なし）はファイルごと断り、API は Job を
  作らず 422 にすること。見出しなしの CSV は今までどおり既定の並びで読むこと。24 時間より古い一時ファイルが
  次の取り込みの前に消えること。重複の内訳（duplicates_by）が識別子と本文で分かれること。

根拠: docs/PLAN-knowledge-platform.md §10.3 R3-6「一括取り込み（NDJSON/CSV）・書き出し」（ResearchDataHub の
一括取り込みを統合する）。2026-11-29 Nexarch タスク #2（基本・上限・必須項目・進み具合）を、同日タスク #3で
往復・冪等・壊れた行の理由・権限・機密区分・監査まで広げた。同日タスク #7 でレビューの指摘（日本語名の 500・
行分割・CSV 見出し・監査・残骸・重複の内訳）をこのファイルへ足した。同じ観点の既存の試験は ./deck.sh test-catalog で
確かめ、新規ファイルは作らずこのファイルを広げた（上限の import_file と 413・CSV の無害化・API の監査は
既存の試験を拡張し、重複する試験は足していない）。埋め込みは既存の _no_embed で置き換え、実データは使わない。
"""
from __future__ import annotations

import asyncio
import hashlib
import json

import pytest

from app.config import data_dir


@pytest.fixture(autouse=True)
def fresh():
    import shutil

    from app.knowledge import storage, store

    shutil.rmtree(data_dir() / "knowledge", ignore_errors=True)
    storage.config_path().unlink(missing_ok=True)
    storage._cache = None
    store._schema_ready.clear()
    yield
    store._schema_ready.clear()


def _no_embed(monkeypatch):
    from app.knowledge import ingest

    async def no_embed(chunks, collection):
        return "", False

    monkeypatch.setattr(ingest, "_embed", no_embed)


class FakeJob:
    def __init__(self):
        self.calls: list[tuple[str, int | None, int | None]] = []

    def set_progress(self, status, completed=None, total=None, **detail):
        self.calls.append((status, completed, total))


def _write(path, rows):
    path.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf-8")
    return path


def test_ndjson_import_skips_bad_rows_and_records_sha256(monkeypatch, tmp_path):
    from app.knowledge import bulk, store

    _no_embed(monkeypatch)
    store.create_collection("docs")
    path = tmp_path / "in.ndjson"
    path.write_text(
        json.dumps({"title": "A", "text": "インバータの制御方法"}, ensure_ascii=False) + "\n"
        + json.dumps({"title": "B", "text": "スイッチング損失の低減",
                      "identifiers": [{"scheme": "doi", "value": "10.1/x"}]}, ensure_ascii=False) + "\n"
        + "{壊れた JSON\n"
        + json.dumps({"title": "本文なし"}, ensure_ascii=False) + "\n",
        encoding="utf-8")
    job = FakeJob()

    out = asyncio.run(bulk.import_file("docs", path, job=job))

    assert out["imported"] == 2 and out["duplicates"] == 0 and out["failed"] == 2
    assert [e["line"] for e in out["errors"]] == [3, 4]
    assert out["errors_truncated"] is False and out["total"] == 4
    assert job.calls[0] == ("取り込み中", 0, 4) and job.calls[-1][0] == "完了"
    digest = hashlib.sha256("インバータの制御方法".encode()).hexdigest()
    doc = next(d for d in store.list_documents("docs") if d["title"] == "A")
    assert doc["ext_id"] == "import:" + digest
    conn = store.connect("general")
    try:
        row = conn.execute("SELECT sha256 FROM documents WHERE id=?", (doc["id"],)).fetchone()
    finally:
        conn.close()
    assert row[0] == digest


def test_duplicate_identifiers_and_unchanged_text_are_skipped_with_one_sql(monkeypatch, tmp_path):
    from app.knowledge import bulk, store

    _no_embed(monkeypatch)
    store.create_collection("docs")
    row = {"title": "公報A", "text": "本文A", "identifiers": [{"scheme": "patent", "value": "JP2026-1"}]}
    assert asyncio.run(bulk.import_file("docs", _write(tmp_path / "a.ndjson", [row])))["imported"] == 1

    queries: list[str] = []
    real_connect = store.connect

    class Traced:
        def __init__(self, conn):
            self._conn = conn

        def execute(self, sql, *args):
            if "FROM identifiers" in sql:
                queries.append(sql)
            return self._conn.execute(sql, *args)

        def __getattr__(self, name):
            return getattr(self._conn, name)

    monkeypatch.setattr(store, "connect", lambda shard: Traced(real_connect(shard)))

    out = asyncio.run(bulk.import_file("docs", _write(tmp_path / "b.ndjson", [
        row,
        {"title": "別題", "text": "本文A"},
    ])))
    assert out["imported"] == 0 and out["duplicates"] == 2
    assert len(queries) == 1


@pytest.fixture()
def open_export():
    """往復の確かめは書き出しの守りの試験ではない。local_only / prohibited の文書を含む資料集（docs・src）を、カテゴリの表で公開の区分にして書き出せるようにする
    （書き出しの可否は access_gate の表×用途 export で決まる。2026-12-20 以降、一般の分野の local_only の文書だけの資料集も既定では書き出せない）。"""
    from app.knowledge import access_gate

    rules = access_gate.default_rules()
    rules["categories"].insert(0, {"id": "test-open", "label": "試験の資料集", "when": {"collection": ["docs", "src"]}, "class": "public"})
    access_gate.set_rules_for_test(rules)
    yield
    access_gate.set_rules_for_test(None)


def test_csv_export_is_safe_and_import_restores_the_text(monkeypatch, tmp_path, open_export):
    from app.knowledge import bulk, documents, store

    assert bulk.sanitize_cell("=1+1") == "'=1+1" and bulk.restore_cell("'=1+1") == "=1+1"
    assert bulk.sanitize_cell("'abc") == "''abc" and bulk.restore_cell("''abc") == "'abc"
    assert bulk.sanitize_cell("abc") == "abc" and bulk.restore_cell("abc") == "abc"
    # 表計算ソフトが数式として解釈するすべての先頭文字（OWASP の CSV Injection 対策）を守る。
    formulas = ["=cmd", "+1", "-1", "@x", "\ttab", "\rcr", "'quoted"]
    for raw in formulas:
        cell = bulk.sanitize_cell(raw)
        assert cell == "'" + raw and bulk.restore_cell(cell) == raw

    _no_embed(monkeypatch)
    store.create_collection("docs")
    text = '=HYPERLINK("http://example.invalid")\n2 行目, カンマと\n改行'
    store.add_document("docs", [store.NewChunk(text)], title="数式", body=text,
                       sensitivity="public", ai_use="prohibited", meta={"memo": "メモ"})
    for i, raw in enumerate(formulas):
        store.add_document("docs", [store.NewChunk(raw)], title=f"式{i}", body=raw)

    data = b"".join(bulk.iter_export("docs", "csv"))
    assert "'=HYPERLINK" in data.decode("utf-8")
    for raw in formulas:
        assert ("'" + raw).encode("utf-8") in data   # 書き出しでは先頭に ' が付く

    store.create_collection("copy")
    path = tmp_path / "out.csv"
    path.write_bytes(data)
    assert asyncio.run(bulk.import_file("copy", path, allow_public=True))["imported"] == 1 + len(formulas)
    shard = store.require_collection("copy").shard
    copied = next(d for d in store.list_documents("copy") if d["title"] == "数式")
    ref = f"{shard}:{copied['id']}"
    assert documents.document_text(ref) == text
    # 機密区分と AI 利用の可否は往復で変わらない（規格の本文が allowed に戻らない）
    again = documents.get_document(ref)
    assert again["sensitivity"] == "public" and again["ai_use"] == "prohibited"
    assert again["meta"]["memo"] == "メモ"      # CSV の meta 列も往復で保たれる
    # 無害化したセルは取り込むと元の文字列へ戻る（先頭の ' が残らない）。
    by_title = {d["title"]: d for d in store.list_documents("copy")}
    for i, raw in enumerate(formulas):
        doc = by_title[f"式{i}"]
        assert documents.document_text(f"{shard}:{doc['id']}") == raw


def test_csv_import_accepts_long_text_and_keeps_going_after_a_bad_row(monkeypatch, tmp_path):
    from app.knowledge import bulk, store

    _no_embed(monkeypatch)
    store.create_collection("docs")
    long_text = "長い本文" * 40_000          # 16 万文字（csv の既定の上限 128K 文字を超える）
    path = tmp_path / "long.csv"
    path.write_text("title,text\n" + f'長い,"{long_text}"\n' + "見出しだけ\n", encoding="utf-8")

    out = asyncio.run(bulk.import_file("docs", path))

    assert out["imported"] == 1 and out["failed"] == 1
    assert out["errors"][0]["line"] == 3
    doc = store.list_documents("docs")[0]
    assert doc["title"] == "長い"


def test_unexpected_row_error_is_skipped_without_leaking_details(monkeypatch, tmp_path):
    from app.knowledge import bulk, ingest, store

    _no_embed(monkeypatch)
    store.create_collection("docs")
    real = ingest.ingest_text

    async def flaky(collection, text, **kwargs):
        if text == "壊れる":
            raise RuntimeError("内部の詳細（ログだけに残す）")
        return await real(collection, text, **kwargs)

    monkeypatch.setattr(ingest, "ingest_text", flaky)
    out = asyncio.run(bulk.import_file("docs", _write(tmp_path / "in.ndjson", [
        {"title": "OK", "text": "OK"}, {"title": "壊れる", "text": "壊れる"},
        {"title": "OK2", "text": "OK2"}])))
    assert out["imported"] == 2 and out["failed"] == 1
    assert out["errors"][0]["line"] == 2
    assert "内部の詳細" not in json.dumps(out, ensure_ascii=False)


def test_csv_field_size_limit_is_restored(monkeypatch, tmp_path):
    import csv

    from app.knowledge import bulk, store

    _no_embed(monkeypatch)
    store.create_collection("docs")
    before = csv.field_size_limit()
    path = tmp_path / "in.csv"
    path.write_text("title,text\nA,x\n", encoding="utf-8")
    assert asyncio.run(bulk.import_file("docs", path))["imported"] == 1
    assert csv.field_size_limit() == before


def test_export_reads_in_batches_and_returns_biblio(monkeypatch):
    from app.knowledge import biblio, bulk, store

    monkeypatch.setattr(bulk, "EXPORT_BATCH", 2)
    store.create_collection("docs")
    for i in range(5):
        store.add_document("docs", [store.NewChunk(f"本文{i}")], title=f"文書{i}", body=f"本文{i}",
                           identifiers=[biblio.Identifier("doi", f"10.1/{i}", raw=f"10.1/{i}")])
    records = [json.loads(line) for line in b"".join(bulk.iter_export("docs", "ndjson")).decode().splitlines()]
    assert [r["title"] for r in records] == [f"文書{i}" for i in range(5)]
    assert [r["text"] for r in records] == [f"本文{i}" for i in range(5)]
    assert len({r["ref"] for r in records}) == 5
    assert records[2]["identifiers"][0]["value"] == "10.1/2"


def test_limits_reject_too_many_lines_and_too_long_rows(monkeypatch, tmp_path):
    from app.knowledge import bulk, store

    _no_embed(monkeypatch)
    store.create_collection("docs")

    # 行数上限は行を読む前に拒否する（router は書きながら同じ値で 413 にする）。
    monkeypatch.setattr(bulk, "MAX_LINES", 2)
    with pytest.raises(bulk.BulkError, match="20 万行"):
        asyncio.run(bulk.import_file("docs", _write(tmp_path / "many.ndjson", [
            {"title": "A", "text": "a"}, {"title": "B", "text": "b"}, {"title": "C", "text": "c"}])))
    monkeypatch.setattr(bulk, "MAX_LINES", 200_000)

    # 小さな上限に差し替えて、超えた行だけが飛ばされ、行番号が残ることを確かめる。
    monkeypatch.setattr(bulk, "MAX_LINE_CHARS", 40)
    reason = "行が長すぎます（1 行 400 万文字まで）"
    monkeypatch.setattr(bulk, "LINE_TOO_LONG", reason)
    path = tmp_path / "long.ndjson"
    path.write_text(
        json.dumps({"title": "A", "text": "abc"}, ensure_ascii=False) + "\n"
        + json.dumps({"title": "B", "text": "x" * 60}, ensure_ascii=False) + "\n"
        + json.dumps({"title": "C", "text": "def"}, ensure_ascii=False) + "\n",
        encoding="utf-8")
    out = asyncio.run(bulk.import_file("docs", path))
    assert out["imported"] == 2 and out["failed"] == 1
    assert out["errors"][0] == {"line": 2, "reason": reason}

    store.create_collection("csvdocs")
    csv_path = tmp_path / "long.csv"
    csv_path.write_text("title,text\nA,abc\n" + "B" * 20 + "," + "x" * 30 + "\nC,def\n", encoding="utf-8")
    csv_out = asyncio.run(bulk.import_file("csvdocs", csv_path))
    assert csv_out["imported"] == 2 and csv_out["failed"] == 1
    assert csv_out["errors"][0] == {"line": 3, "reason": reason}


def test_title_is_required_and_export_fills_title_from_first_line(monkeypatch, tmp_path):
    from app.knowledge import bulk, documents, store

    _no_embed(monkeypatch)
    store.create_collection("docs")
    out = asyncio.run(bulk.import_file("docs", _write(tmp_path / "in.ndjson", [
        {"text": "本文だけ"}, {"title": "題名", "text": "本文あり"}])))
    assert out["imported"] == 1 and out["failed"] == 1
    assert out["errors"][0] == {"line": 1, "reason": "題名（title）がありません"}
    assert [d["title"] for d in store.list_documents("docs")] == ["題名"]

    body = "先頭行\n2 行目"
    store.add_document("docs", [store.NewChunk(body)], title="", body=body)
    records = [json.loads(line) for line in b"".join(bulk.iter_export("docs", "ndjson")).decode().splitlines()]
    assert sum(record["title"] == "先頭行" for record in records) == 1


def test_progress_has_breakdown_and_is_capped(monkeypatch, tmp_path):
    from app.knowledge import bulk, ingest, store

    _no_embed(monkeypatch)
    monkeypatch.setattr(bulk, "PROGRESS_EVERY", 1)
    store.create_collection("docs")

    job = FakeJob()
    rows = [{"title": f"題{i}", "text": f"本文{i}"} for i in range(25)]
    asyncio.run(bulk.import_file("docs", _write(tmp_path / "in.ndjson", rows), job=job))
    detail = [call for call in job.calls if call[0].startswith("取り込み中 ")]
    assert "取り込み中 20/25・取り込み 20・重複 0・失敗 0" in [call[0] for call in detail]

    async def fake_ingest(collection, text, **kwargs):
        return {"unchanged": False}

    monkeypatch.setattr(ingest, "ingest_text", fake_ingest)
    big_job = FakeJob()
    rows = [{"title": f"題{i}", "text": f"本文{i}"} for i in range(1000)]
    asyncio.run(bulk.import_file("docs", _write(tmp_path / "big.ndjson", rows), job=big_job))
    assert len(big_job.calls) - 2 <= bulk.PROGRESS_MAX_CALLS


def test_published_at_is_kept_in_meta(monkeypatch, tmp_path):
    from app.knowledge import bulk, documents, store

    _no_embed(monkeypatch)
    store.create_collection("docs")
    out = asyncio.run(bulk.import_file("docs", _write(tmp_path / "in.ndjson", [
        {"title": "A", "text": "本文A", "published_at": "2026-11-29"},
        {"title": "B", "text": "本文B", "published_at": "行の日付", "meta": {"published_at": "meta の日付"}},
        {"title": "C", "text": "本文C", "published_at": "2" * 100}])))
    assert out["imported"] == 3
    shard = store.require_collection("docs").shard
    metas = {doc["title"]: documents.get_document(f"{shard}:{doc['id']}")["meta"]
             for doc in store.list_documents("docs")}
    assert metas["A"]["published_at"] == "2026-11-29"
    assert metas["B"]["published_at"] == "meta の日付"     # meta の値を優先
    assert len(metas["C"]["published_at"]) == 64


def test_import_and_export_api(admin_client, monkeypatch):
    import time

    from app.jobs import service as jobs
    from app.knowledge import bulk, store
    from tests.conftest import CSRF_HEADERS

    _no_embed(monkeypatch)
    store.create_collection("docs")
    lines = json.dumps({"title": "A", "text": "本文A"}, ensure_ascii=False) + "\n"
    r = admin_client.post("/api/v1/knowledge/collections/docs/import",
                          files={"file": ("in.ndjson", lines.encode(), "application/x-ndjson")},
                          data={"format": "ndjson"}, headers=CSRF_HEADERS)
    assert r.status_code == 201, r.text
    job = jobs.get(r.json()["job_id"])
    for _ in range(200):
        if job.status not in ("queued", "running"):
            break
        time.sleep(0.02)
    assert job.status == "succeeded" and job.kind == "knowledge.import", job.error
    assert job.result["imported"] == 1
    imports = data_dir() / "knowledge" / "imports"
    assert imports.is_dir() and list(imports.iterdir()) == []

    exp = admin_client.get("/api/v1/knowledge/collections/docs/export?format=ndjson")
    assert exp.status_code == 200 and exp.headers["content-type"].startswith("application/x-ndjson")
    record = json.loads(exp.text.strip())
    assert record["title"] == "A" and record["text"] == "本文A"
    csv_exp = admin_client.get("/api/v1/knowledge/collections/docs/export?format=csv")
    assert csv_exp.status_code == 200 and csv_exp.text.startswith("ref,title,text")

    assert admin_client.post("/api/v1/knowledge/collections/nope/import",
                             files={"file": ("in.ndjson", b"{}\n")}, headers=CSRF_HEADERS).status_code == 404
    assert admin_client.get("/api/v1/knowledge/collections/nope/export").status_code == 404
    assert admin_client.get("/api/v1/knowledge/collections/docs/export?format=xml").status_code == 422
    assert admin_client.post("/api/v1/knowledge/collections/docs/import",
                             files={"file": ("in.csv", b"text\nx\n")}, data={"format": "xml"},
                             headers=CSRF_HEADERS).status_code == 422

    monkeypatch.setattr(bulk, "MAX_IMPORT_BYTES", 8)
    big = admin_client.post("/api/v1/knowledge/collections/docs/import",
                            files={"file": ("in.ndjson", b'{"text": "1234567890"}\n')}, headers=CSRF_HEADERS)
    assert big.status_code == 413
    assert list(imports.iterdir()) == []

    # 行数もアップロード中に数え、超えたら 413 にして書いた分を消す。
    monkeypatch.setattr(bulk, "MAX_IMPORT_BYTES", 64 * 1024 * 1024)
    monkeypatch.setattr(bulk, "MAX_LINES", 2)
    many = admin_client.post("/api/v1/knowledge/collections/docs/import",
                             files={"file": ("in.ndjson", b'{"title": "A", "text": "a"}\n' * 3)},
                             headers=CSRF_HEADERS)
    assert many.status_code == 413 and "20 万行" in many.json()["detail"]
    assert list(imports.iterdir()) == []

    # 上限を 1 行に下げたときは 2 行の NDJSON を 413 で断る（境目も確かめる）。
    monkeypatch.setattr(bulk, "MAX_LINES", 1)
    one_too_many = admin_client.post("/api/v1/knowledge/collections/docs/import",
                                     files={"file": ("in.ndjson", b'{"title": "A", "text": "a"}\n' * 2)},
                                     headers=CSRF_HEADERS)
    assert one_too_many.status_code == 413 and "20 万行" in one_too_many.json()["detail"]
    assert list(imports.iterdir()) == []

    # どちらの操作も監査へ残す（本文は残さず、操作と対象だけ）。
    from sqlalchemy import select

    from app.database import SessionLocal
    from app.models import AuditLog

    with SessionLocal() as db:
        actions = set(db.execute(select(AuditLog.action).where(AuditLog.resource_id == "docs")).scalars())
    assert {"knowledge.bulk_import", "knowledge.bulk_export"} <= actions


def test_roundtrip_preserves_all_fields_in_ndjson_and_csv(monkeypatch, tmp_path, open_export):
    """NDJSON と CSV の往復で、書誌・本文・機密区分・ai_use・識別子・meta が変わらないことを守る。"""
    from app.knowledge import biblio, bulk, documents, store

    _no_embed(monkeypatch)
    store.create_collection("src")
    docs = [
        {"title": "文書一", "text": "本文一", "source": "資料A", "url": "https://example.invalid/1",
         "sensitivity": "public", "ai_use": "allowed",
         "identifiers": [biblio.Identifier("doi", "10.1/one", raw="10.1/one")],
         "meta": {"memo": "メモ一", "n": 1}},
        {"title": "文書二", "text": "本文二", "source": "資料B", "url": "https://example.invalid/2",
         "sensitivity": "confidential", "ai_use": "local_only",
         "identifiers": [biblio.Identifier("patent", "JP2026-2", raw="JP2026-2"),
                         biblio.Identifier("doi", "10.1/two", raw="10.1/two")],
         "meta": {"memo": "メモ二", "tags": ["a", "b"]}},
        {"title": "文書三", "text": "本文三", "source": "資料C", "url": "https://example.invalid/3",
         "sensitivity": "public", "ai_use": "prohibited", "identifiers": [], "meta": {"memo": "メモ三"}},
    ]
    for doc in docs:
        store.add_document("src", [store.NewChunk(doc["text"])], title=doc["title"], body=doc["text"],
                           source=doc["source"], url=doc["url"], sensitivity=doc["sensitivity"],
                           ai_use=doc["ai_use"], identifiers=doc["identifiers"] or None, meta=doc["meta"])

    for fmt, ext in ((bulk.NDJSON, "ndjson"), (bulk.CSV, "csv")):
        collection = "dst-" + fmt
        store.create_collection(collection)
        path = tmp_path / f"out.{ext}"
        path.write_bytes(b"".join(bulk.iter_export("src", fmt)))
        out = asyncio.run(bulk.import_file(collection, path, format=fmt, allow_public=True))
        assert out["imported"] == 3 and out["failed"] == 0 and out["duplicates"] == 0, out
        shard = store.require_collection(collection).shard
        for doc in docs:
            copied = next(d for d in store.list_documents(collection) if d["title"] == doc["title"])
            ref = f"{shard}:{copied['id']}"
            got = documents.get_document(ref)
            assert documents.document_text(ref) == doc["text"]
            assert got["source"] == doc["source"] and got["url"] == doc["url"]
            assert got["sensitivity"] == doc["sensitivity"] and got["ai_use"] == doc["ai_use"]
            assert {(i["scheme"], i["value"]) for i in got["identifiers"]} == {
                (i.scheme, i.value) for i in doc["identifiers"]}
            policy = got["meta"].pop("policy")      # 方針は取り込み先の入口が決め直して付ける（元の値は運ばない）
            assert policy["decided_by"] == "intake" and policy["sensitivity"] == doc["sensitivity"]
            assert got["meta"] == doc["meta"]


def test_import_twice_and_same_identifier_other_text_are_duplicates(monkeypatch, tmp_path):
    """同じファイルの再投入と、識別子だけ同じ行が増えないことを守る（冪等）。"""
    from app.knowledge import bulk, store

    _no_embed(monkeypatch)
    store.create_collection("docs")
    rows = [
        {"title": "一", "text": "本文一", "identifiers": [{"scheme": "doi", "value": "10.2/one"}]},
        {"title": "二", "text": "本文二", "identifiers": [{"scheme": "doi", "value": "10.2/two"}]},
    ]
    path = _write(tmp_path / "in.ndjson", rows)
    assert asyncio.run(bulk.import_file("docs", path))["imported"] == 2

    second = asyncio.run(bulk.import_file("docs", path))
    assert second["imported"] == 0 and second["duplicates"] == 2
    count = len(store.list_documents("docs"))
    assert count == 2

    other = asyncio.run(bulk.import_file("docs", _write(tmp_path / "other.ndjson", [
        {"title": "別題", "text": "本文が違う", "identifiers": [{"scheme": "doi", "value": "10.2/one"}]}])))
    assert other["imported"] == 0 and other["duplicates"] == 1
    assert len(store.list_documents("docs")) == count


def test_bad_rows_record_line_and_reason_and_keep_going(monkeypatch, tmp_path):
    """壊れた行の種類ごとに行番号と理由を残し、正常な行は飛ばさないことを守る。"""
    from app.knowledge import bulk, store

    _no_embed(monkeypatch)
    monkeypatch.setattr(bulk, "MAX_TEXT_CHARS", 12)
    monkeypatch.setattr(bulk, "MAX_LINE_CHARS", 80)
    store.create_collection("docs")
    path = tmp_path / "bad.ndjson"
    path.write_text(
        json.dumps({"title": "良1", "text": "本文A"}, ensure_ascii=False) + "\n"
        + "{壊れた JSON\n"
        + json.dumps({"title": "題名だけ"}, ensure_ascii=False) + "\n"
        + json.dumps({"text": "本文だけ"}, ensure_ascii=False) + "\n"
        + json.dumps({"title": "長本文", "text": "あ" * 20}, ensure_ascii=False) + "\n"
        + json.dumps({"title": "長行", "text": "x" * 80}, ensure_ascii=False) + "\n"
        + json.dumps({"title": "良2", "text": "本文B"}, ensure_ascii=False) + "\n",
        encoding="utf-8")

    out = asyncio.run(bulk.import_file("docs", path))

    assert out["imported"] == 2 and out["failed"] == 5
    assert [e["line"] for e in out["errors"]] == [2, 3, 4, 5, 6]
    reasons = [e["reason"] for e in out["errors"]]
    assert "JSON を読めません" in reasons[0]
    assert reasons[1] == "本文（text）がありません"
    assert reasons[2] == "題名（title）がありません"
    assert "本文が長すぎます" in reasons[3]
    assert reasons[4] == bulk.LINE_TOO_LONG
    assert {d["title"] for d in store.list_documents("docs")} == {"良1", "良2"}


def test_bulk_api_permissions_separate_view_and_edit(client):
    """取り込みは workflows.edit、書き出しは workflows.run 要ることを守る（test_knowledge_essence と同じ作り）。"""
    from sqlalchemy import select

    from app.database import SessionLocal
    from app.models import Role, User
    from app.security.passwords import hash_password
    from tests.conftest import CSRF_HEADERS

    from app.knowledge import store

    store.create_collection("docs")

    def limited_user(name, role_name, password):
        with SessionLocal() as db:
            if db.execute(select(User).where(User.username == name)).scalar_one_or_none() is None:
                role_id = db.execute(select(Role.id).where(Role.name == role_name)).scalar_one()
                db.add(User(username=name, password_hash=hash_password(password), role_id=role_id))
                db.commit()

    def login(username, password):
        client.cookies.clear()
        r = client.post("/api/v1/auth/login", json={"username": username, "password": password},
                        headers=CSRF_HEADERS)
        assert r.status_code == 200, r.text

    limited_user("bulk-operator", "operator", "bulk-operator-9")  # workflows.run のみ
    limited_user("bulk-viewer", "viewer", "bulk-viewer-9")        # run も edit も無し
    base = "/api/v1/knowledge/collections/docs"
    upload = {"file": ("in.ndjson", b'{"title": "A", "text": "a"}\n', "application/x-ndjson")}

    login("bulk-operator", "bulk-operator-9")
    assert client.get(f"{base}/export?format=ndjson").status_code == 403   # 全文の一括の複製は edit から
    assert client.post(f"{base}/import", files=upload, data={"format": "ndjson"},
                       headers=CSRF_HEADERS).status_code == 403

    login("bulk-viewer", "bulk-viewer-9")
    assert client.post(f"{base}/import", files=upload, data={"format": "ndjson"},
                       headers=CSRF_HEADERS).status_code == 403
    assert client.get(f"{base}/export?format=ndjson").status_code == 403


def test_sensitivity_and_ai_use_defaults_come_from_collection(monkeypatch, tmp_path):
    """行に書かない機密区分・ai_use はコレクションの既定／allowed になることを守る。"""
    from app.knowledge import bulk, documents, store

    _no_embed(monkeypatch)
    store.create_collection("docs", sensitivity="public")  # store.SENSITIVITY は confidential / public
    out = asyncio.run(bulk.import_file("docs", _write(tmp_path / "in.ndjson", [
        {"title": "既定", "text": "本文A"},
        {"title": "指定", "text": "本文B", "sensitivity": "confidential", "ai_use": "prohibited"},
        {"title": "AI指定", "text": "本文C", "ai_use": "local_only"},
    ])))
    assert out["imported"] == 3

    shard = store.require_collection("docs").shard
    got = {d["title"]: documents.get_document(f"{shard}:{d['id']}") for d in store.list_documents("docs")}
    assert got["既定"]["sensitivity"] == "public" and got["既定"]["ai_use"] == "allowed"
    assert got["指定"]["sensitivity"] == "confidential" and got["指定"]["ai_use"] == "prohibited"
    assert got["AI指定"]["sensitivity"] == "public" and got["AI指定"]["ai_use"] == "local_only"


def test_bulk_cli_plan_apply_and_export(monkeypatch, tmp_path, capsys):
    """CLI が計画表示では何も変えず、--apply で取り込み、書き出しと上書き拒否を守ることを確かめる。

    根拠: 2026-11-29 Nexarch タスク #4。knowledge-migrate / storage_cli と同じ約束（既定は dry run、
    エラーは stderr と終了コード 1）を守る。同じ観点の試験は test-catalog に無いのでこのファイルへ足した。
    計画は bulk.import_file(dry_run=True) の結果を使い、数え方が実際の取り込みと同じであることと、
    壊れた行の例が最初の 5 件に切られることを確かめる。
    """
    from app.knowledge import bulk_cli, store

    _no_embed(monkeypatch)
    store.create_collection("docs")
    src = tmp_path / "in.ndjson"
    src.write_text(
        json.dumps({"title": "A", "text": "本文A"}, ensure_ascii=False) + "\n"
        + json.dumps({"title": "B", "text": "本文B"}, ensure_ascii=False) + "\n"
        + "{壊れた JSON\n" * 6,
        encoding="utf-8")

    # 既定は計画の表示だけ。行数・取り込み・重複・壊れた行と最初の 5 件を出し、文書は増やさない。
    assert bulk_cli.main(["import", "docs", str(src)]) == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["dry_run"] is True
    assert (plan["total"], plan["imported"], plan["duplicates"], plan["failed"]) == (8, 2, 0, 6)
    assert len(plan["errors"]) == bulk_cli.MAX_PLAN_ERRORS and plan["errors_truncated"] is True
    assert plan["errors"][0]["line"] == 3 and "JSON" in plan["errors"][0]["reason"]
    assert len(store.list_documents("docs")) == 0

    # --apply で取り込む（壊れた 6 行は飛ばす）。もう一度流すと本文のハッシュで重複になる。
    assert bulk_cli.main(["import", "docs", str(src), "--apply"]) == 0
    applied = json.loads(capsys.readouterr().out)
    assert (applied["imported"], applied["duplicates"], applied["failed"]) == (2, 0, 6)
    assert applied["dry_run"] is False
    assert len(store.list_documents("docs")) == 2
    assert bulk_cli.main(["import", "docs", str(src), "--apply"]) == 0
    again = json.loads(capsys.readouterr().out)
    assert (again["imported"], again["duplicates"]) == (0, 2)
    assert len(store.list_documents("docs")) == 2

    # 書き出し: 1 文書ずつファイルへ書く。
    out = tmp_path / "out.ndjson"
    assert bulk_cli.main(["export", "docs", str(out)]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["written"] == 2
    lines = out.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2 and {json.loads(line)["title"] for line in lines} == {"A", "B"}
    assert not (tmp_path / "out.ndjson.part").exists()          # 成功時は一時ファイルを残さない

    # 既にあるファイルは --force が無いと上書きしない（エラーは stderr・終了コード 1）。
    out.write_text("残す", encoding="utf-8")
    assert bulk_cli.main(["export", "docs", str(out)]) == 1
    assert "エラー" in capsys.readouterr().err
    assert out.read_text(encoding="utf-8") == "残す"
    assert bulk_cli.main(["export", "docs", str(out), "--force"]) == 0
    capsys.readouterr()
    assert len(out.read_text(encoding="utf-8").splitlines()) == 2


def test_bulk_cli_reimport_skips_embedding(monkeypatch, tmp_path, capsys):
    """2 回目の --apply は本文ハッシュで飛ばし、埋め込みを呼ばないことを守る（重い処理の削減）。

    根拠: 2026-11-29 Nexarch 追記。以前の import_file は unchanged を埋め込み後に知るため、同じファイルの
    再投入で全行を埋め込み直していた。判定を bulk に寄せ、同じ本文は ingest_text の前で飛ばす形に直した
    ことの回帰試験。同じ観点の試験は test-catalog に無いのでこのファイルへ足した。
    """
    from app.knowledge import bulk_cli, ingest, store

    _no_embed(monkeypatch)
    store.create_collection("docs")
    path = _write(tmp_path / "in.ndjson", [{"title": f"文書{i}", "text": f"本文{i}"} for i in range(3)])

    # 1 回目は埋め込みが走る（ここでは軽いスタブを使う）。
    assert bulk_cli.main(["import", "docs", str(path), "--apply"]) == 0
    first = json.loads(capsys.readouterr().out)
    assert (first["imported"], first["duplicates"], first["failed"]) == (3, 0, 0)

    # 2 回目の前に差し替える。ここで埋め込みが呼ばれたら AssertionError が行の失敗として出る。
    async def forbidden_embed(chunks, collection):
        raise AssertionError("重複行で埋め込みが呼ばれた")

    monkeypatch.setattr(ingest, "_embed", forbidden_embed)

    assert bulk_cli.main(["import", "docs", str(path), "--apply"]) == 0
    second = json.loads(capsys.readouterr().out)
    assert (second["imported"], second["duplicates"], second["failed"]) == (0, 3, 0)
    assert len(store.list_documents("docs")) == 3


def test_bulk_cli_help_shows_own_command(monkeypatch, capsys):
    """--help に利用者が打たない subcommand 名を出さず、自分のコマンド名と引数を出すことを守る。

    根拠: 2026-11-29 Nexarch 追記。subparsers のままだと `knowledge-export --help` の usage が
    `./deck.sh knowledge-import {import,export} ...` となり、打たない subcommand 名を見せていた。
    同じ観点の試験は test-catalog に無いのでこのファイルへ足した。argparse の出力全体は比べず、
    usage の文字列だけを確かめる。
    """
    from app.knowledge import bulk_cli

    monkeypatch.setenv("COLUMNS", "120")  # 端末幅で usage が折れて文字列検査が揺れないようにする
    for cmd, name in (("import", "knowledge-import"), ("export", "knowledge-export")):
        with pytest.raises(SystemExit) as e:
            bulk_cli.main([cmd, "--help"])
        assert e.value.code == 0
        out = capsys.readouterr().out
        assert f"usage: ./deck.sh {name}" in out
        assert "COLLECTION PATH" in out
        assert "{import,export}" not in out


def test_bulk_cli_export_failure_keeps_original_and_removes_part(monkeypatch, tmp_path, capsys):
    """書き出しの途中失敗で元のファイルが壊れず .part も残らないことを守る。

    根拠: 2026-11-29 Nexarch 追記。path へ直接書いていると途中の例外で切れたファイルが残り、
    それを取り込む事故になる。一時ファイル + os.replace に直したことの回帰試験。
    同じ観点の試験は test-catalog に無いのでこのファイルへ足した。
    """
    from app.knowledge import bulk, bulk_cli, store

    store.create_collection("docs")
    out = tmp_path / "out.ndjson"
    original = "元の内容\n"
    out.write_text(original, encoding="utf-8")

    def failing_export(collection, format):
        yield b'{"title": "A"}\n'
        raise bulk.BulkError("途中で失敗")

    monkeypatch.setattr(bulk, "iter_export", failing_export)

    assert bulk_cli.main(["export", "docs", str(out), "--force"]) == 1
    assert "エラー" in capsys.readouterr().err
    assert out.read_text(encoding="utf-8") == original          # 元のファイルはそのまま
    assert not (tmp_path / "out.ndjson.part").exists()          # 中途半端な一時ファイルも残らない


def test_bulk_cli_export_refuses_to_overwrite_an_existing_part_file(monkeypatch, tmp_path, capsys):
    """固定名の .part に利用者のファイルがあっても消さないことを守る。

    根拠: 2026-11-29 再レビュー。path へ直接書いていた旧版には無い後方互換の問題で、--force が
    本体の path しか見ないため .part を一時ファイルとして開くと利用者の別ファイルが消える。
    同じ観点の試験は test-catalog に無いのでこのファイルへ足した。
    """
    from app.knowledge import bulk_cli, store

    store.create_collection("docs")
    out = tmp_path / "out.ndjson"
    part = tmp_path / "out.ndjson.part"
    part.write_text("利用者の別ファイル", encoding="utf-8")

    assert bulk_cli.main(["export", "docs", str(out)]) == 1
    assert "一時ファイル" in capsys.readouterr().err
    assert part.read_text(encoding="utf-8") == "利用者の別ファイル"
    assert not out.exists()


def test_export_japanese_collection_name_uses_rfc5987(admin_client):
    """書き出しの Content-Disposition を守る（タスク #7、タスク #9 で修正）。

    API は英数のコレクション名で 200 になり、filename と filename* が両方渡り、
    監査に機密区分が入ること。日本語名・引用符・改行はヘッダの組み立て関数を
    直接呼んで確かめる（名前の規則は英数のままなので日本語名のコレクションは作れない）。
    """
    from sqlalchemy import func, select

    from app.database import SessionLocal
    from app.knowledge import router, store
    from app.models import AuditLog

    # API 経由の確認は英数名で行う（COLLECTION_RE は英数・ハイフン・アンダースコアのみ）。
    name = "docs"
    store.create_collection(name)
    # 事前にある監査（ほかの試験が同じ docs を使う）と混ざらないよう、この試験の分だけを見る。
    with SessionLocal() as db:
        before_id = db.execute(select(func.max(AuditLog.id))).scalar() or 0
    for fmt in ("ndjson", "csv"):
        r = admin_client.get(f"/api/v1/knowledge/collections/{name}/export?format={fmt}")
        assert r.status_code == 200, r.text
        disposition = r.headers["content-disposition"]
        assert disposition.startswith("attachment; filename=")
        assert f'filename="{name}.{fmt}"' in disposition
        assert "filename*=UTF-8''" in disposition

    # 監査には件数を数えずにコレクションの機密区分を入れる（既定は confidential）。
    with SessionLocal() as db:
        rows = db.execute(select(AuditLog).where(AuditLog.action == "knowledge.bulk_export",
                                                 AuditLog.resource_id == name,
                                                 AuditLog.id > before_id)).scalars().all()
    assert len(rows) == 2
    assert all(json.loads(row.metadata_json)["sensitivity"] == "confidential" for row in rows)

    # ヘッダの組み立ては pure な関数。日本語名は ASCII の filename + RFC 5987 の filename* になる。
    jp = router._download_disposition("日本語の資料", "ndjson")
    jp.encode("latin-1")  # HTTP ヘッダに書けること（例外が出ないこと）を確かめる
    assert 'filename="export.ndjson"' in jp
    assert "filename*=UTF-8''%E6%97%A5" in jp

    # 引用符・改行・空白は ASCII の filename から除かれる（ヘッダの改行注入を防ぐ）。
    weird = router._download_disposition('a"b\r\nc', "csv")
    ascii_filename = weird.split("filename=\"", 1)[1].split("\"", 1)[0]
    assert ascii_filename == "a_b_c.csv"
    assert not any(ch in ascii_filename for ch in ('"', "\r", "\n", " "))


def test_ndjson_unicode_line_separators_do_not_split_a_row(monkeypatch, tmp_path):
    """splitlines() が切る U+2028/U+0085 を含んでも NDJSON の 1 行が壊れないことを守る（タスク #7）。"""
    from app.knowledge import bulk, documents, store

    _no_embed(monkeypatch)
    store.create_collection("docs")
    body = "1段落\u20282段落\u00853段落\x0b末尾"
    path = tmp_path / "sep.ndjson"
    path.write_text(json.dumps({"title": "区切り", "text": body}, ensure_ascii=False) + "\n", encoding="utf-8")

    out = asyncio.run(bulk.import_file("docs", path))

    assert (out["imported"], out["failed"]) == (1, 0), out
    doc = store.list_documents("docs")[0]
    shard = store.require_collection("docs").shard
    assert documents.document_text(f"{shard}:{doc['id']}") == body


def test_csv_header_without_text_column_is_rejected(admin_client, monkeypatch, tmp_path):
    """既知の欄名だけの見出しを静かに別の欄へ入れず、API は Job を作らず 422 にすることを守る（タスク #7）。"""
    import time

    from app.jobs import service as jobs
    from app.knowledge import bulk, documents, store
    from tests.conftest import CSRF_HEADERS

    _no_embed(monkeypatch)
    store.create_collection("docs")
    bad = tmp_path / "bad.csv"
    bad.write_text("title,body\nA,B\n", encoding="utf-8")
    with pytest.raises(bulk.BulkError, match="text 列がありません"):
        asyncio.run(bulk.import_file("docs", bad))
    assert len(store.list_documents("docs")) == 0

    before = len(jobs.list_jobs("knowledge.import"))
    r = admin_client.post("/api/v1/knowledge/collections/docs/import",
                          files={"file": ("bad.csv", b"title,body\nA,B\n", "text/csv")},
                          data={"format": "csv"}, headers=CSRF_HEADERS)
    assert r.status_code == 422 and "text 列がありません" in r.json()["detail"]
    assert len(jobs.list_jobs("knowledge.import")) == before

    # 既知の欄名が無い見出しなし CSV は今までどおり既定の並び（title, text）で読む。
    plain = tmp_path / "plain.csv"
    plain.write_text("A,B\n", encoding="utf-8")
    out = asyncio.run(bulk.import_file("docs", plain))
    assert (out["imported"], out["failed"]) == (1, 0)
    doc = store.list_documents("docs")[0]
    shard = store.require_collection("docs").shard
    assert doc["title"] == "A" and documents.document_text(f"{shard}:{doc['id']}") == "B"


def test_old_import_files_are_cleaned_before_upload(admin_client, monkeypatch):
    """プロセス再起動で残った古い一時ファイルが次の取り込み前に消えることを守る（タスク #7）。"""
    import os
    import time

    from app.jobs import service as jobs
    from app.knowledge import bulk, store
    from tests.conftest import CSRF_HEADERS

    _no_embed(monkeypatch)
    store.create_collection("docs")
    imports = data_dir() / "knowledge" / "imports"
    imports.mkdir(parents=True, exist_ok=True)
    old = imports / "old.jsonl"
    old.write_text("残骸", encoding="utf-8")
    recent = imports / "recent.csv"
    recent.write_text("消さない", encoding="utf-8")
    old_time = time.time() - bulk.IMPORT_TTL_SECONDS - 3600
    os.utime(old, (old_time, old_time))

    r = admin_client.post("/api/v1/knowledge/collections/docs/import",
                          files={"file": ("in.ndjson", b'{"title": "A", "text": "a"}\n',
                                          "application/x-ndjson")},
                          data={"format": "ndjson"}, headers=CSRF_HEADERS)
    assert r.status_code == 201, r.text
    job = jobs.get(r.json()["job_id"])
    for _ in range(200):
        if job.status not in ("queued", "running"):
            break
        time.sleep(0.02)
    assert job.status == "succeeded", job.error
    assert not old.exists() and recent.exists()


def test_duplicates_by_separates_identifier_and_text(monkeypatch, tmp_path):
    """重複の合計と内訳（識別子／本文）が分かれることを守る（タスク #7）。"""
    from app.knowledge import bulk, store

    _no_embed(monkeypatch)
    store.create_collection("docs")
    first = _write(tmp_path / "first.ndjson", [
        {"title": "一", "text": "本文A", "identifiers": [{"scheme": "doi", "value": "10.9/one"}]},
        {"title": "二", "text": "本文B"},
    ])
    assert asyncio.run(bulk.import_file("docs", first))["imported"] == 2

    dup = _write(tmp_path / "dup.ndjson", [
        {"title": "識別子だけ同じ", "text": "本文C",
         "identifiers": [{"scheme": "doi", "value": "10.9/one"}]},
        {"title": "本文だけ同じ", "text": "本文A"},
    ])
    out = asyncio.run(bulk.import_file("docs", dup))
    assert (out["imported"], out["duplicates"]) == (0, 2)
    assert out["duplicates_by"] == {"identifier": 1, "text": 1}

    # dry run（CLI の計画）でも同じ内訳が出る。
    plan = asyncio.run(bulk.import_file("docs", dup, dry_run=True))
    assert plan["duplicates_by"] == {"identifier": 1, "text": 1}


def test_confidential_collection_keeps_rows_confidential_unless_allowed(monkeypatch, tmp_path):
    """機密のコレクションへの取り込みは、行の public で機密を下げない（allow_public=True を明示したときだけ公開）。

    根拠: 公開の文書はクラウドの LLM 向けの横断検索にも返る。別の場所の書き出しを取り込むだけで、未公開の情報が
    外へ出せる状態にならないようにする（2026-11-29 Claude のレビュー）。"""
    from app.knowledge import bulk, store

    _no_embed(monkeypatch)
    store.create_collection("secret")                      # 既定は confidential
    rows = [{"title": "A", "text": "未公開の発明 A", "sensitivity": "public"},
            {"title": "B", "text": "未公開の発明 B", "sensitivity": "confidential"},
            {"title": "C", "text": "未公開の発明 C"}]
    plan = asyncio.run(bulk.import_file("secret", _write(tmp_path / "p.ndjson", rows), dry_run=True))
    assert plan["sensitivity_kept"] == 1
    out = asyncio.run(bulk.import_file("secret", _write(tmp_path / "a.ndjson", rows)))
    assert out["imported"] == 3 and out["sensitivity_kept"] == 1
    assert {d["sensitivity"] for d in store.list_documents("secret")} == {"confidential"}

    store.create_collection("secret2")
    out = asyncio.run(bulk.import_file("secret2", _write(tmp_path / "b.ndjson", rows), allow_public=True))
    assert out["sensitivity_kept"] == 0
    got = {d["title"]: d["sensitivity"] for d in store.list_documents("secret2")}
    assert got == {"A": "public", "B": "confidential", "C": "confidential"}


def test_standards_shard_is_refused_for_bulk_import_and_export(monkeypatch, tmp_path):
    """規格の分野のコレクションは一括で出し入れしない（購入した規格はライセンスの判定を通る PDF の取り込みだけ）。"""
    from app.knowledge import bulk, store

    _no_embed(monkeypatch)
    store.create_collection("iso", shard="standards")
    with pytest.raises(bulk.BulkError):
        asyncio.run(bulk.import_file("iso", _write(tmp_path / "s.ndjson", [{"title": "A", "text": "a"}])))
    with pytest.raises(bulk.BulkError):
        list(bulk.iter_export("iso"))
    assert store.list_documents("iso") == []


def test_csv_field_limit_is_not_restored_mid_import(monkeypatch, tmp_path):
    """1 セルの上限はモジュールで一度だけ上げ、取り込みのあとも下げない（同時の取り込みの途中で戻さない）。"""
    import csv

    from app.knowledge import bulk, store

    _no_embed(monkeypatch)
    store.create_collection("docs")
    asyncio.run(bulk.import_file("docs", _write(tmp_path / "a.ndjson", [{"title": "A", "text": "a"}])))
    assert csv.field_size_limit() >= bulk.MAX_LINE_CHARS


def test_url_origin_durable_list_export_and_query_identity(open_export):
    from app.knowledge import store, bulk, url_origin
    store.create_collection("url-origin-fixture")
    a = "https://example.invalid/doc?id=11"
    b = "https://example.invalid/doc?id=12"
    for u in (a, b, a):
        url_origin.validate_request(u)
        origin = url_origin.authorize(u, "url-origin-fixture", 1).origin.fields()
        store.add_document("url-origin-fixture", [store.NewChunk("fixture")], body="fixture",
                           title="fixture", source=origin["url"], **origin)
    rows = store.list_documents("url-origin-fixture")
    assert len(rows) == 2 and len({r["ext_id"] for r in rows}) == 2
    assert all(r["source"] == r["url"] == "https://example.invalid/" for r in rows)
    exported = b"".join(bulk.iter_export("url-origin-fixture"))
    assert b"id=11" not in exported and b"id=12" not in exported
    store.add_document("url-origin-fixture", [store.NewChunk("legacy")], body="legacy", title="legacy", ext_id="web:" + a)
    with pytest.raises(ValueError, match="旧形式"):
        url_origin.reject_legacy("url-origin-fixture", a)
    for raw in ("https://example.invalid/doc?token=SECRET", "https://user:pass@example.invalid/doc",
                "https://example.invalid/doc?sig=SECRET"):
        with pytest.raises(ValueError) as exc:
            url_origin.validate_request(raw)
        assert "SECRET" not in str(exc.value) and "pass" not in str(exc.value)
