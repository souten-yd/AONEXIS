#!/usr/bin/env python3
"""Run the synthetic primary/acquisition integration tests without machine access.

Usage (use the backend's normal dependency environment):
    python scripts/check-research-integration.py
    python scripts/check-research-integration.py --standard
    python scripts/check-research-integration.py --expanded

No subprocesses or socket contacts from the test child; no private configuration.
The audit guard is a test diagnostic, not a security sandbox for untrusted code.
Standard CI still runs its normal, unrestricted-by-this-helper pytest entry.
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import subprocess
import sys
import tempfile


BACKEND = Path(__file__).resolve().parents[1] / "backend"
FOCUSED = (
    "tests/test_legacy_primary_route.py",
    "tests/test_primary_stop_fallback.py",
    "tests/test_astra_late_oa.py",
    "tests/test_research_acquisition_receipt.py",
)
EXPANDED = FOCUSED + (
    "tests/test_research_explicit_ledger.py",
    "tests/test_research_levels.py",
    "tests/test_research_plan_confirm.py",
    "tests/test_research_gather.py",
    "tests/test_deep_research.py",
    "tests/test_research_flow.py",
    "tests/test_offline_research.py",
)
# Existing broader tests that expect the full app/client or a distinct network-boundary fixture.
# They remain part of the normal CI suite; this helper does not change or replace that suite.
EXCLUDE = (
    "not retired_settings and not audited and not fork_of_secret and not chat_job_in_secret"
    " and not send_in_secret and not pressing_midway and not chat_auto_mode"
    " and not chat_web_mode and not egress_blocked_before"
)


def run_child(root: Path, mode: str) -> int:
    root = root.resolve()

    def inside(path: object) -> None:
        if isinstance(path, (str, bytes, os.PathLike)):
            if not Path(os.fsdecode(path)).resolve().is_relative_to(root):
                raise RuntimeError("test write or database connection outside isolated fixture")

    def guard(event: str, args: tuple) -> None:
        if event == "subprocess.Popen":
            # Optional ROCm feature detection probes available help at import. Make
            # it an absent executable rather than permitting a real hardware utility.
            if isinstance(args[1], (list, tuple)) and tuple(args[1]) == ("/usr/bin/amd-smi", "set", "--help"):
                raise FileNotFoundError("test fixture does not run hardware utilities")
        if event in {
            "socket.connect", "socket.getaddrinfo", "socket.gethostbyname",
            "socket.gethostbyname_ex", "socket.bind", "socket.sendto", "subprocess.Popen", "os.system",
        }:
            raise RuntimeError(f"test guard forbids {event}")
        if event == "sqlite3.connect":
            inside(args[0])
        if event == "open" and isinstance(args[2], int):
            if args[2] & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND):
                inside(args[0])

    sys.addaudithook(guard)
    import pytest

    pytest_args = ["-q", "-p", "no:cacheprovider", "-p", "no:logging", f"--basetemp={root / 'tmp' / 'pytest'}"]
    if mode != "standard":
        pytest_args.append("--noconftest")
    if mode == "expanded":
        pytest_args.extend([*EXPANDED, "-k", EXCLUDE])
    else:
        pytest_args.extend(FOCUSED)
    return pytest.main(pytest_args)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--standard", action="store_true", help="Include normal repo conftest for the focused files")
    modes.add_argument("--expanded", action="store_true", help="Include broader synthetic regression tests (no conftest)")
    parser.add_argument("--child", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    mode = "standard" if args.standard else "expanded" if args.expanded else "focused"
    if args.child is not None:
        return run_child(args.child, mode)

    with tempfile.TemporaryDirectory(prefix="research-integration-") as folder:
        root = Path(folder).resolve()
        for name in ("home", "tmp", "data", "config", "cache", "state", "sandbox", "attachments"):
            (root / name).mkdir()
        config = root / "config.yaml"
        config.write_text(
            f"data_dir: {root / 'data'}\nserver:\n  host: 127.0.0.1\n  port: 18765\n"
            f"files:\n  allowed_roots: [{root / 'sandbox'}]\n  mount_roots: []\n"
            f"commander:\n  workdir_roots: [{root / 'sandbox'}]\n",
            encoding="utf-8",
        )
        env = {
            "PATH": os.defpath,
            "HOME": str(root / "home"), "TMPDIR": str(root / "tmp"),
            "XDG_CONFIG_HOME": str(root / "config"), "XDG_CACHE_HOME": str(root / "cache"),
            "XDG_STATE_HOME": str(root / "state"),
            "CONTROL_DECK_CONFIG": str(config), "CONTROL_DECK_DB_URL": f"sqlite:///{root / 'test.db'}",
            "CONTROL_DECK_NO_MACHINE_TASKS": "1", "CONTROL_DECK_NEWS_AUTO": "0",
            "CONTROL_DECK_TRANSLATE_LOOP": "0", "CONTROL_DECK_ATLAS_LOOP": "0",
            "CONTROL_DECK_RENDER_WORKERS": "0", "CONTROL_DECK_ATTACHMENTS_DIR": str(root / "attachments"),
            "PYTHONPATH": str(BACKEND), "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
        }
        command = [sys.executable, "-B", str(Path(__file__).resolve()), "--child", str(root)]
        if mode != "focused":
            command.append(f"--{mode}")
        return subprocess.run(command, cwd=BACKEND, env=env, check=False).returncode


if __name__ == "__main__":
    raise SystemExit(main())
