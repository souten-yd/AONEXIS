"""控えへ写す物・写さない物の一覧。data の下の物は、全部ここに 1 行を持つ（無い物が増えたら tests/test_standby_manifest.py が落ちる）。

道は data からの相対。1 段ごとに fnmatch で見て、上から最初に当たった行を使う。フォルダの行は、その中身の全部を指す。
kind:
- db     SQLite。一貫した写しを作って送る（-wal・-shm は写さず、交代のときは本体と一緒に退ける）
- files  ファイルかフォルダ。中身のまま送る
- key    復号の鍵。写しと別に、守られた道で 1 回だけ送る
- aside  写さないが、交代のときは退ける（残すと、入れ替えた後の中身と食い違う物）
- own    機械ごとの物・作り直せる物。写さず、交代の後もその機械の物を使う
"""
from __future__ import annotations

import os
import stat
from collections.abc import Iterator
from dataclasses import dataclass
from fnmatch import fnmatchcase
from pathlib import Path

from app.config import codedev_dir, data_dir, db_url

MAIN_DB = "control-deck.db"
KEY = "secret.key"
PROJECTS = "@projects"                 # data の外にある Project Lab の置き場。道の先頭に付ける
PROJECT_PATHS = (PROJECTS, "project-lab/publish.json")        # プロジェクトと一緒に動く物。写さない設定（既定）では、送らず、交代でも触らない
HOLD = ".aonexis-standby"              # PROJECTS の中で、入れ替える物と退けた物を置くフォルダ（. で始まる名前は Project Lab に出ない）
SIDES = ("-wal", "-shm")
# 作り直せるフォルダ。CACHEDIR.TAG を持つフォルダ（cargo・pytest など）も送らない
REBUILT = frozenset({"node_modules", ".venv", "venv", "__pycache__", ".next", ".turbo", ".gradle"})


@dataclass(frozen=True)
class Rule:
    path: str
    kind: str
    why: str

    @property
    def copied(self) -> bool:
        return self.kind in ("db", "files")


def _rules(kind: str, why: str, *paths: str) -> list[Rule]:
    return [Rule(path, kind, why) for path in paths]


RULES: tuple[Rule, ...] = (
    # ---- 下の「写す」の型（board/*.json）に当たるが、機械ごとの物（先に当たった行が勝つ）
    *_rules("own", "この機械の CLI の様子を、掲示板へ何回書いたか（写すと、番号が戻って次の様子が届かない）", "board/cli-events.json"),
    # ---- 写す
    *_rules("db", "利用者・会話・Workflow・記録", MAIN_DB),
    *_rules("db", "知識・検索の索引・グラフ", "knowledge/*.sqlite3", "knowledge/graphs/*.sqlite3"),
    *_rules("db", "ニュース・記憶・会話ごとの索引・巡回・掲示板の送り箱", "news/news.sqlite3", "memory/memory.sqlite3", "rag/*.db", "web_collector/crawl.sqlite3", "board/outbox.sqlite3"),
    *_rules("files", "知識の本文と設定", "knowledge/blobs", "knowledge/atlas", "knowledge/access_rules.json", "knowledge/ingest-quality.json", "knowledge/query-translations.json",
            "knowledge/reader-methods.json", "knowledge/research.json", "knowledge/translate-queue.json", "knowledge-sources.json"),
    *_rules("files", "会話の添付・Workflow の成果物・公開したアプリ・絵", "chat-uploads", "workflow-artifacts", "flow-apps", "icons"),
    *_rules("files", "Project Lab", "project-lab/settings.json", "project-lab/publish.json", PROJECTS),
    *_rules("files", "ニュース・掲示板・調べ物の設定", "news/*.json", "news/images", "board/*.json", "research", "web_collector/settings.json", "noesis-docs-sync"),
    *_rules("files", "通知・スキル・外部のモデルの鍵と使った量", "push", "skills", "cloud-providers.json", "cloud-usage.jsonl", "opencode-zen.json", "runpod.json"),
    *_rules("files", "Nexarch の設定と成果物・OpenCode の報告・声の見本", "ai-commander/settings.json", "ai-commander/team-inputs", "ai-commander/team-outputs", "integrations/opencode/reports", "irodori-reference.wav"),
    *_rules("files", "コンパニオン機器", "companion/registry.json", "companion/apps", "companion/elf", "companion/saves", "companion/firmware"),
    *_rules("key", "写した物を開く鍵", KEY),
    *_rules("aside", "知識の置き場（この機械の道が入っている。無ければ data の中を使う）", "knowledge-storage.json"),
    # ---- 写さない: 機械ごと
    *_rules("own", "控えと交代の記録と写し", "standby", "standby.json", "secret-previous.key", ".aonexis-data"),
    *_rules("own", "機械ごとの鍵・開ける名前・つないだ機械・貸し借りの許可と箱", "addon-token.key", "llm-gateway.json", "known-hosts.json", "totp-used.json", "nodes.json", "placement.json", "placement-machines.json", "addon-borrow.json", "addon-borrow.json.lock", "desk-seen.json", "addon-lending", "addon-inbox", "addon-grants", "addon-staged"),
    *_rules("own", "Add-on の登録と記録（どの機械が動かすかは Add-on が決める。2 台で同じ仕事をしない）", "addons", "feature-data", "features", "plugins"),
    *_rules("own", "モデルとランタイムの設定・測った値", "llama-runtime.json", "llm-tasks.json", "llm-gpu-measured.json", "llm-last-seen.json", "model-*.json", "model-share", "resource-load-profiles.json",
            "retrieval-settings.json", "embed-dims.json", "speech-engines.json", "integrations/opencode/*", "models", "runtimes", "archives", "tools"),
    *_rules("own", "ファン・電源・電気代・画面・常駐・端末", "amd-fan-*", "companion/diag", "companion/usb-*.json", "cpu-fan.json", "gpu-tuning.json", "power-schedule.json", "electricity-llm.json", "server-mode.json", "remote_desktop.json", "services",
            "terminal-automation", "terminal-tmux.conf", "scripts"),
    *_rules("own", "Nexarch のチーム・ログイン・開発の作業場（動かしている機械の端末と結び付いている）", "ai-commander/*", "approvals", "gate-code", "sandboxes", "workspaces"),
    *_rules("own", "途中の仕事（動かしていた機械でだけ続けられる）", "jobs", "work", "chat_resume", "project-lab/live", "knowledge/uploads", "knowledge/imports", "uploads", "knowledge/knowledge-snap-*"),
    *_rules("own", "更新の控え・ログ・診断・一時の物・取り直せる物", "devdata-seeded.json", "updates", "backups", "backup.json", "backup-seen.json", "migration-backups", ".control-deck.db.migration.lock", "logs", "news/*.log", "diagnostics", "security", "trash", "tmp", "cache",
            "noesis-replica", "ocw-ocr", "knowledge/backups", "knowledge/README.txt", "knowledge/.controldeck-knowledge"),
)


def classify(path: str) -> Rule | None:
    """道に当たる行。フォルダの行は、その中の物にも当たる。一覧に無ければ None。"""
    path = path.removesuffix("/")
    for side in SIDES:
        path = path.removesuffix(side)
    parts = path.split("/")
    for rule in RULES:
        wanted = rule.path.split("/")
        if len(parts) >= len(wanted) and all(fnmatchcase(part, pattern) for part, pattern in zip(parts, wanted, strict=False)):
            if len(parts) == len(wanted) or "." not in wanted[-1].lstrip("."):      # ファイルの行は、その中を持たない
                return rule
    return None


def parent(path: str) -> bool:
    """一覧の行の途中のフォルダか（knowledge・news など。中身は 1 つずつ行を持つ）。"""
    parts = path.split("/")
    return any(len(wanted) > len(parts) and all(fnmatchcase(part, pattern) for part, pattern in zip(parts, wanted, strict=False))
               for wanted in (rule.path.split("/") for rule in RULES))


def of_projects(path: str) -> bool:
    """プロジェクトと一緒に動く物か。"""
    return path.startswith(PROJECTS + "/") or path in PROJECT_PATHS


def safe(path: str) -> bool:
    """相手から届いた道を、置く場所として使ってよいか。写す物の行に当たり、外へ出ない物だけ。"""
    parts = path.removesuffix("/").split("/")
    if len(path) > 4096 or any(char < " " or char == "\x7f" or "\ud800" <= char <= "\udfff" for char in path) or any(part in ("", ".", "..") or "\\" in part or len(part.encode()) > 255 for part in parts):
        return False
    rule = classify(path)
    if rule is None or not rule.copied or path.endswith(SIDES):
        return False
    return rule.path != PROJECTS or (len(parts) > 1 and parts[1] != HOLD)


def main_db() -> Path:
    from sqlalchemy.engine import make_url

    url = make_url(db_url())
    if url.get_backend_name() != "sqlite" or not url.database:
        raise ValueError("本体の DB が SQLite ではないので、控えは使えません")
    return Path(url.database)


def place(path: str) -> Path:
    """道が指す、この機械の実際の場所。"""
    if path == MAIN_DB or path.startswith(MAIN_DB + "-"):
        return Path(str(main_db()) + path[len(MAIN_DB):])
    head, _, rest = path.partition("/")
    return codedev_dir() / rest if head == PROJECTS else data_dir() / path


def _hidden(name: str) -> bool:
    return name == ".DS_Store" or name.endswith((".tmp", ".part"))


def rebuilt(folder: str | os.PathLike[str], name: str) -> bool:
    """作り直せるフォルダか。"""
    return name in REBUILT or os.path.exists(os.path.join(folder, "CACHEDIR.TAG"))


def _walk(folder: Path, path: str, skipped: list[str]) -> Iterator[tuple[str, Path]]:
    """中のファイル。空のフォルダは「道/」で並べる（.git は、空の refs が無いと壊れた物に見える）。"""
    projects = path.split("/")[0] == PROJECTS
    with os.scandir(folder) as found:
        entries = sorted(found, key=lambda entry: entry.name)
    empty = True
    for entry in entries:
        name = f"{path}/{entry.name}"
        if entry.is_symlink():
            if projects:
                skipped.append(name)
        elif _hidden(entry.name) and not projects:
            continue
        elif entry.is_dir(follow_symlinks=False):
            if not (projects and (name == f"{PROJECTS}/{HOLD}" or rebuilt(entry.path, entry.name))):
                empty = False
                yield from _walk(Path(entry.path), name, skipped)
        elif entry.is_file(follow_symlinks=False):
            if safe(name):
                empty = False
                yield name, Path(entry.path)
            else:
                skipped.append(name)
    if empty and safe(path + "/"):
        yield path + "/", folder


def matches(rule: Rule) -> list[tuple[str, Path]]:
    """行に当たる、この機械にいまある物（ファイルかフォルダの単位）。"""
    if rule.path == PROJECTS:
        return [(PROJECTS, codedev_dir())]
    if "*" not in rule.path:
        found = place(rule.path)
        return [(rule.path, found)] if found.exists() and not found.is_symlink() else []
    result = []
    for found in sorted(data_dir().glob(rule.path)):
        path = found.relative_to(data_dir()).as_posix()
        if classify(path) is rule and not found.is_symlink() and not _hidden(found.name) and not path.endswith(SIDES):
            result.append((path, found))
    return result


def sources(skipped: list[str], *, projects: bool = True) -> Iterator[tuple[str, Path, str]]:
    """送る物（道・場所・kind）。作り直せる物は飛ばす。道に使えない名前の物と、Project Lab のリンクは skipped へ入れる。"""
    for rule in RULES:
        if not rule.copied or not projects and rule.path in PROJECT_PATHS:
            continue
        for path, found in matches(rule):
            mode = found.lstat().st_mode
            if stat.S_ISREG(mode):
                yield path, found, rule.kind
            elif stat.S_ISDIR(mode) and rule.kind == "files":
                yield from ((name, file, "files") for name, file in _walk(found, path, skipped))


def unknown() -> list[str]:
    """data の下にあって、一覧に無い物の名前（画面に出す。黙って漏らさない）。"""
    found = []
    for entry in sorted(data_dir().iterdir()):
        if _hidden(entry.name) or classify(entry.name) or entry == codedev_dir():
            continue
        if not parent(entry.name):
            found.append(entry.name)
        elif entry.is_dir() and not entry.is_symlink():
            found += [f"{entry.name}/{child.name}" for child in sorted(entry.iterdir())
                      if not _hidden(child.name) and not classify(f"{entry.name}/{child.name}") and not parent(f"{entry.name}/{child.name}")]
    return found


def problem() -> str:
    """この機械のデータを写せない理由（無ければ空）。"""
    from app.knowledge import storage

    try:
        main_db()
        placement = storage.load()["placement"]
    except (ValueError, storage.StorageError) as exc:
        return str(exc)
    where = {*placement["db"].values(), *(value for key, value in placement.items() if key != "db")}
    return "" if where <= {storage.LOCAL} else "知識の置き場がこの機械の外（別の保存先）にあるので、写せません。設定で「この PC」に戻してください"
