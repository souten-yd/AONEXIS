"""入れ替え。支度（prepare）は動いている間に、入れ替えそのものは次の起動の最初（at_startup。DB を開く前）に行う。

置き場（どれも data と同じディスク。Project Lab の分は、その置き場の中の .aonexis-standby）:
  next/   これから置く物（支度で写しから作り、SHA-256 と quick_check を確かめた物）
  kept/<時刻>/  退けた物。消すのは人だけ
  swap.json     どこまで進んだか

進み方は 1 通り: ready →（起動）→ moving → started →（起動の終わり）→ 済み。
- ready    支度ができた。ここまでに落ちたら入れ替えない（arm が ready を armed にして初めて進む）
- armed・moving  起動したら、必ず最後まで置く（名前の変更だけ。1 つずつ、済んだかが置き場から分かる）
- started  置き終わり、初めての起動の途中。ここで落ちたら、必ず元へ戻す（新しい中身で起動できないかもしれない）
- returning  元へ戻す途中。起動したら、必ず最後まで戻す
設計では「置いてから起動し直す」だったが、開いたままの SQLite を動かすと書きかけ（-wal）を失うので、起動の最初にだけ動かす形にした。
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import sqlite3
import time
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from typing import Any

from app.config import codedev_dir, data_dir
from app.jsonfile import write_json
from app.security import keystore
from app.standby import manifest, role

logger = logging.getLogger("control_deck.standby")

BORROWERS = "addon-lending/borrowers.json"
PERMITS = "standby/permits.json"
EXTRA = ("standby.json", "secret-previous.key", BORROWERS, PERMITS)        # 写しに無いが、支度で作って一緒に置く物


def _journal() -> Path:
    return data_dir() / "standby" / "swap.json"


def _result() -> Path:
    return data_dir() / "standby" / "last-swap.json"


def _sync(*folders: Path) -> None:
    for folder in folders:
        descriptor = os.open(folder, os.O_RDONLY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)


def _write(state: dict[str, Any]) -> None:
    write_json(_journal(), state, indent=None, make_parents=True)
    _sync(_journal().parent)


def state() -> dict[str, Any]:
    return keystore.read_json(_journal())


def last() -> dict[str, Any]:
    """最後の入れ替えの結果（画面に出す）。"""
    return keystore.read_json(_result())


def _hold(path: str, *parts: str) -> Path:
    """入れ替える物・退けた物の置き場。Project Lab の物は、同じディスクの中で名前を変えられるよう、その置き場の中。"""
    if path.startswith(manifest.PROJECTS):
        return (codedev_dir() / manifest.HOLD).joinpath(*parts) / path.partition("/")[2]
    return (data_dir() / "standby").joinpath(*parts) / path


# ---------------------------------------------------------------- 支度（動いている間）
def prepare(copy: Any, *, epoch: int, say: Callable[[str], None], actor: int, move: bool = False) -> None:
    """使える写しから next/ を作り、確かめる。いまのデータには触らない。actor はこの交代を押した利用者。

    move=True は写しを使い切る（戻すとき。同じ中身を 2 つ置かない）。ほかの世代と同じ実体のファイルは、写し取って残す。"""
    from app.addons.lending import LendError as StandbyError
    from app.standby.incoming import check_db, verify
    from app.standby.snapshot import need_free

    discard()
    _need_same_disk()
    need_free(data_dir(), 0 if move else int(copy.head.get("bytes") or 0))
    items = list(copy.items())
    if not any(item.path == manifest.MAIN_DB for item in items):
        raise StandbyError(409, "copy_broken", "写しに本体の DB がありません")
    for number, item in enumerate(items):
        if number % 200 == 0:
            say(f"写しを確かめて並べています（{number * 100 // len(items)}%）")
        target = _hold(item.path, "next")
        if item.path.endswith("/"):
            target.mkdir(parents=True, exist_ok=True, mode=0o700)
            continue
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        source = copy.file(item.path)
        if move and source.stat().st_nlink == 1:
            os.replace(source, target)
        else:
            shutil.copyfile(source, target)
        verify(target, item)
        os.chmod(target, item.mode)
        os.utime(target, (item.mtime, item.mtime))
        if manifest.classify(item.path).kind == "db":          # type: ignore[union-attr] - 写しは一覧の道だけを持つ
            check_db(target)
    say("鍵と許可を引き継いでいます")
    _keys(copy)
    again = _rebind(actor)
    mine, projects = role.load(), bool(copy.head.get("projects", True))
    write_json(_hold("standby.json", "next"), {**mine, "role": "active", "epoch": epoch, "home": copy.head.get("home") or "", "shared_until": time.time(),
                                               "projects_at": None if projects else _projects_at(copy.head, mine["instance_id"])})
    os.sync()
    if move:
        shutil.rmtree(copy.folder, ignore_errors=True)
    _write({"step": "ready", "epoch": epoch, "at": time.time(), "from": copy.head.get("name"), "made_at": copy.head.get("made_at"), "shared_until": mine["shared_until"], "projects": projects, "again": again})


def _projects_at(head: dict[str, Any], mine: str) -> dict[str, Any] | None:
    """写しに入っていないプロジェクトがある機械。送った機械にも無ければ、その機械が言う所。この機械なら None。"""
    where = head.get("projects_at") or {"id": head.get("instance_id") or "", "name": head.get("name") or "相手の機械"}
    return None if where["id"] == mine else where


def _need_same_disk() -> None:
    from app.addons.lending import LendError as StandbyError

    disk = role.root().stat().st_dev
    if manifest.main_db().parent.stat().st_dev != disk:
        raise StandbyError(409, "other_disk", "本体の DB がデータのフォルダと別のディスクにあるので、入れ替えられません")


def peer_key() -> Path:
    return data_dir() / "standby" / "peer.key"


def _keys(copy: Any) -> None:
    """写しを開く鍵を次の鍵にし、いまの鍵は復号だけに残す。"""
    from app.addons.lending import LendError as StandbyError
    from app.security import crypto

    mine = crypto.current_key()
    key = next((key for key in (mine, peer_key().read_bytes().strip() if peer_key().exists() else b"") if key and crypto.key_id(key) == copy.head.get("key")), None)
    if key is None:
        raise StandbyError(409, "key_missing", "この写しを開く鍵がありません。司令塔からもう一度写してください")
    if key != mine:
        previous = data_dir() / crypto.PREVIOUS_KEYS
        older = previous.read_bytes().split() if previous.exists() else []
        _put(_hold(manifest.KEY, "next"), key)
        _put(_hold(crypto.PREVIOUS_KEYS, "next"), b"\n".join(dict.fromkeys([mine, *older])) + b"\n")


def _put(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600), "wb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())


def _read(path: Path, sql: str, options: str = "") -> list[tuple[Any, ...]]:
    with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro{options}", uri=True)) as db:
        return db.execute(sql).fetchall()


def _people(path: Path, options: str = "") -> tuple[dict[int, str], set[str]]:
    """その DB の利用者（番号 → 名前）と、有効で settings.manage を持つ人の名前。"""
    names, managers = {}, set()
    for user_id, name, active, allowed in _read(path, "SELECT users.id, username, is_active, permissions_json FROM users LEFT JOIN roles ON roles.id = role_id", options):
        names[int(user_id)] = str(name)
        if active and "settings.manage" in json.loads(allowed or "[]"):
            managers.add(str(name))
    return names, managers


def _rebind(actor: int) -> list[dict[str, str]]:
    """この機械で出した許可の「許可した人」を、次の DB の同じ名前の利用者へ付け替える。どちらの DB でも有効な管理者でなければ 0（止まったまま。
    こちらで止めた人の許可を、同じ名前の別の人で生き返らせない）。

    司令塔への許可（PERMITS）が 0 になると、戻った司令塔の頼みを全部断り、司令塔はこの機械が表になったことを知れず、2 台とも表のままになる。
    そのときは、交代を押した人（いまの DB で有効な管理者）が改めて認めた物として、次の DB の管理者へ付ける。付けた分を返す（起動の後に監査へ残す）。"""
    here, ours = _people(manifest.main_db())
    there, theirs = _people(_hold(manifest.MAIN_DB, "next"), "&immutable=1")      # 横に -wal を作らせない
    numbers = {name: user_id for user_id, name in there.items() if name in theirs}
    presser = here.get(actor, "") if here.get(actor) in ours else ""
    again = []
    for path in (BORROWERS, PERMITS):
        raw = keystore.read_json(data_dir() / path)
        for row in (row for rows in raw.values() for row in rows if "approved_by" in row and row.get("state") != "pending"):
            name = here.get(row["approved_by"] or 0, "")
            row["approved_by"] = numbers.get(name, 0) if name in ours else 0
            if path == PERMITS and not row["approved_by"] and presser and numbers:
                owner = presser if presser in numbers else min(numbers, key=lambda each: numbers[each])
                row.update(approved_by=numbers[owner], approved_at=time.time())
                again.append({"id": str(row["id"]), "by": presser, "owner": owner})
        if raw:
            write_json(_hold(path, "next"), raw, indent=None, make_parents=True)
    return again


def arm() -> None:
    """ここから先は、落ちても起動したときに必ず入れ替わる。"""
    held = state()
    if held.get("step") != "ready":
        raise RuntimeError("入れ替えの支度ができていません")
    _write({**held, "step": "armed"})


def discard() -> None:
    """支度を捨てる（始めた入れ替えは捨てられない）。"""
    if state().get("step") not in (None, "ready"):
        raise RuntimeError("入れ替えの途中です")
    _journal().unlink(missing_ok=True)
    for path in ("", manifest.PROJECTS):
        shutil.rmtree(_hold(path, "next"), ignore_errors=True)


# ---------------------------------------------------------------- 入れ替え（起動の最初。DB を開く前）
def _entries(projects: bool) -> list[dict[str, Any]]:
    """置く物・退ける物。写す物の行に当たる、いまある物と次の物の全部。プロジェクトの入っていない写しなら、この機械のプロジェクトには触らない。"""
    found: dict[str, dict[str, Any]] = {}

    def add(path: str, kind: str) -> None:
        found[path] = {"path": path, "db": kind == "db", "next": _hold(path, "next").exists()}

    for rule in manifest.RULES:
        if not projects and rule.path in manifest.PROJECT_PATHS:
            continue
        if rule.path == manifest.PROJECTS:
            for folder in (codedev_dir(), codedev_dir() / manifest.HOLD / "next"):
                for child in sorted(folder.iterdir()) if folder.is_dir() else ():
                    replaced = _hold(f"{manifest.PROJECTS}/{child.name}", "next").exists()
                    if child.name != manifest.HOLD and (replaced or not child.is_symlink()):      # リンクは写らないので、そのまま残す
                        add(f"{manifest.PROJECTS}/{child.name}", "files")
        elif rule.copied or rule.kind == "aside":
            for path, _ in manifest.matches(rule):
                add(path, rule.kind)
            staged = data_dir() / "standby" / "next"
            for file in sorted(staged.glob(rule.path)):
                path = file.relative_to(staged).as_posix()
                if manifest.classify(path) is rule:
                    add(path, rule.kind)
    for path in (manifest.KEY, *EXTRA):
        if _hold(path, "next").exists():
            add(path, "files")
    return list(found.values())


def _move(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.rename(source, target)
    _sync(source.parent, target.parent)


def _side(path: Path, side: str) -> Path:
    return path.with_name(path.name + side)


def _set_aside(source: Path, target: Path, db: bool) -> None:
    """source を target へ退ける。SQLite は書きかけ（-wal）も一緒に。本体を最後に動かすので、途中で止まっても続きが分かる。

    -wal・-shm は、行き先に残りがあっても置き換える。置いていくと、次に来る DB が、よその書きかけを自分の物として読む。"""
    for side in manifest.SIDES if db else ():
        if os.path.lexists(_side(source, side)):
            _move(_side(source, side), _side(target, side))
    if os.path.lexists(source) and not os.path.lexists(target):
        _move(source, target)


def _forward(held: dict[str, Any]) -> None:
    for entry in held["entries"]:
        path, live = entry["path"], manifest.place(entry["path"])
        staged = _hold(path, "next")
        if entry["next"] and not staged.exists():              # もう置いた
            continue
        _set_aside(live, _hold(path, "kept", held["name"]), entry["db"])
        if entry["next"]:
            _move(staged, live)


def _back(held: dict[str, Any]) -> None:
    for entry in reversed(held["entries"]):
        path, live = entry["path"], manifest.place(entry["path"])
        staged, kept = _hold(path, "next"), _hold(path, "kept", held["name"])
        if entry["next"] and not staged.exists():              # 置いた物を下げる
            _set_aside(live, staged, entry["db"])
        elif not entry["next"] and os.path.lexists(kept):      # 初めての起動で、新しく作られた物を下げる
            _set_aside(live, _hold(path, "next", ".new"), entry["db"])
        if os.path.lexists(kept):
            _set_aside(kept, live, entry["db"])


def at_startup() -> None:
    """起動の最初に 1 回。入れ替えの途中なら、決まった方へ最後まで進める。"""
    if not (data_dir() / "standby").exists():                  # 控えを使っていない
        return
    held = state()
    step = held.get("step")
    if step in (None, "ready"):                                # 押し切る前に落ちた。いまのデータのまま
        if any(_hold(path, "next").exists() for path in ("", manifest.PROJECTS)):
            logger.warning("入れ替えの支度の途中で止まっていました。いまのデータのまま起動します")
            discard()
        return
    try:
        if step in ("armed", "moving"):
            if step == "armed":
                held = {**held, "step": "moving", "name": time.strftime("%Y%m%d-%H%M%S"), "entries": _entries(held.get("projects", True))}
                _write(held)
            _forward(held)
            _write({**held, "step": "started"})
            logger.warning("写しへ入れ替えました（元のデータは standby/kept/%s）", held["name"])
            return
        reason = "新しいデータでの最初の起動が終わる前に止まった"
    except OSError as exc:
        logger.exception("写しへ入れ替えられません。元へ戻します")
        reason = f"ファイルを動かせなかった（{type(exc).__name__}）"
    held = {**held, "step": "returning", "reason": held.get("reason") or reason}
    _write(held)
    _back(held)
    _finish({"result": "returned", "reason": held["reason"], "at": time.time()})
    logger.error("入れ替えを取り消し、元のデータへ戻しました: %s", held["reason"])


def _finish(result: dict[str, Any]) -> None:
    write_json(_result(), result)
    _journal().unlink(missing_ok=True)
    _sync(_journal().parent)
    for path in ("", manifest.PROJECTS):
        shutil.rmtree(_hold(path, "next"), ignore_errors=True)


def started() -> None:
    """起動が終わった。新しいデータで動くことが分かったので、入れ替えを終える。"""
    held = state()
    if held.get("step") != "started":
        return
    kept = _hold("", "kept", held["name"])
    kept.mkdir(parents=True, exist_ok=True, mode=0o700)
    write_json(kept / "kept.json", {"at": time.time(), "from": held.get("from"), "shared_until": held.get("shared_until")})
    _finish({"result": "done", "epoch": held["epoch"], "at": time.time(), "kept": held["name"]})
    _record_again(held)
    _carry(held)
    _carry_board(held)


BOARD_OUTBOX = "board/outbox.sqlite3"


def _carry_board(held: dict[str, Any]) -> None:
    """この機械が控えの間に貯めた、掲示板の未送信を新しい送り箱へ足す。入れ替えは送り箱ごと置き換えるので、足さないと退けた箱に残ったまま届かない。

    同じ uid は足さない。失敗しても先へ進む（退けた箱は消さないので、後からでも足せる）。"""
    try:
        from app.board import outbox

        moved = outbox.adopt(_hold(BOARD_OUTBOX, "kept", held["name"]))
        if moved:
            logger.warning("控えの間に貯めた掲示板の未送信 %d 件を、新しい送り箱へ足しました", moved)
    except Exception:  # noqa: BLE001
        logger.exception("前の送り箱の未送信を足せませんでした")


def _record_again(held: dict[str, Any]) -> None:
    """押した人が改めて認めた許可を、新しい DB の監査に残す（入れ替える前の DB に書くと、退けた方に残って見えない）。"""
    from app.audit import service as audit
    from app.database import SessionLocal

    for row in held.get("again") or []:
        with SessionLocal() as db:
            audit.record(db, "standby.permit.renewed", resource_type="standby", resource_id=row["id"], metadata={"by": row["by"], "owner": row["owner"], "from": held.get("from")})


def _carry(held: dict[str, Any]) -> None:
    """写さなかった、作り直せるフォルダ（node_modules など）とリンクを、退けた Project Lab から新しい方へ移す。無くても動くので、失敗しても先へ進む。"""
    for entry in held["entries"]:
        old, new = _hold(entry["path"], "kept", held["name"]), manifest.place(entry["path"])
        if not entry["path"].startswith(manifest.PROJECTS) or not old.is_dir() or not new.is_dir():
            continue
        for folder, names, files in os.walk(old):
            into = new / Path(folder).relative_to(old)
            for name in [*names, *files]:
                source = Path(folder, name)
                link = source.is_symlink()
                if (link or name in names and manifest.rebuilt(source, name)) and into.is_dir() and not os.path.lexists(into / name):
                    try:
                        os.rename(source, into / name)
                    except OSError as exc:
                        logger.warning("前の Project Lab から移せません（%s）", type(exc).__name__)
            names[:] = [name for name in names if (into / name).is_dir() and not manifest.rebuilt(Path(folder, name), name)]


# ---------------------------------------------------------------- 退けた物
_sizes: dict[str, int] = {}             # 退けたデータは変わらないので、数えるのは起動ごとに 1 回（画面が数秒おきに読む）


def _size(folder: Path) -> int:
    return sum(os.lstat(os.path.join(base, name)).st_size for base, _, names in os.walk(folder) for name in names)


def kept() -> list[dict[str, Any]]:
    """退けた古いデータ。新しい順。"""
    found = []
    for folder in sorted((data_dir() / "standby" / "kept").glob("*"), reverse=True):
        info, name = keystore.read_json(folder / "kept.json"), folder.name
        if name not in _sizes:
            _sizes[name] = _size(folder) + _size(_hold(manifest.PROJECTS, "kept", name))
        found.append({"name": name, "at": info.get("at"), "from": info.get("from"), "bytes": _sizes[name]})
    return found


def kept_folder(name: str) -> Path:
    if name not in {folder.name for folder in (data_dir() / "standby" / "kept").glob("*")}:
        raise KeyError(name)
    return data_dir() / "standby" / "kept" / name


def drop_kept(name: str) -> None:
    shutil.rmtree(kept_folder(name))
    shutil.rmtree(_hold(manifest.PROJECTS, "kept", name), ignore_errors=True)
