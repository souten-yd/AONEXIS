"""Opt-in test runner; audit isolation is defense in depth, not an OS sandbox."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import sysconfig
import threading
from urllib.parse import unquote

ROOT = Path(sys.argv[1]).resolve(strict=True)
BACKEND = Path(sys.argv[2]).resolve(strict=True)
HERE = Path(__file__).resolve().parent
assert HERE.parent.parent == BACKEND
assert ROOT.name.startswith("knowledge-lineage.") and ROOT.is_dir()
assert not ROOT.is_relative_to(BACKEND)
assert os.environ["HOME"] == str(ROOT / "home")
assert os.environ["CONTROL_DECK_CONFIG"] == str(ROOT / "config.yaml")
assert os.environ["CONTROL_DECK_DB_URL"] == f"sqlite:///{ROOT}/test.db"
# Configuration contains ONLY synthetic workspace locations. JSON is valid YAML.
(ROOT / "config.yaml").write_text(json.dumps({
    "data_dir": str(ROOT / "data"),
    "server": {"host": "127.0.0.1", "port": 18765},
    "files": {"allowed_roots": [str(ROOT)], "mount_roots": []},
    "commander": {"workdir_roots": [str(ROOT)]},
}), encoding="utf-8")
sys.path[:0] = [str(BACKEND), str(HERE)]

# Allow package/source and ordinary system-library reads, not arbitrary home,
# mounted data or checkout data. Interpreter/venv is an explicitly chosen,
# trusted dependency environment. Do not run against an untrusted checkout.
READ_ROOTS = tuple(p.resolve() for p in (
    ROOT, BACKEND / "app", BACKEND / "tests", HERE,
    *(Path(sysconfig.get_path(k)) for k in ("stdlib", "platstdlib", "purelib", "platlib")),
    Path("/usr/lib"), Path("/usr/local/lib"),
    Path("/usr/share/zoneinfo"), Path("/usr/share/mime"), Path("/lib"), Path("/lib64"),
))
assert Path("/") not in READ_ROOTS
READ_FILES = {p.resolve() for p in (
    BACKEND / "pyproject.toml", Path("/etc/localtime"), Path("/etc/mime.types"),
    Path("/dev/null"), Path("/dev/urandom"), Path("/dev/random"),
)}


def path_at(value, dir_fd=None):
    if isinstance(value, int) and not isinstance(value, bool):
        value = os.readlink(f"/proc/self/fd/{value}")
    if not isinstance(value, (str, bytes, os.PathLike)):
        raise RuntimeError("isolation rejects an unbound filesystem reference")
    path = Path(os.fsdecode(value))
    if not path.is_absolute() and isinstance(dir_fd, int) and dir_fd >= 0:
        # Python's shutil uses fd-relative operations. Resolve only its owned
        # directory descriptor; a foreign descriptor is rejected below.
        path = Path(os.readlink(f"/proc/self/fd/{dir_fd}")) / path
    return path.resolve()


def require_write(value, dir_fd=None):
    if not path_at(value, dir_fd).is_relative_to(ROOT):
        raise RuntimeError("isolated gate forbids filesystem mutation outside workspace")


def require_read(value):
    path = path_at(value)
    if path not in READ_FILES and not any(path.is_relative_to(base) for base in READ_ROOTS):
        raise RuntimeError("isolated gate forbids filesystem read outside test/source/dependencies")


# open audit events omit dir_fd. Keep its exact resolved context in the same
# thread while calling the real os.open (do not change its fd semantics).
_open_at = threading.local()
_real_os_open = os.open


def guarded_os_open(path, flags, mode=0o777, *, dir_fd=None):
    previous = getattr(_open_at, "path", None)
    if dir_fd is not None:
        _open_at.path = path_at(path, dir_fd)
    try:
        return _real_os_open(path, flags, mode, dir_fd=dir_fd)
    finally:
        _open_at.path = previous


os.open = guarded_os_open

violations = []


def audit(event, args):
    # Probe deliberately reports capability unavailable without spawning anything.
    if event == "subprocess.Popen" and list(args[1]) == ["/usr/bin/amd-smi", "set", "--help"]:
        raise FileNotFoundError("synthetic runner: no hardware utility")
    try:
        if event in {
            "socket.connect", "socket.connect_ex", "socket.getaddrinfo", "socket.gethostbyname",
            "socket.gethostbyname_ex", "socket.gethostbyaddr", "socket.getnameinfo",
            "socket.bind", "socket.sendto", "socket.sendmsg",
            "subprocess.Popen", "os.system", "os.exec", "os.posix_spawn", "os.spawn",
            "os.fork", "os.forkpty", "os.kill", "os.killpg",
        }:
            raise RuntimeError("isolated gate forbids " + event)
        if event == "sqlite3.connect" and args[0] != ":memory:":
            database = os.fsdecode(args[0])
            if database.startswith("file:"):
                path, sep, query = database[5:].partition("?")
                if not sep or query != "mode=ro" or not path.startswith("/"):
                    raise RuntimeError("isolated gate forbids unbound SQLite URI")
                require_write(unquote(path))
            else:
                require_write(database)
        if event == "open" and isinstance(args[0], (str, bytes, os.PathLike)):
            flags = args[2] or 0
            value = getattr(_open_at, "path", None) or args[0]
            if flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND):
                require_write(value)
            else:
                require_read(value)
        if event in {"os.remove", "os.rmdir", "os.mkdir"}:
            require_write(args[0], args[-1])
        if event in {"os.rename", "os.link"}:
            require_write(args[0], args[2])
            require_write(args[1], args[3])
        if event == "os.symlink":
            require_write(args[1], args[2])
            require_write(args[0])
        if event in {"os.chmod", "os.chown", "os.utime"}:
            require_write(args[0], args[-1])
        if event == "os.truncate":
            require_write(args[0])
    except RuntimeError:
        violations.append(event)
        raise


sys.addaudithook(audit)
import pytest
# test_reader_harness imports test_docextract only for pure fixture helpers.
# Its tests.conftest import is solely for a constant used by unrelated HTTP
# tests. Do not bootstrap app.main or host monitoring for this one EPUB test.
from types import ModuleType
headers_only = ModuleType("tests.conftest")
headers_only.CSRF_HEADERS = {"X-Requested-With": "ControlDeck"}
sys.modules["tests.conftest"] = headers_only
# Storage checks are real, but don't inspect actual host mount topology:
# the only admitted target is the synthetic local workspace.
from app.knowledge import storage


def synthetic_filesystem(path):
    require_write(path)
    return {"mount": str(ROOT), "fstype": "fixture", "network": False, "source": "fixture"}


storage.filesystem = synthetic_filesystem
# psutil's Linux import initializes CPU-stat caches. Supply fixed test values
# only for this exact import, rather than permitting a host /proc/stat read.
import builtins
import io

_real_open = builtins.open
_CPU_STAT = b"cpu 1 0 1 100 0 0 0 0 0 0\ncpu0 1 0 1 100 0 0 0 0 0 0\nintr 0\n"


def fixed_cpu_stat(file, mode="r", *args, **kwargs):
    if file == "/proc/stat" and mode == "rb":
        return io.BytesIO(_CPU_STAT)
    return _real_open(file, mode, *args, **kwargs)


builtins.open = fixed_cpu_stat
try:
    import psutil  # noqa: F401
finally:
    builtins.open = _real_open

# Choose a fixed CPU model-file variant at import, not the host CPU features.
# No reranker model is loaded or executed by this harness.
_read_text = Path.read_text


def fixed_cpu_probe(path, *args, **kwargs):
    if path == Path("/proc/cpuinfo"):
        return "flags : avx2\n"
    return _read_text(path, *args, **kwargs)


Path.read_text = fixed_cpu_probe
try:
    from app.workflows import cpu_reranker  # noqa: F401
finally:
    Path.read_text = _read_text

files = [str(HERE / name) for name in (
    "test_asset_lineage.py", "test_url_lineage.py", "test_prework.py", "test_origin_scope.py", "test_pdf_resume_scope.py",
)]
files += [
    "tests/test_knowledge_url_origin.py",
    "tests/test_knowledge_store.py",
    "tests/test_reader_harness.py::test_epub_is_read_with_the_standard_library_and_split_by_chapter",
    "tests/test_policy_sheet.py",
    "tests/test_standards_license.py",
]
result = pytest.main([
    "-q", "-p", "no:cacheprovider", "-p", "no:logging", "--noconftest",
    "--basetemp", str(ROOT / "tmp" / "pytest"), *files,
])
if violations:
    print(f"Forbidden audit operations: {len(violations)} ({', '.join(sorted(set(violations)))})", file=sys.stderr)
    raise SystemExit(1)
print("Forbidden audit operations: 0")
raise SystemExit(result)
