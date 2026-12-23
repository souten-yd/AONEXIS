"""クラウド行きの LLM の要求の本文を、守るデータの指紋と照らして断る（ゲートウェイの最後の関所。2026-11-29）。

利用者「難しい守備方法じゃなくて効率的に効果的な防御方法を」。呼び出し側の機密の印（ヘッダ）に頼らず、どの道から来た要求でも、
本文に守るデータの文章が写されていれば止める。AI の判断・指示文には頼らない。

- 守るデータ: 知識の文書のうち `access_gate.is_protected_doc` に当たるもの（patents の分野の非公開・standards の分野・
  ai_use が local_only / prohibited）の本文と、`app/patents/` の案件（請求項・ヒアリング・課題・解決手段・効果・実施形態・メモ）。
  公開の文書・API から取った公報は対象外（誤検知を避ける）。`knowledge/protection.py` が main に入るまでは同じ規則を `_protected` に写している。
- 指紋: 本文を patents/egress.py と同じ正規化（judge._flat: NFKC・小文字・空白と句読点を除く）で平らにし、連続 N 文字の窓の
  hash（numpy の rolling hash を混ぜたもの）を作り、winnowing（連続 W 個の窓の最小 hash だけを残す）で数を減らす。
  W 個の窓の最小を取るので、N+W-1 文字以上の連続一致は必ず同じ指紋を共有する（取りこぼしがない保証）。
- 判定: 要求の messages の文字列から同じ指紋（位置つき）を作り、**同じ文書の指紋が SPAN 文字以内に K 個以上かたまって**
  一致し、かつ**同じ文書との連続一致が平らな文字で MIN_RUN（40）字以上**あるときに断る（403）。散らばった一致（同じ分野の決まり文句・語彙）と、
  短い一般句（連続一致が 18〜30 字）を 3 つ集めただけの一致は数えない。写しの一致は近くに連なり、数十字以上続くため。連続一致の長さは
  指紋の位置（守る資料の側の位置も索引に持つ。本文は持たない）が同じ対角線で連なる長さで決める（2026-12-18）。
- 置き場: メモリ（ソート済みの uint64 配列＋文書の番号の配列）。守るデータの DB ファイルの更新時刻が変わったら、
  event loop を止めずにスレッドで作り直す（作り直しの間は前の指紋で判定）。本文は保持しない（hash と文書の参照だけ）。
"""
from __future__ import annotations

import functools
import logging
import os
import re
import threading
import time
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, field

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view

logger = logging.getLogger("control_deck.gateway.content_guard")
_audit_log = logging.getLogger("control_deck.audit")

# 窓の長さ・winnowing の幅・断る一致数。tests/test_content_guard_eval.py と docs の測定で決めた（誤検知 0 を優先）
N = 16
W = 4
K = 3
SPAN = 60
MIN_RUN = 40   # 3 指紋のかたまりに加え、平らにした本文でこの長さ以上の連続一致（同じ対角線の指紋の連なり）を 1 か所は要求する。
#                公開の文の一般句（定型の英語・技術語の連なり・参考文献の型）は最長でも 18〜30 字。写しは数十〜数百字続く（2026-12-18 の診断）
MIN_RUN_KNOWLEDGE = 60   # 自分の案件（case:）以外の守る資料（買った本・規格など）は、これ未満の連続一致なら断らず伏せて送る。検証の段が送る公開の本文（論文・企業の FAQ）が、守る本の定義文と 40〜46 字だけ重なって 502 になった（2026-12-18 実測）。伏せるので守る資料の本文は外へ出ない
STRICT_PREFIX = "case:"   # 自分のアイデア・案件。常に MIN_RUN（40 字）で断る
REDACT_PAD = 8   # 伏せる範囲の前後に足す余白（平らな字数）。窓の選び方で最初・最後の数字が指紋にならないぶんを覆う
REDACT_MARK = "［伏せ］"
RUN_GAP = N + W  # 同じ対角線の指紋どうしがこの間隔以内なら 1 つの連なりとみなす（1 字の置換・差し引かれた指紋をまたぐ）
REGULAR_DIGITS = True   # 窓の中の長い数字の並びが規則的（等差・連番・同じ数字の繰り返し）なら指紋にしない。年の並び・番号・ページ番号は公開の文でも同じになる。不規則な値（実際の表の値）は持つ
DF_MAX = 8   # この数以上の文書に出る指紋は定型文（請求項の決まり文句・規格の定型）なので持たない
MAX_CASE_FIELD = 200_000
REFUSAL = "守るデータ（規格・自分のアイデア・案件）の本文を含むため、外部のモデルへは送れません"

_B = np.uint64(0x100000001B3)
_M1 = np.uint64(0xFF51AFD7ED558CCD)
_M2 = np.uint64(0xC4CEB9FE1A85EC53)
_S33, _S29 = np.uint64(33), np.uint64(29)


def _flat(text: str) -> str:
    from app.patents import judge

    return judge._flat(text)


def _rolling(cp: np.ndarray) -> np.ndarray:
    """長さ N の連続する文字列ごとの hash（倍々に伸ばす: N=16 なら乗算 4 回）。"""
    h, m = cp, 1
    with np.errstate(over="ignore"):
        while m * 2 <= N:
            h = h[:len(h) - m] * (_B ** np.uint64(m)) + h[m:]
            m *= 2
        if m < N:      # N が 2 のべきでないとき: 残りを 1 文字ずつ足す
            r = N - m
            h = h[:len(h) - r] * (_B ** np.uint64(r)) + _rolling_tail(cp, m, r, len(h) - r)
        h = h.copy()
        h ^= h >> _S33
        h *= _M1
        h ^= h >> _S29
        h *= _M2
        h ^= h >> _S33
    return h


def _rolling_tail(cp: np.ndarray, m: int, r: int, count: int) -> np.ndarray:
    t = np.zeros(count, dtype=np.uint64)
    for j in range(r):
        t = t * _B + cp[m + j:m + j + count]
    return t


_NOHASH = np.uint64(0xFFFFFFFFFFFFFFFF)   # 指紋にしない窓の印（winnowing の最小に選ばれず、最後に捨てる）


_RUN_MIN = 8   # 規則的かを見る数字の並びの最小の長さ（これより短い並びは見ない）
_DIGITS = re.compile(r"\d+")


@functools.lru_cache(maxsize=65536)
def _regular_run(window: str) -> bool:
    """窓の中の最も長い数字の並びが、等差の数の並び（連番・年の並び・同じ数字の繰り返し。桁が増えてもよい。
    始まりの位置は問わない・3 個以上）か。窓の文字だけで決まる。"""
    run = max(_DIGITS.findall(window), key=len, default="")
    if len(run) < _RUN_MIN:
        return False
    for o in range(4):                       # 先頭の o 文字は前の数の末尾（窓の端で切れた分）
        rest = run[o:]
        for w1 in (1, 2, 3, 4):
            for w2 in (w1, w1 + 1):          # 9→10・99→100 のように桁が増える並びも見る
                if len(rest) < w1 + 2 * w2 or rest[0] == "0" and w1 > 1:
                    continue
                first, second = int(rest[:w1]), int(rest[w1:w1 + w2])
                step, want, cur = second - first, [], first
                while sum(map(len, want)) < len(rest) and cur >= 0:
                    want.append(str(cur))
                    cur += step
                if "".join(want)[:len(rest)] == rest:
                    return True
    return False


def _regular_windows(flat: str, cp: np.ndarray) -> np.ndarray:
    """各窓（N 文字）が規則的な数字の並びを持つか。数字が _RUN_MIN 個以上ある窓だけ調べる（ほとんどの文では 0 個）。"""
    isdig = np.fromiter((c.isdecimal() for c in flat), dtype=bool, count=len(flat)) if len(flat) < 4096 else np.isin(
        cp, np.arange(0x30, 0x3A, dtype=np.uint64))
    cs = np.concatenate(([0], np.cumsum(isdig)))
    cand = np.flatnonzero((cs[N:] - cs[:-N]) >= _RUN_MIN)
    out = np.zeros(len(cp) - N + 1, dtype=bool)
    for i in cand:
        out[i] = _regular_run(flat[i:i + N])
    return out


def window_hashes(text: str) -> np.ndarray:
    """winnowing も数字の除外もしない全ての窓の hash（公開の言い回しの集合を作る用）。"""
    flat = _flat(text)
    if len(flat) < N:
        return np.empty(0, dtype=np.uint64)
    return np.unique(_rolling(np.frombuffer(flat.encode("utf-32-le"), dtype=np.uint32).astype(np.uint64)))


def fingerprint_pos(text: str) -> tuple[np.ndarray, np.ndarray]:
    """本文の指紋（winnowing 後の hash と、平らにした本文での位置。位置の重複は除く）。窓が作れなければ空。
    規則的な数字の並びの窓は持たない（REGULAR_DIGITS）。"""
    flat = _flat(text)
    n = len(flat)
    if n < N:
        return np.empty(0, dtype=np.uint64), np.empty(0, dtype=np.int64)
    cp = np.frombuffer(flat.encode("utf-32-le"), dtype=np.uint32).astype(np.uint64)
    h = _rolling(cp)
    if REGULAR_DIGITS:
        h = np.where(_regular_windows(flat, cp), _NOHASH, h)
    h, pos = _winnow(h)
    keep = h != _NOHASH
    return h[keep], pos[keep]


def _winnow(h: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    count = len(h)
    if count >= W:
        # 窓 W 個ごとの最小（同値は右）の位置。位置は単調に増えるので、前と違うものだけ残せば重複がない
        length = count - W + 1
        best, pos = h[:length].copy(), np.arange(length)
        for k in range(1, W):
            cand = h[k:k + length]
            mask = cand <= best
            best = np.where(mask, cand, best)
            pos = np.where(mask, np.arange(length) + k, pos)
        pos = pos[np.concatenate(([True], pos[1:] != pos[:-1]))]
    else:
        pos = np.array([int(h.argmin())])
    return h[pos], pos


def fingerprint(text: str) -> np.ndarray:
    """重複なしの指紋（守るデータ側に持つ形。位置は持たない）。"""
    return np.unique(fingerprint_pos(text)[0])


@dataclass
class Index:
    hashes: np.ndarray      # ソート済み
    docs: np.ndarray        # hashes と並びが同じ。refs への添字
    pos: np.ndarray         # hashes と並びが同じ。守る資料の平らな本文での窓の位置（連続一致の長さを求める用。本文は持たない）
    refs: list[str]
    built: float
    seconds: float
    chars: int

    @property
    def nbytes(self) -> int:
        return int(self.hashes.nbytes + self.docs.nbytes + self.pos.nbytes)

    def _hits(self, text: str):
        """要求の指紋と一致した索引の項目を (文書, 要求の位置, 資料の位置) の配列にする。K 個に満たなければ None。"""
        h, pos = fingerprint_pos(text)
        if not len(h) or not len(self.hashes):
            return None
        lo = np.searchsorted(self.hashes, h, side="left")
        cnt = np.minimum(np.searchsorted(self.hashes, h, side="right") - lo, 64)   # 同じ指紋が 1 文書に何度もあっても上限を置く
        if int((cnt > 0).sum()) < K:
            return None
        total = int(cnt.sum())
        req = np.repeat(np.arange(len(h)), cnt)
        ent = np.repeat(lo, cnt) + (np.arange(total) - np.repeat(np.cumsum(cnt) - cnt, cnt))
        return self.docs[ent].astype(np.int64), pos[req].astype(np.int64), self.pos[ent].astype(np.int64)

    def assess(self, text: str) -> "Assessment":
        """要求の本文の判定。
        - cluster: 同じ文書の指紋が SPAN 文字以内に K 個以上かたまって一致（散らばった一致＝同じ分野の決まり文句・語彙は数えない）。
        - stop: かたまりに加え、送る本文と守る資料の連続一致が MIN_RUN 字以上（自分の案件 case: 以外は MIN_RUN_KNOWLEDGE 字以上。
          その間の長さは断らず伏せる）（指紋の位置が同じ対角線＝要求の位置 − 資料の位置が
          等しく、RUN_GAP 以内で連なる）。写しは数十字以上続くが、短い一般句を集めただけの一致は届かない。
        - ranges: stop が無いとき、かたまりの範囲（平らな本文の位置。最初の窓の始まりから最後の窓の終わりまでに前後 REDACT_PAD を足し、
          重なりは束ねる）。ここを伏せて送る（伏せた後はもう一度判定する）。"""
        hit = self._hits(text)
        if hit is None:
            return Assessment()
        doc, p, q = hit
        # 文書ごとの要求側の位置（重複は除く）で SPAN 以内に K 個
        u = np.unique(np.stack([doc, p], axis=1), axis=0)
        if len(u) < K:
            return Assessment()
        ok = (u[K - 1:, 0] == u[:len(u) - K + 1, 0]) & (u[K - 1:, 1] - u[:len(u) - K + 1, 1] <= SPAN)
        if not ok.any():
            return Assessment()
        docs_ok = np.unique(u[:len(ok), 0][ok])
        # 同じ文書・同じ対角線で RUN_GAP 以内に連なる指紋の長さ（最初〜最後の窓の位置の差 + N）
        keep = np.isin(doc, docs_ok)
        d_doc, d_p, d_d = doc[keep], p[keep], (p - q)[keep]
        order = np.lexsort((d_p, d_d, d_doc))
        d_doc, d_p, d_d = d_doc[order], d_p[order], d_d[order]
        brk = (d_doc[1:] != d_doc[:-1]) | (d_d[1:] != d_d[:-1]) | (d_p[1:] - d_p[:-1] > RUN_GAP)
        starts = np.concatenate(([0], np.flatnonzero(brk) + 1))
        ends = np.concatenate((starts[1:], [len(d_p)])) - 1
        run_len = d_p[ends] - d_p[starts] + N
        strict = np.fromiter((self.refs[int(x)].startswith(STRICT_PREFIX) for x in d_doc[starts]), dtype=bool, count=len(starts))
        need = np.where(strict, MIN_RUN, max(MIN_RUN, MIN_RUN_KNOWLEDGE))
        long_docs = np.unique(d_doc[starts][run_len >= need])
        in_docs = u[np.isin(u[:, 0], docs_ok)]
        cluster = (int(len(in_docs)), int(len(docs_ok)))
        if len(long_docs):
            return Assessment(stop=(int(np.isin(u[:, 0], long_docs).sum()), int(len(long_docs))), cluster=cluster)
        # 伏せる範囲: かたまりに入った指紋と、その SPAN 以内にある同じ文書の指紋
        marked = np.zeros(len(u), dtype=bool)
        for k in range(K):
            marked[np.flatnonzero(ok) + k] = True
        spans: list[tuple[int, int]] = []
        for d in docs_ok:
            rows = np.flatnonzero(u[:, 0] == d)
            pp, mk = u[rows, 1], marked[rows]
            mp = pp[mk]
            near = np.abs(pp[:, None] - mp[None, :]).min(axis=1) <= SPAN if len(mp) else np.zeros(len(pp), bool)
            spans += [(int(x) - REDACT_PAD, int(x) + N + REDACT_PAD) for x in pp[near]]
        spans.sort()
        merged: list[list[int]] = []
        for a0, b0 in spans:
            if merged and a0 <= merged[-1][1]:
                merged[-1][1] = max(merged[-1][1], b0)
            else:
                merged.append([a0, b0])
        return Assessment(cluster=cluster, ranges=[(max(0, a0), b0) for a0, b0 in merged])

    def match(self, text: str) -> tuple[int, int]:
        """(かたまりに当たった指紋の数, その文書の数)。連続一致の長さは見ない（伏せられない道が使う。今までの厳しい判定）。"""
        return self.assess(text).cluster


@dataclass
class Assessment:
    stop: tuple[int, int] = (0, 0)       # 連続一致が MIN_RUN 字以上: (指紋の数, 文書の数)。0 でなければ断る
    cluster: tuple[int, int] = (0, 0)    # 3 指紋のかたまり: (指紋の数, 文書の数)
    ranges: list = field(default_factory=list)           # stop が無く cluster があるとき、伏せる平らな本文の範囲 [(始まり, 終わり)]


def build_index(items: list[tuple[str, str]], public: np.ndarray | Callable[[np.ndarray], np.ndarray] | None = None,
                builtin: bool = True) -> Index:
    """(文書の参照, 本文) の一覧から作る。public（公開・守らない文書の指紋。ソート済み）に出る指紋は持たない:
    守るデータの中の公開の文章（論文・公報の引用・公開の論文を取り込んだ PDF）で、公開の文書を送る要求まで断らない
    ようにする。残るのは自分のアイデア・規格にしか無い文章の指紋だけ（2026-11-29 本番の写しで、公開の論文 30 件を
    誤って断ったのを Claude が見つけて足した）。public は、守るデータの指紋（ソート済み・重複なし）を受けて公開側に出るものだけを
    返す関数でもよい（公開側の全部をメモリに溜めないため）。"""
    t0 = time.perf_counter()
    parts_h, parts_d, parts_p, refs, chars = [], [], [], [], 0
    for ref, text in items:
        fp, fpos = fingerprint_pos(text)
        chars += len(text)
        if not len(fp):
            continue
        parts_h.append(fp)
        parts_p.append(fpos.astype(np.uint32))
        parts_d.append(np.full(len(fp), len(refs), dtype=np.uint32))
        refs.append(ref)
    if parts_h:
        h, d, ps = np.concatenate(parts_h), np.concatenate(parts_d), np.concatenate(parts_p)
        order = np.lexsort((d, h))
        h, d, ps = h[order], d[order], ps[order]
        # 何文書に出るか（同じ文書の中の繰り返しは数えない）
        newdoc = np.concatenate(([True], (h[1:] != h[:-1]) | (d[1:] != d[:-1])))
        newhash = np.concatenate(([True], h[1:] != h[:-1]))
        group = np.cumsum(newhash) - 1
        ndocs = np.bincount(group, weights=newdoc)
        common = (ndocs >= DF_MAX)[group]
        if callable(public):
            public = public(h[newhash])
        if public is not None and len(public):
            common |= np.isin(h, public, assume_unique=False)
        if builtin:
            from app.models_mgmt import content_guard_public

            common |= np.isin(h, content_guard_public.hashes())
        if common.any():
            h, d, ps = h[~common], d[~common], ps[~common]
    else:
        h, d, ps = np.empty(0, dtype=np.uint64), np.empty(0, dtype=np.uint32), np.empty(0, dtype=np.uint32)
    return Index(h, d, ps, refs, time.time(), time.perf_counter() - t0, chars)


# ---- 守るデータの集め方 ----

def _protected(doc: dict, shard: str) -> bool:
    """守るデータかどうかは knowledge/protection の 1 か所で決める（関所の規則を写さない）。
    規格の分野は、判定シートが public・AI 利用可と決めた公開の米国政府の規格（FAA・DoD 配布区分 A）を除く（is_secret_doc と同じ。
    2026-12-18: 以前は規格の分野を丸ごと守り、公開の規格の一般句で調査が止まっていた）。購入した規格（ISO・IEC・JIS・ASTM など）・
    local_only の本・非公開の特許は今までどおり守る。"""
    from app.knowledge import protection
    from app.knowledge import access_gate

    full = {**doc, "shard": shard}
    if not access_gate.is_protected_doc(full):
        return False
    return shard != "standards" or access_gate.is_secret_doc(full)


# 守るか否かの判定に要る列。meta は公開の米国政府の規格の確認（ライセンスの判定結果と入力）に使う
_DOC_SQL = ("SELECT id, sensitivity, ai_use, meta, "
            "CASE WHEN json_valid(meta) THEN json_extract(meta,'$.policy') END AS policy FROM documents")


def _doc_text(conn, doc_id: int) -> str:
    body = conn.execute("SELECT text FROM bodies WHERE doc_id=?", (doc_id,)).fetchone()
    if body is not None:
        return body[0] or ""
    return "\n".join(r[0] for r in conn.execute("SELECT text FROM chunks WHERE doc_id=? ORDER BY idx", (doc_id,)))


def public_fingerprints(wanted: np.ndarray) -> np.ndarray:
    """守らない文書（公開のニュース・論文・公報・一般の資料）の指紋の集合のうち、wanted（守るデータの指紋）に出るもの（ソート済み・重複なし）。
    build_index が差し引く。1 文書ずつ読み、差し引きに使う分だけ持つ（2026-12-20 Mac: 公開の約 14 万件の指紋を全部溜めて
    本体のメモリが 2〜3 GB に膨らんでいた）。"""
    from app.knowledge import store

    if not len(wanted):
        return np.empty(0, dtype=np.uint64)

    parts: list[np.ndarray] = []
    for shard in store.SHARDS:
        try:
            if not store.shard_path(shard).exists():
                continue
            conn = store.connect(shard)
        except Exception:  # noqa: BLE001
            logger.exception("公開の指紋: %s を開けません", shard)
            continue
        try:
            for row in conn.execute(_DOC_SQL).fetchall():
                if _protected(dict(row), shard):
                    continue
                fp = fingerprint(_doc_text(conn, row["id"]))
                fp = fp[wanted[np.minimum(np.searchsorted(wanted, fp), len(wanted) - 1)] == fp]   # wanted はソート済み（isin は毎回並べ直して遅い）
                if len(fp):
                    parts.append(np.unique(fp))
        finally:
            conn.close()
    return np.unique(np.concatenate(parts)) if parts else np.empty(0, dtype=np.uint64)


def _knowledge_items() -> list[tuple[str, str]]:
    from app.knowledge import store

    out: list[tuple[str, str]] = []
    for shard in store.SHARDS:
        try:
            if not store.shard_path(shard).exists():
                continue
            conn = store.connect(shard)
        except Exception:  # noqa: BLE001
            logger.exception("守るデータの指紋: %s を開けません", shard)
            continue
        try:
            for row in conn.execute(_DOC_SQL).fetchall():
                if not _protected(dict(row), shard):
                    continue
                body = conn.execute("SELECT text FROM bodies WHERE doc_id=?", (row["id"],)).fetchone()
                if body is not None:
                    text = body[0]
                else:
                    text = "\n".join(r[0] for r in conn.execute(
                        "SELECT text FROM chunks WHERE doc_id=? ORDER BY idx", (row["id"],)))
                out.append((f"{shard}:{row['id']}", text))
        finally:
            conn.close()
    return out


def _case_items() -> list[tuple[str, str]]:
    from app.patents import store as pstore

    out: list[tuple[str, str]] = []
    try:
        cases = pstore.list_cases()
    except Exception:  # noqa: BLE001
        logger.exception("守るデータの指紋: 案件を読めません")
        return out
    for summary in cases:
        try:
            case = pstore.get_case(int(summary["id"]))
        except Exception:  # noqa: BLE001
            continue
        data = case.get("data") or {}
        fields = [str(v) for k, v in data.items() if isinstance(v, str) and v]
        fields += [str(c.get("text") or "") for c in case.get("claims", [])]
        fields += [str(e.get("note") or "") for e in case.get("events", [])]
        out.append((f"case:{case['id']}", "\n".join(f[:MAX_CASE_FIELD] for f in fields)))
    return out


def collect() -> list[tuple[str, str]]:
    return _knowledge_items() + _case_items()


# ---- 作り直し（更新時刻が変わったら、スレッドで） ----

_lock = threading.Lock()
_index: Index | None = None
_token: tuple | None = None
_building = threading.Event()
_first = threading.Lock()      # 最初の 1 回を二重に作らない


def _watch_token() -> tuple:
    """守るデータの DB の更新時刻（本体と WAL）。1 要求あたり stat 数回。
    news の分野は公開の記事だけ（守るデータを含まない）で数分おきに更新されるので見ない（差し引く公開の指紋が少し古くても
    守りは緩まない。作り直しで CPU を使い続けないため）。"""
    from app.knowledge import store

    out = []
    for shard in store.SHARDS:
        if shard == "news":
            continue
        try:
            base = str(store.shard_path(shard))
        except Exception:  # noqa: BLE001
            continue
        for path in (base, base + "-wal"):
            try:
                st = os.stat(path)
                out.append((path, st.st_mtime_ns, st.st_size))
            except OSError:
                continue
    return tuple(out)


_seq = 0          # 作り直しを始めた順番
_applied = 0      # 今の _index を作った作り直しの順番


def rebuild() -> Index:
    """守るデータの指紋を作り直す。後から始めた作り直しの結果だけを採る（裏の作り直しが、後から始めた作り直しの結果を
    古い状態で上書きしないように。2026-11-29 Claude が試験の競り合いから見つけた）。"""
    global _index, _token, _seq, _applied
    with _lock:
        _seq += 1
        mine = _seq
    token = _watch_token()
    idx = build_index(collect(), public_fingerprints)
    with _lock:
        if mine < _applied:
            return _index if _index is not None else idx
        _index, _token, _applied = idx, token, mine
    logger.info("守るデータの指紋を作りました: 文書 %d 件・指紋 %d 個・%.1f MB・%.2f 秒", len(idx.refs), len(idx.hashes),
                idx.nbytes / 1e6, idx.seconds)
    return idx


def _build_first() -> Index:
    """まだ無いときだけ作る。起動時の裏の作成と最初の要求が重なったら、後から来た方は先の結果を待って使う。"""
    with _first:
        return _index if _index is not None else rebuild()


def _rebuild_bg() -> None:
    if _building.is_set():
        return
    _building.set()

    def run() -> None:
        try:
            if _index is None:
                _build_first()
            else:
                rebuild()
        except Exception:  # noqa: BLE001
            logger.exception("守るデータの指紋の作り直しに失敗しました（前の指紋で判定を続けます）")
        finally:
            _building.clear()

    threading.Thread(target=run, name="content-guard-rebuild", daemon=True).start()


def reset() -> None:
    """試験用: 覚えた指紋を捨てる。"""
    global _index, _token, _applied
    with _lock:
        _index, _token = None, None
        _applied = _seq + 1   # 捨てる前に始まった作り直しの結果は採らない


def stats() -> dict:
    idx = _index
    return {"ready": idx is not None, "docs": len(idx.refs) if idx else 0, "fingerprints": len(idx.hashes) if idx else 0,
            "bytes": idx.nbytes if idx else 0, "build_seconds": round(idx.seconds, 3) if idx else None,
            "building": _building.is_set(), "REGULAR_DIGITS": REGULAR_DIGITS, "N": N, "W": W, "K": K, "SPAN": SPAN, "MIN_RUN": MIN_RUN, "redacted": dict(_redacted)}


def _strings(value, out: list[str]) -> None:
    if isinstance(value, str):
        out.append(value)
    elif isinstance(value, dict):
        for v in value.values():
            _strings(v, out)
    elif isinstance(value, list):
        for v in value:
            _strings(v, out)


def request_text(payload: dict) -> str:
    """要求の messages（content の文字列・パーツ・tool_calls の引数まで）の文字列を連結する。"""
    out: list[str] = []
    _strings(payload.get("messages"), out)
    return "\n".join(out)


def inspect(payload: dict, index: Index | None) -> tuple[int, int]:
    """(一致した指紋の数, 文書の数)。index が無ければ (0, 0)。"""
    if index is None:
        return 0, 0
    return index.match(request_text(payload))


async def ensure_ready() -> Index | None:
    """初回は作り終わるまで待つ（event loop は止めない）。以降は更新時刻が変わっていれば裏で作り直す。"""
    import asyncio

    if _index is None:
        try:
            return await asyncio.to_thread(_build_first)
        except Exception:  # noqa: BLE001
            # 守るデータは「絶対に外へ出さない」（利用者 2026-11-29）。照合できないときは通さない側に倒す（fail-closed）
            logger.exception("守るデータの指紋を作れません（クラウドの LLM への要求を止めます）")
            raise IndexUnavailable() from None
    if _watch_token() != _token:
        _rebuild_bg()
    return _index


class IndexUnavailable(RuntimeError):
    """守るデータの指紋の索引を作れない（照合できない）。"""


def _flat_map(text: str) -> tuple[str, list[int]] | None:
    """平らにした本文と、平らな本文の各文字の元の本文での位置。1 文字ずつ平らにした結果が全体と食い違うとき（合成・展開）は None。"""
    flat, idx = [], []
    for i, ch in enumerate(text):
        f = _flat(ch)
        flat.append(f)
        idx.extend([i] * len(f))
    out = "".join(flat)
    return (out, idx) if out == _flat(text) else None


def redact_text(text: str, index: Index) -> tuple[str, int, int]:
    """文字列のうち、守る資料と 3 指紋のかたまりで一致した範囲を REDACT_MARK に置き換える。(新しい文字列, 伏せた塊の数, 伏せた元の字数)。
    平らな本文の位置から元の本文の位置へ戻せないときは、その文字列を丸ごと伏せる（安全側）。本文は記録しない。"""
    a = index.assess(text)
    if not a.ranges:
        return text, 0, 0
    mapped = _flat_map(text)
    if mapped is None:
        return REDACT_MARK, 1, len(text)
    flat, idx = mapped
    spans: list[list[int]] = []
    for s0, e0 in a.ranges:
        e0 = min(e0, len(flat))
        if s0 >= e0:
            continue
        o0, o1 = idx[s0], idx[e0 - 1] + 1
        if spans and o0 <= spans[-1][1]:
            spans[-1][1] = max(spans[-1][1], o1)
        else:
            spans.append([o0, o1])
    out, chars = text, 0
    for o0, o1 in reversed(spans):
        out = out[:o0] + REDACT_MARK + out[o1:]
        chars += o1 - o0
    return out, len(spans), chars


def _map_strings(value, fn):
    if isinstance(value, str):
        return fn(value)
    if isinstance(value, dict):
        return {k: _map_strings(v, fn) for k, v in value.items()}
    if isinstance(value, list):
        return [_map_strings(v, fn) for v in value]
    return value


_redacted = {"requests": 0, "spans": 0, "chars": 0, "last": 0.0}


def redact_payload(payload: dict, index: Index) -> tuple[int, int]:
    """要求の messages を伏せる（payload を直接書き換える）。(伏せた塊の数, 伏せた字数)。"""
    totals = [0, 0]

    def one(t: str) -> str:
        new, n, c = redact_text(t, index)
        totals[0] += n
        totals[1] += c
        return new

    payload["messages"] = _map_strings(payload.get("messages"), one)
    return totals[0], totals[1]


def redaction_summary() -> dict:
    """診断用: 起動以降に守りが伏せた件数（本文は持たない）。"""
    return dict(_redacted)


async def refuse_protected_content(request, payload: dict) -> None:
    """クラウド行きの要求の本文が守るデータと一致したら 403。本文は記録しない（一致の数と文書の数だけ）。
    索引を作れない（照合できない）ときは 503 で止める（fail-closed）。"""
    from fastapi import HTTPException

    try:
        index = await ensure_ready()
    except IndexUnavailable:
        _audit_log.warning("audit action=gateway.protected_content_unchecked caller=%s model=%s result=denied",
                           request.headers.get("x-control-deck-client", "")[:32], str(payload.get("model") or "")[:120])
        raise HTTPException(status_code=503, detail="守るデータとの照合の準備ができないため、外部の AI へは送れません"
                            "（診断の画面で知識の DB を確かめてください）") from None
    a = index.assess(request_text(payload)) if index is not None else Assessment()
    spans = chars = 0
    if not a.stop[0] and a.cluster[0]:
        # 連続一致が短い（一般句の集まり）かたまりは断らず、その範囲を伏せて送る。伏せた後にもう一度判定し、まだ当たれば断る
        spans, chars = redact_payload(payload, index)
        again = index.match(request_text(payload))
        a = Assessment(stop=again, cluster=again) if again[0] else Assessment()
        if again[0]:
            spans = chars = 0
    matched, docs = a.stop
    if matched:
        _audit_log.warning("audit action=gateway.protected_content_blocked caller=%s model=%s matches=%d docs=%d result=denied",
                           request.headers.get("x-control-deck-client", "")[:32], str(payload.get("model") or "")[:120],
                           matched, docs)
        from app.skills import watch

        watch.note_gate_denied("守る資料の指紋", "gateway")      # そのとき動いていた実行のスキルへ印（因果は断定しない。スキル段 7）
        raise HTTPException(status_code=403, detail=REFUSAL)
    if spans:
        _redacted["requests"] += 1
        _redacted["spans"] += spans
        _redacted["chars"] += chars
        _redacted["last"] = time.time()
        _audit_log.info("audit action=gateway.protected_content_redacted caller=%s model=%s spans=%d chars=%d result=allowed",
                        request.headers.get("x-control-deck-client", "")[:32], str(payload.get("model") or "")[:120], spans, chars)
        try:
            request.state.content_guard_redacted = (spans, chars)
        except Exception:  # noqa: BLE001
            pass
