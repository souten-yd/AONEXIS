"""LLM の使われ方の記録（呼び出し元ごと）・ゲートウェイの鎖の段ごとの時間・アイドル解放の影（2026-12-01 段 1）。

設計: docs/design-llm-route-optimization.md の P3（呼び出し元ごとの記録）・段 1（鎖の段ごとの時間）・P2 の影。
**振る舞いは変えない**。記録するだけで、判断・待ち・解放は今のまま。

- 記録は要求ごとに書かない。メモリの小さな集計表（呼び出し元・種類・モデルごと）へ足し、負荷の記録（diagnostics/load.py）が
  1 分ごとに `drain_load_metrics()` で取りに来て、既存の負荷の記録（load.sqlite3）に 1 回のまとめ書きで残る。
- 呼び出し元は、ゲートウェイでは識別ヘッダ（x-control-deck-client）、内部の直結では呼び出しの階層（どの機能の module か）から決める。
  機能側に名乗らせる手間をかけない（明示したいときは `caller_scope`）。

指標の名前（負荷の記録。`.` で区切るので、呼び出し元・モデルの `.` は `_` に置き換える）:
  llm.use.<呼び出し元>.<種類>.<モデル>.calls|tok_in|tok_out|ms|wait_ms|swaps
      種類: gateway（ゲートウェイ経由）・direct（内部の直結の chat）・embed・rerank・addon（Add-on の AI）・cpu_llm
      ms=生成の所要の合計・wait_ms=調停・載せ替えの待ちの合計・swaps=載せ替え（起動）を伴った回数
  llm.stage.<段>.p50|p95|n          鎖の段ごとの時間（ms。1 分の中央値・95 パーセンタイル・数）
  llm.stage.list_n.p50|p95          1 要求の中の list_instances の回数
  llm.list_instances.calls|p50|p95  list_instances 全体の回数と時間（鎖の外も含む）
  llm.admit.shadow.total|lending|hold|swap|cut_risk   内部の直結が「入なら待った・実行中を切るおそれがあった」回数（影・llm_admission.shadow）
  llm.admit.admitted|waited_ms|refused                 内部の直結を受け入れた数・待ちの合計 ms・上限で断った数（internal_admission が入のとき）
  llm.idle.release|would_extend|reread_5m|reread_30m|reread_s   アイドル解放の影（下の `idle_release`）
"""
from __future__ import annotations

import contextvars
import json
import logging
import os
import re
import sys
import threading
import time
from collections import deque
from pathlib import Path

logger = logging.getLogger("control_deck.llm_trace")

enabled = True            # 設定で記録を切る道（試験・緊急用）。切っても振る舞いは変わらない
MAX_KEYS = 200            # 1 分の集計表の最大の行数（超えたら other へ）
MAX_SAMPLES = 500         # 段ごとの 1 分あたりの標本の上限
KINDS = ("gateway", "direct", "embed", "rerank", "addon", "cpu_llm")

_lock = threading.Lock()
_use: dict[tuple[str, str, str], list[float]] = {}   # (呼び出し元, 種類, モデル) -> [calls, tok_in, tok_out, ms, wait_ms, swaps]
_stages: dict[str, list[float]] = {}
_counters: dict[str, float] = {}
_list_ms: list[float] = []


def _clean(value: str, limit: int = 40) -> str:
    text = re.sub(r"[^A-Za-z0-9_\-]", "_", str(value or "").strip())[:limit]
    return text or "unknown"


# ---------------------------------------------------------------- 呼び出し元
_scope: contextvars.ContextVar[str] = contextvars.ContextVar("llm_trace_caller", default="")
# module の先頭から機能の名前へ（app.<先頭>…）。workflows は中身で分ける。
_WORKFLOW_FILES = (("chat", "assistant"), ("rag", "rag"), ("nodes", "workflows"), ("deep_research", "deep_research"),
                   ("research_tools", "deep_research"))
# 道具の module（rag の post_llm・embed、cpu_reranker）は呼び出し元ではない。その外側の機能を呼び出し元にする
_HELPER_MODULES = {"app.workflows.rag", "app.workflows.cpu_reranker"}
_SKIP_PREFIXES = ("app.models_mgmt.", "app.diagnostics.", "app.security.", "asyncio", "starlette", "fastapi", "anyio", "httpx")


class caller_scope:
    """この中の LLM 呼び出しの呼び出し元を明示する（階層からの推定を上書き）。"""

    def __init__(self, name: str) -> None:
        self.name = name
        self._token: contextvars.Token | None = None

    def __enter__(self) -> "caller_scope":
        self._token = _scope.set(self.name)
        return self

    def __exit__(self, *exc) -> None:
        if self._token is not None:
            _scope.reset(self._token)


def _feature_of(module: str) -> str:
    parts = module.split(".")
    if len(parts) < 2:
        return ""
    head = parts[1]
    if head == "workflows" and len(parts) > 2:
        for prefix, name in _WORKFLOW_FILES:
            if parts[2].startswith(prefix):
                return name
        return "workflows"
    if head == "addon_runtime":
        return "addon"
    return head


def infer_caller(default: str = "internal", *, skip: tuple[str, ...] = ()) -> str:
    """呼び出しの階層（いまの task の await の鎖）をさかのぼり、最初の機能の module を呼び出し元にする。skip は数えない module。"""
    named = _scope.get()
    if named:
        return _clean(named)
    try:
        frame = sys._getframe(1)
    except ValueError:
        return default
    depth = 0
    while frame is not None and depth < 40:
        module = str(frame.f_globals.get("__name__", ""))
        if module.startswith("app.") and not module.startswith(_SKIP_PREFIXES) and module not in _HELPER_MODULES and module not in skip:
            name = _feature_of(module)
            if name:
                return _clean(name)
        frame = frame.f_back
        depth += 1
    return default


# ---------------------------------------------------------------- 使用の記録
def record_call(caller: str, kind: str, model: str, *, prompt_tokens: int = 0, completion_tokens: int = 0,
                duration_ms: float = 0.0, wait_ms: float = 0.0, swapped: bool = False) -> None:
    """1 回の LLM の使用を集計表へ足す（メモリだけ・要求ごとに書かない）。同じモデルの呼び出し間隔も覚える。"""
    if not enabled:
        return
    try:
        key = (_clean(caller), kind if kind in KINDS else "direct", _clean(model, 60))
        with _lock:
            row = _use.get(key)
            if row is None:
                if len(_use) >= MAX_KEYS:
                    key = ("other", key[1], "other")
                    row = _use.setdefault(key, [0.0] * 6)
                else:
                    row = _use[key] = [0.0] * 6
            row[0] += 1
            row[1] += max(0, int(prompt_tokens or 0))
            row[2] += max(0, int(completion_tokens or 0))
            row[3] += max(0.0, float(duration_ms))
            row[4] += max(0.0, float(wait_ms))
            row[5] += 1 if swapped else 0
        if kind in ("gateway", "direct", "addon") and model:
            _note_model_call(str(model))
    except Exception:  # noqa: BLE001 - 記録の不調で LLM の呼び出しを止めない
        logger.debug("LLM の使用の記録に失敗", exc_info=True)


_TOKENS = re.compile(rb'"(prompt_tokens|completion_tokens)"\s*:\s*(\d+)')


def tokens_from_body(content: bytes | None) -> tuple[int, int]:
    """応答の本文の終わりの usage から (入力, 出力) のトークン数。全体を JSON として読み直さない（安く）。"""
    if not content:
        return 0, 0
    tail = content[content.rfind(b'"usage"'):][:400] if b'"usage"' in content[-4000:] else b""
    found = {k.decode(): int(v) for k, v in _TOKENS.findall(tail)}
    return found.get("prompt_tokens", 0), found.get("completion_tokens", 0)


# ---------------------------------------------------------------- 鎖の段ごとの時間
_chain_var: contextvars.ContextVar["Chain | None"] = contextvars.ContextVar("llm_trace_chain", default=None)


class _Stage:
    __slots__ = ("chain", "name", "t0")

    def __init__(self, chain: "Chain", name: str) -> None:
        self.chain, self.name, self.t0 = chain, name, 0.0

    def __enter__(self) -> "_Stage":
        self.t0 = time.perf_counter()
        return self

    def __exit__(self, *exc) -> None:
        self.chain.add(self.name, (time.perf_counter() - self.t0) * 1000)


class Chain:
    """ゲートウェイの 1 要求の中の段ごとの時間。`with chain.stage("auth"):` で測る。finish は何度呼んでもよい。"""

    __slots__ = ("t0", "stages", "list_n", "list_ms", "done")

    def __init__(self) -> None:
        self.t0 = time.perf_counter()
        self.stages: dict[str, float] = {}
        self.list_n = 0
        self.list_ms = 0.0
        self.done = False

    def stage(self, name: str) -> _Stage:
        return _Stage(self, name)

    def add(self, name: str, ms: float) -> None:
        self.stages[name] = self.stages.get(name, 0.0) + ms

    def elapsed_ms(self) -> float:
        return (time.perf_counter() - self.t0) * 1000

    def finish(self) -> None:
        if self.done:
            return
        self.done = True
        if not enabled:
            return
        try:
            with _lock:
                for name, ms in self.stages.items():
                    rows = _stages.setdefault(name, [])
                    if len(rows) < MAX_SAMPLES:
                        rows.append(ms)
                # 転送の前までの合計（ゲートウェイの上乗せの見立て）と list_instances の回数・時間
                pre = sum(ms for name, ms in self.stages.items() if name not in ("forward", "first_token"))
                for name, value in (("pre_total", pre), ("list_n", float(self.list_n)), ("list_ms", self.list_ms)):
                    rows = _stages.setdefault(name, [])
                    if len(rows) < MAX_SAMPLES:
                        rows.append(value)
        except Exception:  # noqa: BLE001
            logger.debug("鎖の時間の記録に失敗", exc_info=True)


def begin_chain() -> Chain | None:
    """要求の入口で呼ぶ。この task（と、そこから起こす to_thread）で使える。切っているときは None。"""
    if not enabled:
        return None
    chain = Chain()
    _chain_var.set(chain)
    return chain


def current_chain() -> Chain | None:
    return _chain_var.get()


class _NullStage:
    def __enter__(self) -> "_NullStage":
        return self

    def __exit__(self, *exc) -> None:
        return None


_NULL = _NullStage()


def stage(name: str):
    """いまの要求の鎖の段を測る（`with llm_trace.stage("lease"):`）。鎖が無い場所（Add-on・調停役の載せ替えなど）では何もしない。"""
    chain = _chain_var.get()
    return chain.stage(name) if chain is not None and not chain.done else _NULL


def note_list_instances(ms: float) -> None:
    """local_llm.list_instances の 1 回ぶん（鎖の中なら、その要求の回数と時間にも足す）。"""
    if not enabled:
        return
    chain = _chain_var.get()
    if chain is not None and not chain.done:
        chain.list_n += 1
        chain.list_ms += ms
    with _lock:
        _counters["list_calls"] = _counters.get("list_calls", 0) + 1
        if len(_list_ms) < MAX_SAMPLES:
            _list_ms.append(ms)


# ---------------------------------------------------------------- 内部の直結の受け入れ（P4）
def count_admit_shadow(seen: dict[str, bool]) -> None:
    """切のとき、内部の直結の 1 回ごとに「入なら待った」状態を数える（メモリだけ）。"""
    _bump("llm.admit.shadow.total")
    for name in ("lending", "hold", "swap", "cut_risk"):
        if seen.get(name):
            _bump(f"llm.admit.shadow.{name}")


def count_admit(outcome: str, *, waited_ms: float = 0.0) -> None:
    """入のとき、内部の直結の受け入れの結果（admitted・refused）と待ちの合計を数える。"""
    _bump(f"llm.admit.{outcome}")
    if waited_ms:
        _bump("llm.admit.waited_ms", waited_ms)


# ---------------------------------------------------------------- アイドル解放の影（P2）
EXTEND_STREAK = 2          # 直近の解放がこの回数続けて、REREAD_WINDOW 以内に読み直されていたら「伸ばすべきだった」
REREAD_WINDOW = 900.0      # 15 分
TRACK_WINDOW = 1800.0      # 解放の後の読み直しを追う時間（30 分）
_calls: dict[str, deque] = {}
_pending_reread: dict[str, float] = {}     # alias -> 解放した時刻（まだ読み直されていない）
_history: dict[str, list[dict]] | None = None


def _history_path() -> Path:
    from app.config import data_dir

    return data_dir().resolve() / "runtimes" / "idle-release-shadow.json"


def _load_history() -> dict[str, list[dict]]:
    global _history
    if _history is None:
        try:
            raw = json.loads(_history_path().read_text(encoding="utf-8"))
            _history = {str(k): list(v) for k, v in raw.items() if isinstance(v, list)} if isinstance(raw, dict) else {}
        except (OSError, ValueError):
            _history = {}
        now = time.time()
        for alias, rows in _history.items():     # 再起動をまたいだ「まだ読み直されていない」解放も追い続ける
            if rows and rows[-1].get("reread_s") is None and now - float(rows[-1].get("at", 0)) <= TRACK_WINDOW:
                _pending_reread[alias] = float(rows[-1]["at"])
    return _history


def _save_history(history: dict[str, list[dict]]) -> None:
    try:
        path = _history_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(history), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        logger.debug("アイドル解放の影の履歴を保存できませんでした", exc_info=True)


def _bump(name: str, value: float = 1.0) -> None:
    with _lock:
        _counters[name] = _counters.get(name, 0) + value


def _note_model_call(alias: str, now: float | None = None) -> None:
    """モデルが呼ばれた。直前に解放されていれば読み直しとして数える。呼び出しの間隔も覚える（ディスクは読まない）。"""
    now = time.time() if now is None else now
    with _lock:
        _calls.setdefault(alias, deque(maxlen=20)).append(now)
        at = _pending_reread.pop(alias, None)
    if at is None:
        return
    gap = now - at
    history = _history or {}
    rows = history.get(alias) or []
    if rows and rows[-1].get("reread_s") is None:
        rows[-1]["reread_s"] = round(gap, 1) if gap <= TRACK_WINDOW else -1
        _save_history(history)
    if 0 <= gap <= TRACK_WINDOW:
        if gap <= 300:
            _bump("llm.idle.reread_5m")
        _bump("llm.idle.reread_30m")
        _bump("llm.idle.reread_s", gap)
        _mark("llm_idle_reread", alias, after_s=round(gap, 1))


def _mark(kind: str, label: str, **detail) -> None:
    try:
        from app.diagnostics.load import recorder

        recorder.mark(kind, label, **detail)
    except Exception:  # noqa: BLE001
        pass


def _streak(rows: list[dict]) -> int:
    streak = 0
    for row in reversed(rows):
        reread = row.get("reread_s")
        if reread is not None and 0 <= float(reread) <= REREAD_WINDOW:
            streak += 1
        else:
            break
    return streak


def effective_idle_minutes(alias: str, policy) -> float:
    """P2: このモデルのアイドルの待ち（分）。直近の解放が続けて 15 分以内に読み直されていたら伸ばす。

    連続 EXTEND_STREAK 回で 2 倍、その上は 3 倍。policy.idle_extend_max_minutes が上限（基本の待ちが上限より長ければ基本のまま）。
    次の解放の後に 15 分以内の読み直しが無ければ連続が切れて元へ戻る。サーバーモード中（GPU を空けたい）は伸ばさない。
    解放の判定だけが使う。載せ替え・貸し出しの解放は見ない。"""
    base = float(policy.idle_unload_minutes)
    if not getattr(policy, "idle_adaptive_extend", True):
        return base
    try:
        streak = _streak(_load_history().get(alias) or [])
        if streak < EXTEND_STREAK:
            return base
        from app.server_mode import service as server_mode

        if server_mode.read_state().get("enabled"):
            return base
        factor = 2 if streak == EXTEND_STREAK else 3
        return max(base, min(float(policy.idle_extend_max_minutes), base * factor))
    except Exception:  # noqa: BLE001 - 判断の不調でアイドル解放を止めない（基本の待ちへ）
        logger.debug("アイドルの待ちの判断に失敗", exc_info=True)
        return base


def idle_release(runtime: str, alias: str, idle_minutes: float, now: float | None = None) -> dict:
    """アイドル解放（解放はいまのまま）のとき、「使われ方から見て伸ばすべきだったか」を判断して記録する。

    判断の材料: ① 直近の解放が続けて 15 分以内に読み直されていたか（EXTEND_STREAK 回続いたら伸ばすべき）
    ② 同じモデルの直近の呼び出しの間隔の中央値。記録するだけで、解放を止めも遅らせもしない。"""
    now = time.time() if now is None else now
    try:
        with _lock:
            stamps = list(_calls.get(alias, ()))
        gaps = sorted(b - a for a, b in zip(stamps, stamps[1:]) if 0 < b - a <= 7200)
        median_gap = gaps[len(gaps) // 2] if gaps else None
        history = _load_history()
        rows = history.setdefault(alias, [])
        streak = _streak(rows)
        extend = streak >= EXTEND_STREAK
        rows.append({"at": round(now, 1), "runtime": runtime, "extend": extend, "streak": streak, "reread_s": None})
        del rows[:-10]
        _pending_reread[alias] = now
        _save_history(history)
        _bump("llm.idle.release")
        if extend:
            _bump("llm.idle.would_extend")
        result = {"alias": alias, "runtime": runtime, "extend": extend, "streak": streak,
                  "median_gap_s": round(median_gap, 1) if median_gap is not None else None, "idle_minutes": idle_minutes}
        _mark("llm_idle_release", alias, **{k: v for k, v in result.items() if k != "alias"})
        return result
    except Exception:  # noqa: BLE001 - 判断の不調で解放を止めない
        logger.debug("アイドル解放の影の記録に失敗", exc_info=True)
        return {}


# ---------------------------------------------------------------- 1 分ごとの取り出し（負荷の記録が呼ぶ）
def _pct(values: list[float], q: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(len(ordered) * q))] if ordered else 0.0


def drain_load_metrics() -> dict[str, float]:
    """この 1 分の集計を {指標名: 値} にして空にする。負荷の記録は値ごとに add する（1 分に 1 つの値なので平均=その値）。"""
    _load_history()     # 初回だけ（collector の thread）。再起動をまたぐ「読み直し待ち」を復元する
    with _lock:
        use, stages, counters, list_ms = dict(_use), dict(_stages), dict(_counters), list(_list_ms)
        _use.clear()
        _stages.clear()
        _counters.clear()
        _list_ms.clear()
    out: dict[str, float] = {}
    for (caller, kind, model), row in use.items():
        base = f"llm.use.{caller}.{kind}.{model.replace('.', '_')}"
        for metric, value in zip(("calls", "tok_in", "tok_out", "ms", "wait_ms", "swaps"), row, strict=True):
            if value:
                out[f"{base}.{metric}"] = round(value, 1)
    for name, rows in stages.items():
        out[f"llm.stage.{name}.p50"] = round(_pct(rows, 0.5), 2)
        out[f"llm.stage.{name}.p95"] = round(_pct(rows, 0.95), 2)
        out[f"llm.stage.{name}.n"] = len(rows)
    if list_ms:
        out["llm.list_instances.calls"] = counters.pop("list_calls", len(list_ms))
        out["llm.list_instances.p50"] = round(_pct(list_ms, 0.5), 2)
        out["llm.list_instances.p95"] = round(_pct(list_ms, 0.95), 2)
    counters.pop("list_calls", None)
    for name, value in counters.items():
        out[name] = round(value, 1)
    return out


def reset() -> None:
    """試験用。"""
    global _history
    with _lock:
        _use.clear()
        _stages.clear()
        _counters.clear()
        _list_ms.clear()
        _calls.clear()
    _pending_reread.clear()
    _history = None


# ---------------------------------------------------------------- 読み出し（診断）
def usage_summary(hours: float = 24.0, now: float | None = None) -> dict:
    """負荷の記録から「LLM の使われ方（呼び出し元ごと）」「鎖の段ごとの時間」「アイドル解放の影」をまとめる。"""
    from app.diagnostics import loadstore

    now = time.time() if now is None else now
    hours = max(0.25, min(float(hours), 24 * 14))
    rows = loadstore.series(now - hours * 3600, now, loadstore.MINUTE, ("llm.",))
    by_caller: dict[tuple[str, str], dict[str, float]] = {}
    by_model: dict[str, dict[str, float]] = {}
    stage_p50: dict[str, list[float]] = {}
    stage_p95: dict[str, list[float]] = {}
    stage_n: dict[str, float] = {}
    idle: dict[str, float] = {}
    admit: dict[str, float] = {}
    list_calls = 0.0
    for row in rows:
        for name, pair in row["v"].items():
            value = pair[0]
            parts = name.split(".")
            if name.startswith("llm.use.") and len(parts) == 6:
                _, _, caller, kind, model, metric = parts
                for table, key in ((by_caller, (caller, kind)), (by_model, model)):
                    cell = table.setdefault(key, {})
                    cell[metric] = cell.get(metric, 0.0) + value
            elif name.startswith("llm.stage.") and len(parts) == 4:
                stage, metric = parts[2], parts[3]
                if metric == "p50":
                    stage_p50.setdefault(stage, []).append(value)
                elif metric == "p95":
                    stage_p95.setdefault(stage, []).append(value)
                elif metric == "n":
                    stage_n[stage] = stage_n.get(stage, 0.0) + value
            elif name.startswith("llm.idle."):
                idle[parts[2]] = idle.get(parts[2], 0.0) + value
            elif name.startswith("llm.admit."):
                admit[".".join(parts[2:])] = admit.get(".".join(parts[2:]), 0.0) + value
            elif name == "llm.list_instances.calls":
                list_calls += value

    def table(source: dict, keyname) -> list[dict]:
        out = []
        for key, cell in source.items():
            calls = cell.get("calls", 0.0)
            out.append({**keyname(key), "calls": int(calls), "tok_in": int(cell.get("tok_in", 0)), "tok_out": int(cell.get("tok_out", 0)),
                        "avg_ms": round(cell.get("ms", 0.0) / calls) if calls else 0,
                        "wait_s": round(cell.get("wait_ms", 0.0) / 1000, 1), "swaps": int(cell.get("swaps", 0))})
        return sorted(out, key=lambda r: r["calls"], reverse=True)

    stages = {s: {"p50": round(sorted(v)[len(v) // 2], 2), "p95": round(max(stage_p95.get(s, [0.0])), 2), "n": int(stage_n.get(s, 0))}
              for s, v in stage_p50.items()}
    return {"hours": hours, "minutes": len(rows),
            "by_caller": table(by_caller, lambda k: {"caller": k[0], "kind": k[1]}),
            "by_model": table(by_model, lambda k: {"model": k}),
            "stages": stages, "list_instances_calls": int(list_calls),
            "idle": {"releases": int(idle.get("release", 0)), "would_extend": int(idle.get("would_extend", 0)),
                     "reread_5m": int(idle.get("reread_5m", 0)), "reread_30m": int(idle.get("reread_30m", 0)),
                     "reread_total_s": round(idle.get("reread_s", 0.0), 1)},
            "admit": {key: int(value) for key, value in sorted(admit.items())}}
