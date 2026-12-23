"""Project Lab「声と立ち絵」の状態の動きと作業列。

状態（人物ごと・state.json）:
  status   idle（未着手）/ draft（下書き）/ submitted（受付）/ working（作業中）/ review（確認待ち）/ done（完了）
           ※ 保存はせず flow から導く（derive_status）。ずれない。
  request  {rid, at, fix(match|image|voice|both|either), gender, age, note, image_prompt, locked}
           受付（submit）で固定。固定後は直せない（直したいときは取り消して出し直す）。
  flow     voice / image / describe の 3 本。それぞれ stage と job（queued|running）と error を持つ。
             voice    : idle → design → select → trial → adopted
             image    : idle → generate → select → picked → adopted
             describe : （新しい人物だけ）idle → ready → done。選んだ立ち絵と設定から caption・ref_text を作る
  current  採用で基準になった物（gender・age・image・voice）。history に日時つきで残る
作業列: GPU は 1 枚なので 1 本の列で順に回す。再起動で running は「失敗・もう一度」、queued は再開。
外の担い手は cast_exec.executors だけを呼ぶ（試験は偽物に差し替える）。
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import shutil
import time
from collections import deque
from datetime import datetime
from pathlib import Path
from typing import Any

from app.project_lab import cast_exec, cast_presets, cast_store, service
from app.project_lab.cast_store import CastError

logger = logging.getLogger("controldeck.project_lab.cast")

FIXES = ("match", "image", "voice", "both", "either")
VOICE_CANDIDATES = 4
IMAGE_CANDIDATES = 4
TRIAL_LINES = 4
MAX_NOTE = 400
MAX_NOTES = 6
PRIVATE_KEYS = {"user_id"}


def now() -> str:
    return datetime.now().astimezone().strftime("%Y-%m-%dT%H:%M:%S%z")


# ---------------------------------------------------------------- 文面

_HEAD = re.compile(r"^\s*(\d+歳|\d+代|年配|年老いた|壮年|中年|若い|成熟した|老|若)?[のな]?"
                   r"(男性|女性|男の子|女の子|少年|少女|青年|老人|中性的な人|男|女)?")


def gender_word(gender: str, age: int | None) -> str:
    child = age is not None and age < 13
    if gender in ("女", "F"):
        return "女の子" if child else "女性"
    if gender in ("男", "M"):
        return "男の子" if child else "男性"
    return "中性的な人"


def retarget_caption(caption: str, gender: str, age: int | None) -> str:
    """説明文の最初の一文（歳・性別）だけを新しい値に直す（SonicForge の voice_cast と同じ考え方）。"""
    if not gender and age is None:
        return caption
    head, sep, rest = caption.partition("。")
    new = (f"{age}歳の" if age is not None else "") + gender_word(gender, age)
    if not sep:
        return new + "。"
    stripped = _HEAD.sub("", head, count=1).lstrip("、の ")
    return new + ("、" + stripped if stripped else "") + "。" + rest


def effective_caption(person: dict[str, Any], request: dict[str, Any] | None, notes: list[str]) -> str:
    request = request or {}
    caption = retarget_caption(str(person.get("caption") or ""), str(request.get("gender") or ""),
                               request.get("age"))
    if notes:
        caption = caption.rstrip() + " 追加の注文: " + " ".join(n.rstrip("。") + "。" for n in notes)
    return caption[:1000]


def default_image_prompt(person: dict[str, Any], request: dict[str, Any], *, edit: bool) -> str:
    """立ち絵の指示文の初期値（画面で直せる）。今の絵を参照する加工と、新しく作る場合で変える。"""
    age = request.get("age")
    gender = {"男": "male", "女": "female"}.get(str(request.get("gender") or ""), "")
    note = str(request.get("note") or "").strip()
    if edit:
        text = "Same character as the reference portrait, but "
        text += f"{age} years old" if age else "with the requested change"
        if gender:
            text += f", {gender}"
        text += ". "
        if note:
            text += f"Additional direction: {note}. "
        text += ("Keep the exact same art style, lighting, colors, framing, bust-up composition and plain "
                 "background as the reference.")
        return text
    parts = [f"Bust-up character portrait of a {age}-year-old {gender or 'person'}".replace("  ", " ")]
    for label, key in (("role", "role"), ("appearance", "look"), ("personality", "personality")):
        value = str(person.get(key) or "").strip()
        if value:
            parts.append(f"{label}: {value}")
    if note:
        parts.append(f"additional direction: {note}")
    parts.append("plain background, clean character art, front-facing, facing the viewer")
    return ". ".join(parts) + "."


_JA = re.compile(r"[\u3040-\u30ff\u3400-\u9fff]")
_SYMBOLS = re.compile(r"[^\w\s\u3040-\u30ff\u3400-\u9fff、。！？…「」ー]")
_MONOLOGUE = re.compile(r"[〈〉<>＜＞]")


def japanese_ratio(text: str) -> float:
    letters = [c for c in text if not c.isspace() and c not in "、。！？…「」・ー"]
    return sum(1 for c in letters if _JA.match(c)) / len(letters) if letters else 1.0


def punctuation_variant(text: str, index: int) -> str:
    """言葉は変えず句読点だけを変えた別の読ませ方（同じ文・同じ声・同じ seed は毎回同じ音になるため）。"""
    body = text.rstrip("。！？…")
    options = [text, "……" + text, text.replace("、", "。"), body + "……", body + "！", "……" + text.replace("、", "。")]
    options = list(dict.fromkeys(options))
    return options[index % len(options)]


def line_problem(text: str) -> str | None:
    """試す台詞から外す理由（〈〉の独白・記号の多い行は止まらずに喋りやすい）。"""
    if _MONOLOGUE.search(text):
        return "〈〉で囲んだ独白は止まらずに喋りやすいため外しました"
    if len(text) > 8 and len(_SYMBOLS.findall(text)) / len(text) > 0.15:
        return "記号が多い行は止まらずに喋りやすいため外しました"
    return None


def lint_person(person: dict[str, Any], request: dict[str, Any] | None, caption: str | None = None) -> list[dict[str, str]]:
    """Irodori（日本語専用）の入力の注意。画面に出す（作業は止めない）。"""
    out: list[dict[str, str]] = []
    cap = caption if caption is not None else str(person.get("caption") or "")
    ref = str(person.get("ref_text") or "")
    if cap and japanese_ratio(cap) < 0.5:
        out.append({"field": "caption", "text": "声の説明文は日本語の自然文で書いてください（Irodori は日本語専用です。英語の説明文は使えません）"})
    if cap and not re.match(r"^\s*(\d+歳|\d+代)?[のな]?(男性|女性|男の子|女の子|少年|少女|青年|老人|中性的な人)", cap):
        out.append({"field": "caption", "text": "先頭の一文に歳と性別をはっきり書くと外しにくくなります（例: 43歳の男性。）"})
    if ref:
        if japanese_ratio(ref) < 0.5:
            out.append({"field": "ref_text", "text": "読む文（ref_text）は日本語にしてください"})
        n = len(ref)
        if n < 15 or n > 40:
            out.append({"field": "ref_text", "text": f"読む文は 15〜40 字の台詞にしてください（いま {n} 字。短すぎ・長すぎると候補が 4〜10 秒に入りません）"})
    return out


def seed_list(project_id: str, pid: str, kind: str, round_no: int, count: int) -> list[int]:
    """回ごとに変わる seed。同じ回・同じ人物なら同じ（再現できる）。"""
    base = int(hashlib.sha256(f"{project_id}/{pid}/{kind}".encode()).hexdigest()[:6], 16) % 100000
    return [base + round_no * 1000 + k * 37 for k in range(count)]


# ---------------------------------------------------------------- 状態

def new_person_state() -> dict[str, Any]:
    return {"request": None, "flow": {}, "result": None, "current": {}, "history": []}


def _flow(person_state: dict[str, Any], target: str) -> dict[str, Any]:
    flows = person_state.setdefault("flow", {})
    if target not in flows:
        base: dict[str, Any] = {"stage": "idle", "job": None, "error": None, "round": 0, "notes": []}
        if target in ("voice", "image"):
            base.update(candidates=[], chosen=None)
        if target == "voice":
            base.update(readings=[], variant=0)
        if target == "image":
            base.update(prompt="", mode="edit")
        if target == "describe":
            base.update(caption="", ref_text="")
        flows[target] = base
    return flows[target]


def targets_of(request: dict[str, Any] | None, person: dict[str, Any]) -> list[str]:
    fix = (request or {}).get("fix")
    if person.get("origin") == "new":
        return ["image", "describe", "voice"]
    return {"image": ["image"], "voice": ["voice"], "both": ["image", "voice"],
            "either": ["image", "voice"]}.get(fix, [])


def _awaiting(target: str, fl: dict[str, Any], voice_blocked: bool = False) -> bool:
    if fl.get("job") or fl.get("error"):
        return False
    stage = fl.get("stage")
    if target == "voice":
        return stage == "select" or (stage == "trial" and bool(fl.get("trial")))
    if target == "image":
        return stage in ("select", "picked")
    if target == "describe":
        return stage == "ready"
    return False


def _finished(target: str, fl: dict[str, Any]) -> bool:
    return fl.get("stage") in ("adopted", "done")


def derive_status(person: dict[str, Any], person_state: dict[str, Any] | None) -> str:
    if not person_state or not person_state.get("request"):
        return "idle"
    request = person_state["request"]
    if not request.get("locked"):
        return "draft"
    if person_state.get("result", {}) and person_state["result"].get("done"):
        return "done"
    targets = targets_of(request, person)
    flows = person_state.get("flow", {})
    if not targets:
        return "done"
    states = {t: flows.get(t) or {} for t in targets}
    if request.get("fix") == "either":
        if any(_finished(t, fl) for t, fl in states.items()):
            return "done"
    elif all(_finished(t, fl) for t, fl in states.items()):
        return "done"
    jobs = [fl.get("job") for fl in states.values() if fl.get("job")]
    if any(job.get("state") == "running" for job in jobs):
        return "working"
    if jobs:
        return "submitted"
    if any(_awaiting(t, fl) for t, fl in states.items()):
        return "review"
    return "working"   # 失敗で止まっている（view の has_error で印を出す）


# ---------------------------------------------------------------- 作業列

_PENDING: deque[tuple[str, str, str, int]] = deque()
_TASK: asyncio.Task | None = None
_CURRENT: dict[str, Any] | None = None


def queue_snapshot(project_id: str | None = None) -> dict[str, Any]:
    pending = [{"project": p, "id": i, "kind": k} for p, i, k, _u in _PENDING if project_id in (None, p)]
    current = dict(_CURRENT) if _CURRENT and project_id in (None, _CURRENT.get("project")) else None
    return {"pending": pending, "current": current, "waiting": len(pending)}


def enqueue(project_id: str, pid: str, kind: str, user_id: int) -> None:
    _PENDING.append((project_id, pid, kind, user_id))


def kick() -> None:
    """列を回す task が無ければ作る（いまの event loop の中で呼ぶ）。"""
    global _TASK
    if _TASK is None or _TASK.done():
        _TASK = asyncio.get_running_loop().create_task(drain())


async def drain() -> None:
    while _PENDING:
        item = _PENDING.popleft()
        try:
            await run_item(*item)
        except Exception:  # noqa: BLE001 - 1 件の失敗で列を止めない
            logger.exception("cast job failed unexpectedly: %s", item[:3])


async def wait_idle() -> None:
    """試験用: 列が空になるまで待つ。"""
    while _PENDING or (_TASK is not None and not _TASK.done()):
        if _TASK is not None and not _TASK.done():
            await asyncio.shield(_TASK)
        else:
            await asyncio.sleep(0)


def reset_for_tests() -> None:
    global _TASK, _CURRENT
    _PENDING.clear()
    _TASK = None
    _CURRENT = None


async def recover_all() -> int:
    """起動時: 途中で止まった作業を直す。running は失敗（もう一度）、queued は列へ戻す。"""
    def scan() -> list[tuple[str, str, str, int]]:
        found: list[tuple[str, str, str, int]] = []
        try:
            root = service.project_root()
            names = sorted(p.name for p in root.iterdir() if p.is_dir() and not p.name.startswith("."))
        except OSError:
            return found
        for name in names:
            try:
                project = service.resolve_project(name)
                if not (cast_store.cast_dir(project) / "state.json").is_file():
                    continue
                with cast_store.mutate(project) as state:
                    for pid, person_state in state["people"].items():
                        for target, fl in (person_state.get("flow") or {}).items():
                            job = fl.get("job")
                            if not job:
                                continue
                            if job.get("state") == "running":
                                fl["job"] = None
                                fl["error"] = "再起動で作業が中断されました。もう一度押してください。"
                                fl["failed_kind"] = job.get("kind")
                            else:
                                found.append((name, pid, job["kind"], int(job.get("user_id") or 0)))
            except (CastError, service.ProjectLabError, OSError, KeyError):
                logger.warning("cast の復旧をスキップ: %s", name)
        return found

    items = await asyncio.to_thread(scan)
    for item in items:
        enqueue(*item)
    if items:
        kick()
    return len(items)


# ---------------------------------------------------------------- 外へ出す形

def public_flow(project: Path, fl: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in fl.items() if k not in {"trial_voice_id"}} | {
        "job": ({k: v for k, v in fl["job"].items() if k not in PRIVATE_KEYS} if fl.get("job") else None)}


LONG_OK_SEC = 10.0   # SonicForge の「長さ」は 4〜10 秒の外。長いだけなら声は使える（2026-12-09 利用者）


def hard_violations(c: dict[str, Any]) -> list[str]:
    """候補を落とす違反だけ。長いだけ（10 秒を超える）の「長さ」は落とさない（画面は「長め」と出すだけ）。"""
    sec = c.get("sec")
    return [v for v in c.get("violations") or []
            if not (v in ("長さ", "too_long") and isinstance(sec, (int, float)) and sec > LONG_OK_SEC)]


def _all_rejected(fl: dict[str, Any] | None) -> bool:
    cands = [c for c in (fl or {}).get("candidates") or [] if c.get("file")]
    return bool(cands) and all(hard_violations(c) for c in cands)


def _report_of(project: Path, pid: str) -> dict[str, Any] | None:
    try:
        return cast_presets.load_report(project, pid)
    except CastError:
        return None


def lines_summary(project: Path, pid: str, fl: dict[str, Any] | None, report: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """全台詞の作り直しの要約（一覧のカード・人物の画面の見出し用）。報告が無く作業も無ければ None。"""
    report = report if report is not None else _report_of(project, pid)
    fl = fl or {}
    if report is None and not fl.get("job") and not fl.get("error"):
        return None
    counts = cast_presets.report_counts(report)
    return {**counts, "version": (report or {}).get("version"), "at": (report or {}).get("at"), "complete": bool((report or {}).get("complete")),
            "progress": fl.get("progress"), "job": ({k: v for k, v in fl["job"].items() if k not in PRIVATE_KEYS}
                                                     if fl.get("job") else None), "error": fl.get("error")}


def preset_of(project: Path, pid: str) -> dict[str, Any] | None:
    try:
        preset = cast_presets.load_preset(project, pid)
        return cast_presets.public(project, preset) if preset else None
    except CastError:
        return None


def person_view(project: Path, person: dict[str, Any], person_state: dict[str, Any] | None) -> dict[str, Any]:
    person_state = person_state or {}
    status = derive_status(person, person_state)
    flows = {t: public_flow(project, fl) for t, fl in (person_state.get("flow") or {}).items()}
    has_error = any(fl.get("error") for fl in flows.values())
    current = person_state.get("current") or {}
    lines = cast_store.load_lines(project, person, cast_store.MAX_LINES)
    report = _report_of(project, person["id"])
    try:
        raw_preset = cast_presets.load_preset(project, person["id"])
    except CastError:
        raw_preset = None
    lines_job = bool((flows.get("lines") or {}).get("job"))
    why = cast_presets.todo_why(raw_preset, report) if lines and not lines_job else None
    return {
        "person": person,
        "status": status,
        "has_error": has_error,
        "request": person_state.get("request"),
        "flow": flows,
        "current": current,
        "result": person_state.get("result"),
        "history": (person_state.get("history") or [])[-30:],
        "lines": lines,
        "lines_summary": lines_summary(project, person["id"], flows.get("lines"), report),
        "lines_stale": bool(lines) and cast_presets.lines_stale(raw_preset, report),
        "needs_lines": why is not None,
        "warnings": lint_person(person, person_state.get("request")),
        "all_rejected": _all_rejected(flows.get("voice")),
        "display_image": (current.get("image") or {}).get("file") or person.get("image") or "",
        "display_voice": (current.get("voice") or {}).get("sample") or person.get("voice_audio") or "",
        "preset": preset_of(project, person["id"]),
    }


def list_view(project: Path, project_id: str) -> dict[str, Any]:
    people = cast_store.load_cast(project)
    state = cast_store.load_state(project)
    presets = cast_presets.list_presets(project)   # 無ければ adopted/ から取り込む
    rows = [person_view(project, p, state["people"].get(p["id"])) for p in people]
    counts: dict[str, int] = {}
    for row in rows:
        counts[row["status"]] = counts.get(row["status"], 0) + 1
    return {"people": rows, "counts": counts, "review_count": counts.get("review", 0),
            "presets": presets, "queue": queue_snapshot(project_id)}


# ---------------------------------------------------------------- 操作（状態を動かす・同期）

def _person_state(state: dict[str, Any], pid: str) -> dict[str, Any]:
    return state["people"].setdefault(pid, new_person_state())


def _history(person_state: dict[str, Any], kind: str, **extra: Any) -> None:
    person_state.setdefault("history", []).append({"kind": kind, "at": now(), **extra})


def _text(value: object, limit: int) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise CastError("文字列で指定してください")
    return value.strip()[:limit]


def save_request(project: Path, pid: str, body: dict[str, Any]) -> dict[str, Any]:
    person = cast_store.find_person(project, pid)
    fix = body.get("fix", "both" if person.get("origin") == "new" else "voice")
    if fix not in FIXES:
        raise CastError("fix は match・image・voice・both・either のどれかです")
    gender = body.get("gender", person.get("gender", ""))
    if gender not in ("", "男", "女", "中性"):
        raise CastError("gender は 男・女・中性 です")
    age = body.get("age", person.get("age"))
    if age is not None and (isinstance(age, bool) or not isinstance(age, int) or not 1 <= age <= 120):
        raise CastError("age は 1〜120 の整数です")
    with cast_store.mutate(project) as state:
        ps = _person_state(state, pid)
        if ps.get("request") and ps["request"].get("locked") and derive_status(person, ps) != "done":
            raise CastError("受付済みの変更は直せません。取り消してから出し直してください")
        ps["request"] = {
            "rid": None, "at": now(), "fix": fix, "gender": gender, "age": age,
            "note": _text(body.get("note"), 600), "image_prompt": _text(body.get("image_prompt"), 4000),
            "locked": False,
        }
        ps["result"] = None
        return ps["request"]


def submit(project: Path, project_id: str, pid: str, user_id: int) -> list[str]:
    """下書きを受け付けて固定し、最初の作業を列へ入れる。"""
    person = cast_store.find_person(project, pid)
    queued: list[str] = []
    with cast_store.mutate(project) as state:
        ps = _person_state(state, pid)
        request = ps.get("request")
        if not request:
            raise CastError("先に変更の内容を保存してください")
        if request.get("locked"):
            raise CastError("すでに受け付けています")
        request.update(locked=True, rid=f"{pid}-{int(time.time())}", at=now())
        _history(ps, "request", **{k: request.get(k) for k in ("rid", "fix", "gender", "age", "note")})
        ps["flow"] = {}
        ps["result"] = None
        if request["fix"] == "match":
            ps["result"] = {"done": True, "at": now(), "summary": "今のままで一致（変更なし）"}
            _history(ps, "accept", note="一致")
            return []
        targets = targets_of(request, person)
        if "image" in targets:
            fl = _flow(ps, "image")
            edit = person.get("origin") != "new" and bool(
                (ps.get("current", {}).get("image") or {}).get("file") or person.get("image"))
            fl["mode"] = "edit" if edit else "generate"
            fl["prompt"] = request.get("image_prompt") or default_image_prompt(person, request, edit=edit)
            fl["prompt_by"] = {"by": "user"} if request.get("image_prompt") else {"by": "rule"}
        if "voice" in targets and person.get("origin") != "new":
            _flow(ps, "voice")
        if "describe" in targets:
            _flow(ps, "describe")
        if "image" in targets:
            _start_image(ps, project_id, pid, user_id, queued, first_prompt=not request.get("image_prompt"))
        if "voice" in targets and person.get("origin") != "new":
            _start_voice_design(ps, project_id, pid, user_id, queued)
    return queued


def _job(fl: dict[str, Any], kind: str, user_id: int) -> None:
    fl["job"] = {"kind": kind, "state": "queued", "user_id": user_id, "at": now()}
    fl["error"] = None
    fl["failed_kind"] = None


def _start_voice_design(ps: dict[str, Any], project_id: str, pid: str, user_id: int, queued: list[str]) -> None:
    fl = _flow(ps, "voice")
    fl["round"] = int(fl.get("round") or 0) + 1
    fl.update(stage="design", candidates=[], chosen=None, trial=None, recommended=None)
    _job(fl, "voice_design", user_id)
    queued.append("voice_design")


def _start_image(ps: dict[str, Any], project_id: str, pid: str, user_id: int, queued: list[str], *,
                 first_prompt: bool = False) -> None:
    fl = _flow(ps, "image")
    fl["round"] = int(fl.get("round") or 0) + 1
    fl.update(stage="generate", candidates=[], chosen=None)
    first = "image_prompt" if first_prompt else "image_generate"
    _job(fl, first, user_id)
    queued.append(first)


def cancel_request(project: Path, project_id: str, pid: str, user_id: int) -> list[str]:
    """受付済み（または下書き）を取り消す。動いている作業があれば断る。試作の仮の声は片付ける。"""
    queued: list[str] = []
    with cast_store.mutate(project) as state:
        ps = _person_state(state, pid)
        flows = ps.get("flow") or {}
        if any((fl.get("job") or {}).get("state") == "running" for fl in flows.values()):
            raise CastError("作業中は取り消せません。終わってからにしてください")
        for fl in flows.values():
            fl["job"] = None
        voice = flows.get("voice")
        ps["request"] = None
        ps["flow"] = {}
        _history(ps, "cancel")
        if voice and voice.get("trial_voice_id"):
            keep = _flow(ps, "voice")
            keep.update(stage="idle", trial_voice_id=voice["trial_voice_id"], after="idle")
            _job(keep, "voice_cleanup", user_id)
            queued.append("voice_cleanup")
    return queued


def _require(fl: dict[str, Any], stage: str | tuple[str, ...], what: str) -> None:
    stages = (stage,) if isinstance(stage, str) else stage
    if fl.get("job"):
        raise CastError("作業の途中です。終わってから押してください")
    if fl.get("stage") not in stages:
        raise CastError(f"いまは{what}できる段ではありません")


def _flow_of(state: dict[str, Any], pid: str, target: str) -> tuple[dict[str, Any], dict[str, Any]]:
    ps = state["people"].get(pid)
    if not ps or not ps.get("request") or not ps["request"].get("locked"):
        raise CastError("受付済みの変更がありません")
    return ps, _flow(ps, target)


def _check_index(fl: dict[str, Any], index: object) -> dict[str, Any]:
    for cand in fl.get("candidates") or []:
        if cand.get("index") == index and cand.get("file"):
            return cand
    raise CastError("その候補はありません")


def voice_pick(project: Path, project_id: str, pid: str, index: int, user_id: int) -> list[str]:
    with cast_store.mutate(project) as state:
        ps, fl = _flow_of(state, pid, "voice")
        _require(fl, ("select", "trial"), "選ぶ")
        cand = _check_index(fl, index)
        fl["chosen"] = cand["index"]
        fl["stage"] = "trial"
        fl["trial"] = None
        fl["variant"] = 0
        fl["reuse_trial"] = False
        # 前の試作の仮の声が残っていれば、試作の前に片付ける（trial ハンドラが行う）
        _job(fl, "voice_trial", user_id)
    return ["voice_trial"]


def star(project: Path, pid: str, target: str, index: int) -> bool:
    """推しの印（候補への付け外し）。作業には影響しない。"""
    if target not in ("voice", "image"):
        raise CastError("target が不正です")
    with cast_store.mutate(project) as state:
        _ps, fl = _flow_of(state, pid, target)
        cand = _check_index(fl, index)
        cand["star"] = not cand.get("star")
        return bool(cand["star"])


def voice_other(project: Path, project_id: str, pid: str, user_id: int) -> list[str]:
    """別の候補: 仮の声を消して、選ぶ段へ戻る。"""
    with cast_store.mutate(project) as state:
        _ps, fl = _flow_of(state, pid, "voice")
        _require(fl, "trial", "別の候補にする")
        fl["after"] = "select"
        _job(fl, "voice_cleanup", user_id)
    return ["voice_cleanup"]


def add_note(fl: dict[str, Any], note: object) -> None:
    text = _text(note, MAX_NOTE)
    if text:
        fl["notes"] = (list(fl.get("notes") or []) + [text])[-MAX_NOTES:]


def voice_redo(project: Path, project_id: str, pid: str, note: object, user_id: int) -> list[str]:
    """作り直す: 注文を足して design へ（仮の声があれば先に消す）。"""
    queued: list[str] = []
    with cast_store.mutate(project) as state:
        ps, fl = _flow_of(state, pid, "voice")
        _require(fl, ("select", "trial", "failed"), "作り直す") if fl.get("stage") != "adopted" else None
        if fl.get("stage") == "adopted":
            raise CastError("採用済みです")
        add_note(fl, note)
        if fl.get("trial_voice_id"):
            fl["after"] = "design"
            _job(fl, "voice_cleanup", user_id)
            queued.append("voice_cleanup")
        else:
            _start_voice_design(ps, project_id, pid, user_id, queued)
    return queued


def voice_retrial(project: Path, project_id: str, pid: str, mode: str, readings: object, user_id: int) -> list[str]:
    """試作の読み直し。mode=punctuation は句読点だけ変える（言葉は変えない）、mode=readings は辞書を足して読み直す。"""
    if mode not in ("punctuation", "readings"):
        raise CastError("mode は punctuation か readings です")
    names: list[str] | None = None
    if readings is not None:
        if not isinstance(readings, list) or len(readings) > 8 or any(
                not isinstance(r, str) or not re.fullmatch(r"[A-Za-z0-9_.\-぀-ヿ㐀-鿿]{1,64}", r) for r in readings):
            raise CastError("読みの辞書の名前が不正です")
        names = list(readings)
    with cast_store.mutate(project) as state:
        _ps, fl = _flow_of(state, pid, "voice")
        _require(fl, "trial", "読み直す")
        if names is not None:
            fl["readings"] = names
        if mode == "punctuation":
            fl["variant"] = int(fl.get("variant") or 0) + 1
        fl["reuse_trial"] = bool(fl.get("trial_voice_id"))
        _job(fl, "voice_trial", user_id)
    return ["voice_trial"]


def voice_caption(project: Path, pid: str, caption: object) -> str:
    """声の説明文を利用者が直す。次の「作り直す」でそのまま使う（LLM は書き直さない）。"""
    text = _text(caption, 1000)
    if not text:
        raise CastError("説明文が空です")
    with cast_store.mutate(project) as state:
        _ps, fl = _flow_of(state, pid, "voice")
        if fl.get("job"):
            raise CastError("作業の途中です。終わってから直してください")
        fl["caption_override"] = text
    return text


def voice_adopt(project: Path, project_id: str, pid: str, user_id: int) -> list[str]:
    with cast_store.mutate(project) as state:
        _ps, fl = _flow_of(state, pid, "voice")
        _require(fl, "trial", "採用")
        if not fl.get("trial"):
            raise CastError("試作の台詞がまだできていません")
        _job(fl, "voice_adopt", user_id)
    return ["voice_adopt"]


def voice_reregister(project: Path, project_id: str, pid: str, user_id: int) -> list[str]:
    """保管した声のプリセットを SonicForge に登録し直す（作業列へ）。"""
    cast_presets.ensure_imported(project)
    if cast_presets.load_preset(project, pid) is None:
        raise CastError("声のプリセットがありません")
    with cast_store.mutate(project) as state:
        fl = _flow(_person_state(state, pid), "voice")
        if fl.get("job"):
            raise CastError("作業の途中です。終わってから登録し直してください")
        _job(fl, "voice_reregister", user_id)
    return ["voice_reregister"]


def lines_rebuild(project: Path, project_id: str, pid: str, user_id: int, *, only: list[str] | None = None,
                  readings: list[str] | None = None) -> list[str]:
    """採用した声で全台詞（only があればその行だけ）を読み直す作業を列へ積む。"""
    cast_presets.ensure_imported(project)
    if cast_presets.load_preset(project, pid) is None:
        raise CastError("採用した声がありません。先に声を採用してください")
    with cast_store.mutate(project) as state:
        fl = _flow(_person_state(state, pid), "lines")
        if fl.get("job"):
            raise CastError("台詞の作業の途中です。終わってから押してください")
        fl.update(only=list(only) if only else None, readings=list(readings or []), cancel=False, progress=None)
        _job(fl, "lines_rebuild", user_id)
    return ["lines_rebuild"]


def lines_asr(project: Path, project_id: str, pid: str, user_id: int) -> list[str]:
    """今の音を作り直さずに ASR（sonic.transcribe）で聞き取り直して評価する作業を列へ積む。"""
    person = cast_store.find_person(project, pid)
    if not cast_store.load_lines(project, person):
        raise CastError("台詞の一覧がありません")
    with cast_store.mutate(project) as state:
        fl = _flow(_person_state(state, pid), "lines")
        if fl.get("job"):
            raise CastError("台詞の作業の途中です。終わってから押してください")
        fl.update(only=None, readings=[], cancel=False, progress=None)
        _job(fl, "lines_asr", user_id)
    return ["lines_asr"]


def lines_cancel(project: Path, project_id: str, pid: str) -> list[str]:
    """順番待ちなら取り消す。動いていれば、いまの 20 行を終えたところで止める（ここまでの結果は残る）。"""
    with cast_store.mutate(project) as state:
        fl = _flow(_person_state(state, pid), "lines")
        job = fl.get("job")
        if not job:
            raise CastError("取り消す台詞の作業がありません")
        if job.get("state") == "running":
            fl["cancel"] = True
        else:
            fl["job"] = None
            fl["progress"] = None
    return []


def _find_row(report: dict[str, Any] | None, stem: str) -> dict[str, Any]:
    row = next((r for r in (report or {}).get("rows") or [] if r.get("stem") == stem or r.get("id") == stem), None)
    if row is None:
        raise CastError("その台詞が見つかりません")
    return row


def _lines_idle(project: Path, pid: str) -> None:
    with cast_store.mutate(project) as state:
        if _flow(_person_state(state, pid), "lines").get("job"):
            raise CastError("台詞の作業の途中です。終わってから押してください")


def lines_accept(project: Path, pid: str, stem: str) -> dict[str, Any]:
    """要確認・読み飛ばしの行を、人が聞いて「これでよい」にする。status を ok にし、元の判定は accepted に残す。
    数（合格・要確認）は report_counts が status から数えるので、ここで別の数え方は持たない。"""
    _lines_idle(project, pid)
    report = cast_presets.load_report(project, pid)
    row = _find_row(report, stem)
    if row.get("accepted"):
        return row
    if row.get("status") not in ("review", "skipped"):
        raise CastError("要確認か読み飛ばしの行だけ「これでよい」にできます")
    if not row.get("file"):
        raise CastError("音がありません。読み直してください")
    row["accepted"] = {"by": "human", "at": now(), "prev_status": row["status"], "prev_reason": row.get("reason")}
    row.update(status="ok", reason=None)
    report["at"] = now()   # 画面の取り直しの鍵
    cast_presets.save_report(project, pid, report)
    return row


def lines_accept_undo(project: Path, pid: str, stem: str) -> dict[str, Any]:
    """「これでよい」を取り消し、元の status・reason に戻す。"""
    _lines_idle(project, pid)
    report = cast_presets.load_report(project, pid)
    row = _find_row(report, stem)
    acc = row.pop("accepted", None)
    if not acc:
        raise CastError("「これでよい」にした行ではありません")
    row.update(status=acc.get("prev_status") or "review", reason=acc.get("prev_reason"))
    report["at"] = now()
    cast_presets.save_report(project, pid, report)
    return row


def image_pick(project: Path, pid: str, index: int) -> None:
    with cast_store.mutate(project) as state:
        _ps, fl = _flow_of(state, pid, "image")
        _require(fl, ("select", "picked"), "選ぶ")
        fl["chosen"] = _check_index(fl, index)["index"]
        fl["stage"] = "picked"


def image_other(project: Path, pid: str) -> None:
    """別の案にする: 選ぶ段へ戻る。"""
    with cast_store.mutate(project) as state:
        _ps, fl = _flow_of(state, pid, "image")
        _require(fl, "picked", "別の案にする")
        fl["chosen"] = None
        fl["stage"] = "select"


def image_prompt(project: Path, pid: str, prompt: object) -> str:
    text = _text(prompt, 4000)
    if not text:
        raise CastError("指示文が空です")
    with cast_store.mutate(project) as state:
        _ps, fl = _flow_of(state, pid, "image")
        fl["prompt"] = text
    return text


def image_redo(project: Path, project_id: str, pid: str, note: object, user_id: int, prompt: object = None) -> list[str]:
    """作り直す: 注文を足して 4 案を作り直す。"""
    queued: list[str] = []
    with cast_store.mutate(project) as state:
        ps, fl = _flow_of(state, pid, "image")
        if fl.get("stage") == "adopted":
            raise CastError("採用済みです")
        if fl.get("job"):
            raise CastError("作業の途中です。終わってから押してください")
        if prompt:
            fl["prompt"] = _text(prompt, 4000)
        add_note(fl, note)
        _start_image(ps, project_id, pid, user_id, queued)
    return queued


def image_adopt(project: Path, project_id: str, pid: str, user_id: int) -> list[str]:
    """採用: adopted/ へ置く（ゲームの素材へは触らない）。新しい人物なら説明文の作成を列へ入れる。"""
    person = cast_store.find_person(project, pid)
    queued: list[str] = []
    with cast_store.mutate(project) as state:
        ps, fl = _flow_of(state, pid, "image")
        _require(fl, "picked", "採用")
        cand = _check_index(fl, fl.get("chosen"))
        source = cast_store.safe_relative(project, cand["file"], must_exist=True)
        target = cast_store.adopted_dir(project, pid) / f"image{source.suffix.lower()}"
        shutil.copyfile(source, target)
        rel = cast_store.relative_to_project(project, target)
        ps.setdefault("current", {})["image"] = {"file": rel, "round": fl["round"], "seed": cand.get("seed"),
                                                 "at": now()}
        fl["stage"] = "adopted"
        _history(ps, "adopt", target="image", file=rel)
        if person.get("origin") == "new":
            dl = _flow(ps, "describe")
            dl["stage"] = "describe"
            _job(dl, "describe", user_id)
            queued.append("describe")
        else:
            _maybe_done(person, ps)
    return queued


def describe_save(project: Path, pid: str, caption: object, ref_text: object) -> None:
    """説明文と読む文を直す（画面で直せる）。"""
    cap = _text(caption, 1000)
    ref = _text(ref_text, 400)
    with cast_store.mutate(project) as state:
        _ps, fl = _flow_of(state, pid, "describe")
        _require(fl, "ready", "直す")
        if cap:
            fl["caption"] = cap
        if ref:
            fl["ref_text"] = ref


def describe_redo(project: Path, project_id: str, pid: str, user_id: int) -> list[str]:
    with cast_store.mutate(project) as state:
        _ps, fl = _flow_of(state, pid, "describe")
        _require(fl, ("ready",), "作り直す")
        fl["stage"] = "describe"
        _job(fl, "describe", user_id)
    return ["describe"]


def describe_confirm(project: Path, project_id: str, pid: str, user_id: int) -> list[str]:
    """説明文を確定して台帳へ書き、声の流れ（候補 4）を始める。"""
    queued: list[str] = []
    with cast_store.mutate(project) as state:
        ps, fl = _flow_of(state, pid, "describe")
        _require(fl, "ready", "確定")
        if not fl.get("caption") or not fl.get("ref_text"):
            raise CastError("説明文と読む文の両方が要ります")
        cast_store.update_person(project, pid, {"caption": fl["caption"], "ref_text": fl["ref_text"]})
        fl["stage"] = "done"
        _history(ps, "describe", caption=fl["caption"][:200])
        _start_voice_design(ps, project_id, pid, user_id, queued)
    return queued


def retry(project: Path, project_id: str, pid: str, target: str, user_id: int) -> list[str]:
    """失敗した作業をもう一度（同じ種類を列へ）。"""
    with cast_store.mutate(project) as state:
        ps = state["people"].get(pid)
        if not ps:
            raise CastError("人物が見つかりません")
        fl = _flow(ps, target)
        if not fl.get("error") or not fl.get("failed_kind"):
            raise CastError("やり直す作業がありません")
        kind = fl["failed_kind"]
        if kind in ("voice_design",):
            fl["round"] = int(fl.get("round") or 1) - 1   # 同じ回をやり直す（回は design 開始で進む）
            queued: list[str] = []
            _start_voice_design(ps, project_id, pid, user_id, queued)
            return queued
        if kind == "image_generate":
            fl["round"] = int(fl.get("round") or 1) - 1
            queued = []
            _start_image(ps, project_id, pid, user_id, queued)
            return queued
        _job(fl, kind, user_id)
        return [kind]


def _maybe_done(person: dict[str, Any], ps: dict[str, Any]) -> None:
    status = derive_status(person, ps)
    if status == "done" and not (ps.get("result") or {}).get("done"):
        parts = []
        current = ps.get("current") or {}
        if current.get("image"):
            parts.append("立ち絵を採用")
        if current.get("voice"):
            parts.append("声を採用")
        ps["result"] = {"done": True, "at": now(), "summary": "・".join(parts) or "完了"}
        _history(ps, "accept", note=ps["result"]["summary"])


# ---------------------------------------------------------------- 作業の中身（非同期）

async def _to(fn, *args):
    return await asyncio.to_thread(fn, *args)


def _update(project: Path, pid: str, fn) -> Any:
    with cast_store.mutate(project) as state:
        return fn(_person_state(state, pid))


def _load_user(user_id: int) -> dict[str, Any]:
    from app.database import SessionLocal
    from app.models import User
    from app.security.deps import user_permissions

    with SessionLocal() as db:
        user = db.get(User, user_id)
        if user is None or not getattr(user, "is_active", True):
            raise CastError("依頼した利用者が見つかりません")
        permissions = user_permissions(user)
    if "workflows.run" not in permissions:
        raise CastError("workflows.run の権限がありません")
    return {"id": user_id, "permissions": permissions}


KIND_TARGET = {"image_prompt": "image", "voice_design": "voice", "voice_trial": "voice", "voice_adopt": "voice", "voice_cleanup": "voice", "voice_reregister": "voice", "lines_rebuild": "lines", "lines_asr": "lines",
               "image_generate": "image", "describe": "describe"}


async def run_item(project_id: str, pid: str, kind: str, user_id: int) -> None:
    global _CURRENT
    target = KIND_TARGET.get(kind)
    try:
        project = service.resolve_project(project_id)
    except service.ProjectLabError:
        return
    if target is None:
        return

    def begin(ps: dict[str, Any]) -> bool:
        fl = _flow(ps, target)
        job = fl.get("job")
        if not job or job.get("kind") != kind:
            return False   # 取り消し等で不要になった
        job["state"] = "running"
        job["started_at"] = now()
        return True

    try:
        if not await _to(_update, project, pid, begin):
            return
    except CastError:
        return
    _CURRENT = {"project": project_id, "id": pid, "kind": kind, "started_at": now(), "step": "開始"}
    error: str | None = None
    try:
        user = await _to(_load_user, user_id)
        handler = HANDLERS[kind]
        await handler(project, project_id, pid, user)
    except (CastError, cast_exec.ExecError) as exc:
        error = str(exc)
    except Exception as exc:  # noqa: BLE001
        logger.exception("cast %s failed", kind)
        error = f"想定外の失敗: {type(exc).__name__}"
    finally:
        _CURRENT = None

    def finish(ps: dict[str, Any]) -> None:
        fl = _flow(ps, target)
        if (fl.get("job") or {}).get("kind") == kind and (fl["job"].get("state") == "running"):
            fl["job"] = None
        if error:
            fl["job"] = None
            fl["error"] = error
            fl["failed_kind"] = kind
            _history(ps, "error", target=target, message=error[:300])

    try:
        await _to(_update, project, pid, finish)
    except CastError:
        logger.exception("cast state write failed")


def _step(text: str) -> None:
    if _CURRENT is not None:
        _CURRENT["step"] = text



async def _llm(project: Path, system: str, prompt: str) -> tuple[str, str]:
    settings = await _to(cast_store.load_settings, project)
    return await cast_exec.executors.llm_text(system, prompt, settings.get("llm_model") or "")


IMAGE_PROMPT_SYSTEM = (
    "You write a single English instruction for an image model. Output only the instruction text, no quotes, "
    "no explanation, at most 90 words.")


def _image_prompt_request(person: dict[str, Any], request: dict[str, Any], base: str, edit: bool) -> str:
    facts = "\n".join(filter(None, [
        f"Gender: {request.get('gender') or person.get('gender') or 'unspecified'}",
        f"Age: {request.get('age') or person.get('age') or 'unspecified'}",
        f"Role: {person.get('role')}", f"Personality: {person.get('personality')}",
        f"Appearance: {person.get('look')}", f"Background: {person.get('profile')}",
        f"User note (Japanese, may be informal): {request.get('note')}"]))
    if edit:
        goal = ("Edit instruction for a character portrait given as the reference image. Keep the same character, "
                "art style, lighting, colors, framing, bust-up composition and plain background; change only what the "
                "facts require (age, gender, appearance). Start with: Same character as the reference portrait.")
    else:
        goal = ("Instruction to generate a bust-up character portrait (front-facing, plain background, clean "
                "character art) of a new character.")
    return f"{goal}\n\nFacts:\n{facts}\n\nDraft you may improve:\n{base}"


async def handle_image_prompt(project: Path, project_id: str, pid: str, user: dict[str, Any]) -> None:
    """立ち絵の指示文を手元の LLM で作る（失敗したら規則の文のまま）。作ったら続けて生成を列へ。"""
    person = await _to(cast_store.find_person, project, pid)
    state = await _to(cast_store.load_state, project)
    ps0 = state["people"][pid]
    fl0 = ps0["flow"]["image"]
    request = ps0.get("request") or {}
    base = fl0.get("prompt") or default_image_prompt(person, request, edit=fl0.get("mode") == "edit")
    _step("手元の LLM で立ち絵の指示文を作っています")
    by: dict[str, Any] = {"by": "rule"}
    prompt = base
    try:
        text, model = await _llm(project, IMAGE_PROMPT_SYSTEM,
                                 _image_prompt_request(person, request, base, fl0.get("mode") == "edit"))
        if text.strip() and japanese_ratio(text) < 0.3:
            prompt, by = text.strip().strip('"')[:4000], {"by": "llm", "model": model}
    except cast_exec.ExecError as exc:
        by = {"by": "rule", "fallback": str(exc)[:120]}

    def done(ps: dict[str, Any]) -> None:
        fl = _flow(ps, "image")
        fl.update(prompt=prompt, prompt_by=by)
        _job(fl, "image_generate", user["id"])

    await _to(_update, project, pid, done)
    enqueue(project_id, pid, "image_generate", user["id"])


VOICE_CAPTION_SYSTEM = (
    "あなたは日本語の声の演出家です。出力は声の説明文だけ（日本語の自然文・200字以内・説明や引用符なし）。"
    "先頭の一文は必ず「43歳の男性。」のように歳と性別だけを言う。続けて声の高さ・質感・話す速さ・間・感情の出し方を具体的に書く。"
    "英語は使わない。")


def pick_recommended(candidates: list[dict[str, Any]]) -> int | None:
    """推しの印は判定の数値で決める（違反の少ない順 → 誤り率の低い順。LLM の判断にしない）。"""
    ok = [c for c in candidates if c.get("file")]
    if not ok:
        return None
    best = min(ok, key=lambda c: (len(hard_violations(c)), c["cer"] if c.get("cer") is not None else 9.0,
                                  abs((c.get("sec") or 6.0) - 6.0)))
    return best["index"]


async def make_caption(project: Path, person: dict[str, Any], request: dict[str, Any] | None,
                       fl: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """声の説明文: 利用者が直した文があればそのまま。メモ・注文があれば手元の LLM に書き直させ、だめなら規則で足す。"""
    if fl.get("caption_override"):
        return str(fl["caption_override"])[:1000], {"by": "user"}
    base = retarget_caption(str(person.get("caption") or ""), str((request or {}).get("gender") or ""),
                            (request or {}).get("age"))
    wishes = [n for n in [str((request or {}).get("note") or "").strip(), *(fl.get("notes") or [])] if n]
    if not wishes:
        return base[:1000], {"by": "rule"}
    prompt = ("今の声の説明文:\n" + base + "\n\n利用者の注文（口語でよい）:\n- " + "\n- ".join(wishes) +
              f"\n\n正解の性別: {(request or {}).get('gender') or '指定なし'}、年齢: {(request or {}).get('age') or '指定なし'}。"
              "注文を反映して、声の説明文を書き直してください。")
    try:
        text, model = await _llm(project, VOICE_CAPTION_SYSTEM, prompt)
        text = text.strip().strip('"「」')[:1000]
        if japanese_ratio(text) >= 0.6 and len(text) >= 10:
            return retarget_caption(text, str((request or {}).get("gender") or ""), (request or {}).get("age")), \
                {"by": "llm", "model": model}
    except cast_exec.ExecError as exc:
        return effective_caption(person, request, wishes), {"by": "rule", "fallback": str(exc)[:120]}
    return effective_caption(person, request, wishes), {"by": "rule", "fallback": "LLM の文が日本語として使えませんでした"}


def _character(person: dict[str, Any], caption: str) -> dict[str, Any]:
    ref = (person.get("ref_text") or "").strip()
    if not ref or not caption.strip():
        raise CastError("声の説明文と読む文（ref_text）が要ります。人物の設定を直してください")
    return {"id": person["id"], "name": person.get("name") or person["id"], "caption": caption, "ref_text": ref}


async def handle_voice_design(project: Path, project_id: str, pid: str, user: dict[str, Any]) -> None:
    person = await _to(cast_store.find_person, project, pid)
    state = await _to(cast_store.load_state, project)
    ps = state["people"][pid]
    fl = ps["flow"]["voice"]
    round_no = int(fl["round"])
    _step("声の説明文を整えています")
    caption, caption_by = await make_caption(project, person, ps.get("request"), fl)
    seeds = seed_list(project_id, pid, "voice", round_no, VOICE_CANDIDATES)
    _step("声の候補を作っています")
    subject = f"cast:{project_id}:{pid}"
    result = await cast_exec.executors.voice_cast(user, {
        "stage": "design", "character": _character(person, caption),
        "candidates": VOICE_CANDIDATES, "seeds": seeds}, subject=subject)
    directory = await _to(cast_store.round_dir, project, pid, "voice", round_no)
    candidates: list[dict[str, Any]] = []
    for row in result.get("candidates") or []:
        cand = {"index": row.get("index"), "seed": row.get("seed"), "status": row.get("status"),
                "sec": row.get("sec"), "f0": row.get("f0_median_hz"), "violations": row.get("violations") or [],
                "cer": row.get("cer"), "asset_id": row.get("asset_id"), "star": False, "file": None}
        if row.get("status") == "ok" and row.get("asset_id"):
            _step(f"候補 {row.get('index')} を保存しています")
            data = await cast_exec.executors.fetch(user, cast_exec.SONIC, row["asset_id"], subject=subject)
            cand["file"] = await _to(cast_store.store_bytes, project, directory, f"cand-{row.get('index')}", data)
        candidates.append(cand)
    if not any(c["file"] for c in candidates):
        raise CastError("声の候補を 1 本も作れませんでした")
    recommended = pick_recommended(candidates)

    def done(ps2: dict[str, Any]) -> None:
        voice = _flow(ps2, "voice")
        voice.update(stage="select", candidates=candidates, recommended=recommended,
                     caption_used=caption, caption_by=caption_by, reason=result.get("reason"),
                     caption_override=None)

    await _to(_update, project, pid, done)


def _voice_name(project_id: str, pid: str, trial: bool) -> str:
    return f"{project_id}-{pid}" + ("-trial" if trial else "")


async def handle_voice_trial(project: Path, project_id: str, pid: str, user: dict[str, Any]) -> None:
    person = await _to(cast_store.find_person, project, pid)
    state = await _to(cast_store.load_state, project)
    fl = state["people"][pid]["flow"]["voice"]
    cand = _check_index(fl, fl.get("chosen"))
    subject = f"cast:{project_id}:{pid}"
    caption = fl.get("caption_used") or person.get("caption") or ""
    name = _voice_name(project_id, pid, True)
    voice_id = fl.get("trial_voice_id")
    reuse = bool(fl.get("reuse_trial")) and bool(voice_id)
    if voice_id and not reuse:
        _step("前の仮の声を片付けています")
        await cast_exec.executors.voice_delete(user, voice_id)

        def cleared(ps: dict[str, Any]) -> None:
            _flow(ps, "voice")["trial_voice_id"] = None

        await _to(_update, project, pid, cleared)
        voice_id = None
    if not voice_id:
        _step("仮の声を登録しています")
        preset = await cast_exec.executors.voice_cast(user, {
            "stage": "preset", "character": _character(person, caption), "voice_name": name,
            "asset_id": cand["asset_id"], "seed": cand.get("seed")}, subject=subject)
        voice_id = preset.get("voice_id")
        if not voice_id:
            raise CastError("仮の声を登録できませんでした")

        def remember(ps: dict[str, Any]) -> None:
            _flow(ps, "voice").update(trial_voice_id=voice_id, trial_voice_name=name)

        await _to(_update, project, pid, remember)   # 失敗しても後で片付けられるよう、すぐ残す
    lines = await _to(cast_store.load_lines, project, person)
    chosen_lines: list[str] = []
    excluded: list[dict[str, str]] = []
    for item in lines:
        reason = skip_reason(item)
        if reason:
            excluded.append({"text": item["text"][:60], "reason": reason})
        elif len(chosen_lines) < TRIAL_LINES:
            chosen_lines.append(item["text"])
    if not chosen_lines:
        chosen_lines = [person.get("ref_text") or ""]
    variant = int(fl.get("variant") or 0)
    spoken = [punctuation_variant(text, variant) for text in chosen_lines]
    payload: dict[str, Any] = {
        "stage": "synth", "voice_id": voice_id, "attempts": 2,
        "lines": [{"key": f"l{i + 1}", "text": text} for i, text in enumerate(spoken)]}
    if fl.get("readings"):
        payload["reading_dictionaries"] = list(fl["readings"])
    _step("台詞を読ませています")
    synth = await cast_exec.executors.voice_cast(user, payload, subject=subject)
    directory = await _to(cast_store.round_dir, project, pid, "voice", int(fl["round"]))
    out: list[dict[str, Any]] = []
    for i, row in enumerate(synth.get("lines") or []):
        best_asset = row.get("asset_id")
        attempts = row.get("attempts") or []
        if not best_asset:
            usable = [a for a in attempts if a.get("asset_id")]
            best_asset = usable[-1]["asset_id"] if usable else None
        gate = next((a for a in attempts if a.get("asset_id") == best_asset), {})
        entry = {"key": row.get("key"), "text": chosen_lines[i] if i < len(chosen_lines) else row.get("text"),
                 "status": row.get("status"), "cer": row.get("cer", gate.get("cer")),
                 "added_ratio": row.get("added_ratio", gate.get("added_ratio")),
                 "reason": row.get("reason") or gate.get("reason"), "spoken_sec": gate.get("spoken_sec"),
                 "file": None}
        if best_asset:
            data = await cast_exec.executors.fetch(user, cast_exec.SONIC, best_asset, subject=subject)
            entry["file"] = await _to(cast_store.store_bytes, project, directory,
                                      f"trial-{cand['index']}-v{variant}-{i + 1}", data)
        out.append(entry)
    if not any(item["file"] for item in out):
        raise CastError("試作の台詞を 1 行も作れませんでした")

    def done(ps: dict[str, Any]) -> None:
        voice = _flow(ps, "voice")
        voice["reuse_trial"] = False
        voice["trial"] = {"voice_name": name, "voice_id": voice_id, "lines": out, "excluded": excluded,
                          "ok_count": synth.get("ok_count"), "rejected_count": synth.get("rejected_count"),
                          "candidate": cand["index"], "variant": variant,
                          "readings": list(voice.get("readings") or [])}

    await _to(_update, project, pid, done)


async def handle_voice_cleanup(project: Path, project_id: str, pid: str, user: dict[str, Any]) -> None:
    state = await _to(cast_store.load_state, project)
    fl = state["people"][pid]["flow"]["voice"]
    after = fl.get("after") or "select"
    if fl.get("trial_voice_id"):
        _step("仮の声を消しています")
        await cast_exec.executors.voice_delete(user, fl["trial_voice_id"])

    def done(ps: dict[str, Any]) -> None:
        voice = _flow(ps, "voice")
        voice.update(trial_voice_id=None, trial_voice_name=None, trial=None, after=None)
        if after == "select":
            voice.update(stage="select", chosen=None)
        elif after == "idle":
            voice.update(stage="idle")
        else:
            voice["queue_design"] = True

    await _to(_update, project, pid, done)
    if after == "design":
        # 続けて design を列へ（同じ依頼者）
        queued: list[str] = []

        def start(ps: dict[str, Any]) -> None:
            _start_voice_design(ps, project_id, pid, user["id"], queued)
            _flow(ps, "voice").pop("queue_design", None)

        await _to(_update, project, pid, start)
        enqueue(project_id, pid, "voice_design", user["id"])


async def handle_voice_adopt(project: Path, project_id: str, pid: str, user: dict[str, Any]) -> None:
    person = await _to(cast_store.find_person, project, pid)
    state = await _to(cast_store.load_state, project)
    fl = state["people"][pid]["flow"]["voice"]
    cand = _check_index(fl, fl.get("chosen"))
    trial = fl.get("trial") or {}
    final = _voice_name(project_id, pid, False)
    subject = f"cast:{project_id}:{pid}"
    _step("同じ名前の声が無いか確かめています")
    existing = [v for v in await cast_exec.executors.voice_list(user) if v.get("name") == final]
    stored = await _to(cast_presets.load_preset, project, pid)
    known = fl.get("adopted_voice_id") or (stored or {}).get("voice_id")   # 取り消して出し直しても、自分の前の声は分かる
    same_sample = bool(known) and fl.get("adopted_voice_asset") == cand["asset_id"]   # 同じ見本のやり直しだけ使い回す
    if existing and not (known and existing[0].get("voice_id") == known):
        raise CastError(f"同じ名前（{final}）の別の声が既にあります。消さずに止めました。SonicForge で名前を確かめてください")
    if existing and not same_sample:
        _step("前の版の声を消しています")   # 前の版の音は presets に残る。声の実体は新しい見本で作り直す
        await cast_exec.executors.voice_delete(user, existing[0]["voice_id"])
        existing = []
    engine: dict[str, Any] = dict(fl.get("adopted_engine") or {}) if existing else {}
    caption = fl.get("caption_used") or person.get("caption") or ""
    if existing:
        voice_id = existing[0]["voice_id"]
    else:
        _step("声を登録しています")
        preset = await cast_exec.executors.voice_cast(user, {
            "stage": "preset", "character": _character(person, caption), "voice_name": final,
            "asset_id": cand["asset_id"], "seed": cand.get("seed")}, subject=subject)
        voice_id = preset.get("voice_id")
        if not voice_id:
            raise CastError("声を登録できませんでした")
        inner = preset.get("preset") if isinstance(preset.get("preset"), dict) else {}
        engine = {k: (inner.get(k) or preset.get(k)) for k in cast_presets.ENGINE_KEYS
                  if isinstance(inner.get(k) or preset.get(k), str)}

        def remember(ps: dict[str, Any]) -> None:
            _flow(ps, "voice").update(adopted_voice_id=voice_id, adopted_voice_asset=cand["asset_id"],
                                      adopted_engine=engine)

        await _to(_update, project, pid, remember)
    if fl.get("trial_voice_id"):
        _step("仮の声を消しています")
        await cast_exec.executors.voice_delete(user, fl["trial_voice_id"])

    def files() -> dict[str, Any]:
        sample_src = cast_store.safe_relative(project, cand["file"], must_exist=True)
        return cast_presets.adopt(
            project, pid, voice_name=final, voice_id=voice_id, caption=caption, ref_text=person.get("ref_text") or "",
            seed=cand.get("seed"), round_no=fl.get("round"), candidate=cand.get("index"),
            gender=person.get("gender") or "", age=person.get("age"), readings=list(fl.get("readings") or []),
            caption_source=cast_presets._caption_source(fl), engine=engine, at=now(), sample_src=sample_src,
            trial_lines=list(trial.get("lines") or []), name=person.get("name") or "")

    record = await _to(files)

    def done(ps: dict[str, Any]) -> None:
        voice = _flow(ps, "voice")
        voice.update(stage="adopted", trial_voice_id=None, trial_voice_name=None)
        ps.setdefault("current", {})["voice"] = {
            "voice_name": final, "voice_id": voice_id, "sample": record["sample"], "lines": record["lines"],
            "at": record["at"], "version": record["version"]}
        _history(ps, "adopt", target="voice", voice_name=final, version=record["version"])
        _maybe_done(person, ps)

    await _to(_update, project, pid, done)
    await _queue_lines_after_adopt(project, project_id, pid, user["id"], person)


async def _queue_lines_after_adopt(project: Path, project_id: str, pid: str, user_id: int, person: dict[str, Any]) -> None:
    """採用の後、その人物の台詞が全部ある場合は、全台詞の作り直しを列へ積む。
    設定 auto_lines_after_adopt が true のときだけ（既定は積まない。1 人ずつ直す間、次の人の候補作りを待たせないため。
    まとめては一覧の大きなボタン、その人だけは人物の画面の副ボタンで作る）。"""
    settings = await _to(cast_store.load_settings, project)
    if not settings.get("auto_lines_after_adopt"):
        return
    lines = await _to(cast_store.load_lines, project, person)
    if not lines:
        return

    def queue(ps: dict[str, Any]) -> bool:
        fl = _flow(ps, "lines")
        if fl.get("job"):
            return False
        fl.update(only=None, readings=[], cancel=False, progress=None)
        _job(fl, "lines_rebuild", user_id)
        return True

    if await _to(_update, project, pid, queue):
        enqueue(project_id, pid, "lines_rebuild", user_id)


async def handle_voice_reregister(project: Path, project_id: str, pid: str, user: dict[str, Any]) -> None:
    """保管した見本の音（presets の sample）から、同じ voice_name で SonicForge に声を作り直す。"""
    preset = await _to(cast_presets.load_preset, project, pid)
    if not preset or not preset.get("voice_name") or not preset.get("sample"):
        raise CastError("登録し直す声のプリセットがありません")
    name = preset["voice_name"]
    _step("SonicForge の声を確かめています")
    voices = await cast_exec.executors.voice_list(user)
    same = [v for v in voices if v.get("name") == name]
    if any(v.get("voice_id") == preset.get("voice_id") for v in voices):
        return   # 既にある。何もしない
    if same:
        raise CastError(f"同じ名前（{name}）の別の声が既にあります。消さずに止めました。SonicForge で名前を確かめてください")
    sample = cast_store.safe_relative(project, preset["sample"], must_exist=True)
    _step("保管した見本の音から声を作り直しています")
    made = await cast_exec.executors.voice_clone(
        user, name=name, path=sample, ref_text=preset.get("ref_text") or "",
        model=str((preset.get("engine") or {}).get("model") or ""))
    voice_id = made.get("voice_id")
    if not isinstance(voice_id, str) or not voice_id:
        raise CastError("声を作り直せませんでした（voice_id が返りませんでした）")
    engine = {k: made[k] for k in cast_presets.ENGINE_KEYS if isinstance(made.get(k), str)}
    await _to(cast_presets.set_voice_id, project, pid, voice_id, engine, now())

    def done(ps: dict[str, Any]) -> None:
        cur = ps.setdefault("current", {}).get("voice")
        if cur:
            cur["voice_id"] = voice_id
        fl = _flow(ps, "voice")
        fl["adopted_voice_id"] = voice_id
        fl["adopted_voice_asset"] = None
        _history(ps, "reregister", target="voice", voice_name=name)

    await _to(_update, project, pid, done)


LINE_CHUNK = 20          # synth は 1 回 20 行まで
LINE_VARIANT_TRIES = 3   # 最初 + 句読点を変えて読み直し 2 回
PASS_STATUS = {"ok"}


def line_stems(lines: list[dict[str, Any]]) -> list[str]:
    """台詞 id から、ファイル名に使える重ならない名前を作る（line-N は試作のファイルと混ざるので避ける）。"""
    seen: set[str] = set()
    out: list[str] = []
    for index, item in enumerate(lines):
        stem = re.sub(r"[^A-Za-z0-9_.-]", "_", str(item.get("id") or f"l{index + 1}"))[:64].strip(".") or f"l{index + 1}"
        if re.fullmatch(r"line-\d+", stem):
            stem = "l_" + stem
        base, n = stem, 1
        while stem in seen:
            n += 1
            stem = f"{base}-{n}"[:64]
        seen.add(stem)
        out.append(stem)
    return out


def skip_reason(item: dict[str, Any]) -> str | None:
    """読ませずに外す行の理由（独白・鳴き声の印、〈〉・記号の多い行）。無ければ None。"""
    if item.get("kind") in ("monologue", "cry"):
        return "独白・鳴き声の印が付いているため外しました"
    return line_problem(item["text"])


async def handle_lines_rebuild(project: Path, project_id: str, pid: str, user: dict[str, Any]) -> None:
    """採用した声で台詞を 20 行ずつ読み直す。ASR の関門を通らなかった行は句読点だけ変えて 2 回まで読み直し、
    それでも落ちた行は「要確認」で残す。〈〉の独白・鳴き声は読ませず「外した行」にする。"""
    person = await _to(cast_store.find_person, project, pid)
    preset = await _to(cast_presets.load_preset, project, pid)
    if not preset or not preset.get("voice_id"):
        raise CastError("採用した声がありません")
    state = await _to(cast_store.load_state, project)
    fl = (state["people"].get(pid) or {}).get("flow", {}).get("lines") or {}
    only = set(fl.get("only") or [])
    readings = list(fl.get("readings") or [])
    lines = await _to(cast_store.load_lines, project, person)
    if not lines:
        raise CastError("台詞の一覧がありません")
    stems = line_stems(lines)
    subject = f"cast:{project_id}:{pid}"
    old = await _to(cast_presets.load_report, project, pid)
    old_rows = {r.get("id"): r for r in (old or {}).get("rows") or []} if (only and old) else {}
    rows: list[dict[str, Any]] = []
    todo: list[int] = []
    for i, item in enumerate(lines):
        reason = skip_reason(item)
        prior = old_rows.get(item["id"])
        row = {"id": item["id"], "stem": stems[i], "text": item["text"], "kind": item.get("kind"),
               "status": "pending", "cer": None, "added_ratio": None, "spoken_sec": None, "attempts": 0,
               "reason": None, "file": ""}
        if reason:
            row.update(status="skipped", reason=reason)
        elif only and item["id"] not in only and prior:
            row = prior            # 指定の行だけ読み直す。ほかは前の結果を残す
        elif only and item["id"] not in only:
            pass
        else:
            if only and prior:
                row["attempts"] = int(prior.get("attempts") or 0)   # 前の試行の続きの句読点で読む
            todo.append(i)
        rows.append(row)
    total = len(todo)
    report: dict[str, Any] = {"schema": 1, "voice_name": preset["voice_name"], "voice_id": preset["voice_id"],
                              "version": preset.get("version"), "at": now(), "complete": False, "rows": rows,
                              "chunk": LINE_CHUNK}
    done_count = 0
    directory = await _to(cast_presets.lines_dir, project, pid)
    cancelled = False

    def progress(ps: dict[str, Any]) -> bool:
        flow = _flow(ps, "lines")
        flow["progress"] = {"done": done_count, "total": total}
        return bool(flow.get("cancel"))

    await _to(_update, project, pid, progress)
    for start in range(0, total, LINE_CHUNK):
        chunk = todo[start:start + LINE_CHUNK]
        waiting = list(chunk)
        base = {i: int(rows[i].get("attempts") or 0) if only else 0 for i in chunk}
        for attempt in range(LINE_VARIANT_TRIES):
            if not waiting:
                break
            _step(f"台詞 {done_count}/{total} を読ませています" + (f"（読み直し {attempt}）" if attempt else ""))
            payload: dict[str, Any] = {
                "stage": "synth", "voice_id": preset["voice_id"], "attempts": 1,
                "lines": [{"key": rows[i]["stem"], "text": punctuation_variant(rows[i]["text"], base[i] + attempt)}
                          for i in waiting]}
            if readings:
                payload["reading_dictionaries"] = readings
            synth = await cast_exec.executors.voice_cast(user, payload, subject=subject)
            by_key = {r.get("key"): r for r in synth.get("lines") or []}
            retry: list[int] = []
            for i in waiting:
                res = by_key.get(rows[i]["stem"]) or {}
                tries = res.get("attempts") or []
                asset = res.get("asset_id") or next((a["asset_id"] for a in reversed(tries) if a.get("asset_id")), None)
                gate = next((a for a in tries if a.get("asset_id") == asset), {})
                rows[i].update(
                    status="ok" if res.get("status") in PASS_STATUS else "review", attempts=base[i] + attempt + 1,
                    cer=res.get("cer", gate.get("cer")), added_ratio=res.get("added_ratio", gate.get("added_ratio")),
                    spoken_sec=gate.get("spoken_sec"),
                    reason=None if res.get("status") in PASS_STATUS else (res.get("reason") or gate.get("reason") or res.get("status") or "結果が返りませんでした"))
                if asset:
                    data = await cast_exec.executors.fetch(user, cast_exec.SONIC, asset, subject=subject)
                    path = await _to(cast_store.store_bytes, project, directory, rows[i]["stem"], data)
                    rows[i]["file"] = path
                if rows[i]["status"] != "ok":
                    retry.append(i)
            waiting = retry
        done_count += len(chunk)
        report["at"] = now()
        await _to(cast_presets.save_report, project, pid, report)
        if await _to(_update, project, pid, progress):
            cancelled = start + LINE_CHUNK < total
            if cancelled:
                break
    report["complete"] = not cancelled
    report["at"] = now()
    await _to(cast_presets.save_report, project, pid, report)

    def finish(ps: dict[str, Any]) -> None:
        flow = _flow(ps, "lines")
        flow.update(cancel=False, progress={"done": done_count, "total": total})
        counts = cast_presets.report_counts(report)
        _history(ps, "lines_rebuild", ok=counts["ok"], review=counts["review"], skipped=counts["skipped"],
                 total=counts["total"], cancelled=cancelled)

    await _to(_update, project, pid, finish)


ASR_CER_MAX = 0.15       # 聞き取り直しの合格線（SonicForge の synth の関門とは別の、ControlDeck 側の線）
ASR_ADDED_MAX = 1.12     # 聞こえた文字数 / 台詞の文字数がこれを超えたら付け足し・暴走


def _norm(text: str) -> str:
    import unicodedata

    return re.sub(r"[^\w]", "", unicodedata.normalize("NFKC", text or ""))


def asr_judge(text: str, heard: str) -> dict[str, Any]:
    """台詞と聞き取り結果を突き合わせる。cer（文字の編集距離 / 台詞の文字数）・誤読の箇所（正→聞）・合否。"""
    import difflib

    ref, got = _norm(text), _norm(heard)
    if not ref:
        return {"status": "unchecked", "cer": None, "misread": []}
    previous = list(range(len(got) + 1))
    for i, a in enumerate(ref, 1):
        row = [i]
        for j, b in enumerate(got, 1):
            row.append(min(previous[j] + 1, row[j - 1] + 1, previous[j - 1] + (a != b)))
        previous = row
    cer = previous[-1] / len(ref)
    misread: list[str] = []
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, ref, got, autojunk=False).get_opcodes():
        if tag != "equal":
            misread.append(f"{ref[i1:i2] or '∅'}→{got[j1:j2] or '∅'}")
    ok = cer <= ASR_CER_MAX and len(got) / len(ref) <= ASR_ADDED_MAX
    return {"status": "ok" if ok else "rejected", "cer": round(cer, 4), "misread": misread[:12]}


def report_row(item: dict[str, Any], stem: str, *, file: str, asr: dict[str, Any] | None) -> dict[str, Any]:
    """台詞 1 行の報告の行。asr（過去の評価）があれば判定に使う。外す行は skipped。"""
    row: dict[str, Any] = {"id": item["id"], "stem": stem, "text": item["text"], "kind": item.get("kind"),
                           "status": "pending", "cer": None, "added_ratio": None, "spoken_sec": None, "attempts": 0,
                           "reason": None, "file": file}
    reason = skip_reason(item)
    if reason:
        row.update(status="skipped", reason=reason, file="")
    elif asr and asr.get("status") in ("ok", "rejected"):
        row.update(status="ok" if asr["status"] == "ok" else "review", cer=asr.get("cer"),
                   heard=asr.get("heard") or "", misread=list(asr.get("misread") or []),
                   reason=None if asr["status"] == "ok" else "ASR の評価で合格線に届きませんでした")
    return row


async def handle_lines_asr(project: Path, project_id: str, pid: str, user: dict[str, Any]) -> None:
    """今の音を作り直さず、ASR で聞き取り直して評価する。20 行ごとに報告を書く。取り消しは 20 行の区切りで止まる。"""
    person = await _to(cast_store.find_person, project, pid)
    lines = await _to(cast_store.load_lines, project, person)
    if not lines:
        raise CastError("台詞の一覧がありません")
    stems = line_stems(lines)
    old = await _to(cast_presets.load_report, project, pid)
    prior = {r.get("id"): r for r in (old or {}).get("rows") or []}
    preset = await _to(cast_presets.load_preset, project, pid) or {}
    rows: list[dict[str, Any]] = []
    for item, stem in zip(lines, stems):
        if item["id"] in prior:
            rows.append(prior[item["id"]])
            continue
        file = ""
        if item.get("audio"):
            try:
                file = await _to(lambda a=item["audio"]: cast_store.relative_to_project(
                    project, cast_store.safe_relative(project, a, must_exist=True, suffixes=cast_store.MEDIA_SUFFIXES)))
            except CastError:
                file = ""
        rows.append(report_row(item, stem, file=file, asr=item.get("asr")))
    todo = [i for i, r in enumerate(rows) if r.get("status") != "skipped" and r.get("file")]
    total = len(todo)
    report: dict[str, Any] = {"schema": 1, "voice_name": preset.get("voice_name"), "voice_id": preset.get("voice_id"),
                              "version": preset.get("version", (old or {}).get("version")), "at": now(),
                              "complete": False, "rows": rows, "chunk": LINE_CHUNK,
                              "evaluated_by": "asr", "imported": bool((old or {}).get("imported"))}
    done_count = 0
    cancelled = False

    def progress(ps: dict[str, Any]) -> bool:
        flow = _flow(ps, "lines")
        flow["progress"] = {"done": done_count, "total": total}
        return bool(flow.get("cancel"))

    await _to(_update, project, pid, progress)
    for start in range(0, total, LINE_CHUNK):
        for i in todo[start:start + LINE_CHUNK]:
            _step(f"台詞 {done_count}/{total} を聞き取り直しています")
            path = await _to(lambda f=rows[i]["file"]: cast_store.safe_relative(project, f, must_exist=True))
            heard = await cast_exec.executors.transcribe(user, path)
            judged = asr_judge(rows[i]["text"], heard)
            ok = judged["status"] == "ok"
            rows[i].update(status="ok" if ok else "review", cer=judged["cer"], heard=heard[:400],
                           misread=judged["misread"], reason=None if ok else "ASR の聞き取りが台詞と合いません")
            done_count += 1
        report["at"] = now()
        await _to(cast_presets.save_report, project, pid, report)
        if await _to(_update, project, pid, progress):
            cancelled = start + LINE_CHUNK < total
            if cancelled:
                break
    report["complete"] = not cancelled
    report["at"] = now()
    await _to(cast_presets.save_report, project, pid, report)

    def finish(ps: dict[str, Any]) -> None:
        flow = _flow(ps, "lines")
        flow.update(cancel=False, progress={"done": done_count, "total": total})
        counts = cast_presets.report_counts(report)
        _history(ps, "lines_asr", ok=counts["ok"], review=counts["review"], skipped=counts["skipped"],
                 total=counts["total"], cancelled=cancelled)

    await _to(_update, project, pid, finish)


CANVAS_LONG = 1024          # 立ち絵の長い辺
CANVAS_STEP = 16            # 拡散モデルの寸法の刻み
DEFAULT_PORTRAIT = (640, 1024)   # 元の絵が無いとき（新しい人物）の縦長の立ち絵


def portrait_canvas(source: Path | None) -> tuple[int, int]:
    """元の立ち絵と同じ縦横比の寸法（長い辺 1024・16 の倍数）。読めなければ縦長の既定。
    寸法を渡さないと MediaForge は正方形で描き、縦長の立ち絵が横に広がる（2026-12-09 利用者の指摘）。"""
    if source is None:
        return DEFAULT_PORTRAIT
    try:
        from PIL import Image

        with Image.open(source) as im:
            w, h = im.size
    except Exception:  # noqa: BLE001 - 壊れた・読めない画像は既定へ
        return DEFAULT_PORTRAIT
    if w <= 0 or h <= 0:
        return DEFAULT_PORTRAIT
    ratio = min(max(w / h, 0.5), 2.0)

    def snap(v: float) -> int:
        return max(CANVAS_STEP * 16, int(round(v / CANVAS_STEP)) * CANVAS_STEP)

    return (CANVAS_LONG, snap(CANVAS_LONG / ratio)) if ratio >= 1 else (snap(CANVAS_LONG * ratio), CANVAS_LONG)


async def handle_image_generate(project: Path, project_id: str, pid: str, user: dict[str, Any]) -> None:
    person = await _to(cast_store.find_person, project, pid)
    state = await _to(cast_store.load_state, project)
    ps0 = state["people"][pid]
    fl0 = ps0["flow"]["image"]
    round_no = int(fl0["round"])
    mode = fl0.get("mode", "edit")
    notes = fl0.get("notes") or []
    prompt = fl0.get("prompt") or default_image_prompt(person, ps0.get("request") or {}, edit=mode == "edit")
    if notes:
        prompt = prompt.rstrip() + " Additional requests: " + " ".join(notes)
    grant = None
    source = None
    if mode == "edit":
        rel = ((ps0.get("current") or {}).get("image") or {}).get("file") or person.get("image")
        if not rel:
            raise CastError("今の立ち絵がありません（cast.json の image を設定してください）")
        source = await _to(lambda: cast_store.safe_relative(project, rel, must_exist=True, suffixes=cast_store.MEDIA_SUFFIXES))
        grant = await _to(cast_exec.executors.read_grant, user, source)
    size = await _to(portrait_canvas, source)
    directory = await _to(cast_store.round_dir, project, pid, "image", round_no)
    seeds = seed_list(project_id, pid, "image", round_no, IMAGE_CANDIDATES)
    subject = f"cast:{project_id}:{pid}"
    errors: list[str] = []
    for index, seed in enumerate(seeds, start=1):
        _step(f"立ち絵の案 {index}/{len(seeds)} を作っています")
        try:
            asset = await cast_exec.executors.image_job(
                user, operation="image.edit" if mode == "edit" else "image.generate",
                intent=prompt, seed=seed, grant_id=grant, size=size)
            data = await cast_exec.executors.fetch(user, cast_exec.MEDIA, asset, subject=subject)
            rel_file = await _to(cast_store.store_bytes, project, directory, f"cand-{index}", data)
        except (cast_exec.ExecError, CastError) as exc:
            errors.append(str(exc))
            continue
        cand = {"index": index, "seed": seed, "asset_id": asset, "file": rel_file, "star": False}

        def add(ps: dict[str, Any], cand=cand) -> None:
            fl = _flow(ps, "image")
            fl["candidates"] = [*fl.get("candidates", []), cand]

        await _to(_update, project, pid, add)   # 1 案ごとに見えるようにする
    if len(errors) == len(seeds):
        raise CastError("立ち絵を 1 枚も作れませんでした: " + errors[0])

    def done(ps: dict[str, Any]) -> None:
        fl = _flow(ps, "image")
        fl.update(stage="select", skipped=len(errors))

    await _to(_update, project, pid, done)


DESCRIBE_PROMPT = (
    "この画像は、ある人物の立ち絵です。下の設定と画像から、この人物の「声の説明文」と「読ませる文」を日本語で作ってください。\n"
    "声の説明文: 先頭の一文は「43歳の男性。」のように歳と性別だけを言い、続けて声の高さ・質感・話す速さ・間・感情の出し方を"
    "具体的に（全体で 200 字以内）。\n読ませる文: その人物らしい短い一文（30〜60 字、読みの割れる固有名詞は避ける）。\n"
    "出力は次の 2 行だけ。\n説明文: ...\n読む文: ...\n\n設定:\n{profile}")


def parse_describe(text: str) -> tuple[str, str]:
    caption = re.search(r"説明文\s*[:：]\s*(.+)", text)
    ref = re.search(r"読む文\s*[:：]\s*(.+)", text)
    if not caption or not ref:
        raise CastError("VLM の答えから説明文と読む文を取り出せませんでした。もう一度押してください")
    return caption.group(1).strip()[:1000], ref.group(1).strip().strip("「」")[:400]


async def handle_describe(project: Path, project_id: str, pid: str, user: dict[str, Any]) -> None:
    person = await _to(cast_store.find_person, project, pid)
    state = await _to(cast_store.load_state, project)
    ps0 = state["people"][pid]
    request = ps0.get("request") or {}
    image_rel = ((ps0.get("current") or {}).get("image") or {}).get("file")
    if not image_rel:
        raise CastError("採用した立ち絵がありません")
    data = await _to(lambda: cast_store.safe_relative(project, image_rel, must_exist=True, suffixes=cast_store.MEDIA_SUFFIXES).read_bytes())
    profile = "\n".join(filter(None, [
        f"名前: {person.get('name')}", f"性別: {request.get('gender') or person.get('gender') or '指定なし'}",
        f"年齢: {request.get('age') or person.get('age') or '指定なし'}",
        f"役: {person.get('role')}", f"性格: {person.get('personality')}", f"見た目: {person.get('look')}",
        f"話し方: {person.get('speech_style')}", f"設定: {person.get('profile')}", f"メモ: {request.get('note')}"]))
    _step("手元の VLM で声の説明文を作っています")
    settings = await _to(cast_store.load_settings, project)
    answer, vlm_model = await cast_exec.executors.describe(DESCRIBE_PROMPT.format(profile=profile), data,
                                                           settings.get("llm_model") or "")
    caption, ref_text = parse_describe(answer)
    caption = retarget_caption(caption, str(request.get("gender") or person.get("gender") or ""),
                               request.get("age") or person.get("age"))

    def done(ps: dict[str, Any]) -> None:
        fl = _flow(ps, "describe")
        fl.update(stage="ready", caption=caption, ref_text=ref_text, by={"by": "vlm", "model": vlm_model})

    await _to(_update, project, pid, done)


HANDLERS = {"image_prompt": handle_image_prompt, 
    "voice_design": handle_voice_design, "voice_trial": handle_voice_trial,
    "voice_cleanup": handle_voice_cleanup, "voice_adopt": handle_voice_adopt, "voice_reregister": handle_voice_reregister,
    "lines_rebuild": handle_lines_rebuild, "lines_asr": handle_lines_asr,
    "image_generate": handle_image_generate, "describe": handle_describe,
}
