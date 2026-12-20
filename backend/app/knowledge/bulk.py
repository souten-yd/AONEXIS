"""ナレッジの一括取り込み（NDJSON/CSV）と書き出し。

- 1 行 1 文書。取り込みはファイル全体（64 MiB まで）を読んでから 1 行ずつ解析する（書き出しは 1 文書ずつ
  ストリームする）。保存は既存の ``ingest.ingest_text``（= 入口 ``intake``）を通す。保存の仕組みは作らない。
- 壊れた行は止めずに飛ばし、行番号と理由を最大 ``MAX_ERRORS`` 件残す（超えた分は件数だけ）。
  予期しない行の失敗も飛ばすが、内部の詳細はログにだけ残す（取り消しは通す）。
- 登録済みの識別子（公報番号・DOI など）と本文の SHA-256 は ``load_existing`` で SQL 2 本まとめて読み、
  埋め込みの前に同じ行を飛ばす（同じ本文の再投入で埋め込みをやり直さない）。``dry_run=True`` では保存せず、
  同じ判定だけで内訳を返す（CLI の計画表示はこの結果を使う）。
- ``ext_id`` は本文の SHA-256 から作る（``import:<sha256>``）。``sha256`` も文書に残すので、同じ本文を
  2 回取り込んでも増えない。
- 書き出しは 200 件ずつ読み、1 文書ずつ返す（全件をメモリに載せない）。
- CSV の列は ``title,text,source,url,ext_id,sensitivity,identifiers,ai_use,meta``（1 行目が見出し。見出しが
  無ければこの順）。見出しには ``text`` 列が要る。既知の欄名（``title`` など）が並ぶのに ``text`` が無い
  見出しはファイルごと断る（静かに別の欄へ入るのを防ぐ）。``text`` は必須。識別子は ``scheme:value`` を
  ``;`` で区切る。書き出しは
  ``ref,title,text,source,url,sensitivity,ai_use,identifiers,meta`` を出し、meta は往復で保たれる（ref は
  取り込み側で作り直すので読まない）。
- CSV は表計算ソフトで開いても数式が動かないよう、先頭が ``= + - @``・タブ・CR の値と、先頭が ``'`` の値に
  ``'`` を付ける。取り込みでは先頭の ``'`` を 1 つ外す。書き出したものを取り込むと元の文字列に戻る。
- 行数は 1 ファイル 20 万行まで（超えたらファイルごと拒否）。1 行は 400 万文字までで、超えた行は理由を
  残して飛ばす。``title`` は必須で、空の行は飛ばす。書き出しでは title が空なら本文の先頭行を充てる。
- 行の ``published_at``（64 文字まで）は文書の表に列が無いので ``meta["published_at"]`` へ入れる
  （meta に既に値があればそちらを優先する）。
- **機密を下げない**（2026-11-29 Claude のレビュー）: 機密（confidential）のコレクションへの取り込みでは、行の
  ``sensitivity: public`` を機密のまま入れ、件数を ``sensitivity_kept`` に返す。公開の文書はクラウドの LLM 向けの
  横断検索にも返るので、別の場所の書き出しを取り込むだけで未公開の情報が外へ出せる状態にならないようにする。
  公開として入れるのは、取り込む人が ``allow_public=True``（API の allow_public・CLI の --allow-public）を明示したときだけ。
- **規格（standards の分野）は一括で出し入れしない**: 取り込みは入口（``intake``）が license_input の無い書き込みとして断り、
  書き出しはここで断る（行の ai_use で判定を飛ばさない・全文の複製を書き出さない）。
- 行の解析（CSV・JSON・本文の SHA-256）はスレッドで行い、event loop を止めない。
"""
from __future__ import annotations

import asyncio
import csv
import hashlib
import io
import json
import logging
import re
import time
from pathlib import Path
from typing import Iterator

from app.knowledge import biblio, documents, ingest, intake, protection, store
from app.knowledge import access_gate

logger = logging.getLogger(__name__)

NDJSON = "ndjson"
CSV = "csv"
FORMAT_ALIASES = {"": "", "auto": "", "ndjson": NDJSON, "jsonl": NDJSON, "json": NDJSON, "csv": CSV}

# 取り込みの上限。ファイルはアップロード（router）でも同じ値で 413 にする。
MAX_IMPORT_BYTES = 64 * 1024 * 1024
MAX_LINES = 200_000      # 1 ファイルの行数上限（router のアップロードも同じ値で 413 にする）
MAX_LINE_CHARS = 4_000_000  # 1 行（NDJSON の 1 行 / CSV の 1 行のセルの合計）の文字数上限
MAX_TEXT_CHARS = 2_000_000
MAX_ERRORS = 200
MAX_TITLE_CHARS = 300
MAX_FIELD_CHARS = 4096
MAX_IDENTIFIERS = 200

LINE_TOO_LONG = f"行が長すぎます（1 行 {MAX_LINE_CHARS // 10000} 万文字まで）"
MAX_LINES_MESSAGE = "一括取り込みは 20 万行までです"
PROGRESS_EVERY = 20      # 何行ごとに job.set_progress を呼ぶか（実際は下の step で上行）
PROGRESS_MAX_CALLS = 200  # 1 ファイルの進み具合の更新は最大 200 回
EXPORT_BATCH = 200       # 書き出しで 1 回に読む文書数

CSV_FIELDS = ("title", "text", "source", "url", "ext_id", "sensitivity", "identifiers", "ai_use", "meta")
CSV_EXPORT_FIELDS = ("ref", "title", "text", "source", "url", "sensitivity", "ai_use", "identifiers", "meta")
# 見出しと判定する欄名（小文字で比較）。published_at は行の欄として受け付けるので見出しにもあり得る。
KNOWN_CSV_NAMES = frozenset(CSV_FIELDS) | {"published_at"}
CSV_HEADER_ERROR = "CSV の見出しに text 列がありません（title,text,... の見出しにするか、見出しを付けないでください）"

# アップロードの一時ファイル。プロセスが落ちた残骸を次の取り込みの前に掃除する。
IMPORT_SUFFIXES = (".ndjson", ".jsonl", ".json", ".csv")
IMPORT_TTL_SECONDS = 24 * 60 * 60

# 既定の 128K 文字では本文の長い 1 セルで csv が例外になる。上限はプロセス全体の設定なので、読み込み時に一度だけ
# 上げて戻さない（取り込みのたびに上げ下げすると、同時に走る別の取り込みの途中で戻ってしまう）。上げるだけなので
# ほかの CSV の処理を壊さない。
csv.field_size_limit(max(csv.field_size_limit(), MAX_LINE_CHARS))

STANDARDS_SHARD = "standards"
STANDARDS_REFUSED = "規格の分野のコレクションは一括で取り込み・書き出しできません（購入した規格はライセンスの判定を通る PDF の取り込みだけ）"

# 表計算ソフトが数式として解釈する先頭文字（OWASP の CSV Injection 対策）。
_DANGEROUS = frozenset("=+-@\t\r")


class BulkError(ValueError):
    """一括取り込み・書き出しの入力の誤り（利用者に見せてよい理由）。"""


# ---- 形式 ----

def normalize_format(value: str) -> str:
    """format の指定を ndjson / csv にそろえる。空・auto は空（自動判定）を返す。"""
    key = (value or "").strip().lower()
    if key not in FORMAT_ALIASES:
        raise BulkError("format は ndjson か csv を指定してください")
    return FORMAT_ALIASES[key]


def detect_format(given: str = "", filename: str = "", sample: str = "") -> str:
    """指定 → 拡張子 → 中身の先頭行の順で形式を決める。決められなければ BulkError。"""
    fmt = normalize_format(given)
    if fmt:
        return fmt
    suffix = Path(filename or "").suffix.lower()
    if suffix in (".ndjson", ".jsonl", ".json"):
        return NDJSON
    if suffix == ".csv":
        return CSV
    for line in (sample or "").lstrip("\ufeff").splitlines():
        if line.strip():
            return NDJSON if line.lstrip().startswith("{") else CSV
    raise BulkError("形式を判定できません。format=ndjson か format=csv を指定してください")


def count_lines(data: bytes) -> int:
    """行数（最後の改行の後に文字があれば 1 行として数える）。進み具合の分母に使う。"""
    if not data:
        return 0
    return data.count(b"\n") + (0 if data.endswith(b"\n") else 1)


def _decode(data: bytes) -> str:
    for encoding in ("utf-8-sig", "cp932"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise BulkError("文字コードを判別できません（UTF-8 か Shift_JIS で保存してください）")


# ---- CSV の無害化と復元 ----

def sanitize_cell(value: str) -> str:
    """CSV へ書く前に、数式として解釈される先頭文字と ' の前に ' を付ける。"""
    if value and (value[0] in _DANGEROUS or value[0] == "'"):
        return "'" + value
    return value


def restore_cell(value: str) -> str:
    """取り込むときに、sanitize_cell が付けた先頭の ' を 1 つ外す（往復で元に戻る）。"""
    return value[1:] if value.startswith("'") else value


# ---- 1 行の解析 ----

def _field(raw: dict, name: str, limit: int = MAX_FIELD_CHARS) -> str:
    value = raw.get(name)
    if value is None:
        return ""
    if not isinstance(value, str):
        raise BulkError(f"{name} は文字列にしてください")
    return value.strip()[:limit]


def _first_line(text: str) -> str:
    for line in text.splitlines():
        if line.strip():
            return line.strip()[:MAX_TITLE_CHARS]
    return ""


def parse_identifiers(value) -> list[biblio.Identifier]:
    """``[{"scheme","value","edition"}]`` か ``"scheme:value;..."`` を識別子の一覧にする。"""
    if value in (None, ""):
        return []
    if isinstance(value, str):
        items: list = [part for part in re.split(r"[;\n]", value) if part.strip()]
    elif isinstance(value, list):
        items = value
    else:
        raise BulkError("identifiers は配列か「scheme:value」を ; で区切った文字列にしてください")
    out: list[biblio.Identifier] = []
    for item in items:
        if isinstance(item, str):
            scheme, sep, val = item.partition(":")
            if not sep or not scheme.strip() or not val.strip():
                raise BulkError(f"識別子の形式が不正です: {item}（scheme:value）")
            out.append(biblio.Identifier(scheme=scheme.strip(), value=val.strip(), raw=item.strip()))
        elif isinstance(item, dict):
            scheme = str(item.get("scheme") or "").strip()
            val = str(item.get("value") or "").strip()
            if not scheme or not val:
                raise BulkError("識別子には scheme と value が要ります")
            out.append(biblio.Identifier(scheme=scheme, value=val,
                                         edition=str(item.get("edition") or ""),
                                         raw=str(item.get("raw") or f"{scheme}:{val}")))
        else:
            raise BulkError("識別子は文字列かオブジェクトにしてください")
    if len(out) > MAX_IDENTIFIERS:
        raise BulkError(f"識別子は 1 文書 {MAX_IDENTIFIERS} 件までです")
    return out


def normalize_row(raw: dict) -> dict:
    """1 行の辞書を、取り込みに使う形へそろえる（text は必須）。"""
    text = raw.get("text")
    if not isinstance(text, str) or not text.strip():
        raise BulkError("本文（text）がありません")
    if len(text) > MAX_TEXT_CHARS:
        raise BulkError(f"本文が長すぎます（1 文書 {MAX_TEXT_CHARS} 文字まで）")
    sensitivity = _field(raw, "sensitivity").lower()
    if sensitivity and sensitivity not in store.SENSITIVITY:
        raise BulkError(f"sensitivity は {', '.join(store.SENSITIVITY)} のどれかにしてください")
    ai_use = _field(raw, "ai_use").lower() or "allowed"
    if ai_use not in store.AI_USE:
        raise BulkError(f"ai_use は {', '.join(store.AI_USE)} のどれかにしてください")
    meta = raw.get("meta")
    if meta is None:
        meta = {}
    if isinstance(meta, str):
        if not meta.strip():
            meta = {}
        else:
            try:
                meta = json.loads(meta)
            except json.JSONDecodeError as exc:
                raise BulkError("meta は JSON にしてください") from exc
    if not isinstance(meta, dict):
        raise BulkError("meta はオブジェクトにしてください")
    try:
        json.dumps(meta, ensure_ascii=False)
    except (TypeError, ValueError) as exc:
        raise BulkError("meta を JSON にできません") from exc
    # 文書の表に published_at 列は無い。行にあれば meta へ入れる（meta に既にあればそちらを優先）。
    published_at = _field(raw, "published_at", 64)
    if published_at and "published_at" not in meta:
        meta["published_at"] = published_at
    title = _field(raw, "title", MAX_TITLE_CHARS)
    if not title:
        raise BulkError("題名（title）がありません")
    return {"title": title, "text": text, "source": _field(raw, "source"), "url": _field(raw, "url"),
            "ext_id": _field(raw, "ext_id"), "sensitivity": sensitivity or None, "ai_use": ai_use,
            "identifiers": parse_identifiers(raw.get("identifiers")), "meta": meta}


def parse_ndjson_line(line: str) -> dict:
    try:
        raw = json.loads(line)
    except json.JSONDecodeError as exc:
        raise BulkError(f"JSON を読めません: {exc.msg}（{exc.colno} 文字目）") from exc
    if not isinstance(raw, dict):
        raise BulkError("1 行は JSON のオブジェクトにしてください")
    return normalize_row(raw)


def parse_csv_row(cells: list[str], header: list[str]) -> dict:
    if len(cells) > len(header) and any(cell.strip() for cell in cells[len(header):]):
        raise BulkError(f"列が多すぎます（{len(header)} 列のところ {len(cells)} 列。カンマを含む値は \"\" で囲んでください）")
    values = [restore_cell(cell) for cell in cells]
    return normalize_row(dict(zip(header, values)))


def _header_names(cells: list[str]) -> list[str]:
    return [restore_cell(cell).strip().lower() for cell in cells]


def _check_header_names(names: list[str]) -> None:
    """既知の欄名が並ぶのに text が無い見出しは、別の欄へ静かに入らないようファイルごと断る。"""
    if "text" not in names and any(name in KNOWN_CSV_NAMES for name in names):
        raise BulkError(CSV_HEADER_ERROR)


def _csv_header(cells: list[str]) -> tuple[list[str], bool]:
    names = _header_names(cells)
    _check_header_names(names)
    if "text" in names:
        return names, True
    # 既知の欄名が無ければ見出しなしとみなし、既定の並びで読む（"A,B" など）。
    return list(CSV_FIELDS), False


def validate_csv_header_line(sample: str) -> None:
    """アップロード直後に先頭行だけを調べ、見出し付き CSV を Job を作る前に 422 にする。

    ``iter_rows`` の ``_csv_header`` と同じ判定を使う（判定が 2 か所に分かれないようにする）。
    """
    if not sample:
        return
    try:
        cells = next(csv.reader(io.StringIO(sample, newline="")))
    except (csv.Error, StopIteration):
        return
    _check_header_names(_header_names(cells))


def cleanup_old_imports(directory: Path) -> list[str]:
    """24 時間より古いアップロード残骸を消す（消せなくても警告だけ出して続ける）。"""
    cutoff = time.time() - IMPORT_TTL_SECONDS
    removed: list[str] = []
    for path in directory.glob("*"):
        if path.suffix.lower() not in IMPORT_SUFFIXES or not path.is_file():
            continue
        try:
            if path.stat().st_mtime >= cutoff:
                continue
            path.unlink()
            removed.append(path.name)
        except OSError:
            logger.warning("一括取り込みの一時ファイルを消せませんでした: %s", path.name, exc_info=True)
    return removed


def iter_rows(text: str, fmt: str) -> Iterator[tuple[int, dict | None, str]]:
    """(行番号, 行, 理由) を返す。読めない行は行=None・理由つき（呼び出し側は止めずに飛ばす）。"""
    if fmt == NDJSON:
        # splitlines() は U+2028/U+0085/\x0b でも切るので、本文にそれらを含む 1 行が割れないよう
        # count_lines と同じ \n だけを区切りにする（CRLF の末尾 \r は json.loads が無視する）。
        for line_no, line in enumerate(text.split("\n"), 1):
            if not line.strip():
                continue
            if len(line) > MAX_LINE_CHARS:
                yield line_no, None, LINE_TOO_LONG
                continue
            try:
                yield line_no, parse_ndjson_line(line), ""
            except BulkError as exc:
                yield line_no, None, str(exc)
        return
    # 1 セルの上限はモジュールの読み込みで上げてある（上の field_size_limit）
    reader = csv.reader(io.StringIO(text, newline=""))
    header = list(CSV_FIELDS)
    first = True
    while True:
        try:
            cells = next(reader)
        except StopIteration:
            return
        except csv.Error as exc:
            # 1 セルの文字数が field_size_limit を超えた場合も「行が長すぎ」として扱う。
            reason = LINE_TOO_LONG if "field larger than field limit" in str(exc) else f"CSV を読めません: {exc}"
            yield reader.line_num, None, reason
            continue
        line_no = reader.line_num
        if not any(cell.strip() for cell in cells):
            continue
        if sum(len(cell) for cell in cells) > MAX_LINE_CHARS:
            yield line_no, None, LINE_TOO_LONG
            continue
        if first:
            first = False
            names, is_header = _csv_header(cells)
            if is_header:
                header = names
                continue
        try:
            yield line_no, parse_csv_row(cells, header), ""
        except BulkError as exc:
            yield line_no, None, str(exc)


# ---- 取り込み ----

def load_existing(collection: str) -> tuple[set[tuple[str, str]], set[str]]:
    """登録済みの識別子（own=1）と本文の sha256 を、SQL 2 本で読む。

    重複判定はこの 2 つの集合だけを見る。CLI の計画表示（dry run）も同じ判定を使うので、
    判定の規則が 2 か所に分かれない。
    """
    ref = store.require_collection(collection)
    conn = store.connect(ref.shard)
    try:
        ident_rows = conn.execute(
            "SELECT i.scheme, i.value FROM identifiers i JOIN documents d ON d.id = i.doc_id "
            "WHERE d.collection_id = ? AND i.own = 1", (ref.id,)).fetchall()
        sha_rows = conn.execute(
            "SELECT sha256 FROM documents WHERE collection_id=? AND sha256 <> ''", (ref.id,)).fetchall()
    finally:
        conn.close()
    return ({(row[0], row[1]) for row in ident_rows}, {row[0] for row in sha_rows if row[0]})


def _progress(job, message: str, done: int, total: int) -> None:
    if job is not None:
        job.set_progress(message, done, total)


def _refuse_standards(ref: store.CollectionRef) -> None:
    if ref.shard == STANDARDS_SHARD:
        raise BulkError(STANDARDS_REFUSED)


def refuse_export(ref: store.CollectionRef) -> None:
    """書き出し（外へ出す操作）を断る。規格、または守るデータ（patents の分野の非公開の文書・ai_use が外へ出せない文書）を
    含むコレクションは、文書を除くのではなくコレクションごと断る（分かりやすさ優先。2026-11-29 利用者の決定）。"""
    _refuse_standards(ref)
    if access_gate.collection_has_protected_docs(ref):
        raise BulkError(access_gate.EXPORT_REFUSAL)


def _parse_all(text: str, fmt: str) -> list[tuple[int, dict | None, str, str]]:
    """全行を解析し、本文の SHA-256 も付ける（スレッドで呼ぶ。event loop を止めない）。"""
    out = []
    for line_no, row, reason in iter_rows(text, fmt):
        digest = hashlib.sha256(row["text"].encode("utf-8")).hexdigest() if row is not None else ""
        out.append((line_no, row, reason, digest))
    return out


async def import_file(collection: str, path: Path, *, format: str = "", job=None,
                      dry_run: bool = False, allow_public: bool = False) -> dict:
    """1 ファイルをコレクションへ取り込み、件数と理由を返す（``dry_run`` では保存しない）。

    保存は ``ingest.ingest_text`` を通す（埋め込み・全文検索の索引・書誌は既存の処理が行う）。
    ``load_existing`` が読んだ識別子と本文の SHA-256 で、同じ行は ``ingest_text`` を呼ぶ前に飛ばす。
    取り込んだ行の識別子と SHA-256 はその場で集合へ足すので、同じファイル内の重複も埋め込まない。
    ``dry_run=True`` では ``ingest_text`` を呼ばず、同じ判定だけで imported / duplicates / failed /
    errors を数える（CLI の計画表示と実際の取り込みで判定がずれないようにする）。
    ``duplicates`` は合計、``duplicates_by`` は「識別子が同じ」「本文が同じ」の内訳（CLI の計画にも出る）。
    """
    path = Path(path)
    ref = await asyncio.to_thread(store.require_collection, collection)
    try:   # 書き込みの判定は入口だけ（規格の分野はここで断られる）。1 行ずつ失敗にしないよう先に確かめる
        await asyncio.to_thread(intake.admit, collection)
    except store.KnowledgeError as exc:
        raise BulkError(str(exc)) from exc
    size = await asyncio.to_thread(lambda: path.stat().st_size)
    if size > MAX_IMPORT_BYTES:
        raise BulkError(f"ファイルが大きすぎます（上限 {MAX_IMPORT_BYTES // (1024 * 1024)} MiB）")
    data = await asyncio.to_thread(path.read_bytes)
    total = count_lines(data)
    if total > MAX_LINES:
        raise BulkError(MAX_LINES_MESSAGE)
    text = await asyncio.to_thread(_decode, data)
    del data
    fmt = detect_format(format, path.name, text[:65536])
    existing, existing_sha = await asyncio.to_thread(load_existing, collection)

    label = "確認中" if dry_run else "取り込み中"
    imported = duplicates = failed = kept = 0
    duplicates_by = {"identifier": 0, "text": 0}

    def duplicate(kind: str) -> None:
        nonlocal duplicates
        duplicates += 1
        duplicates_by[kind] += 1

    errors: list[dict] = []
    # 20 行ごと、ただし 1 ファイル最大 PROGRESS_MAX_CALLS 回（大きなファイルで更新が増えすぎないように）。
    step = max(PROGRESS_EVERY, total // PROGRESS_MAX_CALLS)
    _progress(job, label, 0, total)

    def fail(line_no: int, reason: str) -> None:
        nonlocal failed
        failed += 1
        if len(errors) < MAX_ERRORS:
            errors.append({"line": line_no, "reason": reason})

    rows = await asyncio.to_thread(_parse_all, text, fmt)
    del text
    for index, (line_no, row, reason, digest) in enumerate(rows):
        if index % 200 == 0:
            await asyncio.sleep(0)       # 計画だけ（dry run）でも、ほかの要求を待たせない
        admission = None
        if row is not None:
            # 区分の決め方（機密の資料集は公開へ下げない）は入口だけ。計画（dry_run）も同じ関数で数える
            admission = intake.admit(collection, kind="bulk", sensitivity=row["sensitivity"], ai_use=row["ai_use"],
                                     allow_public=allow_public)
            kept += 1 if admission.policy["sensitivity_kept"] else 0
        if row is None:
            fail(line_no, reason)
        else:
            # データの問題（KnowledgeError）は理由を利用者へ返す。予期しない失敗も行を止めずに飛ばすが、
            # 内部の詳細はログだけへ残し、利用者には一般的な文言を返す（取り消し BaseException は通す）。
            try:
                pairs = {(ident.scheme, ident.value) for ident in row["identifiers"]}
                by_identifier = bool(pairs & existing)
                by_text = digest in existing_sha
                if by_identifier or by_text:
                    duplicate("identifier" if by_identifier else "text")
                    existing_sha.add(digest)
                elif dry_run:
                    imported += 1
                    existing |= pairs
                    existing_sha.add(digest)
                else:
                    meta = dict(row["meta"])
                    if row["ext_id"] and "imported_ext_id" not in meta:
                        meta["imported_ext_id"] = row["ext_id"]
                    result = await ingest.ingest_text(
                        collection, row["text"], title=row["title"], source=row["source"], url=row["url"],
                        admission=admission, meta=meta or None,
                        ext_id=f"import:{digest}", identifiers=row["identifiers"] or None, sha256=digest)
                    if result.get("unchanged"):
                        # ext_id は本文の SHA-256 から作るので、unchanged は本文が同じ場合。
                        duplicate("text")
                        existing_sha.add(digest)
                    else:
                        imported += 1
                        existing |= pairs
                        existing_sha.add(digest)
            except store.KnowledgeError as exc:
                fail(line_no, str(exc))
            except Exception:
                logger.warning("一括取り込みで行 %d を飛ばしました", line_no, exc_info=True)
                fail(line_no, "この行を取り込めませんでした（詳細はサーバーのログ）")
        if job is not None and line_no % step == 0:
            _progress(job, f"{label} {line_no}/{total}・取り込み {imported}・重複 {duplicates}・失敗 {failed}",
                      line_no, total)

    _progress(job, "完了", total, total)
    return {"collection": collection, "format": fmt, "total": total, "imported": imported,
            "duplicates": duplicates, "duplicates_by": duplicates_by, "failed": failed, "errors": errors,
            "errors_truncated": failed > len(errors), "dry_run": dry_run, "sensitivity_kept": kept}


# ---- 書き出し ----

def _next_document_ids(ref: store.CollectionRef, after_id: int, limit: int) -> list[int]:
    conn = store.connect(ref.shard)
    try:
        rows = conn.execute("SELECT id FROM documents WHERE collection_id=? AND id>? ORDER BY id LIMIT ?",
                            (ref.id, after_id, limit)).fetchall()
    finally:
        conn.close()
    return [int(row[0]) for row in rows]


def _export_record(ref: str) -> dict:
    doc = documents.get_document(ref)
    text = documents.document_text(ref)
    # 書き出しでは title が空なら本文の先頭行を充てる（取り込みでは title 必須）。
    return {"ref": ref, "title": doc["title"] or _first_line(text), "text": text,
            "source": doc["source"], "url": doc["url"], "sensitivity": doc["sensitivity"],
            "ai_use": doc["ai_use"], "identifiers": doc["identifiers"],
            "references": doc["references"],
            "meta": {k: v for k, v in doc["meta"].items() if k != "policy"}}   # 方針は取り込む側の入口が決め直す


def _identifiers_cell(identifiers: list[dict]) -> str:
    return ";".join(f"{item['scheme']}:{item['value']}" for item in identifiers)


def _csv_line(values: list[str]) -> bytes:
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow([sanitize_cell(str(value)) for value in values])
    return buffer.getvalue().encode("utf-8")


def iter_export(collection: str, format: str = NDJSON) -> Iterator[bytes]:
    """コレクションの文書を 200 件ずつ読み、1 文書ずつ返す。"""
    fmt = normalize_format(format) or NDJSON
    ref = store.require_collection(collection)
    refuse_export(ref)
    if fmt == CSV:
        yield _csv_line(list(CSV_EXPORT_FIELDS))
    last_id = 0
    while True:
        ids = _next_document_ids(ref, last_id, EXPORT_BATCH)
        if not ids:
            return
        for doc_id in ids:
            last_id = doc_id
            record = _export_record(f"{ref.shard}:{doc_id}")
            if fmt == NDJSON:
                yield (json.dumps(record, ensure_ascii=False) + "\n").encode("utf-8")
            else:
                yield _csv_line([record["ref"], record["title"], record["text"], record["source"],
                                 record["url"], record["sensitivity"], record["ai_use"],
                                 _identifiers_cell(record["identifiers"]),
                                 json.dumps(record["meta"], ensure_ascii=False)])
