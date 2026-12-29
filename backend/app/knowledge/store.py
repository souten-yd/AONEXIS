"""ControlDeck の統合ナレッジストア（一般・特許・規格）。

ResearchDataHub と PatentBuddy を ControlDeck へ統合するための正本（docs/PLAN-knowledge-platform.md）。

- 分野（shard）ごとに SQLite ファイルを分ける: data_dir/knowledge/{general,patents,standards,news}.sqlite3（news はニュースの記事。公開情報）。
  呼び出し側はコレクション名だけを渡し、どのファイルにあるかを意識しない。
  後で別のサーバーへ分けられるよう、ファイルをまたぐ JOIN・トランザクションは作らない。
- 全文検索は ResearchDataHub と同じ日本語 2-gram（unicode61 + textproc）。2 文字語（「電圧」等）も当たる。
- ベクトルは vectors 表にモデル名つきで持ち、検索時は RAM 上の正規化済み行列で一括計算する
  （旧 rag.py の「毎回全件を読んで 1 件ずつ計算」を置き換える）。書き込みのたびに vec_gen を上げ、
  キャッシュはそれを見て作り直す。
- 機密区分 sensitivity: confidential（既定）/ public。外部（クラウド）LLM 向けの横断検索では
  confidential を返さない（アイデアの流出防止。policy は search_all を参照）。
- 原本・図などの大きなファイルは blobs/sha256 にハッシュ名で置き、DB には参照と保存先（location）だけを持つ。
- どの保存先（この PC・NAS など）に何を置くかは app.knowledge.storage の設定で決める。

同期関数だけを持つ。async から呼ぶときは asyncio.to_thread を使うこと（AGENTS.md 絶対ルール 9）。
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import sqlite3
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

import numpy as np

from app.knowledge import storage, textproc

logger = logging.getLogger("control_deck.knowledge.store")

SHARDS = ("general", "patents", "standards", "news")
SENSITIVITY = ("confidential", "public")
BASIS = ("source_fact", "model_inference", "user_authored")
COLLECTION_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS collections(
  id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, kind TEXT NOT NULL DEFAULT 'general',
  sensitivity TEXT NOT NULL DEFAULT 'confidential', config TEXT NOT NULL DEFAULT '{}',
  description TEXT NOT NULL DEFAULT '', legacy_source TEXT NOT NULL DEFAULT '',
  created REAL NOT NULL, updated REAL NOT NULL);
CREATE TABLE IF NOT EXISTS documents(
  id INTEGER PRIMARY KEY, collection_id INTEGER NOT NULL, ext_id TEXT,
  title TEXT NOT NULL DEFAULT '', source TEXT NOT NULL DEFAULT '', url TEXT NOT NULL DEFAULT '',
  sha256 TEXT NOT NULL DEFAULT '', sensitivity TEXT NOT NULL DEFAULT 'confidential',
  basis TEXT NOT NULL DEFAULT 'source_fact', meta TEXT NOT NULL DEFAULT '{}',
  chunk_count INTEGER NOT NULL DEFAULT 0, created REAL NOT NULL, updated REAL NOT NULL,
  UNIQUE(collection_id, ext_id));
CREATE INDEX IF NOT EXISTS ix_documents_collection ON documents(collection_id, id DESC);
CREATE TABLE IF NOT EXISTS bodies(doc_id INTEGER PRIMARY KEY, text TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS chunks(
  id INTEGER PRIMARY KEY, doc_id INTEGER NOT NULL, collection_id INTEGER NOT NULL, idx INTEGER NOT NULL,
  text TEXT NOT NULL, parent TEXT, locator TEXT NOT NULL DEFAULT '{}');
CREATE INDEX IF NOT EXISTS ix_chunks_doc ON chunks(doc_id);
CREATE INDEX IF NOT EXISTS ix_chunks_collection ON chunks(collection_id);
CREATE TABLE IF NOT EXISTS vectors(
  chunk_id INTEGER PRIMARY KEY, model TEXT NOT NULL, dim INTEGER NOT NULL, vec BLOB NOT NULL);
CREATE INDEX IF NOT EXISTS ix_vectors_model ON vectors(model);
CREATE TABLE IF NOT EXISTS blobs(
  sha256 TEXT PRIMARY KEY, mime TEXT NOT NULL, bytes INTEGER NOT NULL, relpath TEXT NOT NULL, created REAL NOT NULL,
  location TEXT NOT NULL DEFAULT 'local', role TEXT NOT NULL DEFAULT 'original');
CREATE TABLE IF NOT EXISTS document_assets(
  id INTEGER PRIMARY KEY, doc_id INTEGER NOT NULL, sha256 TEXT NOT NULL, role TEXT NOT NULL,
  ord INTEGER NOT NULL DEFAULT 0, meta TEXT NOT NULL DEFAULT '{}');
CREATE INDEX IF NOT EXISTS ix_assets_doc ON document_assets(doc_id);
CREATE TABLE IF NOT EXISTS annotations(
  id INTEGER PRIMARY KEY, doc_id INTEGER NOT NULL, kind TEXT NOT NULL, basis TEXT NOT NULL,
  review_status TEXT NOT NULL DEFAULT 'unreviewed', content TEXT NOT NULL,
  source_revision TEXT NOT NULL DEFAULT '', created REAL NOT NULL);
CREATE INDEX IF NOT EXISTS ix_annotations_doc ON annotations(doc_id);
CREATE TABLE IF NOT EXISTS identifiers(
  id INTEGER PRIMARY KEY, doc_id INTEGER NOT NULL, scheme TEXT NOT NULL, value TEXT NOT NULL,
  edition TEXT NOT NULL DEFAULT '', own INTEGER NOT NULL, raw TEXT NOT NULL DEFAULT '');
CREATE INDEX IF NOT EXISTS ix_identifiers_value ON identifiers(scheme, value, own);
CREATE INDEX IF NOT EXISTS ix_identifiers_doc ON identifiers(doc_id);
CREATE TABLE IF NOT EXISTS legacy_imports(
  source TEXT PRIMARY KEY, status TEXT NOT NULL, detail TEXT NOT NULL DEFAULT '', updated REAL NOT NULL);
"""

# 段の版の記録（2026-11-30 取り込みの統廃合 段 2・棚卸し 10.2/D11）。文書ごとに、どの版の読み・分割・埋め込み・方針で
# 作ったか（と各段の完了印）を持つ。追加の表だけ（既存の表・列は変えない）。無い文書は「記録なし」＝今までどおり。
STAGES_DDL = """
CREATE TABLE IF NOT EXISTS doc_stages(
  doc_id INTEGER PRIMARY KEY, parser TEXT NOT NULL DEFAULT '', parser_ver INTEGER NOT NULL DEFAULT 0,
  splitter TEXT NOT NULL DEFAULT '', splitter_ver INTEGER NOT NULL DEFAULT 0, splitter_params TEXT NOT NULL DEFAULT '{}',
  embed_model TEXT NOT NULL DEFAULT '', policy_ver INTEGER NOT NULL DEFAULT 0,
  parse_done INTEGER NOT NULL DEFAULT 0, split_done INTEGER NOT NULL DEFAULT 0,
  embed_done INTEGER NOT NULL DEFAULT 0, index_done INTEGER NOT NULL DEFAULT 0, updated REAL NOT NULL DEFAULT 0)
"""


class KnowledgeError(ValueError):
    pass


@dataclass(frozen=True)
class CollectionRef:
    shard: str
    id: int
    name: str
    kind: str
    sensitivity: str
    config: dict


def shard_path(shard: str) -> Path:
    if shard not in SHARDS:
        raise KnowledgeError(f"不正な分野: {shard}")
    try:
        return storage.db_path(shard)
    except storage.StorageError as exc:
        raise KnowledgeError(str(exc)) from exc


_schema_ready: set[str] = set()
_schema_lock = threading.Lock()


def connect(shard: str) -> sqlite3.Connection:
    path = shard_path(shard)
    conn = sqlite3.connect(path, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=10000")
    # 表があるかを毎回確かめる（ファイルの置き換え・作り直しで、覚えた状態が古くなるため。inode は使い回される）
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='identifiers'").fetchone() is None:
        with _schema_lock:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.executescript(SCHEMA)
            _add_missing_columns(conn)
            conn.execute("CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5("
                         "tok, tokenize='unicode61 remove_diacritics 0')")
            conn.commit()
    elif str(path) not in _schema_ready:
        _add_missing_columns(conn)   # 後から足した列（このプロセスで最初に開いたとき 1 回）
        conn.commit()
        _schema_ready.add(str(path))
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn


# 後から足した列（既に作られたファイルにも足す。起動時ではなく、そのファイルを初めて開いたとき 1 回）
_LATE_COLUMNS = {
    "documents": [("ai_use", "TEXT NOT NULL DEFAULT 'allowed'")],
    "blobs": [("location", "TEXT NOT NULL DEFAULT 'local'"), ("role", "TEXT NOT NULL DEFAULT 'original'")],
}
AI_USE = ("prohibited", "local_only", "allowed")


def _add_missing_columns(conn: sqlite3.Connection) -> None:
    conn.execute(STAGES_DDL)   # 後から足した表（冪等）
    # 会話の置き場（chat-<会話ID>）が種類 general で作られていた分を conversation へ直す（冪等・2026-12-05）。
    # 直さないと「他の会話の答え」が一般の分野の検索・横断検索の索引へ混ざる
    conn.execute("UPDATE collections SET kind='conversation' WHERE kind='general' AND name LIKE 'chat-%'")
    for table, columns in _LATE_COLUMNS.items():
        have = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
        for name, decl in columns:
            if name not in have:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")


def _now() -> float:
    return time.time()


def _bump_vectors(conn: sqlite3.Connection) -> None:
    conn.execute("INSERT INTO meta(key, value) VALUES('vec_gen', '1') "
                 "ON CONFLICT(key) DO UPDATE SET value = CAST(value AS INTEGER) + 1")


# ---- コレクション ----

def _row_to_ref(shard: str, row: sqlite3.Row) -> CollectionRef:
    try:
        config = json.loads(row["config"] or "{}")
    except json.JSONDecodeError:
        config = {}
    return CollectionRef(shard, int(row["id"]), row["name"], row["kind"], row["sensitivity"], config)


def find_collection(name: str) -> CollectionRef | None:
    if not COLLECTION_RE.match(name or ""):
        raise KnowledgeError(f"不正なコレクション名: {name}（英数・ハイフン・アンダースコア 1〜64 文字）")
    for shard in SHARDS:
        if not shard_path(shard).exists():
            continue
        conn = connect(shard)
        try:
            row = conn.execute("SELECT * FROM collections WHERE name=?", (name,)).fetchone()
        finally:
            conn.close()
        if row is not None:
            return _row_to_ref(shard, row)
    return None


def require_collection(name: str) -> CollectionRef:
    ref = find_collection(name)
    if ref is None:
        raise KnowledgeError(f"コレクションが存在しません: {name}")
    return ref


def create_collection(name: str, *, shard: str = "general", kind: str = "general",
                      sensitivity: str = "confidential", config: dict | None = None,
                      description: str = "", legacy_source: str = "") -> CollectionRef:
    if sensitivity not in SENSITIVITY:
        raise KnowledgeError(f"不正な機密区分: {sensitivity}")
    if find_collection(name) is not None:
        raise KnowledgeError(f"コレクションは既に存在します: {name}")
    if name.startswith("__trash_") and kind != "trash":
        raise KnowledgeError("この名前は ごみ箱 が使います")
    if name.startswith("chat-") and kind == "general":
        kind = "conversation"   # 会話の置き場。種類が general のままだと、他の会話の資料が一般の分野の検索へ混ざる（2026-12-05）
    now = _now()
    conn = connect(shard)
    try:
        conn.execute(
            "INSERT INTO collections(name, kind, sensitivity, config, description, legacy_source, created, updated) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (name, kind, sensitivity, json.dumps(config or {}, ensure_ascii=False), description, legacy_source, now, now))
        conn.commit()
    finally:
        conn.close()
    return require_collection(name)


COLLECTION_KINDS = ("general", "conversation", "patent", "generic", "standard", "law", "classification", "news", "paper", "book")


def set_collection_kind(name: str, kind: str) -> CollectionRef:
    """コレクションの種類（審査基準・法令は law、分類辞書は classification）。AI 支援の引用に使う。"""
    if kind not in COLLECTION_KINDS:
        raise KnowledgeError(f"不正な種類: {kind}")
    ref = require_collection(name)
    conn = connect(ref.shard)
    try:
        conn.execute("UPDATE collections SET kind=?, updated=? WHERE id=?", (kind, _now(), ref.id))
        conn.commit()
    finally:
        conn.close()
    return require_collection(name)


def collections_of_kind(kind: str) -> list[str]:
    return [c["collection"] for c in list_collections() if c["kind"] == kind]


def set_collection_config(name: str, config: dict) -> CollectionRef:
    ref = require_collection(name)
    conn = connect(ref.shard)
    try:
        conn.execute("UPDATE collections SET config=?, updated=? WHERE id=?",
                     (json.dumps(config, ensure_ascii=False), _now(), ref.id))
        conn.commit()
    finally:
        conn.close()
    return require_collection(name)


def delete_collection(name: str) -> bool:
    ref = find_collection(name)
    if ref is None:
        return False
    conn = connect(ref.shard)
    docs: list[int] = []
    try:
        ids = [r[0] for r in conn.execute("SELECT id FROM chunks WHERE collection_id=?", (ref.id,))]
        _delete_chunk_rows(conn, ids)
        docs = [r[0] for r in conn.execute("SELECT id FROM documents WHERE collection_id=?", (ref.id,))]
        _delete_document_side_rows(conn, docs)
        _delete_essence_rows(conn, docs)
        _delete_link_rows(conn, ref.shard, docs)
        conn.execute("DELETE FROM documents WHERE collection_id=?", (ref.id,))
        conn.execute("DELETE FROM collections WHERE id=?", (ref.id,))
        conn.commit()
    finally:
        conn.close()
    # ほかの分野に置いてある「target がこのコレクションの文書」のリンクも消す（コミットの後）
    _delete_link_rows_other_shards(ref.shard, docs)
    return True


def has_shared_collections() -> bool:
    """会話以外のコレクションがあるか（会話の道具を渡すかの判定。件数は数えない）。"""
    for shard in SHARDS:
        if not shard_path(shard).exists():
            continue
        conn = connect(shard)
        try:
            if conn.execute("SELECT 1 FROM collections WHERE kind NOT IN ('conversation', 'trash') LIMIT 1").fetchone():
                return True
        finally:
            conn.close()
    return False


def list_collections() -> list[dict]:
    out = []
    for shard in SHARDS:
        if not shard_path(shard).exists():
            continue
        conn = connect(shard)
        try:
            rows = conn.execute(
                "SELECT c.*, (SELECT COUNT(*) FROM documents d WHERE d.collection_id=c.id) AS docs, "
                "(SELECT COUNT(*) FROM chunks k WHERE k.collection_id=c.id) AS chunk_total "
                "FROM collections c WHERE c.kind<>'trash' ORDER BY c.name").fetchall()
        finally:
            conn.close()
        for row in rows:
            ref = _row_to_ref(shard, row)
            out.append({"collection": ref.name, "shard": shard, "kind": ref.kind,
                        "sensitivity": ref.sensitivity, "config": ref.config,
                        "documents": int(row["docs"]), "chunks": int(row["chunk_total"]),
                        "description": row["description"], "updated": row["updated"]})
    return out


# ---- 文書 ----

def _delete_chunk_rows(conn: sqlite3.Connection, chunk_ids: list[int]) -> None:
    if not chunk_ids:
        return
    for start in range(0, len(chunk_ids), 500):
        part = chunk_ids[start:start + 500]
        marks = ",".join("?" * len(part))
        conn.execute(f"DELETE FROM chunks_fts WHERE rowid IN ({marks})", part)
        removed = conn.execute(f"DELETE FROM vectors WHERE chunk_id IN ({marks})", part).rowcount
        conn.execute(f"DELETE FROM chunks WHERE id IN ({marks})", part)
        if removed:
            _bump_vectors(conn)


def _delete_document_side_rows(conn: sqlite3.Connection, doc_ids: list[int]) -> None:
    for start in range(0, len(doc_ids), 500):
        part = doc_ids[start:start + 500]
        marks = ",".join("?" * len(part))
        for table in ("bodies", "document_assets", "annotations", "identifiers", "doc_stages"):
            conn.execute(f"DELETE FROM {table} WHERE doc_id IN ({marks})", part)


def _delete_essence_rows(conn: sqlite3.Connection, doc_ids: list[int]) -> None:
    """文書を消すときに知識エッセンス・レビュー・版の番号も消す（表がまだ無い分野では何もしない）。

    知識エッセンスは app/knowledge/essence.py が後から足した表なので、開いたことの無い分野の
    DB には表が無いことがある。そのときは消すものも無い。
    """
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='knowledge_essences'").fetchone() is None:
        return
    for start in range(0, len(doc_ids), 500):
        part = [int(d) for d in doc_ids[start:start + 500]]
        marks = ",".join("?" * len(part))
        conn.execute(f"DELETE FROM knowledge_essence_reviews WHERE essence_id IN "
                      f"(SELECT id FROM knowledge_essences WHERE doc_id IN ({marks}))", part)
        conn.execute(f"DELETE FROM knowledge_essences WHERE doc_id IN ({marks})", part)
        conn.execute(f"DELETE FROM knowledge_essence_epochs WHERE doc_id IN ({marks})", part)


def _carry_essences(conn: sqlite3.Connection, old_doc_id: int, new_doc_id: int) -> None:
    """置き換えた文献の知識エッセンス・レビュー・版の番号を新しい id へ付け直す（annotations と同じ考え）。

    版が変わったので版の番号（epoch）を 1 進める。番号は置き換えのたびに単調に増えるだけで
    減らないため、同じ文面へ戻しても前の版で付けた承認は戻らない（app/knowledge/essence.py の決まり）。
    """
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='knowledge_essences'").fetchone() is None:
        return
    conn.execute("UPDATE knowledge_essences SET doc_id=? WHERE doc_id=?", (new_doc_id, old_doc_id))
    conn.execute("UPDATE knowledge_essence_epochs SET doc_id=?, epoch=epoch+1 WHERE doc_id=?",
                 (new_doc_id, old_doc_id))
    # 番号の行がまだ無い文書の最初の置き換えは 1 から
    conn.execute("INSERT OR IGNORE INTO knowledge_essence_epochs(doc_id, epoch) VALUES(?, 1)", (new_doc_id,))


def _carry_links(conn: sqlite3.Connection, shard: str, old_doc_id: int, new_doc_id: int) -> None:
    """置き換えた文献の技術仮説のリンクも新しい id へ付け直す（essence と同じ考え。app/knowledge/links.py）。

    リンクは「分野:番号」の文字列で文献を指すため、置き換えで番号が変わると付け直しが要る。
    ここでは同じ分野（今の接続）の行だけ直す。target が別の分野のリンクは
    _carry_links_other_shards がコミットの後に直す（ファイルをまたぐトランザクションを作らない決まり）。
    付け直しても失効の判定（知識が今の版で承認済みか）は変わらない: 知識の行は _carry_essences で
    新しい id へ移り、epoch が 1 進むので前の版の承認は効かなくなる。
    """
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='knowledge_links'").fetchone() is None:
        return
    old_ref, new_ref = f"{shard}:{int(old_doc_id)}", f"{shard}:{int(new_doc_id)}"
    conn.execute("UPDATE knowledge_links SET source_doc_ref=? WHERE source_doc_ref=?", (new_ref, old_ref))
    conn.execute("UPDATE knowledge_links SET target_doc_ref=? WHERE target_doc_ref=?", (new_ref, old_ref))


def _carry_links_other_shards(shard: str, old_doc_id: int, new_doc_id: int) -> None:
    """target がこの文献を指すリンクのうち、ほかの分野に置いてあるものを付け直す（コミットの後に呼ぶ）。

    リンクの行は source 側の分野に置くので、target が別の分野のときはそちらの DB に
    置いてある行を別々に直さないと付け替えが残る。失敗しても文書の登録を落とさない:
    付け替えが残っていればリンクは失効（stale）として見えるだけ（links._approved_item は
    無い文書を失効として扱う）なので、警告を残して続ける（AGENTS.md ルール 7・8）。
    """
    old_ref, new_ref = f"{shard}:{int(old_doc_id)}", f"{shard}:{int(new_doc_id)}"
    for other in SHARDS:
        if other == shard:
            continue
        try:
            if not shard_path(other).exists():
                continue
            conn = connect(other)
        except (sqlite3.Error, KnowledgeError):
            # storage の設定が壊れているなど、開けない分野は警告を残して続ける
            # （本体の登録はコミット済み。付け替えが残ればリンクは失効として見えるだけ）
            logger.warning("技術仮説のリンクの付け替えに失敗しました（分野 %s の接続）", other, exc_info=True)
            continue
        try:
            if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                            "AND name='knowledge_links'").fetchone() is None:
                continue
            changed = conn.execute("UPDATE knowledge_links SET target_doc_ref=? WHERE target_doc_ref=?",
                                    (new_ref, old_ref)).rowcount
            if changed:
                conn.commit()
        except sqlite3.Error:
            logger.warning("技術仮説のリンクの付け替えに失敗しました（分野 %s の文書 %s）",
                           other, old_ref, exc_info=True)
        finally:
            conn.close()


def _delete_link_rows(conn: sqlite3.Connection, shard: str, doc_ids: list[int]) -> None:
    """文書を消すときにその文書を指す技術仮説のリンク・レビューも消す（表が無い分野では何もしない）。

    条件の ? の数だけ値を渡す（source と target の 2 つの IN 句で同じ組を 2 回使う）。
    ここで消すのはこの分野（今の接続）に置いてある行。target がほかの分野の文書を指すリンクは
    そちらの DB にも置けるため、_delete_link_rows_other_shards がコミットの後に消す。
    """
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='knowledge_links'").fetchone() is None:
        return
    for start in range(0, len(doc_ids), 500):
        part = [f"{shard}:{int(d)}" for d in doc_ids[start:start + 500]]
        marks = ",".join("?" * len(part))
        values = part + part
        conn.execute(f"DELETE FROM knowledge_link_reviews WHERE link_id IN "
                     f"(SELECT id FROM knowledge_links WHERE source_doc_ref IN ({marks}) "
                     f"OR target_doc_ref IN ({marks}))", values)
        conn.execute(f"DELETE FROM knowledge_links WHERE source_doc_ref IN ({marks}) "
                     f"OR target_doc_ref IN ({marks})", values)


def _delete_link_rows_other_shards(shard: str, doc_ids: list[int]) -> None:
    """削除した文書を target に持つリンクのうち、ほかの分野に置いてあるものを消す（コミットの後に呼ぶ）。

    リンクの行は source 側の分野に置くので、target が別の分野のときはそちらの DB に
    置いてある行を別々に消さないと残る。残った行は id の使い回しで無関係な文書を指し、
    古いリンク判断が「復活」して見える。失敗しても文書の削除を落とさない: 警告を残して
    続ける（links._approved_item は無い文書を失効として扱う）。
    """
    refs = [f"{shard}:{int(d)}" for d in doc_ids]
    for other in SHARDS:
        if other == shard:
            continue
        try:
            if not shard_path(other).exists():
                continue
            conn = connect(other)
        except (sqlite3.Error, KnowledgeError):
            # storage の設定が壊れているなど、開けない分野は警告を残して続ける（本体の削除は済んでいる）
            logger.warning("技術仮説のリンクの削除に失敗しました（分野 %s の接続）", other, exc_info=True)
            continue
        try:
            if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                            "AND name='knowledge_links'").fetchone() is None:
                continue
            for start in range(0, len(refs), 500):
                part = refs[start:start + 500]
                marks = ",".join("?" * len(part))
                values = part + part
                changed = conn.execute(
                    f"DELETE FROM knowledge_link_reviews WHERE link_id IN "
                    f"(SELECT id FROM knowledge_links WHERE source_doc_ref IN ({marks}) "
                    f"OR target_doc_ref IN ({marks}))", values).rowcount
                changed += conn.execute(
                    f"DELETE FROM knowledge_links WHERE source_doc_ref IN ({marks}) "
                    f"OR target_doc_ref IN ({marks})", values).rowcount
                if changed:
                    conn.commit()
        except sqlite3.Error:
            logger.warning("技術仮説のリンクの削除に失敗しました（分野 %s の文書）", other, exc_info=True)
        finally:
            conn.close()


@dataclass
class NewChunk:
    text: str
    parent: str | None = None
    locator: dict | None = None
    vector: np.ndarray | None = None


@dataclass(frozen=True)
class AssetIncarnation:
    """Internal receipt for one committed insertion, not an authorization grant."""

    shard: str
    collection_id: int
    collection: str
    doc_id: int
    source_sha: str
    generation: bytes
    collection_generation: bytes
    rule_stamp: tuple[bytes, str]
    actor: tuple | None = None


def _install_asset_incarnations(conn: sqlite3.Connection) -> None:
    # Called only from the opted-in ingestion writer, in its write transaction.
    # No backfill: pre-existing documents cannot be adopted by delayed workers.
    # Triggers also cover delete, replace, copy and direct inserts in this shard.
    conn.execute("CREATE TABLE IF NOT EXISTS asset_incarnations("
                 "doc_id INTEGER PRIMARY KEY, generation BLOB NOT NULL UNIQUE)")
    conn.execute("CREATE TRIGGER IF NOT EXISTS asset_incarnation_insert AFTER INSERT ON documents "
                 "BEGIN INSERT INTO asset_incarnations(doc_id,generation) VALUES(NEW.id,randomblob(16)) "
                 "ON CONFLICT(doc_id) DO UPDATE SET generation=excluded.generation; END")
    conn.execute("CREATE TRIGGER IF NOT EXISTS asset_incarnation_delete AFTER DELETE ON documents "
                 "BEGIN DELETE FROM asset_incarnations WHERE doc_id=OLD.id; END")
    conn.execute("CREATE TRIGGER IF NOT EXISTS asset_incarnation_change "
                 "AFTER UPDATE OF id,collection_id,ext_id,sha256,sensitivity,ai_use,meta ON documents "
                 "WHEN OLD.id IS NOT NEW.id OR OLD.collection_id IS NOT NEW.collection_id "
                 "OR OLD.ext_id IS NOT NEW.ext_id OR OLD.sha256 IS NOT NEW.sha256 "
                 "OR OLD.sensitivity IS NOT NEW.sensitivity OR OLD.ai_use IS NOT NEW.ai_use "
                 "OR OLD.meta IS NOT NEW.meta "
                 "BEGIN DELETE FROM asset_incarnations WHERE doc_id=OLD.id; END")

    # One small collection epoch row, not an O(documents) rewrite on change.
    conn.execute("CREATE TABLE IF NOT EXISTS asset_collection_incarnations("
                 "collection_id INTEGER PRIMARY KEY, generation BLOB NOT NULL UNIQUE)")
    conn.execute("CREATE TRIGGER IF NOT EXISTS asset_collection_insert AFTER INSERT ON collections "
                 "BEGIN DELETE FROM asset_collection_incarnations WHERE collection_id=NEW.id; END")
    conn.execute("CREATE TRIGGER IF NOT EXISTS asset_collection_delete AFTER DELETE ON collections "
                 "BEGIN DELETE FROM asset_collection_incarnations WHERE collection_id=OLD.id; END")
    conn.execute("CREATE TRIGGER IF NOT EXISTS asset_collection_change "
                 "AFTER UPDATE OF id,name,kind,sensitivity,config ON collections "
                 "WHEN OLD.id IS NOT NEW.id OR OLD.name IS NOT NEW.name OR OLD.kind IS NOT NEW.kind "
                 "OR OLD.sensitivity IS NOT NEW.sensitivity OR OLD.config IS NOT NEW.config "
                 "BEGIN DELETE FROM asset_collection_incarnations WHERE collection_id=OLD.id; END")


def capture_asset_collection(name: str) -> tuple[CollectionRef, bytes]:
    """Capture the exact collection at admission, before extraction."""
    ref = require_collection(name)
    conn = connect(ref.shard)
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT * FROM collections WHERE id=? AND name=? AND kind<>'trash'",
                           (ref.id, name)).fetchone()
        if row is None:
            raise KnowledgeError("取り込み先の資料集が変わりました")
        ref = _row_to_ref(ref.shard, row)
        _install_asset_incarnations(conn)
        conn.execute("INSERT OR IGNORE INTO asset_collection_incarnations(collection_id,generation) "
                     "VALUES(?,randomblob(16))", (ref.id,))
        generation = conn.execute("SELECT generation FROM asset_collection_incarnations WHERE collection_id=?",
                                  (ref.id,)).fetchone()[0]
        conn.commit()
        return ref, generation
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()


def _verify_admitted_collection(conn, ref: CollectionRef, expected: tuple[str, int, bytes]) -> CollectionRef:
    if (ref.shard, ref.id) != expected[:2]:
        raise KnowledgeError("取り込みの許可後に資料集が変わりました")
    exists = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='asset_collection_incarnations'").fetchone()
    row = exists and conn.execute("SELECT c.* FROM collections c JOIN asset_collection_incarnations e ON e.collection_id=c.id "
                                  "WHERE c.id=? AND c.name=? AND c.kind<>'trash' AND e.generation=?",
                                  (ref.id, ref.name, expected[2])).fetchone()
    if not row:
        raise KnowledgeError("取り込みの許可後に資料集が変わりました")
    return _row_to_ref(ref.shard, row)


def _asset_policy_allows(row: sqlite3.Row, shard: str) -> bool:
    from app.knowledge import access_gate, intake

    doc = dict(row)
    doc["shard"] = shard
    try:
        doc["meta"] = json.loads(doc["meta"])
        policy = intake.policy_of(doc)
        if not policy or policy.get("decided_by") != "intake" or policy.get("store_fulltext") is not True:
            return False
        if shard == "standards":
            license_input = intake.license_from_meta(doc["meta"])
            if license_input is None:
                return False
            decision = intake.evaluate_license(license_input)
            if not access_gate.decide_license(decision, "store") or decision.ai_use != doc["ai_use"]:
                return False
        return (access_gate.processing_of(doc)["store_fulltext"] is True
                and access_gate.decide(doc, tier="human", locked=False, purpose="store").visible)
    except (TypeError, ValueError, KeyError, AttributeError):
        return False


@contextmanager
def asset_publication(receipt: AssetIncarnation):
    """Serialize identity comparison and asset writes in one short transaction."""
    if not isinstance(receipt, AssetIncarnation):
        raise KnowledgeError("保存した文書の識別子がありません")
    from app.knowledge import access_gate

    # Lock order is rule epoch -> shard. Rule mutation cannot cross this commit.
    with access_gate.asset_policy_scope() as held:
        access_gate.verify_asset_policy(receipt.rule_stamp, held())
        conn = connect(receipt.shard)
        try:
            conn.execute("BEGIN IMMEDIATE")
            exists = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='asset_collection_incarnations'").fetchone()
            current = exists and conn.execute(
                "SELECT d.*, c.name AS collection, c.kind AS collection_kind, c.sensitivity AS collection_sensitivity "
                "FROM asset_incarnations i JOIN documents d ON d.id=i.doc_id "
                "JOIN collections c ON c.id=d.collection_id "
                "JOIN asset_collection_incarnations e ON e.collection_id=c.id "
                "WHERE i.doc_id=? AND i.generation=? AND d.sha256=? AND c.id=? AND c.name=? AND c.kind<>'trash' "
                "AND e.generation=?",
                (receipt.doc_id, receipt.generation, receipt.source_sha, receipt.collection_id,
                 receipt.collection, receipt.collection_generation),
            ).fetchone()
            if not current:
                raise KnowledgeError("取り込み先の文書が変わったため、原本・図表を登録しません")
            from app.knowledge import intake
            intake._verify_late_asset_actor(receipt.actor, current["collection"], current["collection_kind"])
            if not _asset_policy_allows(current, receipt.shard):
                raise KnowledgeError("現在の資料の規則では原本・図表を登録できません")
            yield conn
            # Recheck at the transaction end, including detectable outside edits.
            access_gate.verify_asset_policy(receipt.rule_stamp, held())
            intake._verify_late_asset_actor(receipt.actor, current["collection"], current["collection_kind"])
            if not _asset_policy_allows(current, receipt.shard):
                raise KnowledgeError("現在の資料の規則では原本・図表を登録できません")
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()


@dataclass(frozen=True)
class RebuildSource:
    shard: str
    collection_id: int
    collection: str
    collection_generation: bytes
    doc_id: int
    generation: bytes
    ext_id: str | None
    source_sha: str
    sensitivity: str
    ai_use: str
    meta: str
    original_sha: str


def capture_rebuild_source(conn, shard: str, doc_id: int, collection_scope: tuple[str, int, bytes]) -> RebuildSource:
    """Called with an existing write transaction enclosing the document read."""
    row = conn.execute("SELECT d.*, c.name AS collection, c.kind AS collection_kind FROM documents d "
                       "JOIN collections c ON c.id=d.collection_id WHERE d.id=?", (doc_id,)).fetchone()
    originals = conn.execute("SELECT a.sha256,b.mime FROM document_assets a LEFT JOIN blobs b ON a.sha256=b.sha256 "
                             "WHERE a.doc_id=? AND a.role='original'", (doc_id,)).fetchall()
    if (row is None or row["collection_kind"] == "trash" or len(originals) != 1
            or originals[0]["mime"] != "application/pdf"):
        raise KnowledgeError("作り直す原本を確認できません")
    ref = CollectionRef(shard, row["collection_id"], row["collection"], row["collection_kind"], "", {})
    _verify_admitted_collection(conn, ref, collection_scope)
    _install_asset_incarnations(conn)
    # Only the new, current rebuild may adopt a legacy row. Delayed writers
    # cannot adopt it; the receipt is random, never derived from rowid/content.
    conn.execute("INSERT OR IGNORE INTO asset_incarnations(doc_id,generation) VALUES(?,randomblob(16))", (doc_id,))
    generation = conn.execute("SELECT generation FROM asset_incarnations WHERE doc_id=?", (doc_id,)).fetchone()[0]
    collection_generation = conn.execute("SELECT generation FROM asset_collection_incarnations WHERE collection_id=?",
                                         (row["collection_id"],)).fetchone()[0]
    return RebuildSource(shard, row["collection_id"], row["collection"], collection_generation, doc_id, generation,
                         row["ext_id"], row["sha256"], row["sensitivity"], row["ai_use"],
                         json.dumps(json.loads(row["meta"] or "{}"), sort_keys=True), originals[0]["sha256"])


def _verify_rebuild_source(conn, ref, expected):
    if not isinstance(expected, RebuildSource):
        raise KnowledgeError("作り直す原本または資料の扱いが変わりました")
    if (ref.shard, ref.id, ref.name) != (expected.shard, expected.collection_id, expected.collection):
        raise KnowledgeError("作り直す原本または資料の扱いが変わりました")
    exists = conn.execute("SELECT COUNT(*) FROM sqlite_master WHERE type='table' "
                          "AND name IN ('asset_incarnations','asset_collection_incarnations')").fetchone()[0] == 2
    old = exists and conn.execute(
        "SELECT d.ext_id,d.sha256,d.sensitivity,d.ai_use,d.meta FROM documents d "
        "JOIN asset_incarnations i ON i.doc_id=d.id JOIN collections c ON c.id=d.collection_id "
        "JOIN asset_collection_incarnations e ON e.collection_id=c.id "
        "WHERE d.id=? AND i.generation=? AND c.id=? AND c.name=? AND c.kind<>'trash' AND e.generation=?",
        (expected.doc_id, expected.generation, ref.id, ref.name, expected.collection_generation)).fetchone()
    originals = conn.execute("SELECT a.sha256,b.mime FROM document_assets a LEFT JOIN blobs b ON a.sha256=b.sha256 "
                             "WHERE a.doc_id=? AND a.role='original'", (expected.doc_id,)).fetchall()
    if (not old or old["ext_id"] != expected.ext_id or old["sha256"] != expected.source_sha
            or old["sensitivity"] != expected.sensitivity or old["ai_use"] != expected.ai_use
            or json.dumps(json.loads(old["meta"] or "{}"),sort_keys=True) != expected.meta
            or [tuple(r) for r in originals] != [(expected.original_sha, "application/pdf")]):
        raise KnowledgeError("作り直す原本または資料の扱いが変わりました")


def verify_rebuild_source(collection, expected):
    ref = require_collection(collection)
    conn = connect(ref.shard)
    try:
        _verify_rebuild_source(conn, ref, expected)
    finally:
        conn.close()


def add_document(name: str, chunks: list[NewChunk], *, source: str = "", title: str = "",
                 url: str = "", ext_id: str | None = None, sha256: str = "", body: str | None = None,
                 sensitivity: str | None = None, basis: str = "source_fact", meta: dict | None = None,
                 model: str = "", replace_collection: bool = False, ai_use: str = "allowed",
                 identifiers: list | None = None, force: bool = False, stages: dict | None = None,
                 fts: bool = True, legacy_url_identities: tuple[str, ...] = (), _asset_receipt: bool = False,
                 _asset_rule_stamp: tuple[bytes, str] | None = None,
                 _asset_collection_scope: tuple[str, int, bytes] | None = None, _asset_validate=None,
                 _asset_actor_witness: tuple | None = None, _rebuild_source=None, _unchanged_summary_receipt: bool = False) -> dict:
    """1 文書を 1 トランザクションで登録する。fts=False は全文検索の索引へ入れない（資料の区分の表の「全文検索に入れる」を切った行）。件数の上限で切り詰めない。

    同じ ext_id の文書があれば置き換える（冪等な再投入）。sha256 も同じなら何も書かない。
    """
    if basis not in BASIS:
        raise KnowledgeError(f"不正な basis: {basis}")
    if ai_use not in AI_USE:
        raise KnowledgeError(f"不正な ai_use: {ai_use}")
    ref = require_collection(name)
    from app.knowledge import biblio

    own = identifiers if identifiers is not None else biblio.own_identifiers(title, ext_id or "", source)
    if identifiers is None and not own and body:
        own = biblio.head_identifiers(body)
    refs = biblio.references(body if body is not None else "\n".join(c.text for c in chunks), own)
    level = sensitivity or ref.sensitivity
    if level not in SENSITIVITY:
        raise KnowledgeError(f"不正な機密区分: {level}")
    now = _now()
    conn = connect(ref.shard)
    replaced_doc_id: int | None = None
    removed_docs: list[int] = []
    try:
        conn.execute("BEGIN IMMEDIATE")
        if _asset_receipt:
            if _asset_collection_scope is None or _asset_validate is None:
                raise KnowledgeError("取り込み前の許可を確認できません")
            _asset_validate(_verify_admitted_collection(conn, ref, _asset_collection_scope))
            if _asset_rule_stamp is None:
                raise KnowledgeError("資料の規則の版を確認できません")
            _install_asset_incarnations(conn)
            conn.execute("INSERT OR IGNORE INTO asset_collection_incarnations(collection_id,generation) "
                         "VALUES(?,randomblob(16))", (ref.id,))
        if _rebuild_source is not None:
            _verify_rebuild_source(conn, ref, _rebuild_source)
            if ext_id != _rebuild_source.ext_id or sha256 != _rebuild_source.original_sha:
                raise KnowledgeError("作り直す原本が変わりました")
        if legacy_url_identities:
            from app.knowledge import url_origin
            aliases = url_origin.validate_legacy_identities(legacy_url_identities)
            if ext_id not in aliases:
                raise KnowledgeError("URL の取り込み識別子が一致しません")
            # Recheck before even a collection reset; legacy IDs are neither
            # rewritten nor duplicated. Compare in this serialized write.
            old_urls = conn.execute("SELECT ext_id FROM documents WHERE collection_id=? AND ext_id LIKE 'web:%'", (ref.id,))
            if any(url_origin.legacy_matches(name, row[0], aliases) for row in old_urls):
                raise KnowledgeError("旧形式の URL 資料があります。重複防止のため取り込みません。")
        carried: list = []
        if replace_collection:
            ids = [r[0] for r in conn.execute("SELECT id FROM chunks WHERE collection_id=?", (ref.id,))]
            _delete_chunk_rows(conn, ids)
            docs = [r[0] for r in conn.execute("SELECT id FROM documents WHERE collection_id=?", (ref.id,))]
            _delete_document_side_rows(conn, docs)
            _delete_essence_rows(conn, docs)
            _delete_link_rows(conn, ref.shard, docs)
            removed_docs = [int(d) for d in docs]
            conn.execute("DELETE FROM documents WHERE collection_id=?", (ref.id,))
        if ext_id is not None:
            old = conn.execute("SELECT id, sha256, meta FROM documents WHERE collection_id=? AND ext_id=?",
                               (ref.id, ext_id)).fetchone()
            if old is not None and sha256 and old["sha256"] == sha256 and not force:
                result = {"doc_id": int(old["id"]), "unchanged": True, "added_chunks": 0}
                # A fresh authenticated public-standard ingestion may retry a missing
                # summary, but cannot adopt pre-incarnation rows or overwrite a summary.
                # This receipt is internal, and the freshly derived body/layout and
                # actual original bytes must still match at summary consumption.
                if (_unchanged_summary_receipt and _asset_receipt and _asset_actor_witness
                        and _asset_actor_witness[1] == "patents.fetch"
                        and ref.name == ref.shard == "standards" and ref.kind == "standard"):
                    current_meta = json.loads(old["meta"] or "{}")
                    same_origin = all(current_meta.get(key) == (meta or {}).get(key) for key in
                                      ("standard", "source", "source_url", "pdf_url", "publisher",
                                       "doc_number", "revision", "title", "official_description", "distribution"))
                    generation = conn.execute("SELECT generation FROM asset_incarnations WHERE doc_id=?",
                                              (old["id"],)).fetchone()
                    if same_origin and generation is not None and not current_meta.get("summary"):
                        _asset_validate(_verify_admitted_collection(conn, ref, _asset_collection_scope))
                        collection_generation = conn.execute("SELECT generation FROM asset_collection_incarnations WHERE collection_id=?",
                                                             (ref.id,)).fetchone()[0]
                        result["_asset_incarnation"] = AssetIncarnation(
                            ref.shard, ref.id, ref.name, int(old["id"]), sha256, generation[0],
                            collection_generation, _asset_rule_stamp, _asset_actor_witness)
                conn.rollback()
                return result
            if old is not None:
                if ref.kind == "book":
                    try:
                        custom_title = json.loads(old["meta"] or "{}").get("book_display_title")
                    except (ValueError, AttributeError):
                        custom_title = None
                    if isinstance(custom_title, str) and custom_title:
                        title = custom_title
                        meta = {**(meta or {}), "book_display_title": custom_title}
                # AI の分析・人のレビューは新しい版へ持ち越す（版が違うので stale と表示される。古い承認は復活させない）
                carried = conn.execute("SELECT kind, basis, review_status, content, source_revision, created "
                                       "FROM annotations WHERE doc_id=?", (old["id"],)).fetchall()
                ids = [r[0] for r in conn.execute("SELECT id FROM chunks WHERE doc_id=?", (old["id"],))]
                _delete_chunk_rows(conn, ids)
                _delete_document_side_rows(conn, [int(old["id"])])
                conn.execute("DELETE FROM documents WHERE id=?", (old["id"],))
                replaced_doc_id = int(old["id"])
        doc_id = conn.execute(
            "INSERT INTO documents(collection_id, ext_id, title, source, url, sha256, sensitivity, basis, meta, "
            "chunk_count, created, updated, ai_use) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (ref.id, ext_id, title, source, url, sha256, level, basis,
             json.dumps(meta or {}, ensure_ascii=False), len(chunks), now, now, ai_use)).lastrowid
        conn.executemany("INSERT INTO identifiers(doc_id, scheme, value, edition, own, raw) VALUES(?,?,?,?,?,?)",
                         [(doc_id, i.scheme, i.value, i.edition, 1, i.raw[:120]) for i in own]
                         + [(doc_id, i.scheme, i.value, i.edition, 0, i.raw[:120]) for i in refs])
        if body is not None:
            conn.execute("INSERT INTO bodies(doc_id, text) VALUES(?,?)", (doc_id, body))
        for note in carried:
            conn.execute("INSERT INTO annotations(doc_id, kind, basis, review_status, content, source_revision, created) "
                         "VALUES(?,?,?,?,?,?,?)", (doc_id, *tuple(note)))
        if replaced_doc_id is not None:
            # 知識エッセンスも新しい版へ持ち越す。版の番号（epoch）を 1 進めるので、
            # 前の版の承認は同じ文面へ戻っても戻らない
            _carry_essences(conn, replaced_doc_id, int(doc_id))
            # 技術仮説のリンクも新しい id へ付け直す（失効の判定は知識の側で変わる）
            _carry_links(conn, ref.shard, replaced_doc_id, int(doc_id))
        wrote_vectors = False
        for idx, chunk in enumerate(chunks):
            cid = conn.execute(
                "INSERT INTO chunks(doc_id, collection_id, idx, text, parent, locator) VALUES(?,?,?,?,?,?)",
                (doc_id, ref.id, idx, chunk.text, chunk.parent,
                 json.dumps(chunk.locator or {}, ensure_ascii=False))).lastrowid
            if fts:
                conn.execute("INSERT INTO chunks_fts(rowid, tok) VALUES(?,?)", (cid, textproc.index_text(chunk.text)))
            if chunk.vector is not None:
                vec = np.asarray(chunk.vector, dtype=np.float32)
                conn.execute("INSERT INTO vectors(chunk_id, model, dim, vec) VALUES(?,?,?,?)",
                             (cid, model, int(vec.shape[0]), vec.tobytes()))
                wrote_vectors = True
        if wrote_vectors:
            _bump_vectors(conn)
        if stages is not None:
            st = stages
            conn.execute(
                "INSERT OR REPLACE INTO doc_stages(doc_id, parser, parser_ver, splitter, splitter_ver, splitter_params, "
                "embed_model, policy_ver, parse_done, split_done, embed_done, index_done, updated) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (doc_id, st.get("parser", ""), int(st.get("parser_ver", 0)), st.get("splitter", ""),
                 int(st.get("splitter_ver", 0)), json.dumps(st.get("splitter_params") or {}, ensure_ascii=False),
                 st.get("embed_model", "") if wrote_vectors else "", int(st.get("policy_ver", 0)),
                 1, 1, 1 if wrote_vectors else 0, 1, now))
        conn.execute("UPDATE collections SET updated=? WHERE id=?", (now, ref.id))
        generation = (conn.execute("SELECT generation FROM asset_incarnations WHERE doc_id=?", (doc_id,)).fetchone()[0]
                      if _asset_receipt else None)
        collection_generation = (conn.execute("SELECT generation FROM asset_collection_incarnations "
                                              "WHERE collection_id=?", (ref.id,)).fetchone()[0] if _asset_receipt else None)
        if _asset_receipt:
            _asset_validate(_verify_admitted_collection(conn, ref, _asset_collection_scope))
        conn.commit()
        total = conn.execute("SELECT COUNT(*) FROM chunks WHERE collection_id=?", (ref.id,)).fetchone()[0]
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()
    # ほかの分野の DB も触る処理は、本体のコミットの後・try の外で（本体が登録できたのに
    # 例外で落とさない。ファイルをまたぐトランザクションを作らない決まりも守る）
    if replaced_doc_id is not None:
        # target が別の分野にいるリンクはコミットの後に付け直す（トランザクションをまたがない）
        _carry_links_other_shards(ref.shard, replaced_doc_id, int(doc_id))
    if removed_docs:
        # 置き換えで消した文書を target に持つリンク（ほかの分野に置いてあるもの）も消す
        _delete_link_rows_other_shards(ref.shard, removed_docs)
    result = {"doc_id": int(doc_id), "unchanged": False, "added_chunks": len(chunks), "total_chunks": int(total)}
    if generation is not None:
        result["_asset_incarnation"] = AssetIncarnation(ref.shard, ref.id, ref.name, int(doc_id), sha256, generation,
                                                         collection_generation, _asset_rule_stamp, _asset_actor_witness)
    return result


def list_documents(name: str) -> list[dict]:
    ref = require_collection(name)
    conn = connect(ref.shard)
    try:
        rows = conn.execute(
            "SELECT id, ext_id, title, source, url, sensitivity, basis, meta, chunk_count, created "
            "FROM documents WHERE collection_id=? ORDER BY created DESC, id DESC", (ref.id,)).fetchall()
    finally:
        conn.close()
    out = []
    for row in rows:
        try:
            meta = json.loads(row["meta"] or "{}")
        except json.JSONDecodeError:
            meta = {}
        out.append({"id": int(row["id"]), "ext_id": row["ext_id"], "title": row["title"],
                    "source": row["source"], "url": row["url"], "sensitivity": row["sensitivity"],
                    "basis": row["basis"], "added_at": row["created"], "chunk_count": int(row["chunk_count"]),
                    "strategy": meta.get("strategy")})
    return out


def set_book_title(shard: str, doc_id: int, title: str) -> bool:
    """対象の確認と変更は同じトランザクション。ごみ箱や別分類への変更は通さない。"""
    if shard != "general" or not shard_path(shard).exists() or not 0 < doc_id < 2**63:
        raise KnowledgeError("変更できる本がありません")
    conn = connect(shard)
    try:
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT d.title, d.meta FROM documents d JOIN collections c ON c.id=d.collection_id "
                "WHERE d.id=? AND c.kind='book'", (doc_id,),
            ).fetchone()
            if row is None:
                raise KnowledgeError("変更できる本がありません")
            meta = json.loads(row["meta"] or "{}")
            if row["title"] == title and meta.get("book_display_title") == title:
                return False
            meta["book_display_title"] = title
            conn.execute("UPDATE documents SET title=?, meta=?, updated=? WHERE id=?",
                         (title, json.dumps(meta, ensure_ascii=False), _now(), doc_id))
        return True
    finally:
        conn.close()


def update_meta(shard: str, doc_id: int, fn) -> dict:
    """文書の meta を読み、fn(meta) -> 新しい meta で 1 トランザクションで書き換える（本文・断片・識別子は触らない）。"""
    conn = connect(shard)
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT meta FROM documents WHERE id=?", (doc_id,)).fetchone()
        if row is None:
            conn.rollback()
            raise KnowledgeError("文書がありません")
        try:
            meta = json.loads(row[0] or "{}")
        except json.JSONDecodeError:
            meta = {}
        new = fn(meta)
        conn.execute("UPDATE documents SET meta=?, updated=? WHERE id=?", (json.dumps(new, ensure_ascii=False), _now(), doc_id))
        conn.commit()
        return new
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()


def delete_document(name: str, doc_id: int) -> bool:
    ref = require_collection(name)
    conn = connect(ref.shard)
    try:
        row = conn.execute("SELECT id FROM documents WHERE id=? AND collection_id=?", (doc_id, ref.id)).fetchone()
        if row is None:
            return False
        ids = [r[0] for r in conn.execute("SELECT id FROM chunks WHERE doc_id=?", (doc_id,))]
        _delete_chunk_rows(conn, ids)
        _delete_document_side_rows(conn, [doc_id])
        _delete_essence_rows(conn, [doc_id])
        _delete_link_rows(conn, ref.shard, [doc_id])
        conn.execute("DELETE FROM documents WHERE id=?", (doc_id,))
        conn.commit()
    finally:
        conn.close()
    # ほかの分野に置いてある「target がこの文書」のリンクも消す（コミットの後）
    _delete_link_rows_other_shards(ref.shard, [doc_id])
    return True


def copy_collection(source: str, target: str) -> bool:
    """会話の分岐用。文書・チャンク・ベクトルを写す（原本ファイルは共有）。"""
    from app.knowledge import intake

    intake.admit(source)   # 書き込みの判定は入口だけ（規格の分野は license_input が無いので写せない）
    src = find_collection(source)
    if src is None or find_collection(target) is not None:
        return False
    create_collection(target, shard=src.shard, kind=src.kind, sensitivity=src.sensitivity, config=src.config)
    dst = require_collection(target)
    conn = connect(src.shard)
    try:
        conn.execute("BEGIN IMMEDIATE")
        doc_map: dict[int, int] = {}
        for doc in conn.execute("SELECT * FROM documents WHERE collection_id=? ORDER BY id", (src.id,)).fetchall():
            new_id = conn.execute(
                "INSERT INTO documents(collection_id, ext_id, title, source, url, sha256, sensitivity, basis, meta, "
                "chunk_count, created, updated, ai_use) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (dst.id, doc["ext_id"], doc["title"], doc["source"], doc["url"], doc["sha256"], doc["sensitivity"],
                 doc["basis"], doc["meta"], doc["chunk_count"], doc["created"], _now(), doc["ai_use"])).lastrowid
            doc_map[int(doc["id"])] = int(new_id)
            for table, cols in (("bodies", "text"), ("document_assets", "sha256, role, ord, meta"),
                                ("annotations", "kind, basis, review_status, content, source_revision, created"),
                                ("identifiers", "scheme, value, edition, own, raw")):
                conn.execute(f"INSERT INTO {table}(doc_id, {cols}) SELECT ?, {cols} FROM {table} WHERE doc_id=?",
                             (new_id, doc["id"]))
        wrote_vectors = False
        for chunk in conn.execute("SELECT * FROM chunks WHERE collection_id=? ORDER BY id", (src.id,)).fetchall():
            cid = conn.execute(
                "INSERT INTO chunks(doc_id, collection_id, idx, text, parent, locator) VALUES(?,?,?,?,?,?)",
                (doc_map[int(chunk["doc_id"])], dst.id, chunk["idx"], chunk["text"], chunk["parent"],
                 chunk["locator"])).lastrowid
            conn.execute("INSERT INTO chunks_fts(rowid, tok) VALUES(?,?)", (cid, textproc.index_text(chunk["text"])))
            vec = conn.execute("SELECT model, dim, vec FROM vectors WHERE chunk_id=?", (chunk["id"],)).fetchone()
            if vec is not None:
                conn.execute("INSERT INTO vectors(chunk_id, model, dim, vec) VALUES(?,?,?,?)",
                             (cid, vec["model"], vec["dim"], vec["vec"]))
                wrote_vectors = True
        if wrote_vectors:
            _bump_vectors(conn)
        conn.commit()
    except BaseException:
        conn.rollback()
        conn.close()
        delete_collection(target)  # 途中で失敗したら空の写し先を残さない
        raise
    conn.close()
    return True


def chunk_rows(name: str) -> list[dict]:
    """GraphRAG などの後処理用。id・text・parent を順に返す。"""
    ref = require_collection(name)
    conn = connect(ref.shard)
    try:
        rows = conn.execute("SELECT id, text, parent FROM chunks WHERE collection_id=? ORDER BY id",
                            (ref.id,)).fetchall()
    finally:
        conn.close()
    return [{"id": int(r["id"]), "text": r["text"], "parent": r["parent"]} for r in rows]


def collection_text_chars(name: str) -> int:
    """断片の文字数の合計（会話の資料の大きさ）。"""
    ref = require_collection(name)
    conn = connect(ref.shard)
    try:
        return int(conn.execute("SELECT COALESCE(SUM(LENGTH(text)), 0) FROM chunks WHERE collection_id=?",
                                (ref.id,)).fetchone()[0])
    finally:
        conn.close()


def material_rows(name: str) -> list[tuple[int, str, str | None, str]]:
    """(doc_id, text, parent, source) を文書の順・断片の順で返す（資料をすべて入れるとき用）。"""
    ref = require_collection(name)
    conn = connect(ref.shard)
    try:
        rows = conn.execute(
            "SELECT c.doc_id, c.text, c.parent, d.source FROM chunks c LEFT JOIN documents d ON d.id=c.doc_id "
            "WHERE c.collection_id=? ORDER BY c.doc_id, c.idx", (ref.id,)).fetchall()
    finally:
        conn.close()
    return [(int(r[0]), r[1], r[2], r[3] or "") for r in rows]


# ---- 原本・図（ハッシュ名のファイル） ----

def _write_blob_file(directory: Path, digest: str, content: bytes) -> None:
    path = directory / digest[:2] / digest
    if path.exists() and path.stat().st_size == len(content):
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".part")
    with tmp.open("wb") as fh:
        fh.write(content)
        fh.flush()
        os.fsync(fh.fileno())
    tmp.replace(path)


def put_blob(shard: str, content: bytes, mime: str, role: str = "original") -> str:
    """役割（original / figure / extraction …）に応じた保存先へ置く。

    設定の保存先が使えない（NAS が外れている）ときは「この PC」に置き、location に記録する。
    後で ./deck.sh knowledge-storage relocate で設定どおりの場所へ移す。
    """
    digest = hashlib.sha256(content).hexdigest()
    wanted = storage.blob_target_for(role)
    location = wanted
    try:
        directory = storage.blob_dir(wanted)
    except storage.StorageUnavailable:
        location, directory = storage.LOCAL, storage.blob_dir(storage.LOCAL)
    _write_blob_file(directory, digest, content)
    conn = connect(shard)
    try:
        conn.execute("INSERT OR IGNORE INTO blobs(sha256, mime, bytes, relpath, created, location, role) "
                     "VALUES(?,?,?,?,?,?,?)", (digest, mime, len(content), f"{digest[:2]}/{digest}", _now(), location, role))
        conn.commit()
    finally:
        conn.close()
    return digest


def blob_info(sha256: str) -> tuple[str, sqlite3.Row] | None:
    if not SHA256_RE.match(sha256 or ""):
        raise KnowledgeError("不正なハッシュ")
    for shard in SHARDS:
        if not shard_path(shard).exists():
            continue
        conn = connect(shard)
        try:
            row = conn.execute("SELECT * FROM blobs WHERE sha256=?", (sha256,)).fetchone()
        finally:
            conn.close()
        if row is not None:
            return shard, row
    return None


def known_blobs(digests: set[str]) -> set[str]:
    """digests のうち、知識の原本として持っている物（たくさんのファイルをまとめて見くらべる）。"""
    found: set[str] = set()
    rows = sorted(digests)
    for shard in SHARDS if rows else ():
        if not shard_path(shard).exists():
            continue
        conn = connect(shard)
        try:
            for at in range(0, len(rows), 500):
                part = rows[at:at + 500]
                found.update(row["sha256"] for row in conn.execute(f"SELECT sha256 FROM blobs WHERE sha256 IN ({','.join('?' * len(part))})", part))
        finally:
            conn.close()
    return found


def blob_path(sha256: str) -> Path:
    """読み出し用のパス。記録された保存先が使えなければバックアップ先の写しを探す。"""
    info = blob_info(sha256)
    if info is None:
        raise KnowledgeError("ファイルがありません")
    _, row = info
    candidates = [row["location"], *[t for t in storage.backup_targets() if t != row["location"]]]
    for name in candidates:
        try:
            directory = storage.blob_dir(name).resolve()
        except storage.StorageError:
            continue
        path = (directory / sha256[:2] / sha256).resolve()
        if directory not in path.parents:
            raise KnowledgeError("不正なパス")
        if path.exists():
            return path
    raise KnowledgeError("ファイルの保存先を使えません（NAS が外れていないか確認）")


# ---- 検索 ----

class _VectorCache:
    """(shard, model) ごとの正規化済み行列。vec_gen が変わったら読み直す。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._items: dict[tuple[str, str, int], tuple[int, np.ndarray, np.ndarray, np.ndarray]] = {}

    def get(self, shard: str, model: str, dim: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        conn = connect(shard)
        try:
            row = conn.execute("SELECT value FROM meta WHERE key='vec_gen'").fetchone()
            gen = int(row[0]) if row else 0
            key = (str(shard_path(shard)), model, dim)
            with self._lock:
                hit = self._items.get(key)
                if hit is not None and hit[0] == gen:
                    return hit[1], hit[2], hit[3]
            if model:
                rows = conn.execute(
                    "SELECT v.chunk_id, c.collection_id, v.vec FROM vectors v JOIN chunks c ON c.id=v.chunk_id "
                    "WHERE v.model=? AND v.dim=?", (model, dim)).fetchall()
            else:  # 次元だけで選ぶ（旧 rag.py と同じ。モデル名を記録していない旧データ用）
                rows = conn.execute(
                    "SELECT v.chunk_id, c.collection_id, v.vec FROM vectors v JOIN chunks c ON c.id=v.chunk_id "
                    "WHERE v.dim=?", (dim,)).fetchall()
        finally:
            conn.close()
        ids = np.fromiter((r[0] for r in rows), dtype=np.int64, count=len(rows))
        colls = np.fromiter((r[1] for r in rows), dtype=np.int64, count=len(rows))
        if rows:
            mat = np.frombuffer(b"".join(r[2] for r in rows), dtype=np.float32).reshape(len(rows), dim).copy()
            mat /= np.linalg.norm(mat, axis=1, keepdims=True) + 1e-8
        else:
            mat = np.zeros((0, dim), dtype=np.float32)
        with self._lock:
            self._items[key] = (gen, ids, colls, mat)
        return ids, colls, mat


_vectors = _VectorCache()


def _fts_ranks(conn: sqlite3.Connection, question: str, collection_ids: list[int], limit: int) -> list[int]:
    marks = ",".join("?" * len(collection_ids))
    sql = ("SELECT c.id FROM chunks_fts JOIN chunks c ON c.id=chunks_fts.rowid "
           f"WHERE chunks_fts MATCH ? AND c.collection_id IN ({marks}) ORDER BY bm25(chunks_fts) LIMIT ?")
    found: list[int] = []
    strict = textproc.parse_query(question)
    try:
        if strict:
            found = [r[0] for r in conn.execute(sql, (strict, *collection_ids, limit))]
        if len(found) < limit // 4 and not textproc.has_explicit_syntax(question):
            # 文章の質問はフレーズが一致しにくいので、2-gram の OR で補う（ResearchDataHub の bm25_loose）
            loose = textproc.or_query(question)
            if loose:
                seen = set(found)
                for (cid,) in conn.execute(sql, (loose, *collection_ids, limit)):
                    if cid not in seen:
                        found.append(cid)
                        seen.add(cid)
    except sqlite3.OperationalError:
        return found
    return found[:limit]


def evidence_version(row) -> tuple:
    """Identity/authorization fields selected alongside a ranked hit, not queried again by ID."""
    return (row["collection_id"], row["name"], row["kind"], row["created"], row["updated"], row["sha256"],
            row["title"], row["source"], row["sensitivity"], row["ai_use"],
            hashlib.sha256((row["meta"] or "").encode("utf-8")).digest())


def search(names: Iterable[str], question: str, *, query_vector: np.ndarray | None = None, model: str = "",
           mode: str = "hybrid", hybrid_weight: float = 0.5, limit: int = 80,
           exclude_confidential: bool = False, allow_other_models: bool = True, evidence_snapshot: bool = False) -> list[dict]:
    """コレクション（複数・分野をまたいでよい）を検索し、RRF で並べた候補を返す。"""
    # Explicit lexical constraints must also govern vector/hybrid candidates.
    if textproc.has_explicit_syntax(question):
        mode = "fulltext"
    by_shard: dict[str, list[CollectionRef]] = {}
    for name in names:
        ref = find_collection(name)
        if ref is not None:
            by_shard.setdefault(ref.shard, []).append(ref)
    k = 60
    weight = min(max(float(hybrid_weight), 0.0), 1.0)
    scored: list[tuple[float, str, int]] = []
    for shard, refs in by_shard.items():
        coll_ids = [r.id for r in refs]
        scores: dict[int, float] = {}
        if mode in ("vector", "hybrid") and query_vector is not None:
            q = np.asarray(query_vector, dtype=np.float32)
            wanted = np.array(coll_ids, dtype=np.int64)
            ids, colls, mat = _vectors.get(shard, model, int(q.shape[0]))
            mask = np.isin(colls, wanted) if len(ids) else np.zeros(0, dtype=bool)
            if not mask.any() and model and allow_other_models:
                ids, colls, mat = _vectors.get(shard, "", int(q.shape[0]))
                mask = np.isin(colls, wanted) if len(ids) else np.zeros(0, dtype=bool)
            if len(ids) and mask.any():
                # 行列は写さない（100k×1024 で 400MB）。全行を計算し、対象外を -inf にする
                sims = mat @ (q / (np.linalg.norm(q) + 1e-8))
                if not mask.all():
                    sims = np.where(mask, sims, -np.inf)
                top = min(limit * 2, int(mask.sum()))
                order = np.argpartition(-sims, top - 1)[:top]
                order = order[np.argsort(-sims[order])]
                w = 1.0 if mode == "vector" else weight
                for rank, pos in enumerate(order):
                    cid = int(ids[pos])
                    scores[cid] = scores.get(cid, 0.0) + w / (k + rank)
        if mode in ("fulltext", "hybrid"):
            conn = connect(shard)
            try:
                ranked = _fts_ranks(conn, question, coll_ids, limit * 2)
            finally:
                conn.close()
            w = 1.0 if mode == "fulltext" else 1.0 - weight
            for rank, cid in enumerate(ranked):
                scores[cid] = scores.get(cid, 0.0) + w / (k + rank)
        scored.extend((score, shard, cid) for cid, score in scores.items())
    scored.sort(key=lambda item: -item[0])
    return _hydrate(scored[:limit * 2], exclude_confidential,
                    **({"evidence_snapshot": True} if evidence_snapshot else {}))[:limit]


def _hydrate(scored: list[tuple[float, str, int]], exclude_confidential: bool, *, evidence_snapshot: bool = False) -> list[dict]:
    by_shard: dict[str, list[int]] = {}
    for _, shard, cid in scored:
        by_shard.setdefault(shard, []).append(cid)
    rows: dict[tuple[str, int], sqlite3.Row] = {}
    for shard, ids in by_shard.items():
        conn = connect(shard)
        try:
            for start in range(0, len(ids), 500):
                part = ids[start:start + 500]
                marks = ",".join("?" * len(part))
                for row in conn.execute(
                        "SELECT c.id, c.text, c.parent, c.locator, d.id AS doc_id, d.title, d.source, d.url, "
                        "d.collection_id, d.created, d.updated, d.sha256, d.meta, col.name, col.kind, "
                        "d.sensitivity, d.basis, d.ai_use, CASE WHEN json_valid(d.meta) THEN json_extract(d.meta,'$.policy') END AS policy, col.name AS collection FROM chunks c "
                        "JOIN documents d ON d.id=c.doc_id JOIN collections col ON col.id=c.collection_id "
                        f"WHERE c.id IN ({marks})", part):
                    rows[(shard, int(row["id"]))] = row
        finally:
            conn.close()
    out = []
    for score, shard, cid in scored:
        row = rows.get((shard, cid))
        if row is None:
            continue
        if exclude_confidential and row["sensitivity"] != "public":
            continue
        try:
            locator = json.loads(row["locator"] or "{}")
        except json.JSONDecodeError:
            locator = {}
        out.append({"score": round(score, 5), "text": row["text"], "parent": row["parent"],
                    "chunk_ref": f"{shard}:{cid}", "doc_ref": f"{shard}:{row['doc_id']}",
                    "collection": row["collection"], "title": row["title"], "source": row["source"],
                    "url": row["url"], "sensitivity": row["sensitivity"], "basis": row["basis"], "ai_use": row["ai_use"],
                    "policy": row["policy"], "locator": locator})
        if evidence_snapshot:
            out[-1]["_evidence_version"] = evidence_version(row)
    return out


def search_all(question: str, *, consumer: str, bound: Iterable[str] = (), shards: tuple[str, ...] = SHARDS, **kwargs) -> list[dict]:
    """全分野（shards で絞れる）の横断検索。consumer=cloud のときは、会話に紐づくコレクション（bound）以外の
    confidential な文書を返さない。consumer は呼び出し側が答えを作る LLM の種類で決める。"""
    if consumer not in ("local", "cloud"):
        raise KnowledgeError("consumer は local か cloud")
    bound_set = set(bound)
    names = [c["collection"] for c in list_collections() if c["shard"] in shards and (c["kind"] != "conversation" or c["collection"] in bound_set)]
    if consumer == "local":
        from app.knowledge import access_gate

        # 資料の関所: 自分の案件・アイデアは鍵のある扱いのときだけ（R4）。それ以外のローカルは無制限（R1）
        return [h for h in search(names, question, **kwargs) if access_gate.allowed(h, "local")]
    others = [n for n in names if n not in bound_set]
    mine = [n for n in names if n in bound_set]
    merged = search(mine, question, **kwargs) + search(others, question, exclude_confidential=True, **kwargs)
    # 守るデータ（規格・自分のアイデア）は、会話に結び付けたコレクションでもクラウド向けには返さない
    from app.knowledge import protection
    from app.knowledge import access_gate

    merged = [m for m in merged if not access_gate.is_protected_doc(m)]
    merged.sort(key=lambda m: -m["score"])
    return merged[:int(kwargs.get("limit", 80))]


def stats() -> dict:
    out = {}
    for shard in SHARDS:
        path = shard_path(shard)
        if not path.exists():
            out[shard] = {"exists": False}
            continue
        conn = connect(shard)
        try:
            out[shard] = {"exists": True, "bytes": path.stat().st_size, "target": storage.db_target(shard),
                          **{t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                             for t in ("collections", "documents", "chunks", "vectors", "blobs")},
                          "blob_bytes_by_location": {r[0]: int(r[1]) for r in conn.execute(
                              "SELECT location, SUM(bytes) FROM blobs GROUP BY location")}}
        finally:
            conn.close()
    return out
