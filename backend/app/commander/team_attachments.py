"""司令塔の依頼に添える参考の資料（2026-12-05）。

背景: 時計の相棒の絵を Codex に作らせたとき、利用者の参考の絵（Git の対象外・公開リポジトリに入れない）を
担い手の worktree へ渡す道が無く、担い手が「参照の PNG がありません」と質問で止まった。

作り:
- 依頼の `inputs`（ホスト上のファイルかフォルダの絶対パス）を、チームの保管 `data/ai-commander/team-inputs/<team>/`
  へ読み取り専用で写す（#991 の team-outputs と同じ考え）。保管は全部の担い手の箱へ `/team-inputs` として読むだけで見せる。
  作業場所（worktree）には置かない＝Git に入らない。.nexarch/inputs の `input_paths`（team_inputs.py・画面の
  「作業場所を選んで頼む」の資料）とは別の道で、こちらは「Git の外」が目的。
- 許す場所: 作業場所の許可の範囲（workdir.roots）と、ControlDeck の data の下の決まった場所（DATA_PLACES）だけ。
  鍵・.ssh・.config・秘密の置き場（files の拒否の表・cli_box.protected_paths）は断る。data のそれ以外（DB・鍵・設定・
  Add-on の認証）は断る。リンクはたどらない・写さない。
- 守る資料（判定シート intake が決めた protected。knowledge の原本の blob）は、閉じたチーム（local_only＝ローカル LLM だけ）にだけ渡す。
  区分の無い資料（利用者の私物の画像など）は通る。分からない knowledge の原本は守る側に倒す。
- 上限: 合計 200MB・1000 ファイル・1 回 20 件。
"""
from __future__ import annotations

import logging
import os
import re
import shutil
from dataclasses import dataclass
from pathlib import Path

from app.commander import teams, workdir
from app.config import data_dir
from app.files.service import _same_or_within
from app.security.paths import is_within, normalize

logger = logging.getLogger(__name__)

INPUTS_MAX = 20
TOTAL_MAX = 200 * 1024 * 1024
FILES_MAX = 1000
PATH_MAX = 4096
BOX_INPUTS_PATH = "/team-inputs"          # 箱の中で保管が見える道（読むだけ）
# ControlDeck の data の下で、資料として渡してよい決まった場所（それ以外の data は断る）
DATA_PLACES = ("chat-uploads", "addon-outputs", "ai-commander/team-outputs", "knowledge/blobs")
# 中に入っていても写さないもの（鍵・秘密・Git の履歴）
_SECRET_NAME = re.compile(r"(^\.env($|\.)|^id_(rsa|dsa|ecdsa|ed25519)|\.(pem|key|p12|pfx|kdbx)$|^\.netrc$|^\.npmrc$|^\.pypirc$|^secret\.key$)", re.I)
_SKIP_DIRS = {".git", ".ssh", ".gnupg", ".aws", ".kube"}
_HOME_SECRETS = (".ssh", ".config", ".gnupg", ".aws", ".kube", ".docker", ".keys", ".claude", ".codex", ".local/share/keyrings")


@dataclass
class Item:
    source: Path
    size: int
    files: int
    protected: bool
    label: str = ""


def inputs_dir(team_id: str) -> Path:
    """チームごとの資料の保管（`data/ai-commander/team-inputs/<team_id>/`）。チームを消すとき一緒に消す。"""
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", team_id):
        raise teams.TeamError("チーム id が正しくありません")
    return data_dir() / "ai-commander" / "team-inputs" / team_id


def _secret_places() -> list[Path]:
    from app.files import service as files
    from app.maintenance import cli_box

    out = {normalize(str(Path.home() / rel)) for rel in _HOME_SECRETS}
    out.update(files._deny_roots())          # noqa: SLF001 - 拒否の場所は files と同じ表（二重に持たない）
    data = normalize(str(data_dir()))
    out.update(p for p in cli_box.protected_paths() if p != data)   # data 全体は下で決まった場所だけ通す
    return sorted(out, key=str)


def _data_place(path: Path) -> bool:
    data = normalize(str(data_dir()))
    return any(is_within(path, data / rel) or path == data / rel for rel in DATA_PLACES)


def _knowledge_blob_protected(path: Path) -> bool:
    """knowledge の原本（blobs/<xx>/<sha256>）が守る資料か。判定は文書の方針（intake が書いた meta.policy）を読む
    knowledge/policy_sheet.read。blob が分からない・分野が守る側・読めないときは守る側（fail-closed）。"""
    from app.knowledge import access_gate, store

    sha = path.name
    if not store.SHA256_RE.match(sha):
        return True
    try:
        info = store.blob_info(sha)
    except Exception:  # noqa: BLE001
        return True
    if info is None:
        return True
    shard = info[0]
    from app.knowledge import access_gate

    if shard in access_gate.PROTECTED_SHARDS:
        return True      # 守る分野（資料の関所の定義）
    try:
        conn = store.connect(shard)
        try:
            rows = conn.execute("SELECT d.* FROM documents d LEFT JOIN document_assets a ON a.doc_id=d.id "
                                "WHERE d.sha256=? OR a.sha256=?", (sha, sha)).fetchall()
        finally:
            conn.close()
    except Exception:  # noqa: BLE001
        return True
    if not rows:
        return True
    return any(access_gate.classify({**dict(row), "shard": shard}) != "public" for row in rows)


def _measure(path: Path) -> tuple[int, int]:
    """(バイト, ファイル数)。リンクと写さない名前は数えない。"""
    if path.is_file():
        return path.stat().st_size, 1
    total = count = 0
    for current, dirs, files in os.walk(path, followlinks=False):
        dirs[:] = [d for d in dirs if d not in _SKIP_DIRS and not (Path(current) / d).is_symlink()]
        for name in files:
            item = Path(current) / name
            try:
                if item.is_symlink() or not item.is_file() or _SECRET_NAME.search(name):
                    continue
                total += item.stat().st_size
                count += 1
            except OSError:
                continue
    return total, count


def classify(raw: object) -> list[Item]:
    """依頼の inputs の検証（写さない）。許す場所・秘密・上限を確かめ、守る資料かを判定する。断るときは TeamError。"""
    if raw in (None, "", []):
        return []
    if not isinstance(raw, list):
        raise teams.TeamError("inputs は絶対パスの文字列のリストで指定してください")
    if len(raw) > INPUTS_MAX:
        raise teams.TeamError(f"inputs は {INPUTS_MAX} 件までです")
    items: list[Item] = []
    seen: set[Path] = set()
    for text in raw:
        if not isinstance(text, str) or not text.strip() or len(text) > PATH_MAX or any(ord(c) < 0x20 or ord(c) == 0x7F for c in text):
            raise teams.TeamError("inputs のパスは制御文字のない文字列で指定してください")
        p = Path(text).expanduser()
        if not p.is_absolute():
            raise teams.TeamError("inputs は絶対パスで指定してください")
        resolved = normalize(str(p))          # realpath（リンクで外へ出られない）
        # 秘密の置き場は存在より先に断る（無い物を探して何があるかを漏らさない）
        if any(_same_or_within(resolved, s) for s in _secret_places()):  # noqa: SLF001
            raise teams.TeamError(f"資料に使えない場所です（鍵・設定・秘密の置き場）: {resolved}")
        data = normalize(str(data_dir()))
        in_data = _same_or_within(resolved, data)  # noqa: SLF001
        if in_data:
            if not _data_place(resolved):
                raise teams.TeamError(f"AONEXIS の data の中で資料にできる場所は {', '.join(DATA_PLACES)} だけです: {resolved}")
        elif not any(is_within(resolved, r) for r in workdir.roots()):
            raise teams.TeamError(f"作業フォルダのルートの外です: {resolved}")
        if not resolved.exists():
            raise teams.TeamError(f"存在しません: {resolved}")
        if not (resolved.is_file() or resolved.is_dir()):
            raise teams.TeamError(f"ファイルでもフォルダでもありません: {resolved}")
        if resolved in seen:
            continue
        seen.add(resolved)
        size, files = _measure(resolved)
        protected = in_data and is_within(resolved, data / "knowledge" / "blobs") and (
            _knowledge_blob_protected(resolved) if resolved.is_file()
            else True)    # blobs のフォルダごとは分からないので守る側
        items.append(Item(resolved, size, files, protected))
    if sum(i.size for i in items) > TOTAL_MAX:
        raise teams.TeamError(f"資料の合計が大きすぎます（{TOTAL_MAX // (1024 * 1024)}MB まで）")
    if sum(i.files for i in items) > FILES_MAX:
        raise teams.TeamError(f"資料のファイルが多すぎます（{FILES_MAX} 件まで）")
    return items


def require_closed_team(items: list[Item], local_only: bool) -> None:
    """守る資料は閉じたチーム（local_only＝担い手もリーダーもローカル LLM だけ。Claude・Codex・OpenRouter は選べない）にだけ渡す。
    判定は資料の関所（access_gate.attachments_refused）。ここは断りの文を作るだけ。"""
    from app.knowledge import access_gate

    bad = [i for i in items if i.protected]
    if access_gate.attachments_refused([i.source.name for i in bad], local_only):
        raise teams.TeamError("守る資料（規格・非公開の特許など）はローカル LLM だけのチーム（local_only）にだけ渡せます: "
                              + ", ".join(i.source.name for i in bad[:3]))


def _unique(name: str, taken: set[str]) -> str:
    base = name or "資料"
    if base not in taken:
        return base
    for n in range(2, 1000):
        if f"{n}-{base}" not in taken:
            return f"{n}-{base}"
    return os.urandom(3).hex() + "-" + base


def _copy(src: Path, dest: Path) -> None:
    """写す。リンク・鍵・.git は写さない。写しは読み取り専用（フォルダは r-x）。"""
    if src.is_file():
        shutil.copy2(src, dest)
        os.chmod(dest, 0o444)
        return
    dest.mkdir()
    for current, dirs, files in os.walk(src, followlinks=False):
        dirs[:] = sorted(d for d in dirs if d not in _SKIP_DIRS and not (Path(current) / d).is_symlink())
        base = dest / Path(current).relative_to(src)
        base.mkdir(exist_ok=True)
        for name in sorted(files):
            item = Path(current) / name
            if item.is_symlink() or not item.is_file() or _SECRET_NAME.search(name):
                continue
            shutil.copy2(item, base / name)
            os.chmod(base / name, 0o444)
    for current, _dirs, _files in os.walk(dest, topdown=False):
        os.chmod(current, 0o555)


def stage(team_id: str, items: list[Item]) -> list[dict]:
    """検証済みの資料を保管へ写し、チームの行（label・source・size・files・protected）を返す。失敗したら写した分を消す。"""
    if not items:
        return []
    root = inputs_dir(team_id)
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    taken = {p.name for p in root.iterdir()}
    rows: list[dict] = []
    made: list[Path] = []
    try:
        for item in items:
            label = _unique(item.source.name, taken)
            dest = root / label
            _copy(item.source, dest)
            made.append(dest)
            taken.add(label)
            rows.append({"label": label, "source": str(item.source), "size": item.size, "files": item.files,
                         "protected": item.protected})
    except OSError as exc:
        remove(team_id)
        raise teams.TeamError(f"資料を写せませんでした: {exc}") from exc
    return rows


def remove(team_id: str) -> None:
    """保管を消す（読み取り専用の写しなので権限を戻してから）。"""
    try:
        root = inputs_dir(team_id)
    except teams.TeamError:
        return
    if not root.exists():
        return
    for current, dirs, _files in os.walk(root):
        for d in dirs:
            try:
                os.chmod(Path(current) / d, 0o755)
            except OSError:
                pass
    shutil.rmtree(root, ignore_errors=True)


def note_text(team_id: str, rows: list[dict]) -> str:
    """依頼文へ足す資料の一覧（中身は展開しない）。箱では /team-inputs・箱の外（OpenCode）では保管の実体の道。"""
    if not rows:
        return ""
    store = inputs_dir(team_id)
    lines = [f"【依頼に添えられた参考の資料】読むだけ。箱の中では {BOX_INPUTS_PATH}（箱の外の担い手は {store}）。Git には入っていない。"]
    lines += [f"- {BOX_INPUTS_PATH}/{r['label']}（{r['size']} バイト・{r['files']} ファイル）" for r in rows]
    lines.append("リポジトリに入れてよい資料だけ、必要なら作業場所へ写してコミットすること（私物の絵は入れない）。")
    return "\n".join(lines)
