"""開発の物差し `./deck.sh dev-metrics`: 対策の前に基準を取るための、週ごとの数え方（計画 docs/PLAN-board-and-skills.md 段 0）。

    ./deck.sh dev-metrics [--weeks 8] [--json] [--no-github] [--no-save]
    ./deck.sh dev-metrics record <仕事の ID> <correction|user_edit> [メモ]

目的と根拠: 2026-12-04 利用者の計画（板・つまずきの台帳・スキルの台帳）。物差しが良くならない仕組みは止める、そのために
**対策の前の値**を取る。使わないもの: 時計の時間・コミット数・自己申告・LLM の採点。

何をどこから数えるか（すべて読み取りだけ。既存の記録を再利用し、新しい保管場所は訂正の JSONL だけ）
- 仕事の ID = PR 番号（板の仕事の ID と後で結べるよう、関数は `work_id` を文字列で受ける）。
- 関門の記録（~/.local/share/controldeck-gate/q-*.log の「=== HH:MM #N 開始」…「判定: 合格/不合格（理由）」「#N MERGED」「#N ぶつかり」）
  → PR ごとの関門の回数・不合格・ぶつかり（差し戻し）・理由。日付は書かれていないのでファイルの更新日から逆算する。
  `N#` の行（Noesis の関門）は ControlDeck の PR 番号と混ざるので数えない。記録の無い古い PR は「関門 未計測」。
- GitHub の PR（`gh pr list` の読み取りだけ。取る関数は `fetch_merged_prs`。呼び出し側が指定したときだけ外へ出る）
  → マージ時刻・変更したファイル・題名。マージ後 7 日以内に同じファイルを触る直し（題名が fix/修正/直す…）を「マージ後の直し」として元の PR に結ぶ。
  生成物（docs の地図・目録・ロックファイル）は同じファイルとして数えない。
- 試験の台帳（testharness の results.sqlite3、`testledger.store_dir()`。読み取り専用で開く）→ 失敗の指紋（`testharness.readers.fingerprint`
  を再利用）。同じ指紋が「解決の印」の後にまた出たら再発。解決の印 = 同じ branch で同じ試験が通った / 台帳の failures が fixed になった。
  揺れ（outcome=flaky）は再発に数えない。
- 利用者の訂正・利用者が手を入れた回数 = `events.jsonl`（`record_event`）。記録の入口だけで、いまは過去の記録が無い（未計測）。
- 費用: 取れる記録がまだ無いので常に「未計測」。

外から見えた直し（1 つの PR あたり）= max(関門の不合格, 関門の回数 - 1) + 利用者の訂正 + マージ後の直しの PR 数。
「1 回で通った」= その合計が 0。マージ後 7 日たっていない PR は「熟成中」で、マージ後の直しが後から増えうる。
"""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
import subprocess
import sys
import time
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

POST_MERGE_DAYS = 7
HOTSPOT_SHARE = 0.05
UNMEASURED = "未計測"
DEFAULT_GATE_DIR = Path.home() / ".local" / "share" / "controldeck-gate"
DEFAULT_REPO = "souten-yd/AONEXIS"
EVENT_KINDS = ("correction", "user_edit")
FIX_TITLE = re.compile(r"^\s*(fix|bugfix|hotfix)\b|[:：(（]\s*fix\b|修正|直す|直し|不具合|バグ|誤り", re.I)
GENERATED = ("docs/test-catalog.md", "docs/ROUTE-MAP.md", "docs/ROUTE-MAP-MACOS.md", "docs/FEATURE-MAP.md", "package-lock.json", "frontend/package-lock.json")


# ------------------------------------------------------------------ 関門の記録

@dataclass
class GateRun:
    pr: int
    at: datetime            # 開始（ローカル時刻。日付はファイルの更新日からの逆算）
    verdict: str            # pass / fail / conflict / unknown
    reason: str = ""
    state: str = ""         # MERGED / OPEN / ""


_START = re.compile(r"^=== (\d\d):(\d\d) #(\d+) 開始")
_END = re.compile(r"^=== (\d\d):(\d\d) #(\d+) 終了")
_VERDICT = re.compile(r"^判定: (合格|不合格)(?:（(.*)）)?")
_CONFLICT = re.compile(r"^#(\d+) ぶつかり: (.*)")
_STATE = re.compile(r"^#(\d+) (MERGED|OPEN|CLOSED)\b")


def parse_gate_log(text: str, mtime: datetime) -> list[GateRun]:
    """1 つの q-*.log を読む。終了行の無い run（実行中）は捨てる。日付は mtime から後ろ向きに割り当てる。"""
    blocks: list[dict] = []
    cur: dict | None = None
    for line in text.splitlines():
        line = line.strip()
        m = _START.match(line)
        if m:
            cur = {"hm": (int(m[1]), int(m[2])), "pr": int(m[3]), "verdict": "unknown", "reason": "", "state": "", "done": False}
            blocks.append(cur)
            continue
        if cur is None:
            continue
        if _END.match(line):
            cur["done"] = True
            cur = None
        elif (m := _VERDICT.match(line)):
            cur["verdict"] = "pass" if m[1] == "合格" else "fail"
            cur["reason"] = (m[2] or "").strip()
        elif (m := _CONFLICT.match(line)):
            cur["verdict"] = "conflict"
            cur["reason"] = f"ぶつかり: {m[2].strip()}"
        elif (m := _STATE.match(line)):
            cur["state"] = m[2]
    anchor = mtime
    runs: list[GateRun] = []
    for b in reversed(blocks):
        at = datetime.combine(anchor.date(), datetime.min.time()).replace(hour=b["hm"][0], minute=b["hm"][1])
        if at > anchor + timedelta(minutes=1):
            at -= timedelta(days=1)
        anchor = at
        if b["done"]:
            runs.append(GateRun(b["pr"], at, b["verdict"], b["reason"], b["state"]))
    runs.reverse()
    return runs


def read_gate_runs(gate_dir: Path) -> list[GateRun]:
    runs: dict[tuple[int, datetime], GateRun] = {}
    if not gate_dir.is_dir():
        return []
    for p in sorted(gate_dir.glob("q-*.log")):
        try:
            text = p.read_text(encoding="utf-8", errors="replace")
            mtime = datetime.fromtimestamp(p.stat().st_mtime)
        except OSError:
            continue
        for r in parse_gate_log(text, mtime):
            runs[(r.pr, r.at)] = r
    return sorted(runs.values(), key=lambda r: r.at)


# ------------------------------------------------------------------ GitHub の PR

def fetch_merged_prs(repo: str, since: date, until: date | None = None, run: Callable[..., Any] = subprocess.run,
                     page: int = 60) -> list[dict]:
    """マージ済み PR（番号・題名・マージ時刻・変更したファイル）を gh の読み取りで取る。呼び出し側が指定したときだけ使う。

    files を含む一括の取得は GitHub が 504 を返すので、日付の窓で取り、窓が上限（page）に達したら半分に割って取り直す。
    """
    until = until or date.today()
    out: dict[int, dict] = {}

    def window(a: date, b: date) -> None:
        cmd = ["gh", "pr", "list", "-R", repo, "--state", "merged", "--limit", str(page), "--search", f"merged:{a.isoformat()}..{b.isoformat()}",
               "--json", "number,title,mergedAt,files"]
        rows = json.loads(run(cmd, capture_output=True, text=True, timeout=180, check=True).stdout)
        if len(rows) >= page and a < b:
            mid = a + (b - a) // 2
            window(a, mid)
            window(mid + timedelta(days=1), b)
            return
        for p in rows:
            out[p["number"]] = {"number": p["number"], "title": p.get("title") or "", "merged_at": p["mergedAt"],
                                "files": [f["path"] for f in p.get("files") or []]}

    cur = since
    while cur <= until:
        end = min(cur + timedelta(days=1), until)
        window(cur, end)
        cur = end + timedelta(days=1)
    return sorted(out.values(), key=lambda p: p["number"])


def _parse_ts(value: str | float) -> datetime:
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value, tz=timezone.utc)
    return datetime.fromisoformat(str(value).replace("Z", "+00:00"))


def is_fix_title(title: str) -> bool:
    return bool(FIX_TITLE.search(title or ""))


def hotspot_files(prs: list[dict], share: float = HOTSPOT_SHARE, minimum: int = 8) -> set[str]:
    """多くの PR が毎回触る共有の登録簿（route_map.py・main.py など）。ここが同じでも「同じ所を直した」とは言えないので結び付けから外す。"""
    counts: dict[str, int] = defaultdict(int)
    for p in prs:
        for f in set(p.get("files", [])):
            counts[f] += 1
    limit = max(minimum, int(len(prs) * share))
    return {f for f, n in counts.items() if n >= limit}


def link_post_merge_fixes(prs: list[dict], days: int = POST_MERGE_DAYS) -> dict[int, list[int]]:
    """元の PR 番号 → マージ後 days 日以内に、同じファイルを触った直しの PR 番号の一覧。

    同じファイルに数えないもの: 生成物・docs 配下（文書は直しの対象にしない）・多くの PR が毎回触る共有の登録簿（hotspot_files）。"""
    hot = hotspot_files(prs)
    info = []
    for p in prs:
        files = {f for f in p.get("files", []) if f not in GENERATED and not f.startswith("docs/") and f not in hot}
        info.append((p["number"], _parse_ts(p["merged_at"]), files, is_fix_title(p.get("title", ""))))
    out: dict[int, list[int]] = {}
    for num, merged, files, _ in info:
        fixes = [n2 for n2, m2, f2, is_fix in info
                 if is_fix and n2 != num and merged < m2 <= merged + timedelta(days=days) and files & f2]
        if fixes:
            out[num] = sorted(fixes)
    return out


# ------------------------------------------------------------------ 利用者の訂正（記録の入口）

def events_path(data_dir: Path) -> Path:
    return data_dir / "dev-metrics" / "events.jsonl"


def record_event(path: Path, work_id: str | int, kind: str, note: str = "", ts: float | None = None) -> dict:
    """利用者の訂正（correction）・利用者が手を入れた（user_edit）を JSONL へ 1 行足す。MCP や画面からもこの関数を呼ぶ。"""
    if kind not in EVENT_KINDS:
        raise ValueError(f"kind は {EVENT_KINDS} のどれか: {kind}")
    row = {"ts": float(ts if ts is not None else time.time()), "work_id": str(work_id), "kind": kind, "note": note[:500]}
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    return row


def read_events(path: Path) -> list[dict] | None:
    """記録のファイルが無いとき None（未計測）。壊れた行は飛ばす。"""
    if not path.is_file():
        return None
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if row.get("kind") in EVENT_KINDS and "ts" in row:
            rows.append(row)
    return rows


# ------------------------------------------------------------------ 試験の台帳の指紋

def _fingerprint_fn() -> Callable[[str], str]:
    from app.config import REPO_ROOT

    tool = str(REPO_ROOT / "tools" / "testharness")
    if tool not in sys.path:
        sys.path.append(tool)
    from testharness.readers import fingerprint  # noqa: PLC0415 - 道具は標準ライブラリだけ

    return fingerprint


def read_fingerprint_events(db: Path) -> dict[str, Any] | None:
    """台帳から failed の出現（指紋・試験・branch・時刻）と、解決の印（同じ branch の合格・failures の fixed）を取る。台帳が無ければ None。"""
    if not db.is_file():
        return None
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=5)
    try:
        occ = conn.execute(
            "SELECT c.fingerprint, c.case_id, r.branch, r.started FROM cases c JOIN runs r ON r.run_id=c.run_id "
            "WHERE c.outcome='failed' AND c.fingerprint<>'' ORDER BY r.started").fetchall()
        case_ids = sorted({o[1] for o in occ})
        passes: dict[tuple[str, str], list[float]] = defaultdict(list)
        for i in range(0, len(case_ids), 500):
            chunk = case_ids[i:i + 500]
            q = ("SELECT c.case_id, r.branch, r.started FROM cases c JOIN runs r ON r.run_id=c.run_id "
                 f"WHERE c.outcome='passed' AND c.case_id IN ({','.join('?' * len(chunk))})")
            for cid, br, ts in conn.execute(q, chunk):
                passes[(cid, br or "")].append(ts)
        fixed: dict[str, list[float]] = defaultdict(list)
        for fp, ts in conn.execute("SELECT fingerprint, moved_at FROM failures WHERE status='fixed' AND moved_at IS NOT NULL"):
            fixed[fp].append(ts)
    finally:
        conn.close()
    return {"occurrences": [{"fp": o[0], "case": o[1], "branch": o[2] or "", "ts": o[3]} for o in occ],
            "passes": {k: sorted(v) for k, v in passes.items()}, "fixed": dict(fixed)}


def count_recurrences(data: dict[str, Any]) -> list[dict]:
    """再発した出現の一覧（指紋・時刻）。同じ指紋の出現 i が、前の出現 i-1 との間に解決の印を挟んでいれば再発。"""
    from bisect import bisect_right

    by_fp: dict[str, list[dict]] = defaultdict(list)
    for o in sorted(data["occurrences"], key=lambda o: o["ts"]):
        by_fp[o["fp"]].append(o)
    out = []
    for fp, occs in by_fp.items():
        for prev, cur in zip(occs, occs[1:]):
            if cur["ts"] - prev["ts"] < 1:
                continue
            resolved = any(prev["ts"] < t < cur["ts"] for t in data["fixed"].get(fp, []))
            if not resolved:
                for o in occs:
                    ts_list = data["passes"].get((o["case"], prev["branch"] if o is prev else o["branch"]), [])
                    j = bisect_right(ts_list, prev["ts"])
                    if o["branch"] == prev["branch"] and j < len(ts_list) and ts_list[j] < cur["ts"]:
                        resolved = True
                        break
            if resolved:
                out.append({"fp": fp, "ts": cur["ts"], "case": cur["case"]})
    return out


# ------------------------------------------------------------------ 週ごとの集計

def week_start(d: date) -> date:
    return d - timedelta(days=d.weekday())


def week_label(d: date) -> str:
    y, w, _ = d.isocalendar()
    return f"{y}-W{w:02d}"


def compute(*, weeks: int, today: date, gate_runs: list[GateRun] | None, prs: list[dict] | None,
            ledger: dict[str, Any] | None, events: list[dict] | None, pitfalls: list[dict] | None = None) -> dict:
    """週ごとの値を作る。引数が None の源は「未計測」として出す（0 と区別する）。"""
    start = week_start(today) - timedelta(weeks=weeks - 1)
    labels = [start + timedelta(weeks=i) for i in range(weeks)]
    rows = {w: {"week": week_label(w), "from": w.isoformat()} for w in labels}

    def wk(ts_or_dt: Any) -> date | None:
        d = _parse_ts(ts_or_dt).astimezone().date() if not isinstance(ts_or_dt, datetime) else ts_or_dt.date()
        w = week_start(d)
        return w if w in rows else None

    # --- 関門（PR ごと）
    gate_by_pr: dict[int, list[GateRun]] = defaultdict(list)
    for r in gate_runs or []:
        gate_by_pr[r.pr].append(r)

    def gate_fix(pr: int) -> int | None:
        runs = gate_by_pr.get(pr)
        if not runs:
            return None
        fails = sum(1 for r in runs if r.verdict == "fail")
        return max(fails, len(runs) - 1)

    # --- PR とマージ後の直し
    links = link_post_merge_fixes(prs) if prs is not None else {}
    fix_prs = {p["number"] for p in prs or [] if is_fix_title(p.get("title", ""))}
    ev_by_pr: dict[str, int] = defaultdict(int)
    for e in events or []:
        ev_by_pr[e["work_id"]] += e["kind"] == "correction"
    for w in labels:
        rows[w].update({"prs_merged": None, "gate_measured_prs": None, "gate_runs": None, "gate_fails": None, "gate_conflicts": None,
                        "rework_prs": None, "first_pass": None, "first_pass_rate": None, "visible_fixes": None,
                        "visible_fixes_per_pr": None, "post_merge_fix_prs": None, "change_failure_rate": None,
                        "rework_rate": None, "maturing_prs": None, "corrections": None, "user_edits": None,
                        "recurrences": None, "failed_fingerprints": None, "recurrence_rate": None, "pitfall_episodes": None, "pitfall_known": None,
                        "pitfall_after_fix": None, "pitfall_recurrence_rate": None, "cost": UNMEASURED})
    if prs is not None:
        per: dict[date, list[dict]] = defaultdict(list)
        for p in prs:
            w = wk(p["merged_at"])
            if w:
                per[w].append(p)
        now = datetime.now(timezone.utc) if today >= date.today() else datetime.combine(today, datetime.max.time(), tzinfo=timezone.utc)
        for w in labels:
            ps = per.get(w, [])
            row = rows[w]
            row["prs_merged"] = len(ps)
            row["post_merge_fix_prs"] = sum(1 for p in ps if p["number"] in fix_prs)
            row["rework_rate"] = _rate(row["post_merge_fix_prs"], len(ps))
            matured = [p for p in ps if _parse_ts(p["merged_at"]) + timedelta(days=POST_MERGE_DAYS) <= now]
            row["maturing_prs"] = len(ps) - len(matured)
            row["change_failure_rate"] = _rate(sum(1 for p in matured if p["number"] in links), len(matured)) if matured else None
            if gate_runs is not None:
                measured = [p for p in ps if p["number"] in gate_by_pr]
                row["gate_measured_prs"] = len(measured)
                runs = [r for p in measured for r in gate_by_pr[p["number"]]]
                row["gate_runs"] = len(runs)
                row["gate_fails"] = sum(1 for r in runs if r.verdict == "fail")
                row["gate_conflicts"] = sum(1 for r in runs if r.verdict == "conflict")
                row["rework_prs"] = sum(1 for p in measured if len(gate_by_pr[p["number"]]) >= 2)
                if measured:
                    fixes = [(gate_fix(p["number"]) or 0) + ev_by_pr.get(str(p["number"]), 0) + len(links.get(p["number"], []))
                             for p in measured]
                    row["visible_fixes"] = sum(fixes)
                    row["visible_fixes_per_pr"] = round(sum(fixes) / len(measured), 2)
                    row["first_pass"] = sum(1 for f in fixes if f == 0)
                    row["first_pass_rate"] = _rate(row["first_pass"], len(measured))
    # --- 利用者の訂正・手入れ（記録の無い週は 0、記録そのものが無ければ未計測）
    if events is not None:
        for w in labels:
            rows[w]["corrections"] = rows[w]["user_edits"] = 0
        for e in events:
            w = wk(e["ts"] if not isinstance(e["ts"], (int, float)) else datetime.fromtimestamp(e["ts"]))
            if w:
                rows[w]["corrections" if e["kind"] == "correction" else "user_edits"] += 1
    # --- 指紋の再発
    if ledger is not None:
        rec = count_recurrences(ledger)
        for w in labels:
            rows[w]["recurrences"] = 0
            rows[w]["failed_fingerprints"] = 0
        seen: dict[date, set[str]] = defaultdict(set)
        for o in ledger["occurrences"]:
            w = wk(datetime.fromtimestamp(o["ts"]))
            if w:
                seen[w].add(o["fp"])
        for w, s in seen.items():
            rows[w]["failed_fingerprints"] = len(s)
        rec_fp: dict[date, set[str]] = defaultdict(set)
        for r in rec:
            w = wk(datetime.fromtimestamp(r["ts"]))
            if w:
                rows[w]["recurrences"] += 1
                rec_fp[w].add(r["fp"])
        for w in labels:
            rows[w]["recurrence_rate"] = _rate(len(rec_fp[w]), rows[w]["failed_fingerprints"])
    # --- つまずきの台帳（段 2）の主の物差し 1: 既知のつまずきの再発率（全部の源の指紋から。その週に出た「回」のうち、前に同じ指紋の回があったものの割合）
    if pitfalls is not None:
        from app.board import pitfalls as pf

        for w in labels:
            rows[w].update({"pitfall_episodes": 0, "pitfall_known": 0, "pitfall_after_fix": 0})
        for e in pf.episodes(pitfalls):
            w = wk(datetime.fromtimestamp(e["ts"]))
            if w:
                rows[w]["pitfall_episodes"] += 1
                rows[w]["pitfall_known"] += e["known"]
                rows[w]["pitfall_after_fix"] += e["after_fix"]
        for w in labels:
            rows[w]["pitfall_recurrence_rate"] = _rate(rows[w]["pitfall_known"], rows[w]["pitfall_episodes"])
    unmeasured = []
    if gate_runs is None or not gate_runs:
        unmeasured.append("関門の記録（q-*.log が無い）")
    if prs is None:
        unmeasured.append("GitHub の PR（--no-github）")
    if ledger is None:
        unmeasured.append("試験の台帳")
    if events is None:
        unmeasured.append("利用者の訂正・手入れ（記録の入口を作っただけで、まだ 1 件も記録が無い）")
    unmeasured.append("仕事あたりの費用（トークン・GPU 時間・定額の使用量を仕事の ID で結ぶ記録が無い）")
    return {"generated_at": datetime.now().isoformat(timespec="seconds"), "weeks": [rows[w] for w in labels], "unmeasured": unmeasured,
            "gate_run_total": len(gate_runs or []), "gate_pr_total": len(gate_by_pr)}


def _rate(n: int, d: int) -> float | None:
    return round(n / d, 3) if d else None


# ------------------------------------------------------------------ 表示・保存・命令

COLUMNS = (("week", "週"), ("prs_merged", "PR"), ("gate_measured_prs", "関門記録"), ("gate_fails", "不合格"), ("gate_conflicts", "ぶつかり"),
           ("rework_prs", "再流し"), ("first_pass_rate", "1回で通過"), ("visible_fixes_per_pr", "直し/PR"), ("post_merge_fix_prs", "直しPR"),
           ("change_failure_rate", "変更失敗率"), ("recurrences", "再発"), ("failed_fingerprints", "指紋"), ("recurrence_rate", "再発率"),
           ("pitfall_episodes", "つまずき"), ("pitfall_recurrence_rate", "既知の再発率"), ("pitfall_after_fix", "直後の再発"), ("corrections", "訂正"), ("user_edits", "手入れ"), ("cost", "費用"))


def render_table(result: dict) -> str:
    def cell(v: Any) -> str:
        return UNMEASURED if v is None else str(v)

    header = [h for _, h in COLUMNS]
    lines = ["\t".join(header)]
    for row in result["weeks"]:
        lines.append("\t".join(cell(row[k]) for k, _ in COLUMNS))
    lines.append("")
    lines.append("未計測: " + " / ".join(result["unmeasured"]))
    return "\n".join(lines)


def _data_dir() -> Path:
    from app.config import data_dir

    return data_dir()


def run_report(args: argparse.Namespace) -> int:
    today = date.today()
    data_dir = Path(args.data_dir).expanduser() if args.data_dir else _data_dir()
    gate_runs = read_gate_runs(Path(args.gate_dir).expanduser())
    prs = None
    if not args.no_github:
        since = week_start(today) - timedelta(weeks=args.weeks - 1) - timedelta(days=POST_MERGE_DAYS)
        try:
            prs = fetch_merged_prs(args.repo, since)
        except (subprocess.SubprocessError, OSError, ValueError) as exc:
            print(f"GitHub の PR を取れませんでした: {exc}", file=sys.stderr)
    ledger = None
    try:
        from app.diagnostics import testledger

        ledger = read_fingerprint_events(testledger.store_dir() / "results.sqlite3")
    except (sqlite3.Error, ImportError) as exc:
        print(f"試験の台帳を読めません: {exc}", file=sys.stderr)
    events = read_events(events_path(data_dir))
    pitfalls = None
    try:      # つまずきの出来事（指紋つき）。集めるだけで Noesis へは送らない（読む源は上と同じ）
        from app.board import pitfalls as pf

        ledger_rows = None
        try:
            from app.diagnostics import testledger as tl

            ledger_rows = pf.read_ledger_failures(tl.store_dir() / "results.sqlite3", 0.0)
        except (sqlite3.Error, ImportError):
            pass
        pitfalls = pf.collect(gate_runs=gate_runs, ledger=ledger_rows, events=events, prs=prs)
    except ImportError as exc:
        print(f"つまずきの出来事を作れません: {exc}", file=sys.stderr)
    result = compute(weeks=args.weeks, today=today, gate_runs=gate_runs, prs=prs, ledger=ledger, events=events, pitfalls=pitfalls)
    if not args.no_save:
        out = data_dir / "dev-metrics" / "weekly.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2) if args.json else render_table(result))
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == "record":
        p = argparse.ArgumentParser(prog="dev-metrics record")
        p.add_argument("work_id")
        p.add_argument("kind", choices=EVENT_KINDS)
        p.add_argument("note", nargs="?", default="")
        p.add_argument("--data-dir")
        a = p.parse_args(argv[1:])
        dd = Path(a.data_dir).expanduser() if a.data_dir else _data_dir()
        print(json.dumps(record_event(events_path(dd), a.work_id, a.kind, a.note), ensure_ascii=False))
        return 0
    p = argparse.ArgumentParser(prog="dev-metrics", description="開発の物差し（週ごと）")
    p.add_argument("--weeks", type=int, default=8)
    p.add_argument("--json", action="store_true")
    p.add_argument("--repo", default=DEFAULT_REPO)
    p.add_argument("--gate-dir", default=str(DEFAULT_GATE_DIR))
    p.add_argument("--data-dir", help="保存・訂正の記録の置き場（既定は AONEXIS の data_dir）")
    p.add_argument("--no-github", action="store_true", help="GitHub へ取りに行かない（PR の項目は未計測）")
    p.add_argument("--no-save", action="store_true", help="data_dir の weekly.json へ保存しない")
    return run_report(p.parse_args(argv))


if __name__ == "__main__":
    raise SystemExit(main())
