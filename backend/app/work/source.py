"""配る作業場所の今の姿（未コミットの変更も）。1 回の頼みで 1 つ作り、どの機械も同じコミットから始める。

履歴は送らない（team_bundle.snapshot の history=False）。利用者のブランチ・index・ファイルは変えない。
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import tempfile
from pathlib import Path
from typing import NamedTuple

from app.commander import team_bundle
from app.commander.team_git import GitError
from app.config import data_dir
from app.security import git_guard

logger = logging.getLogger(__name__)


class Bundle(NamedTuple):
    path: Path
    size: int
    sha256: str


def project_id(project: Path) -> str:
    """同じリポジトリの作業ツリーは 1 つのプロジェクトとして数える（前に送った中身と、前にかかった秒を使い回す）。"""
    repo = git_guard.find(project)
    return hashlib.sha256(str(repo.common_dir if repo else project).encode()).hexdigest()[:32]


class Source:
    """作業場所の姿 1 つと、そこから作った束。使い終えたら close。"""

    def __init__(self, project: Path, key: str) -> None:
        """git を動かすので、スレッドの中で作る。送れない形なら GitError。"""
        self.path, self.key = project.resolve(), key
        try:
            self.id = project_id(self.path)
        except git_guard.UnsafeRepository as exc:
            raise GitError(str(exc)) from exc
        shot = team_bundle.snapshot(self.path, key, history=False)
        self.commit, self.left_out, self.ref = shot.commit, shot.left_out, team_bundle.base_ref(key)
        self._folder: tempfile.TemporaryDirectory[str] | None = None
        self._bundles: dict[str, Bundle] = {}
        self._making = asyncio.Lock()

    def refusal(self, *, local_only: bool) -> str:
        """ほかの機械へ送れない理由（鍵らしいファイル・守る資料）。無ければ空。"""
        try:
            team_bundle.check_contents(self.path, self.commit, local_only=local_only)
        except GitError as exc:
            return str(exc)
        return ""

    async def bundle(self, have: str) -> tuple[str, Bundle]:
        """(相手が持つコミット, そこから足りない分の束)。have を知らなければ全部。同じ束は作り直さない。"""
        async with self._making:
            if have and not (team_bundle.valid_commit(have) and await asyncio.to_thread(team_bundle.has_commit, self.path, have)):
                have = ""
            if have not in self._bundles:
                self._bundles[have] = await asyncio.to_thread(self._pack, have)
            return have, self._bundles[have]

    def _pack(self, have: str) -> Bundle:
        if self._folder is None:
            root = data_dir() / "work" / "tmp"
            root.mkdir(parents=True, exist_ok=True, mode=0o700)
            self._folder = tempfile.TemporaryDirectory(prefix="send-", dir=root)
        path = Path(self._folder.name) / f"{have or 'all'}.bundle"
        size = team_bundle.pack_change(self.path, self.ref, path, have=have) if have else team_bundle.pack(self.path, self.ref, path)
        return Bundle(path, size, team_bundle.sha256(path))

    def close(self) -> None:
        if self._folder is not None:
            self._folder.cleanup()
        team_bundle.forget(self.path, self.key)
