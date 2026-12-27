"""CodeDEVのread-only discovery、manifest、artifact catalog。"""
from __future__ import annotations

import csv
import io
import itertools
import json
import mimetypes
import os
import re
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from app.config import codedev_dir, data_dir
from app.schemas.project_lab import ProjectManifest
from app.security import git_guard
from app.workflows.redaction import redact

MAX_PROJECTS = 100
MAX_ARTIFACTS = 500
MAX_MANIFEST_BYTES = 256 * 1024
MAX_INLINE_TEXT_BYTES = 256 * 1024
MAX_CSV_ROWS = 200
SKIP_DIRS = {".git", ".controldeck", ".venv", "venv", "node_modules", "__pycache__", ".next", "dist", "build"}
NON_ARTIFACT_NAMES = {
    "package.json", "package-lock.json", "pnpm-lock.yaml", "yarn.lock", "tsconfig.json",
    "jsconfig.json", "composer.json", "cargo.lock", "project.json",
}
CODE_LANGUAGES = {
    ".py": "python", ".pyw": "python", ".js": "javascript", ".mjs": "javascript",
    ".cjs": "javascript", ".jsx": "javascript", ".ts": "typescript", ".tsx": "typescript",
    ".css": "css", ".scss": "css", ".sass": "css", ".sh": "shell", ".bash": "shell",
    ".yml": "yaml", ".yaml": "yaml", ".toml": "toml", ".ini": "ini", ".cfg": "ini",
    ".sql": "sql", ".rs": "rust", ".go": "go", ".java": "java", ".rb": "ruby",
    ".php": "php", ".c": "c", ".h": "c", ".cpp": "cpp", ".hpp": "cpp", ".cs": "csharp",
    ".kt": "kotlin", ".swift": "swift", ".xml": "xml", ".vue": "vue", ".svelte": "svelte",
}
# 単体fileとして実行できるruntime。shellやcompile言語は隔離実行の対象外に保つ。
FILE_RUNTIMES = {".py": "python3", ".pyw": "python3", ".js": "node", ".mjs": "node", ".cjs": "node"}
ARTIFACT_KINDS = {
    ".html": "html", ".htm": "html", ".png": "image", ".jpg": "image", ".jpeg": "image",
    ".webp": "image", ".gif": "image", ".svg": "image", ".csv": "table", ".tsv": "table",
    ".json": "json", ".md": "markdown", ".markdown": "markdown", ".pdf": "pdf",
    ".mp3": "audio", ".wav": "audio", ".ogg": "audio", ".flac": "audio", ".m4a": "audio", ".mp4": "video", ".webm": "video",
    ".log": "log", ".txt": "text", ".text": "text",
    **{suffix: "code" for suffix in CODE_LANGUAGES},
}
# 一覧には出さないが、HTMLから読み込まれる補助リソースとして配信を許可する拡張子。
STATIC_RESOURCE_TYPES = {
    ".woff", ".woff2", ".ttf", ".otf", ".eot", ".ico", ".map", ".webmanifest",
    ".wasm", ".bin", ".data",
    ".glb", ".gltf", ".obj", ".mtl", ".fbx", ".stl", ".ply", ".hdr", ".exr", ".ktx2", ".basis",
    ".avif", ".bmp", ".apng", ".aac", ".m4v", ".mov", ".vtt", ".srt",
}
# Pythonのmimetypesが知らない拡張子だけを補う（moduleやWASMはMIMEが違うと読み込めない）。
EXTRA_MEDIA_TYPES = {
    ".map": "application/json", ".ktx2": "image/ktx2", ".basis": "application/octet-stream",
    ".data": "application/octet-stream", ".mtl": "text/plain", ".obj": "text/plain",
}
# HTMLが外部CDN等を読み込むか（preview既定では遮断するため、UIで理由を示す）。
EXTERNAL_REFERENCE = re.compile(r"""(?:src|href)\s*=\s*["']?(?:https?:)?//""", re.I)
MAX_EXTERNAL_SCAN_BYTES = 512 * 1024
SENSITIVE_NAME = re.compile(r"(^|[._-])(secret|secrets|credential|credentials|private[_-]?key|id_rsa|id_ed25519)([._-]|$)", re.I)
SENSITIVE_TEXT = re.compile(
    r"(?im)(\b(?:authorization|password|passwd|token|secret|api[_-]?token|api[_-]?key)\b[ \t]*[:=][ \t]*)([^\s,;&]+)"
)


class ProjectLabError(ValueError):
    pass


RUN_MEMORY_MAX_MB_RANGE = (512, 16384)
DEFAULT_SETTINGS = {"allow_external_preview": False, "run_memory_max_mb": 2048}


def _clamp_memory_mb(value: Any) -> int:
    """範囲外・壊れた値は既定へ倒す（実行のMemoryMaxに使うので、極端な値を通さない）。"""
    low, high = RUN_MEMORY_MAX_MB_RANGE
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        return DEFAULT_SETTINGS["run_memory_max_mb"]
    return value


def _settings_path() -> Path:
    root = (data_dir() / "project-lab").resolve()
    root.mkdir(parents=True, exist_ok=True)
    return root / "settings.json"


def get_settings() -> dict[str, Any]:
    """preview挙動の設定。既定は外部読み込みを遮断する。"""
    settings = dict(DEFAULT_SETTINGS)
    try:
        raw = json.loads(_settings_path().read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            settings["allow_external_preview"] = bool(raw.get("allow_external_preview"))
            settings["run_memory_max_mb"] = _clamp_memory_mb(raw.get("run_memory_max_mb", DEFAULT_SETTINGS["run_memory_max_mb"]))
    except (FileNotFoundError, OSError, json.JSONDecodeError):
        pass
    return settings


def save_settings(patch: dict[str, Any]) -> dict[str, Any]:
    settings = get_settings()
    if "allow_external_preview" in patch:
        settings["allow_external_preview"] = bool(patch["allow_external_preview"])
    if "run_memory_max_mb" in patch:
        value = patch["run_memory_max_mb"]
        if _clamp_memory_mb(value) != value:
            raise ProjectLabError("run_memory_max_mbは512〜16384の整数で指定してください")
        settings["run_memory_max_mb"] = value
    path = _settings_path()
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(settings, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temp, path)
    return settings


def project_root() -> Path:
    """プロジェクトの置き場。設定に従うので、OpenCode側と必ず同じ場所を指す。"""
    return codedev_dir().resolve()


def _inside(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def resolve_project(project_id: str) -> Path:
    if (not project_id or len(project_id) > 128 or project_id in {".", ".."}
            or project_id.startswith(".") or any(char in project_id for char in "/\\\x00")):
        raise ProjectLabError("project IDが不正です")
    root = project_root()
    candidate = root / project_id
    try:
        resolved = candidate.resolve(strict=True)
    except (FileNotFoundError, OSError) as exc:
        raise ProjectLabError("projectが見つかりません") from exc
    if not resolved.is_dir() or not _inside(resolved, root):
        raise ProjectLabError("CodeDEV外のprojectは開けません")
    return resolved


def delete_project(project_id: str) -> dict[str, Any]:
    """プロジェクトをフォルダごと削除する。

    境界の検証は resolve_project に任せる（CodeDEV の外・symlink 脱出はそこで弾かれる）。
    その上で root 自身を消さないことだけ追加で確かめる。

    CodeDEV 直下が symlink の場合は、指す先ではなく link だけを外す。利用者が
    「別の場所にある物を並べておくための名前」を消したつもりで、実体まで消えると困る。
    """
    project = resolve_project(project_id)
    root = project_root()
    if project == root or not _inside(project, root):
        raise ProjectLabError("CodeDEV配下のプロジェクトのみ削除できます")
    manifest, _ = _read_manifest(project)
    name = manifest.name if manifest else project_id
    entry = root / project_id
    if entry.is_symlink():
        entry.unlink()
        return {"id": project_id, "name": name, "path": str(project), "link_only": True}
    shutil.rmtree(project)
    return {"id": project_id, "name": name, "path": str(project), "link_only": False}


def rename_project(project_id: str, name: str) -> dict[str, Any]:
    """表示名（manifest の name）だけを書き換える。フォルダ名・他の項目は変えない。"""
    from app.integrations.opencode import projects as auto_projects

    project = resolve_project(project_id)
    try:
        result = auto_projects.set_display_name(str(project), name)
    except auto_projects.ProjectError as exc:
        raise ProjectLabError(str(exc)) from exc
    return {"id": project_id, "name": result["name"]}


def resolve_artifact(project: Path, relative_path: str) -> Path:
    normalized = relative_path.replace("\\", "/")
    if not normalized or normalized.startswith(("/", "~")) or ".." in normalized.split("/") or "\x00" in normalized:
        raise ProjectLabError("artifact pathが不正です")
    try:
        resolved = (project / normalized).resolve(strict=True)
    except (FileNotFoundError, OSError) as exc:
        raise ProjectLabError("artifactが見つかりません") from exc
    if not resolved.is_file() or not _inside(resolved, project):
        raise ProjectLabError("project外のartifactは開けません")
    if ARTIFACT_KINDS.get(resolved.suffix.lower()) is None and resolved.suffix.lower() not in STATIC_RESOURCE_TYPES:
        raise ProjectLabError("このfile typeは成果物previewの対象外です")
    if SENSITIVE_NAME.search(resolved.name):
        raise ProjectLabError("秘密情報を含む可能性があるfile名はpreview対象外です")
    return resolved


def _read_manifest(project: Path) -> tuple[ProjectManifest | None, list[dict[str, str]]]:
    path = project / ".controldeck" / "project.json"
    if not path.exists():
        return None, []
    try:
        resolved = path.resolve(strict=True)
        if not _inside(resolved, project) or resolved.stat().st_size > MAX_MANIFEST_BYTES:
            raise ProjectLabError("manifestがproject外を指すか、size上限を超えています")
        raw = json.loads(resolved.read_text(encoding="utf-8"))
        return ProjectManifest.model_validate(raw), []
    except ValidationError as exc:
        message = "; ".join(f"{'.'.join(str(part) for part in item['loc'])}: {item['msg']}" for item in exc.errors())
        return None, [{"code": "MANIFEST_INVALID", "severity": "error", "message": message}]
    except json.JSONDecodeError as exc:
        return None, [{"code": "MANIFEST_INVALID", "severity": "error", "message": f"JSON構文が不正です（line {exc.lineno}, column {exc.colno}）"}]
    except OSError:
        return None, [{"code": "MANIFEST_INVALID", "severity": "error", "message": "manifestを安全に読み込めません"}]
    except ProjectLabError as exc:
        return None, [{"code": "MANIFEST_INVALID", "severity": "error", "message": str(exc)}]


def load_manifest(project: Path) -> ProjectManifest:
    manifest, diagnostics = _read_manifest(project)
    if manifest is None:
        message = diagnostics[0]["message"] if diagnostics else ".controldeck/project.jsonがありません"
        raise ProjectLabError(message)
    return manifest


def redact_text(value: str) -> str:
    return SENSITIVE_TEXT.sub(r"\1***", value)


def _manifest_out(manifest: ProjectManifest | None) -> dict[str, Any] | None:
    if manifest is None:
        return None
    return {
        "schemaVersion": manifest.schema_version, "name": manifest.name, "description": manifest.description,
        "profiles": [{
            "id": profile.id, "label": profile.label, "type": profile.type,
            "command": profile.command, "cwd": profile.cwd,
            "environmentNames": sorted(profile.environment), "secretRefs": profile.secret_refs,
            "artifacts": profile.artifacts,
            "watch": profile.watch.model_dump() if profile.watch else None,
        } for profile in manifest.profiles],
    }


def _technologies(project: Path) -> list[str]:
    result: list[str] = []
    if (project / "pyproject.toml").is_file() or list(project.glob("requirements*.txt")) or any(project.glob("*.py")):
        result.append("python")
    package_path = project / "package.json"
    if package_path.is_file():
        result.append("node")
        try:
            package_text = package_path.read_text(encoding="utf-8")[:512_000].lower()
            for needle, label in (("vite", "vite"), ("next", "nextjs"), ("react", "react"), ("vue", "vue")):
                if f'"{needle}"' in package_text and label not in result:
                    result.append(label)
        except OSError:
            pass
    if (project / "CMakeLists.txt").is_file():
        result.append("cmake")
    if (project / "Cargo.toml").is_file():
        result.append("rust")
    if any(project.glob("*.sln")) or any(project.glob("*.csproj")):
        result.append("dotnet")
    if (project / "index.html").is_file():
        result.append("static-web")
    return result


def _git_summary(project: Path) -> dict[str, Any] | None:
    git_dir = project / ".git"
    if not git_dir.exists():
        return None
    branch = "detached"
    try:
        head = (git_dir / "HEAD").read_text(encoding="utf-8").strip()
        if head.startswith("ref: "):
            branch = head.rsplit("/", 1)[-1]
    except OSError:
        pass
    dirty: bool | None = None
    try:
        result = subprocess.run(
            git_guard.command(project, "status", "--porcelain", "--untracked-files=normal"), env=git_guard.environment(os.environ),
            cwd=project, capture_output=True, text=True, timeout=2, check=False,
        )
        if result.returncode == 0:
            dirty = bool(result.stdout.strip())
    except (OSError, subprocess.SubprocessError, git_guard.UnsafeRepository):
        pass
    return {"branch": branch, "dirty": dirty}


def is_artifact_name(name: str) -> bool:
    """この名前の file を、成果物の一覧に出すか。"""
    return (name.lower() not in NON_ARTIFACT_NAMES and Path(name).suffix.lower() in ARTIFACT_KINDS
            and not SENSITIVE_NAME.search(name))


# Add-on が作った物を置く、プロジェクト直下のフォルダ
OUTPUT_DIRECTORY = "assets"


def output_directory(project: Path) -> Path:
    """Add-on が作った物を置く所。無ければ作る（掘るのは直下の 1 段だけで、既にあれば触らない）。"""
    directory = project / OUTPUT_DIRECTORY
    directory.mkdir(exist_ok=True)
    resolved = directory.resolve()
    if not resolved.is_dir() or not _inside(resolved, project):
        raise ProjectLabError("project外のフォルダには置けません")
    return resolved


def _artifact_candidates(project: Path, manifest: ProjectManifest | None) -> list[Path]:
    candidates: set[Path] = set()
    for current, directories, files in os.walk(project, followlinks=False):
        current_path = Path(current)
        depth = len(current_path.relative_to(project).parts)
        directories[:] = [name for name in directories if name not in SKIP_DIRS and not name.startswith(".") and depth < 6]
        for name in files:
            if len(candidates) >= MAX_ARTIFACTS:
                break
            path = current_path / name
            if is_artifact_name(name):
                candidates.add(path)
    if manifest:
        for profile in manifest.profiles:
            for pattern in profile.artifacts:
                for path in itertools.islice(project.glob(pattern), MAX_ARTIFACTS):
                    if len(candidates) >= MAX_ARTIFACTS:
                        break
                    if path.is_file() and is_artifact_name(path.name):
                        candidates.add(path)
    return sorted(candidates, key=lambda item: item.relative_to(project).as_posix())[:MAX_ARTIFACTS]


def _text_preview(path: Path, kind: str) -> tuple[str | None, Any | None]:
    try:
        if path.stat().st_size > MAX_INLINE_TEXT_BYTES:
            return None, None
        text = path.read_text(encoding="utf-8", errors="replace")
        if kind == "json":
            structured = redact(json.loads(text))
            return json.dumps(structured, ensure_ascii=False, indent=2), structured
        if kind == "table":
            dialect = "excel-tab" if path.suffix.lower() == ".tsv" else "excel"
            rows = list(csv.reader(io.StringIO(text), dialect=dialect))[:MAX_CSV_ROWS + 1]
            headers = rows[0] if rows else []
            sensitive_columns = {index for index, header in enumerate(headers) if SENSITIVE_TEXT.search(f"{header}=value")}
            data_rows = [["***" if index in sensitive_columns else cell for index, cell in enumerate(row)] for row in rows[1:MAX_CSV_ROWS + 1]]
            return None, {"headers": headers, "rows": data_rows, "truncated": len(rows) > MAX_CSV_ROWS}
        return redact_text(text[:MAX_INLINE_TEXT_BYTES]), None
    except (OSError, json.JSONDecodeError, csv.Error):
        return None, None


def media_type(path: Path) -> str:
    """配信時のContent-Type。moduleやWASMはMIMEが違うとブラウザが実行しない。"""
    suffix = path.suffix.lower()
    if suffix in EXTRA_MEDIA_TYPES:
        return EXTRA_MEDIA_TYPES[suffix]
    return mimetypes.guess_type(path.name)[0] or "application/octet-stream"


def _uses_external_resources(path: Path) -> bool:
    try:
        if path.stat().st_size > MAX_EXTERNAL_SCAN_BYTES:
            return False
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            return EXTERNAL_REFERENCE.search(handle.read(MAX_EXTERNAL_SCAN_BYTES)) is not None
    except OSError:
        return False


def artifact_info(project: Path, path: Path, *, include_preview: bool = False) -> dict[str, Any] | None:
    try:
        resolved = path.resolve(strict=True)
        if not _inside(resolved, project) or not resolved.is_file():
            return None
        stat = resolved.stat()
    except OSError:
        return None
    suffix = resolved.suffix.lower()
    kind = ARTIFACT_KINDS.get(suffix)
    if not kind:
        return None
    relative = resolved.relative_to(project).as_posix()
    text, structured = _text_preview(resolved, kind) if include_preview else (None, None)
    return {
        "path": relative, "name": resolved.name, "kind": kind,
        "external": kind == "html" and _uses_external_resources(resolved),
        "language": CODE_LANGUAGES.get(suffix, ""),
        "runnable": suffix in FILE_RUNTIMES,
        "mimeType": mimetypes.guess_type(resolved.name)[0] or "application/octet-stream",
        "size": stat.st_size, "modifiedAt": datetime.fromtimestamp(stat.st_mtime, timezone.utc).isoformat(),
        "previewText": text, "structuredPreview": structured,
    }


def project_detail(project_id: str) -> dict[str, Any]:
    project = resolve_project(project_id)
    manifest, diagnostics = _read_manifest(project)
    artifacts = [item for path in _artifact_candidates(project, manifest) if (item := artifact_info(project, path)) is not None]
    stat = project.stat()
    return {
        "id": project_id,
        "name": manifest.name if manifest else project.name,
        "description": manifest.description if manifest else "",
        "createdBy": manifest.created_by if manifest else None,
        "path": str(project),
        "modifiedAt": datetime.fromtimestamp(stat.st_mtime, timezone.utc).isoformat(),
        "technologies": _technologies(project),
        "git": _git_summary(project),
        "manifest": _manifest_out(manifest),
        "diagnostics": diagnostics,
        "artifacts": artifacts,
        "capabilities": {"discovery": True, "artifactPreview": True, "execution": True, "webProxy": True, "llmEvaluation": False},
    }


def list_projects() -> list[dict[str, Any]]:
    root = project_root()
    rows: list[dict[str, Any]] = []
    for candidate in root.iterdir():
        if len(rows) >= MAX_PROJECTS or candidate.name.startswith(".") or not candidate.is_dir():
            continue
        try:
            resolved = candidate.resolve(strict=True)
            if not _inside(resolved, root):
                continue
            manifest, diagnostics = _read_manifest(resolved)
            stat = resolved.stat()
            rows.append({
                "id": candidate.name, "name": manifest.name if manifest else candidate.name,
                "description": manifest.description if manifest else "",
                "createdBy": manifest.created_by if manifest else None,
                "modifiedAt": datetime.fromtimestamp(stat.st_mtime, timezone.utc).isoformat(),
                "technologies": _technologies(resolved), "git": _git_summary(resolved),
                "diagnostics": diagnostics,
                "capabilities": {"discovery": True, "artifactPreview": True, "execution": True, "webProxy": True, "llmEvaluation": False},
                "artifactCount": len(_artifact_candidates(resolved, manifest)),
                "profileCount": len(manifest.profiles) if manifest else 0,
            })
        except (OSError, ProjectLabError):
            continue
    return sorted(rows, key=lambda row: row["modifiedAt"], reverse=True)
