"""外のスキルの取得（GitHub の commit 固定の tarball）。

取得は外への出口の関所（`web_collector/egress.pinned_get_sync`）だけを通す。以前は git を subprocess で直に呼んでいた
（docs/ISSUES.md「外部スキルの取得が外への出口の関所とルートマップを通っていない」）。git の取得は検査済みの IP へ
つなぐ保証も、リダイレクトの各段の検査も無かった。

- 宛先は github.com → codeload.github.com だけ（https）。リダイレクトの各段も許可ホストの中だけ。
- ref は 40 桁の commit だけ。branch や tag は同じ操作が日によって別物を持ってくるので受けない。
  GitHub の tarball は先頭のフォルダ名と global header に commit を持つので、渡した ref と一致するかを確かめる。
- 展開は書き込む場所をこちらで決める（`..`・絶対パス・symlink 経由の書き込み・hardlink・装置を断る）。
  symlink は「あった」ことを検査へ見せるため、そのまま作る（先へは降りない）。導入は検査が不合格にする。
"""
from __future__ import annotations

import io
import json
import os
import re
import tarfile
from pathlib import Path

from app.security.offline import ExternalResearchBlocked
from app.web_collector import egress, github_api

MAX_ARCHIVE_BYTES = 80 * 1024 * 1024
MAX_MEMBERS = 20000
MAX_FILE_BYTES = 40 * 1024 * 1024
MAX_TOTAL_BYTES = 200 * 1024 * 1024
USER_AGENT = "ControlDeck-skills"


class FetchError(RuntimeError):
    pass


def github_slug(repository: str) -> tuple[str, str]:
    match = re.fullmatch(r"https://github\.com/([A-Za-z0-9._-]+)/([A-Za-z0-9._-]+?)(?:\.git)?/?", repository)
    if not match:
        raise FetchError("GitHub のリポジトリの URL ではありません")
    return match.group(1), match.group(2)


def download(repository: str, ref: str) -> bytes:
    """commit 固定の tarball を取る。外への出口の関所を通す。"""
    if not re.fullmatch(r"[0-9a-f]{40}", ref):
        raise FetchError("commit は 40 桁で固定してください（branch・tag は受けません）")
    owner, repo = github_slug(repository)
    url = f"https://github.com/{owner}/{repo}/archive/{ref}.tar.gz"
    try:
        return egress.pinned_get_sync(url, hosts=egress.GITHUB_ARCHIVE, limit=MAX_ARCHIVE_BYTES, timeout=60,
                                      headers={"User-Agent": USER_AGENT})
    except egress.EgressRejected as exc:
        raise FetchError(f"取得できません: {exc}") from exc
    except OSError as exc:
        raise FetchError(f"取得に失敗しました: {exc}") from exc
    except ExternalResearchBlocked as exc:  # 秘密の会話の中など。取得しない
        raise FetchError(str(exc)) from exc


def _relative(name: str) -> list[str]:
    parts = [p for p in name.split("/") if p not in ("", ".")]
    if name.startswith("/") or ".." in parts or any("\0" in p for p in parts):
        raise FetchError(f"書庫の中に不正なパスがあります: {name!r}")
    return parts


def _check_parents(dest: Path, target: Path) -> None:
    """書き込み先の途中に symlink があれば、その先へ書いてしまう。dest の外へ出ないことを確かめる。"""
    real = os.path.realpath(dest)
    parent = os.path.realpath(target.parent)
    if parent != real and not parent.startswith(real + os.sep):
        raise FetchError("書庫が展開先の外へ書こうとしました")


def extract(data: bytes, dest: Path, *, ref: str, subpaths: tuple[str, ...], need_license: bool) -> None:
    """tarball を dest へ展開する。subpaths ごとに dest/<末尾の名前>/ へ、LICENSE は dest/UPSTREAM-LICENSE へ。"""
    try:
        archive = tarfile.open(fileobj=io.BytesIO(data), mode="r:gz")
    except (tarfile.TarError, OSError, EOFError) as exc:
        raise FetchError("取得した書庫を開けません") from exc
    dest.mkdir(parents=True, exist_ok=True)
    total = 0
    count = 0
    seen = {s: False for s in subpaths}
    license_seen = False
    with archive:
        header_commit = str(getattr(archive, "pax_headers", {}).get("comment", ""))
        top = ""
        for member in archive:
            count += 1
            if count > MAX_MEMBERS:
                raise FetchError("書庫のファイル数が多すぎます")
            parts = _relative(member.name)
            if not parts:
                continue
            if not top:
                top = parts[0]
                if header_commit != ref and not top.endswith(ref):
                    raise FetchError("取得した中身が、固定した commit と一致しません")
            elif parts[0] != top:
                raise FetchError("書庫の先頭のフォルダが一つではありません")
            rest = parts[1:]
            if not rest:
                continue
            joined = "/".join(rest)
            target: Path | None = None
            for sub in subpaths:
                prefix = sub.strip("/")
                if joined == prefix or joined.startswith(prefix + "/"):
                    seen[sub] = True
                    target = dest / Path(prefix).name / Path(*rest[len(prefix.split("/")):]) if joined != prefix else dest / Path(prefix).name
                    break
            else:
                if joined == "LICENSE" and member.isfile():
                    target = dest / "UPSTREAM-LICENSE"
                    license_seen = True
            if target is None:
                continue
            if member.islnk() or member.ischr() or member.isblk() or member.isfifo() or member.isdev():
                raise FetchError(f"書庫に不正な種類のファイルがあります: {member.name}")
            _check_parents(dest, target)
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
            elif member.issym():
                target.parent.mkdir(parents=True, exist_ok=True)
                os.symlink(member.linkname, target)
            elif member.isfile():
                if member.size > MAX_FILE_BYTES:
                    raise FetchError(f"大きすぎるファイルがあります: {member.name}")
                total += member.size
                if total > MAX_TOTAL_BYTES:
                    raise FetchError("展開した大きさが上限を超えました")
                target.parent.mkdir(parents=True, exist_ok=True)
                source = archive.extractfile(member)
                if source is None:
                    raise FetchError(f"読めないファイルです: {member.name}")
                with source, open(target, "xb") as out:
                    out.write(source.read(member.size + 1))
                os.chmod(target, 0o755 if member.mode & 0o111 else 0o644)
    for sub, found in seen.items():
        if not found:
            raise FetchError(f"スキルに想定した中身がありません: {sub}")
    if need_license and not license_seen:
        raise FetchError("外部スキルのlicenseがありません")


# ---------------------------------------------------------------- 出どころの解決（GitHub の API を読むだけ）
MAX_API_BYTES = 8 * 1024 * 1024
_NAME = r"[A-Za-z0-9._-]+"


def parse_github_url(text: str) -> dict:
    """GitHub の URL を {owner, repo, rest} に分ける。`rest` は `/tree/<ref>/<path>` 以降の文字（無ければ空）。"""
    match = re.fullmatch(rf"https://github\.com/({_NAME})/({_NAME}?)(?:\.git)?(?:/(?:tree|blob)/(.+?))?/?", text.strip())
    if not match:
        raise FetchError("GitHub の URL（https://github.com/<owner>/<repo> かその中のフォルダ）を入れてください")
    return {"owner": match.group(1), "repo": match.group(2), "rest": (match.group(3) or "").strip("/")}


def _api(path: str, *, accept: str = "application/vnd.github+json") -> bytes:
    url = f"https://api.github.com{path}"
    try:
        return github_api.get_sync(url, hosts=egress.GITHUB_API, limit=MAX_API_BYTES, timeout=30,
                                      headers={"User-Agent": USER_AGENT, "Accept": accept,
                                               "X-GitHub-Api-Version": "2022-11-28"})
    except egress.EgressRejected as exc:
        raise FetchError(f"取得できません: {exc}") from exc
    except OSError as exc:
        hint = "" if github_api.find_rate_limit(exc) else "（GitHub の API は認証なしだと 1 時間 60 回までです）" if "403" in str(exc) or "429" in str(exc) else ""
        raise FetchError(f"GitHub に問い合わせられませんでした: {exc}{hint}") from exc
    except ExternalResearchBlocked as exc:
        raise FetchError(str(exc)) from exc


def resolve_commit(owner: str, repo: str, ref: str = "") -> str:
    """branch・tag・commit（無ければ既定の branch の先頭）を、いまの commit（40 桁）に直す。取り込むのは、この commit に固定した中身。"""
    if re.fullmatch(r"[0-9a-f]{40}", ref):
        return ref
    target = ref or "HEAD"
    if not re.fullmatch(r"[A-Za-z0-9._/@~^+-]{1,200}", target) or ".." in target:
        raise FetchError("ref が不正です")
    text = _api(f"/repos/{owner}/{repo}/commits/{target}", accept="application/vnd.github.sha").decode("ascii", "replace").strip()
    if not re.fullmatch(r"[0-9a-f]{40}", text):
        raise FetchError("commit を解決できませんでした")
    return text


def skill_folders(owner: str, repo: str, commit: str) -> list[str]:
    """その commit の木から、SKILL.md を直下に持つフォルダの一覧（リポジトリの根なら ""）。木だけを読む（中身は取らない）。"""
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise FetchError("commit は 40 桁で固定してください")
    try:
        tree = json.loads(_api(f"/repos/{owner}/{repo}/git/trees/{commit}?recursive=1"))
    except ValueError as exc:
        raise FetchError("GitHub の返事を読めません") from exc
    if not isinstance(tree, dict) or not isinstance(tree.get("tree"), list):
        raise FetchError("GitHub の返事を読めません")
    folders = sorted({str(item["path"]).rsplit("/", 1)[0] if "/" in str(item["path"]) else ""
                      for item in tree["tree"] if item.get("type") == "blob" and str(item.get("path", "")).split("/")[-1] == "SKILL.md"})
    return folders[:500]


def split_ref_and_path(owner: str, repo: str, rest: str) -> tuple[str, str]:
    """`<ref>/<path>` を、ref とフォルダの道に分ける。ref に `/` が入ることがあるので、短い方から commit として解決できるかを試す（最大 3 回）。"""
    if not rest:
        return "", ""
    parts = rest.split("/")
    for size in range(1, min(len(parts), 3) + 1):
        candidate = "/".join(parts[:size])
        try:
            resolve_commit(owner, repo, candidate)
        except FetchError:
            continue
        return candidate, "/".join(parts[size:])
    raise FetchError("URL の中の branch・tag を解決できませんでした")
