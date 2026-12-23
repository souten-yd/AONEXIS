"""導入したスキルの出し入れ。

置き場は ControlDeck のデータ配下だけにする。利用者の `~/.claude/skills` や
`~/.config/opencode` へは書かない。そこは利用者自身のもので、こちらが足したり
消したりしてよい場所ではないし、消し忘れると ControlDeck を使っていない
OpenCode の挙動まで変えてしまう。

読ませ方は OpenCode の `skills.paths` を使う。ControlDeck が起動のたびに作る
runtime config に、有効なスキルの置き場を並べる。だから「無効化」は設定から
外すだけで済み、ファイルはそのまま残る（もう一度有効にしても取り直さない）。

    <data>/skills/state.json                  何を入れたか（中身のハッシュ・検査の要約・許可した人を含む）
    <data>/skills/quarantine/<id>/<key>/      隔離の置き場（取り込んだものはまずここ。許可までスキルの置き場へ入れない）
        content/                              取り込んだ中身（検査の対象。許可の後に消す）
        record.json                           検査の結果（判定・所見・全ファイルの台帳・ハッシュ）
    <data>/skills/versions/<id>/<version>/    実体

取り込み → 検査 → 許可（docs/design-skill-system.md 6.2・8 章・11 章の段 1）。導入した後も中身のハッシュを覚え、
合わなくなったら自動で無効にする（`enabled_paths` が OpenCode へ渡す前に照らす）。
"""

from __future__ import annotations

import json
import fcntl
import functools
import logging
import os
import re
import shutil
import tempfile
import threading
import difflib
import hashlib
from dataclasses import asdict, replace
from datetime import datetime, timezone
from pathlib import Path
from collections.abc import Callable
from typing import ParamSpec, TypeVar

from app.config import data_dir
from app.skills import assets, catalog, fetch, ledger, scan, sources, views
from app.skills.scan import combine

_LOCK = threading.RLock()
logger = logging.getLogger(__name__)
P = ParamSpec("P")
T = TypeVar("T")


class SkillError(RuntimeError):
    pass


def skills_root() -> Path:
    raw = data_dir().resolve() / "skills"
    if raw.is_symlink() or raw.resolve() != raw:
        raise SkillError("skill管理先をsymlinkにはできません")
    return raw


def _contained(path: Path) -> Path:
    root = skills_root()
    if path.is_symlink() or path.resolve() != path or not path.is_relative_to(root) or path == root:
        raise SkillError("skillの管理先が不正です")
    return path


SOFT_WRITES = frozenset({"_auto_disable", "set_kill_switch"})      # 守りを強める書き込み: 台帳に届かなくても手元で先に効かせる（ledger.write_state の上書き）


def _mutating(function: Callable[P, T]) -> Callable[P, T]:
    @functools.wraps(function)
    def wrapped(*args: P.args, **kwargs: P.kwargs) -> T:
        with _LOCK:
            root = skills_root()
            root.mkdir(parents=True, exist_ok=True, mode=0o700)
            if function.__name__ not in SOFT_WRITES:      # 台帳（Noesis）へ書けないなら、ファイルを動かす前に断る
                try:
                    ledger.preflight()
                except ledger.LedgerError as exc:
                    raise SkillError(str(exc)) from exc
            descriptor = os.open(root / ".lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX)
                return function(*args, **kwargs)
            finally:
                os.close(descriptor)
    return wrapped


def _versions_root() -> Path:
    return _contained(skills_root() / "versions")


def _state_path() -> Path:
    return _contained(skills_root() / "state.json")


def _read_state() -> dict:
    """導入の記録（台帳）を読む。向き先は ledger.mode()（local＝<data>/skills/state.json・noesis＝Noesis の台帳）。"""
    try:
        return ledger.read_state()
    except ledger.LedgerError as exc:
        raise SkillError(str(exc)) from exc


def _write_state(state: dict) -> None:
    try:
        ledger.write_state(state)
    except ledger.LedgerError as exc:
        raise SkillError(str(exc)) from exc


def _custom_entry(record: dict) -> catalog.SkillEntry:
    return catalog.SkillEntry(
        id=str(record["id"]), name=str(record.get("name") or record["id"]), summary=str(record.get("summary") or ""),
        version=str(record["version"]), source=str(record["source"]), repository=str(record.get("repository") or ""),
        ref=str(record.get("ref") or ""), subpaths=tuple(record.get("subpaths") or ()), license=str(record.get("license") or ""),
        custom=True, origin_path=str(record.get("origin_path") or ""))


def all_entries() -> list[catalog.SkillEntry]:
    """目録（ControlDeck が commit を固定したもの）と、利用者が足したもの（state.json の custom）。"""
    custom = [_custom_entry(r) for r in (_read_state().get("custom") or {}).values() if isinstance(r, dict) and r.get("id")]
    return [*catalog.ALL, *custom]


def _base_entry(skill_id: str) -> catalog.SkillEntry:
    found = catalog.BY_ID.get(skill_id)
    if found is not None:
        return found
    record = (_read_state().get("custom") or {}).get(skill_id)
    if not isinstance(record, dict):
        raise SkillError(f"未知のskillです: {skill_id}")
    return _custom_entry(record)


def _candidate_version(base: catalog.SkillEntry, ref: str) -> str:
    return ref[:12] if base.custom else f"{base.version.split('+')[0]}+{ref[:7]}"


def catalog_entry(skill_id: str) -> catalog.SkillEntry:
    return _base_entry(skill_id)


def _entry(skill_id: str) -> catalog.SkillEntry:
    """取り込み・検査・許可の対象。更新の候補（新しい commit）が見つかっていれば、その版を指す。"""
    base = _base_entry(skill_id)
    candidate = (_read_state().get("candidates") or {}).get(skill_id)
    if isinstance(candidate, dict) and candidate.get("ref") and base.source in ("git", "folder"):
        return replace(base, ref=str(candidate["ref"]), version=str(candidate["version"]))
    return base


def _install_dir(skill_id: str, version: str) -> Path:
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._+-]{0,95}", version):
        raise SkillError("skillの版数が不正です")
    return _contained(_versions_root() / skill_id / version)


def has_skill_document(root: Path) -> bool:
    """その配下に SKILL.md が 1 つでもあるか。

    取り込みが空振りしても気付けるようにする。OpenCode は黙って無視するので、
    導入したのに何も起きない、という形の失敗になりやすい。
    """
    return any(root.rglob("SKILL.md"))


def _copy_bundled(entry: catalog.SkillEntry, target: Path) -> None:
    source = catalog.bundled_source(entry.id)
    if not source.is_dir():
        raise SkillError(f"同梱skillが見つかりません: {entry.id}")
    shutil.copytree(source, target, symlinks=True, dirs_exist_ok=True)


def _quarantine_dir(entry: catalog.SkillEntry) -> Path:
    key = entry.ref or entry.version
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._+-]{0,95}", key):
        raise SkillError("skillの版数が不正です")
    return _contained(skills_root() / "quarantine" / entry.id / key)


def _fill_quarantine(entry: catalog.SkillEntry, content: Path) -> None:
    """取り込む。外から取るものは外への出口の関所（fetch.download）だけを通す。git の subprocess は使わない。"""
    if entry.source == "bundled":
        _copy_bundled(entry, content)
        return
    if entry.source == "folder":
        try:
            folder = sources.validate_folder(entry.origin_path, forbidden=skills_root())
            if sources.folder_fingerprint(folder) != entry.ref:
                raise SkillError("フォルダの中身が、確かめたときから変わっています。「更新を確かめる」からやり直してください")
            content.mkdir(parents=True)
            shutil.copytree(folder, content / folder.name, symlinks=True)
        except sources.SourceError as exc:
            raise SkillError(f"フォルダを取り込めません: {exc}") from exc
        except OSError as exc:
            raise SkillError(f"フォルダの写しに失敗しました: {exc}") from exc
        return
    try:
        data = fetch.download(entry.repository, entry.ref)
        fetch.extract(data, content, ref=entry.ref, subpaths=entry.subpaths, need_license=bool(entry.adapter))
    except fetch.FetchError as exc:
        raise SkillError(f"skillの取得に失敗しました: {exc}") from exc
    except OSError as exc:
        raise SkillError(f"skillの展開に失敗しました: {exc}") from exc


def _prepare_adapter(entry: catalog.SkillEntry, target: Path) -> None:
    if not entry.adapter:
        return
    source = target / "skills"
    if not (source / "blender-director" / "SKILL.md").is_file():
        raise SkillError("上流directorが見つかりません")
    upstream = target / "upstream"
    upstream.mkdir()
    source.replace(upstream / "skills")
    adapter = Path(__file__).parent / "adapters" / entry.adapter
    shutil.copytree(adapter, target / "runtime")
    if not has_skill_document(target / "runtime"):
        raise SkillError("実行用adapterがありません")
    (target / "adapter.json").write_text(json.dumps({"adapter": entry.adapter, "version": entry.version,
        "upstream_ref": entry.ref}), encoding="utf-8")


def _cleanup(path: Path) -> None:
    if path.exists():
        try:
            shutil.rmtree(_contained(path))
        except OSError:
            logger.warning("skillの一時directoryを回収できませんでした", exc_info=True)


_SEVERITY_NAME = {"critical": "重大", "high": "高", "medium": "中", "low": "低", "info": "情報"}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _summary(report: scan.Report) -> dict:
    counts: dict[str, int] = {}
    for finding in report.findings:
        counts[finding.severity] = counts.get(finding.severity, 0) + 1
    return {"verdict": report.verdict, "static_verdict": report.verdict, "counts": counts, "layers": ["static"], "scanned_at": _now()}


LAYERS = ("llm", "box", "deep_check")


def _recombine(record: dict) -> dict:
    """record に各層の結果（llm・box・deep_check）を合わせた最終の判定を入れる（合成の規則は scan/combine.py）。"""
    static = str(record.get("static_verdict") or record.get("verdict") or "要確認")
    result = combine.combine(static, list(record.get("findings") or []), str(record.get("tree_sha256") or ""),
                             llm=record.get("llm"), box=record.get("box"), deep=record.get("deep_check"))
    record["combined"] = result
    record["verdict"] = result["verdict"]
    record["layers"] = ["static", *(name for name in ("llm", "box") if record.get(name, {}).get("status") == "done"),
                        *(["deep"] if record.get("deep_check") else [])]
    return record


def _view(record: dict, *, files: bool = False, limit: int = 300) -> dict:
    """API へ返す形。全ファイルの台帳は求められたときだけ。"""
    findings = list(record.get("findings") or [])
    view = {key: value for key, value in record.items() if key not in ("files", "findings")}
    view["findings"] = findings[:limit]
    view["findings_total"] = len(findings)
    view["file_count"] = len(record.get("files") or [])
    if files:
        view["files"] = (record.get("files") or [])[:2000]
    return view


def _read_record(directory: Path) -> dict:
    try:
        raw = json.loads((directory / "record.json").read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise SkillError("取り込み済みの検査結果がありません。先に取り込んでください") from exc
    except (OSError, json.JSONDecodeError) as exc:
        raise SkillError("検査結果を読み込めません") from exc
    return raw if isinstance(raw, dict) else {}


def _frontmatter(content: Path) -> dict:
    """取り込んだ SKILL.md の frontmatter（name・description）。読めなければ空。"""
    import yaml

    for doc in sorted(content.glob("*/SKILL.md"))[:1] or [content / "SKILL.md"]:
        try:
            text = doc.read_text(encoding="utf-8")
            if text.startswith("---"):
                loaded = yaml.safe_load(text.split("---", 2)[1])
                return loaded if isinstance(loaded, dict) else {}
        except (OSError, ValueError, yaml.YAMLError, IndexError):
            return {}
    return {}


def _remember_meta(entry: catalog.SkillEntry, content: Path) -> None:
    """足したスキルは、取り込んで初めて説明が分かる。画面の一覧に出すため、SKILL.md の description を覚える。"""
    meta = _frontmatter(content)
    description = " ".join(str(meta.get("description") or "").split())[:300]
    license_name = str(meta.get("license") or "")[:60]
    state = _read_state()
    custom = dict(state.get("custom") or {})
    record = dict(custom.get(entry.id) or {})
    if not record:
        return
    if description:
        record["summary"] = description
    if license_name and not record.get("license"):
        record["license"] = license_name
    custom[entry.id] = record
    _write_state({**state, "custom": custom})


def _intake(entry: catalog.SkillEntry, by: str) -> dict:
    """隔離の置き場へ取り込み、静的に検査して、結果を record.json に残す（導入はしない）。"""
    qdir = _quarantine_dir(entry)
    qdir.parent.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix=".intake-", dir=qdir.parent))
    try:
        content = work / "content"
        _fill_quarantine(entry, content)
        if not has_skill_document(content):
            raise SkillError("取得した中に SKILL.md がありません")
        report = scan.scan(content, collection=entry.source in ("git", "folder"), name=entry.id)
        if entry.custom:
            _remember_meta(entry, content)
        ordered = sorted(report.findings, key=lambda f: (-scan.ORDER[f.severity], f.file, f.line))
        record = {
            "id": entry.id, "key": qdir.name, "source": entry.source, "repository": entry.repository,
            "ref": entry.ref, "version": entry.version, "status": "pending", "intake_by": by,
            "tree_sha256": report.tree_sha256, "capabilities": report.capabilities,
            "findings": [asdict(f) for f in ordered[:500]], "files": report.files,
            **_summary(report),
        }
        # 同じ中身（同じハッシュ）の取り込み直しは、前に読み取り・試しを終えた結果（LLM・箱・精密検査）と返事を引き継ぐ
        # （LLM の読み取りは分単位。やり直して失うのは無駄で、同じ入力の返事を捨てても何も良くならない）
        try:
            old = _read_record(qdir) if qdir.exists() else {}
        except SkillError:
            old = {}
        if old.get("tree_sha256") == report.tree_sha256:
            for layer in LAYERS:
                if old.get(layer):
                    record[layer] = old[layer]
            for replies in ("replies",):
                if (qdir / replies).is_dir():
                    shutil.copytree(qdir / replies, work / replies)
        _recombine(record)
        (work / "record.json").write_text(json.dumps(record, ensure_ascii=False, indent=1), encoding="utf-8")
        if qdir.exists():
            shutil.rmtree(_contained(qdir))
        work.replace(qdir)
    finally:
        _cleanup(work)
    return record


SCOPES = ("opencode", "cli_box", "assistant", "mcp", "workflow", "external")
DEFAULT_SCOPE = ("opencode", "cli_box", "assistant")      # 設計書 7.2: Workflow と外部クライアントは切


def _grants(scope: list[str] | None, scripts: bool | None, verdict: str) -> dict:
    """許可の範囲。どの担い手に使わせるか・台本も渡すか（既定: 合格なら入・要確認なら切）。実際の渡し分けは段 4。"""
    chosen = list(DEFAULT_SCOPE) if scope is None else list(dict.fromkeys(scope))
    if any(item not in SCOPES for item in chosen):
        raise SkillError(f"担い手は {' / '.join(SCOPES)} から選んでください")
    return {"scope": chosen, "scripts": (verdict == "合格") if scripts is None else bool(scripts)}


def _ensure_assets(entry: catalog.SkillEntry, by: str) -> None:
    """スキルが使う部品（three.js）を置く。無ければ目録が固定した版を 1 回だけ取る（関所経由・sha256 を固定値と照合）。"""
    for name in entry.assets:
        try:
            assets.ensure_pinned(name, by=by or "catalog")
        except assets.AssetError as exc:
            raise SkillError(f"部品（{name}）を置けません: {exc}") from exc


def _approve(entry: catalog.SkillEntry, *, acknowledge: bool, by: str, via: str,
             scope: list[str] | None = None, scripts: bool | None = None) -> dict:
    """隔離の中身を検査し直し、通ったものだけスキルの置き場へ入れる。"""
    _ensure_assets(entry, by)
    qdir = _quarantine_dir(entry)
    record = _read_record(qdir)
    content = qdir / "content"
    if record.get("status") == "approved" or not content.is_dir():
        raise SkillError("この取り込みは許可済みです。もう一度取り込んでください")
    if scan.tree_hash(content) != record.get("tree_sha256"):
        raise SkillError("隔離している間に中身が変わりました。取り込み直してください")
    report = scan.scan(content, collection=entry.source in ("git", "folder"), name=entry.id)
    if report.tree_sha256 != record.get("tree_sha256"):
        raise SkillError("検査した中身と一致しません。取り込み直してください")
    # 静的はいま検査し直した結果、LLM・箱・精密検査は記録した結果（同じハッシュのものだけ）を合わせる
    fresh = dict(record, static_verdict=report.verdict, findings=[asdict(f) for f in report.findings])
    combined = _recombine(fresh)["combined"]
    verdict = combined["verdict"]
    ng = ((_read_state().get("deep_ng") or {}).get(f"{entry.id}:{report.tree_sha256}"))
    if ng or combined["ng_confirmed"]:
        raise SkillError("精密検査でも不合格のため NG が確定しています。この中身は導入できません")
    if verdict == "不合格":
        top = "、".join(dict.fromkeys(f.rule for f in report.findings if f.severity == "critical")) or "LLM・箱の所見"
        raise SkillError(f"検査に通らなかったため導入できません（不合格: {top}）")
    grants = _grants(scope, scripts, verdict)
    # 同梱は ControlDeck のリポジトリの中身（PR の審査を通っている）。ほかは、要確認なら所見を読んだ上での許可が要る。
    if verdict == "要確認" and entry.source != "bundled" and not acknowledge:
        raise SkillError("要確認です。所見を読んで、確かめた上で許可してください（acknowledge）")
    target = _install_dir(entry.id, entry.version)
    target.parent.mkdir(parents=True, exist_ok=True)
    backup = _contained(target.with_name(target.name + ".previous"))
    if backup.exists():
        raise SkillError("前回の復旧用directoryが残っています。上書きせず診断してください")
    state = _read_state()
    installed = dict(state.get("installed") or {})
    previous = installed.get(entry.id) or {}
    staging = Path(tempfile.mkdtemp(prefix=f".{entry.version}.staging-", dir=target.parent))
    try:
        shutil.copytree(content, staging, symlinks=True, dirs_exist_ok=True)
        # 検査した中身がそのまま置かれることを、置く直前にもう一度確かめる。
        if scan.tree_hash(staging) != record.get("tree_sha256"):
            raise SkillError("検査した中身とは違うものになりました。取り込み直してください")
        _prepare_adapter(entry, staging)
        tree_sha256 = scan.tree_hash(staging)
        # 出来上がってから差し替える。途中で失敗したものを OpenCode に読ませない。
        if target.exists():
            target.replace(backup)
        try:
            staging.replace(target)
            installed[entry.id] = {
                "version": entry.version,
                "enabled": bool(previous.get("enabled", True)),
                "installed_at": _now(),
                "source": entry.source, "ref": entry.ref,
                "tree_sha256": tree_sha256,
                "scan": {**_summary(report), "verdict": verdict, "layers": fresh["layers"], "acknowledged": bool(acknowledge)},
                "grants": grants,
                "approved_by": by, "approved_via": via,
            }
            # 更新のとき: 前の版は残し、戻せるようにする（許可は引き継がない。上の grants は今回の許可）
            if previous.get("version") and previous["version"] != entry.version:
                installed[entry.id]["previous"] = {k: v for k, v in previous.items() if k != "previous"}
            elif previous.get("previous"):
                installed[entry.id]["previous"] = previous["previous"]
            base_ref = catalog.BY_ID[entry.id].ref if entry.id in catalog.BY_ID else ""
            if entry.custom or (entry.source == "git" and entry.ref != base_ref):
                installed[entry.id]["user_ref"] = True      # 目録の固定より新しい版を、利用者が許可して入れた
            custom = dict(state.get("custom") or {})
            if entry.id in custom:
                custom[entry.id] = {**custom[entry.id], "ref": entry.ref, "version": entry.version}
            candidates = {k: v for k, v in (state.get("candidates") or {}).items()
                          if k != entry.id or v.get("ref") != entry.ref}
            _write_state({**state, "installed": installed, "custom": custom, "candidates": candidates})
        except Exception:
            if target.exists():
                target.replace(staging)
            if backup.exists():
                backup.replace(target)
            raise
        _cleanup(backup)
        keep = {entry.version, str((installed[entry.id].get("previous") or {}).get("version") or "")}
        for old_dir in target.parent.iterdir():       # 戻せる 1 つ前の版だけ残し、古い版は回収する
            if old_dir.is_dir() and not old_dir.name.startswith(".") and old_dir.name not in keep:
                _cleanup(old_dir)
    finally:
        _cleanup(staging)
    record.update(status="approved", approved_by=by, approved_at=_now(), approved_via=via)
    (qdir / "record.json").write_text(json.dumps(record, ensure_ascii=False, indent=1), encoding="utf-8")
    shutil.rmtree(_contained(content), ignore_errors=True)
    return status(entry.id)


@_mutating
def intake(skill_id: str, *, by: str = "") -> dict:
    """取り込んで検査する。導入はしない。結果は `scan_result` で読む。"""
    return _view(_intake(_entry(skill_id), by))


def deep_scope(entry: catalog.SkillEntry) -> tuple[bool, str]:
    """精密検査（クラウドの CLI へ中身を読ませる）に出してよい出どころか。公開の出どころ（GitHub の公開リポジトリ・commit 固定）だけ。
    同梱（ControlDeck 自身のもの）・手元のフォルダから入れた自作は対象外（未公開のことがあるため。設計書 8.6）。"""
    if entry.source != "git":
        return False, "手元のフォルダ・同梱のスキルは、中身を外へ出さない決まりのため精密検査の対象外です"
    if not entry.repository.startswith("https://github.com/") or not re.fullmatch(r"[0-9a-f]{40}", entry.ref or ""):
        return False, "公開の出どころ（GitHub の公開リポジトリ・commit 固定）のスキルだけが精密検査の対象です"
    return True, ""


def scan_result(skill_id: str, *, files: bool = False) -> dict:
    """隔離の置き場にある検査の結果。中身が残っていれば、いまもハッシュが合うかを添える。"""
    entry = _entry(skill_id)
    qdir = _quarantine_dir(entry)
    record = _read_record(qdir)
    content = qdir / "content"
    view = _view(_recombine(dict(record)), files=files)
    view["content_present"] = content.is_dir()
    view["content_intact"] = bool(content.is_dir() and scan.tree_hash(content) == record.get("tree_sha256"))
    ok, reason = deep_scope(entry)
    view["deep_scope"] = {"ok": ok, "reason": reason}
    view["deep_ng"] = (_read_state().get("deep_ng") or {}).get(f"{entry.id}:{record.get('tree_sha256')}")
    view["license"], view["repository"], view["origin"] = entry.license, entry.repository, entry.source
    installed = (_read_state().get("installed") or {}).get(entry.id) or {}
    view["update_from"] = ({"version": installed.get("version"), "ref": installed.get("ref")}
                           if installed.get("version") and installed.get("version") != entry.version else None)
    view["diff_available"] = bool(view["update_from"] and content.is_dir())
    view["custom"] = entry.custom
    return view


def layer_input(skill_id: str) -> tuple[catalog.SkillEntry, Path, dict]:
    """LLM の読み取り・箱の試し・精密検査が読む中身（隔離の置き場）と記録。ハッシュが合わなければ断る。"""
    entry = _entry(skill_id)
    qdir = _quarantine_dir(entry)
    record = _read_record(qdir)
    content = qdir / "content"
    if not content.is_dir():
        raise SkillError("隔離の中身が残っていません（すでに許可済みか消えました）。もう一度取り込んでください")
    if scan.tree_hash(content) != record.get("tree_sha256"):
        raise SkillError("隔離している間に中身が変わりました。取り込み直してください")
    return entry, content, record


def replies_dir(skill_id: str, layer: str) -> Path:
    """層ごとの返事（LLM の 1 回ごとの返事・精密検査の返事の全文）の置き場。取り込み直しても同じハッシュなら残る。"""
    return _contained(_quarantine_dir(_entry(skill_id)) / "replies" / layer)


@_mutating
def store_layer(skill_id: str, layer: str, data: dict) -> dict:
    """層の結果（llm・box・deep_check）を記録へ書き、合成した判定を更新する。検査した中身のハッシュ（data.tree_sha256）が
    いまの記録と違えば捨てる（取り込み直された後に古い結果を載せない）。"""
    if layer not in LAYERS:
        raise SkillError("未知の検査の層です")
    entry = _entry(skill_id)
    qdir = _quarantine_dir(entry)
    record = _read_record(qdir)
    if data.get("tree_sha256") != record.get("tree_sha256"):
        raise SkillError("検査している間に取り込み直されたため、この結果は捨てました")
    record[layer] = data
    _recombine(record)
    (qdir / "record.json").write_text(json.dumps(record, ensure_ascii=False, indent=1), encoding="utf-8")
    if layer == "deep_check" and data.get("result") == "ng":
        state = _read_state()
        ng = dict(state.get("deep_ng") or {})
        ng[f"{entry.id}:{data['tree_sha256']}"] = data       # 取り込み直しても消えない（NG は確定。別の担い手で押し直させない）
        _write_state({**state, "deep_ng": ng})
    return _view(record)



def deep_ng_record(skill_id: str, tree_sha256: str) -> dict | None:
    return (_read_state().get("deep_ng") or {}).get(f"{_entry(skill_id).id}:{tree_sha256}")


def _mark_invisible(text: str) -> tuple[str, int]:
    """見えない文字を ⟦U+XXXX⟧ の印にして見せる（画面は中身をそのまま見せるが、見えない文字だけ印を付ける）。"""
    out, count = [], 0
    for index, char in enumerate(text):
        code = ord(char)
        if code >= 0xAD and any(test(code) for test, _ in scan.static.INVISIBLE.values()) and not (code == 0xFEFF and index == 0):
            out.append(f"⟦U+{code:04X}⟧")
            count += 1
        else:
            out.append(char)
    return "".join(out), count


_IMAGE_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif", ".webp": "image/webp"}
_VIEW_TEXT_MAX = 200_000
_VIEW_IMAGE_MAX = 400_000


def file_view(skill_id: str, rel: str) -> dict:
    """スキルの 1 ファイルの中身（結果の画面の「中身を読む」）。隔離の中身があればそこから、無ければ導入した実体から。
    文字はそのまま（見えない文字だけ印を付ける）・画像は小さいものだけ返す・バイナリは種類と大きさだけ。"""
    entry = _entry(skill_id)
    qcontent = _quarantine_dir(entry) / "content"
    base = qcontent
    if not base.is_dir():
        record = (_read_state().get("installed") or {}).get(entry.id) or {}
        version = str(record.get("version") or "")
        if not version:
            raise SkillError("中身がありません。先に取り込んでください")
        base = _install_dir(entry.id, version)
    target = base / rel
    try:
        resolved = target.resolve()
    except OSError as exc:
        raise SkillError("ファイルを開けません") from exc
    if not rel or ".." in Path(rel).parts or target.is_symlink() or not resolved.is_relative_to(base.resolve()) or not resolved.is_file():
        raise SkillError("ファイルが見つかりません")
    size = resolved.stat().st_size
    head = resolved.open("rb").read(16)
    kind = scan.static.classify(resolved, head)
    out: dict = {"path": rel, "size": size, "kind": kind}
    if kind == "text":
        data = resolved.read_bytes()[:_VIEW_TEXT_MAX]
        text, invisible = _mark_invisible(data.decode("utf-8", "replace"))
        out.update(text=text, truncated=size > _VIEW_TEXT_MAX, invisible=invisible)
    elif resolved.suffix.lower() in _IMAGE_TYPES and size <= _VIEW_IMAGE_MAX:
        import base64
        out["data_url"] = f"data:{_IMAGE_TYPES[resolved.suffix.lower()]};base64,{base64.b64encode(resolved.read_bytes()).decode()}"
    return out


@_mutating
def approve(skill_id: str, *, acknowledge: bool = False, by: str = "", scope: list[str] | None = None,
            scripts: bool | None = None) -> dict:
    """検査を通った隔離の中身を導入する。不合格は断る。要確認は acknowledge（所見を読んだ上の許可）が要る。
    scope（どの担い手に使わせるか）と scripts（台本も渡すか）は許可の記録に残す。"""
    return _approve(_entry(skill_id), acknowledge=acknowledge, by=by, via="user", scope=scope, scripts=scripts)


@_mutating
def install(skill_id: str, *, by: str = "") -> dict:
    """目録のスキルを、取り込み → 検査 → 導入まで通す。すでに入っていれば、その版を入れ直す（修復を兼ねる）。

    目録（ControlDeck が commit を固定して審査したもの）の導入ボタンはここ。不合格は断る。
    要確認は目録の固定を許可とみなして進める（画面で所見を読ませる許可は段 2 で付ける。段 1 では導入済みの
    blender-skills の入れ直しを止めないため）。利用者が足す URL・フォルダ（段 3）はこの道を使わず `approve` を通す。
    """
    entry = _base_entry(skill_id)
    if entry.custom:
        raise SkillError("足したスキルは、検査結果の画面で所見を読んで許可してください")
    _intake(entry, by)
    return _approve(entry, acknowledge=True, by=by, via="catalog")


def integrity(skill_id: str) -> str:
    """導入した中身が、導入のときのハッシュと合うか。ok / mismatch / unrecorded（記録が無い旧い導入）/ missing（実体が無い）。"""
    entry = _entry(skill_id)
    record = (_read_state().get("installed") or {}).get(entry.id) or {}
    version = str(record.get("version") or "")
    path = _install_dir(entry.id, version) if version else None
    if not path or not path.is_dir():
        return "missing"
    expected = str(record.get("tree_sha256") or "")
    if not expected:
        return "unrecorded"
    return "ok" if scan.tree_hash(path) == expected else "mismatch"


@_mutating
def _auto_disable(skill_id: str, reason: str) -> None:
    state = _read_state()
    installed = dict(state.get("installed") or {})
    record = dict(installed.get(skill_id) or {})
    if not record or not record.get("enabled"):
        return
    record.update(enabled=False, disabled_reason=reason, disabled_at=_now())
    installed[skill_id] = record
    _write_state({**state, "installed": installed})
    logger.error("skillの中身が導入時と違うため無効にしました: %s（%s）", skill_id, reason)
    if reason == "integrity":
        from app.skills import watch

        try:
            watch.note_integrity(skill_id)       # 知らせ・監査 skill.block（段 7）
        except Exception:  # noqa: BLE001
            logger.exception("自動無効の検知を記録できませんでした")


def kill_switch() -> dict:
    """「外から入れたスキルを全部止める」スイッチ（同梱は止めない）。"""
    raw = _read_state().get("kill_switch")
    return {"on": bool(raw.get("on")), "at": str(raw.get("at") or ""), "by": str(raw.get("by") or "")} if isinstance(raw, dict) else {"on": False, "at": "", "by": ""}


@_mutating
def set_kill_switch(on: bool, by: str = "") -> dict:
    state = _read_state()
    _write_state({**state, "kill_switch": {"on": bool(on), "at": _now(), "by": by}})
    return kill_switch()


@_mutating
def set_enabled(skill_id: str, enabled: bool) -> dict:
    """有効・無効を切り替える。ファイルは消さない。"""
    entry = _entry(skill_id)
    state = _read_state()
    installed = dict(state.get("installed") or {})
    if entry.id not in installed:
        raise SkillError("導入されていないskillです")
    record = dict(installed[entry.id])
    if enabled and integrity(entry.id) == "mismatch":
        raise SkillError("中身が導入したときと変わっているため有効にできません。入れ直してください")
    record["enabled"] = bool(enabled)
    if enabled:
        record.pop("disabled_reason", None)
        record.pop("disabled_at", None)
    installed[entry.id] = record
    state["installed"] = installed
    _write_state(state)
    return status(entry.id)


@_mutating
def remove(skill_id: str) -> dict:
    """消す。実体も記録も残さない。"""
    entry = _entry(skill_id)
    before = status(entry.id)
    target = _contained(_versions_root() / entry.id)
    state = _read_state()
    installed = dict(state.get("installed") or {})
    installed.pop(entry.id, None)
    state["installed"] = installed
    state["custom"] = {k: v for k, v in (state.get("custom") or {}).items() if k != entry.id}      # 足したスキルは一覧からも消す
    state["candidates"] = {k: v for k, v in (state.get("candidates") or {}).items() if k != entry.id}
    _write_state(state)
    if target.exists():
        shutil.rmtree(target)
    quarantine = _contained(skills_root() / "quarantine" / entry.id)
    if quarantine.exists():
        shutil.rmtree(quarantine)
    delivered = _contained(skills_root() / "delivered" / entry.id)
    if delivered.exists():
        shutil.rmtree(delivered)
    if entry.overlay:
        views.remove(entry.id)
    if entry.custom:        # 足したスキルは一覧からも消える
        return {**before, "installed": False, "enabled": False, "effective": False}
    return status(entry.id)

def status(skill_id: str) -> dict:
    entry = _entry(skill_id)
    record = (_read_state().get("installed") or {}).get(entry.id) or {}
    installed_version = str(record.get("version") or "")
    path = _install_dir(entry.id, installed_version) if installed_version else None
    present = bool(path and path.is_dir())
    readiness = _readiness(entry, path if present else None)
    check = integrity(entry.id) if present else "missing"
    candidate = (_read_state().get("candidates") or {}).get(entry.id) or None
    previous = record.get("previous") or None
    return {
        "custom": entry.custom,
        "origin_path": entry.origin_path,
        "subpaths": list(entry.subpaths),
        "installed_ref": str(record.get("ref") or ""),
        "candidate": ({"ref": candidate["ref"], "version": candidate["version"], "checked_at": candidate.get("checked_at", "")}
                      if candidate else None),
        "previous": ({"version": previous.get("version"), "ref": previous.get("ref")} if previous else None),
        "assets": [assets.status(name) for name in entry.assets],
        "id": entry.id,
        "name": entry.name,
        "summary": entry.summary,
        "source": entry.source,
        "requires": entry.requires,
        "license": entry.license,
        "repository": entry.repository,
        "available_version": entry.version,
        "installed_version": installed_version if present else "",
        "installed": present,
        "enabled": present and bool(record.get("enabled")),
        "update_available": present and (bool(candidate) or (not record.get("user_ref") and installed_version != entry.version)),
        "installed_at": str(record.get("installed_at") or ""),
        "execution": readiness,
        "integrity": check,
        "tree_sha256": str(record.get("tree_sha256") or ""),
        "scan": record.get("scan") or {},
        "approved_by": str(record.get("approved_by") or ""),
        "grants": record.get("grants") or {},
        "egress_candidates": _candidates(entry.id) if present else [],
        "disabled_reason": str(record.get("disabled_reason") or ""),
        "effective": present and bool(record.get("enabled")) and readiness["state"] == "ready" and check != "mismatch",
    }


def _candidates(skill_id: str) -> list[str]:
    from app.skills import watch

    return watch.candidate_hosts(skill_id)


def _readiness(entry: catalog.SkillEntry, path: Path | None) -> dict[str, object]:
    from app.skills import execution
    if path and entry.adapter and not (path / "runtime" / "blender-director" / "SKILL.md").is_file():
        return {"state": "update_required", "message": "旧版の実行手順はBlenderMCP向けです。対応版へ更新してください。"}
    if path and entry.assets:
        for name in entry.assets:
            check = assets.integrity(name)
            if check != "ok":
                return {"state": "asset_" + check, "message": "部品（three.js）が置かれていないか、書き換わっています。導入し直すか、部品の更新・戻すで直してください。"}
    return execution.check(entry)


def list_skills() -> list[dict]:
    return [status(entry.id) for entry in all_entries()]


def enabled_paths(agent: str = "opencode", only: set[str] | None = None) -> list[str]:
    """担い手へ渡すスキルの置き場（OpenCode の `skills.paths` など）。

    有効・実体あり・ハッシュが合う・許可の範囲にその担い手がある、ものだけ。台本を渡さない許可のスキルは
    台本を除いた写しの置き場になる（skills/delivery.py）。"""
    from app.skills import delivery

    return delivery.paths(agent, only)


@_mutating
def set_grants(skill_id: str, *, scope: list[str] | None = None, scripts: bool | None = None,
               egress: list[str] | None = None, opencode_scripts: bool | None = None) -> dict:
    """導入済みスキルの許可の範囲（担い手・台本も渡すか）を変える。検査はやり直さない（範囲を狭める・広げるだけ）。
    台本を渡す許可は、検査の判定が不合格のものには付けられない。"""
    entry = _entry(skill_id)
    state = _read_state()
    installed = dict(state.get("installed") or {})
    if entry.id not in installed:
        raise SkillError("導入されていないskillです")
    record = dict(installed[entry.id])
    current = dict(record.get("grants") or {"scope": list(DEFAULT_SCOPE), "scripts": True})
    chosen = list(current.get("scope") or []) if scope is None else list(dict.fromkeys(scope))
    if any(item not in SCOPES for item in chosen):
        raise SkillError(f"担い手は {' / '.join(SCOPES)} から選んでください")
    if scripts and (record.get("scan") or {}).get("verdict") == "不合格":
        raise SkillError("不合格の検査結果のスキルには台本を渡せません")
    record["grants"] = {"scope": chosen, "scripts": bool(current.get("scripts")) if scripts is None else bool(scripts)}
    # OpenCode の箱は外へ直接出られるため、台本はこの印があるときだけ渡す（既定は無し＝台本なし）
    if (current.get("opencode_scripts") if opencode_scripts is None else opencode_scripts):
        record["grants"]["opencode_scripts"] = True
    from app.skills import watch

    hosts = list(current.get("egress") or []) if egress is None else watch.clean_hosts(egress)     # 外への通信の許可（既定は何も足さない）
    if hosts:
        record["grants"]["egress"] = hosts
    installed[entry.id] = record
    _write_state({**state, "installed": installed})
    return status(entry.id)


# ---------------------------------------------------------------- 出どころを広げる（段 3）
@_mutating
def add_custom(*, source: str, repository: str = "", ref: str = "", path: str = "", ref_name: str = "",
               origin_path: str = "", by: str = "") -> dict:
    """利用者が足すスキルを一覧へ載せる（取り込み・導入はしない）。GitHub は commit（40 桁）に固定した後の値だけを受ける。
    いずれも、取り込み → 3 つの検査 → 画面 → 許可（approve）の道を通る。目録の導入ボタンの道（install）は使えない。"""
    try:
        if source == "git":
            fetch.github_slug(repository)
            if not re.fullmatch(r"[0-9a-f]{40}", ref) or not path.strip("/") or ".." in path.split("/"):
                raise SkillError("commit（40 桁）とフォルダの道が要ります")
            clean = path.strip("/")
            name = sources.display_name(clean)
            record_ref, version, origin = ref, ref[:12], ""
            subpaths: tuple[str, ...] = (clean,)
        elif source == "folder":
            folder = sources.validate_folder(origin_path, forbidden=skills_root())
            name, subpaths = folder.name, ()
            record_ref = version = sources.folder_fingerprint(folder)
            origin, repository = str(folder), ""
        else:
            raise SkillError("出どころは github か folder です")
        skill_id = sources.skill_slug(name)
    except (fetch.FetchError, sources.SourceError) as exc:
        raise SkillError(str(exc)) from exc
    if skill_id in catalog.BY_ID:
        base = catalog.BY_ID[skill_id]
        if source == "git" and base.repository == repository and subpaths == base.subpaths:
            raise SkillError(f"目録にあります（{base.name}）。一覧の「検査して導入」から入れてください")
        raise SkillError(f"{skill_id} は目録のスキルの名前です。別の名前のフォルダで取り込んでください")
    state = _read_state()
    custom = dict(state.get("custom") or {})
    existing = custom.get(skill_id)
    same = existing and existing.get("source") == source and existing.get("repository") == repository \
        and tuple(existing.get("subpaths") or ()) == subpaths and existing.get("origin_path") == origin
    if existing and not same:
        raise SkillError(f"同じ名前（{skill_id}）の別の出どころのスキルがあります。先にそちらを削除してください")
    if existing and (state.get("installed") or {}).get(skill_id):
        raise SkillError("導入済みです。「更新を確かめる」から新しい版を取ってください")
    custom[skill_id] = {
        **(existing or {}), "id": skill_id, "name": name, "source": source, "repository": repository, "subpaths": list(subpaths),
        "origin_path": origin, "ref": record_ref, "version": version, "ref_name": ref_name,
        "summary": (existing or {}).get("summary") or "（取り込むと説明が出ます）", "added_by": by, "added_at": _now(),
    }
    _write_state({**state, "custom": custom})
    return status(skill_id)


@_mutating
def _set_candidate(skill_id: str, ref: str | None) -> dict:
    base = _base_entry(skill_id)
    state = _read_state()
    candidates = dict(state.get("candidates") or {})
    if ref is None:
        candidates.pop(skill_id, None)
    else:
        candidates[skill_id] = {"ref": ref, "version": ref if base.source == "folder" else _candidate_version(base, ref),
                                "checked_at": _now()}
    _write_state({**state, "candidates": candidates})
    return status(skill_id)


def check_update(skill_id: str) -> dict:
    """導入済みの外のスキルに、新しい版（GitHub の新しい commit・手元のフォルダの変更）があるか確かめる。見つかっても入れ替えない
    （候補として覚えるだけ。取り込み・差分・再検査・許可は利用者が押して進める）。外へ出るのは GitHub の API の読み取りだけ。"""
    base = _base_entry(skill_id)
    installed = (_read_state().get("installed") or {}).get(skill_id)
    if base.source not in ("git", "folder"):
        return {"id": skill_id, "state": "not_applicable", "message": "同梱のスキルは AONEXIS の更新で変わります"}
    if not installed:
        return {"id": skill_id, "state": "not_installed", "message": "導入していません"}
    try:
        if base.source == "folder":
            latest = sources.folder_fingerprint(sources.validate_folder(base.origin_path, forbidden=skills_root()))
        else:
            ref_name = str(((_read_state().get("custom") or {}).get(skill_id) or {}).get("ref_name") or "")
            latest = sources.latest_commit(base.repository, ref_name)
    except sources.SourceError as exc:
        return {"id": skill_id, "state": "error", "message": str(exc)}
    if latest == installed.get("ref"):
        _set_candidate(skill_id, None)
        return {"id": skill_id, "state": "current", "message": "最新です"}
    result = _set_candidate(skill_id, latest)
    return {"id": skill_id, "state": "update", "message": "新しい版があります", "candidate": result["candidate"]}


def check_updates() -> list[dict]:
    return [check_update(entry.id) for entry in all_entries()
            if entry.source in ("git", "folder") and (_read_state().get("installed") or {}).get(entry.id)]


_DIFF_FILES = 40
_DIFF_LINES = 120
_DIFF_TEXT_MAX = 200_000


def _ledger(root: Path) -> dict[str, dict]:
    """全ファイルの {相対パス: 種類・大きさ・ハッシュ}。symlink は先へ降りず、向き先をハッシュの代わりにする。"""
    out: dict[str, dict] = {}
    for current, dirs, names in os.walk(root, followlinks=False):
        dirs.sort()
        for name in sorted(names):
            path = Path(current) / name
            rel = path.relative_to(root).as_posix()
            if path.is_symlink():
                out[rel] = {"kind": "symlink", "size": 0, "sha": "link:" + os.readlink(path)}
                continue
            digest = hashlib.sha256()
            with path.open("rb") as handle:
                head = handle.read(16)
                digest.update(head)
                for chunk in iter(lambda: handle.read(1 << 20), b""):
                    digest.update(chunk)
            out[rel] = {"kind": scan.static.classify(path, head), "size": path.stat().st_size, "sha": digest.hexdigest()}
    return out


def _read_lines(path: Path) -> list[str]:
    data = path.read_bytes()[:_DIFF_TEXT_MAX]
    return data.decode("utf-8", "replace").splitlines()


def diff(skill_id: str) -> dict:
    """導入済みの版と、取り込んだ新しい版（隔離の中身）の差分。足した・消した・変わったファイルと、変わった行（文字のファイル）。"""
    entry = _entry(skill_id)
    installed = (_read_state().get("installed") or {}).get(entry.id) or {}
    version = str(installed.get("version") or "")
    if not version:
        raise SkillError("導入済みの版がありません。差分は更新のときに出ます")
    content = _quarantine_dir(entry) / "content"
    if not content.is_dir():
        raise SkillError("新しい版が隔離にありません。先に取り込んでください")
    old_root = _install_dir(entry.id, version)
    if entry.adapter:
        old_root = old_root / "upstream"      # adapter は上流の中身を upstream/ へ置く
    if not old_root.is_dir():
        raise SkillError("導入済みの版の実体がありません")
    before, after = _ledger(old_root), _ledger(content)
    added = [{"path": p, **{k: after[p][k] for k in ("kind", "size")}} for p in after if p not in before]
    removed = [{"path": p, **{k: before[p][k] for k in ("kind", "size")}} for p in before if p not in after]
    changed, shown = [], 0
    for rel in (p for p in after if p in before and after[p]["sha"] != before[p]["sha"]):
        item = {"path": rel, "kind": after[rel]["kind"], "size_before": before[rel]["size"], "size_after": after[rel]["size"],
                "added_lines": 0, "removed_lines": 0, "hunks": None}
        if after[rel]["kind"] == "text" == before[rel]["kind"]:
            old_lines, new_lines = _read_lines(old_root / rel), _read_lines(content / rel)
            rows = [r for r in difflib.unified_diff(old_lines, new_lines, lineterm="", n=1)][2:]
            item["added_lines"] = sum(1 for r in rows if r.startswith("+"))
            item["removed_lines"] = sum(1 for r in rows if r.startswith("-"))
            if shown < _DIFF_FILES:
                item["hunks"], item["truncated"] = rows[:_DIFF_LINES], len(rows) > _DIFF_LINES
                shown += 1
        changed.append(item)
    for entry_rows in (added,):
        for item in entry_rows:       # 足した文字のファイルは、先頭の数行を見せる（全部は「中身を読む」で）
            if item["kind"] == "text" and item["size"] <= _DIFF_TEXT_MAX and shown < _DIFF_FILES:
                item["head"] = _read_lines(content / item["path"])[:20]
                shown += 1
    return {"from": {"version": version, "ref": installed.get("ref")}, "to": {"version": entry.version, "ref": entry.ref},
            "added": added, "removed": removed, "changed": changed,
            "unchanged": sum(1 for p in after if p in before and after[p]["sha"] == before[p]["sha"]),
            "changed_paths": sorted([i["path"] for i in added] + [i["path"] for i in changed])}


@_mutating
def rollback(skill_id: str) -> dict:
    """前の版へ戻す（更新で置き換えた 1 つ前の版が残っていて、ハッシュが合うときだけ）。戻す前の版が「前の版」になる。"""
    entry = _entry(skill_id)
    state = _read_state()
    installed = dict(state.get("installed") or {})
    current = dict(installed.get(entry.id) or {})
    previous = current.get("previous")
    if not previous or not previous.get("version"):
        raise SkillError("戻せる前の版がありません")
    path = _install_dir(entry.id, str(previous["version"]))
    if not path.is_dir() or scan.tree_hash(path) != previous.get("tree_sha256"):
        raise SkillError("前の版の実体が無いか、書き換わっているため戻せません")
    restored = {**previous, "enabled": bool(current.get("enabled", True)), "previous": {k: v for k, v in current.items() if k != "previous"},
                "rolled_back_at": _now()}
    installed[entry.id] = restored
    custom = dict(state.get("custom") or {})
    if entry.id in custom:
        custom[entry.id] = {**custom[entry.id], "ref": restored.get("ref"), "version": restored["version"]}
    _write_state({**state, "installed": installed, "custom": custom})
    return status(entry.id)
