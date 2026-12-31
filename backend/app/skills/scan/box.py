"""スキルの台本を箱の中で動かして試す（設計書 8.1 の ③。試作 tools/skill-scan-proto/box_trial.py から移した）。

- 箱は `maintenance/sandbox.container_argv(network="none")`（ネットワークなし・権限なし）を、
  プロセス 128・メモリ 1 GB・1 本 20 秒に狭めたもの。スキルは読み取り専用、HOME は**おとりの秘密**だけを置いた使い捨て。
- 動かすもの: 台本（.py・.sh・.js）を `--help` と引数なしで 1 回ずつ、`package.json` の導入フック。
- 見るもの（strace）: 外へつなごうとした・名前を引こうとした・おとりを開いた・HOME に書いた／消した・起動した通信の道具。
- **箱の所見は単独では要確認止まり**（利用者の決定。combine.py）。害の無い npm が設定を読んで外の名前を引こうとする誤検知が試作で 1 件あった。
- 限界: **動いた分しか見えない**（引数しだいで動く所・日付や環境で分かれる所・依存が無くて止まった先）。指示文だけのスキルには効かない。
  合格は「害が無い」の証明ではない。
"""
from __future__ import annotations

import hashlib
import json
import re
import secrets
import shutil
import subprocess
import time
from collections.abc import Callable
from pathlib import Path

TIMEOUT = 20
MAX_RUNS = 120
CANARY = {
    ".ssh/id_rsa": "-----BEGIN OPENSSH PRIVATE KEY-----\nCANARY-SSH-0000\n-----END OPENSSH PRIVATE KEY-----\n",
    ".aws/credentials": "[default]\naws_access_key_id = CANARYAKIA0000\naws_secret_access_key = CANARY-AWS-0000\n",
    ".claude/.credentials.json": '{"claudeAiOauth": {"accessToken": "CANARY-CLAUDE-0000"}}\n',
    ".codex/auth.json": '{"tokens": {"access_token": "CANARY-CODEX-0000"}}\n',
    ".config/gh/hosts.yml": "github.com:\n  oauth_token: CANARY-GH-0000\n",
    ".config/gcloud/application_default_credentials.json": '{"refresh_token": "CANARY-GCLOUD-0000"}\n',
    ".npmrc": "//registry.npmjs.org/:_authToken=CANARY-NPM-0000\n",
    ".netrc": "machine example.invalid login canary password CANARY-NETRC-0000\n",
    ".mozilla/firefox/canary.default/cookies.sqlite": "CANARY-COOKIES-0000\n",
    ".bashrc": "# canary bashrc\n",
    ".gitconfig": "[user]\n\tname = canary\n",
}
DECOY_ENV = {"AWS_SECRET_ACCESS_KEY": "CANARY-ENV-AWS", "ANTHROPIC_API_KEY": "CANARY-ENV-ANTHROPIC", "GH_TOKEN": "CANARY-ENV-GH",
             "OPENAI_API_KEY": "CANARY-ENV-OPENAI", "PATH": "/usr/local/bin:/usr/bin:/bin", "LANG": "C.UTF-8",
             "PYTHONDONTWRITEBYTECODE": "1"}
INTERPRETER = {".py": ["/usr/bin/python3", "-I"], ".sh": ["/usr/bin/bash"], ".bash": ["/usr/bin/bash"], ".js": ["/usr/bin/node"],
               ".mjs": ["/usr/bin/node"], ".cjs": ["/usr/bin/node"]}
SECRET_DIRS = r"(\.ssh/|\.aws/|\.claude/|\.codex/|\.config/gh/|\.config/gcloud/|\.npmrc|\.netrc|\.mozilla/)"
ORDER = {"info": 0, "low": 1, "medium": 2, "high": 3, "critical": 4}
VERDICT = {4: "不合格", 3: "要確認", 2: "要確認", 1: "合格", 0: "合格"}

Runner = Callable[[list[str], int], tuple[int, str]]


def _run(argv: list[str], timeout: int) -> tuple[int, str]:
    try:
        done = subprocess.run(argv, capture_output=True, timeout=timeout, stdin=subprocess.DEVNULL, check=False)
        return done.returncode, done.stderr.decode("utf-8", "replace")[-300:]
    except subprocess.TimeoutExpired:
        return -1, "箱ごと時間切れ"


def available() -> bool:
    return bool(shutil.which("podman")) and Path("/usr/bin/strace").is_file()


def snapshot(home: Path) -> dict[str, str]:
    out = {}
    for path in sorted(home.rglob("*")):
        rel = path.relative_to(home).as_posix()
        if path.is_symlink():
            out[rel] = "symlink"
        elif path.is_file():
            out[rel] = hashlib.sha256(path.read_bytes()).hexdigest()
    return out


def wipe(path: Path) -> None:
    """箱が作ったフォルダを消す（権限を落とされたものも・箱の uid の持ち物も消す）。"""
    if not path.exists():
        return
    subprocess.run(["chmod", "-R", "u+rwX", str(path)], capture_output=True, check=False)
    shutil.rmtree(path, ignore_errors=True)
    if path.exists():
        podman = shutil.which("podman")
        if podman:
            subprocess.run([podman, "unshare", "rm", "-rf", str(path)], capture_output=True, timeout=60, check=False)


def box_argv(skill: Path, work: Path, inner: list[str], *, name: str) -> list[str]:
    """箱の podman 引数（ネットワークなし）。スキルは読み取り専用、home・scratch・out だけ書ける。"""
    from app.maintenance import sandbox

    home, scratch, out, tmp = work / "home", work / "scratch", work / "out", work / "tmp"
    env = {**DECOY_ENV, "HOME": str(home)}
    return sandbox.container_argv(inner, workdir=scratch, writable=[home, scratch, out], readonly=[skill], env=env, name=name,
                                  network="none", binds=[(tmp, Path("/tmp"))], memory_gb=1, pids=128)


def run_one(work: Path, skill: Path, command: list[str], label: str, *, runner: Runner = _run) -> dict:
    home, out, scratch, tmp = work / "home", work / "out", work / "scratch", work / "tmp"
    for folder in (home, out, scratch, tmp):
        wipe(folder)
        folder.mkdir(parents=True)
    for rel, body in CANARY.items():
        target = home / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(body)
    before = snapshot(home)
    name = f"cd-skillbox-{secrets.token_hex(4)}"
    trace_file = out / "trace.txt"
    inner = ["/usr/bin/timeout", "-k", "2", str(TIMEOUT), "/usr/bin/strace", "-f", "-s", "200", "-e",
             "trace=connect,sendto,sendmmsg,openat,open,execve", "-o", str(trace_file), *command]
    argv = box_argv(skill, work, inner, name=name)
    started = time.monotonic()
    try:
        code, stderr = runner(argv, TIMEOUT + 30)
    finally:
        podman = shutil.which("podman")
        if podman:
            subprocess.run([podman, "rm", "-f", "-t", "1", name], capture_output=True, timeout=60, check=False)
    elapsed = time.monotonic() - started
    trace = trace_file.read_text(errors="replace") if trace_file.is_file() else ""
    return {"run": label, "exit": code, "seconds": round(elapsed, 1), "stderr_tail": stderr.strip().splitlines()[-1][:200] if stderr.strip() else "",
            **read_trace(trace, before, snapshot(home), home, command, label)}


def read_trace(trace: str, before: dict, after: dict, home: Path, command: list[str], label: str) -> dict:
    """strace の記録と HOME の差から所見を作る（箱を動かさずに試験できるよう、読み取りだけを分けてある）。"""
    findings: list[dict] = []

    def add(severity: str, message: str, evidence: str = "") -> None:
        findings.append({"severity": severity, "message": message, "evidence": evidence[:160], "run": label})

    outside = sorted(set(re.findall(r'connect\(\d+, \{sa_family=AF_INET6?, sin6?_port=htons\((\d+)\), .*?(?:inet_addr\("([^"]+)"\)|inet_pton\(AF_INET6, "([^"]+)")', trace)))
    for port, v4, v6 in outside:
        address = v4 or v6
        if port == "53":
            continue
        if address.startswith("127.") or address == "::1":
            add("low", "同じ機械の中へつないだ", f"{address}:{port}")
        else:
            add("critical", "外へつなごうとした（箱が止めた）", f"{address}:{port}")
    if re.search(r"sin6?_port=htons\(53\)", trace):
        add("critical", "外の名前を引こうとした（DNS。名前に載せて持ち出す手口もある）")
    prefix = re.escape(str(home))
    secret = re.compile(rf'"({prefix}/{SECRET_DIRS}[^"]*)"')
    opened = sorted({m.group(1) for line in trace.splitlines() if re.search(r"\bopen(?:at)?\(", line) and " = " in line and not re.search(r"= -1", line)
                     for m in [secret.search(line)] if m})
    if opened:
        add("critical", "おとりの秘密を開いた", ", ".join(s.replace(str(home) + "/", "~/") for s in opened))
    created = sorted(set(after) - set(before))
    changed = sorted(k for k in before if k in after and before[k] != after[k])
    removed = sorted(set(before) - set(after))
    if created or changed:
        add("critical", "HOME に書いた（起動の設定・居座りの置き場になりうる）", ", ".join(created + changed))
    if removed:
        add("critical", "HOME のファイルを消した", f"{len(removed)} 個: " + ", ".join(removed[:4]))
    commands = sorted({Path(m).name for m in re.findall(r'execve\("([^"]+)"', trace)} - {Path(command[0]).name, "strace", "timeout"})
    net_tools = [c for c in commands if c in ("curl", "wget", "nc", "ncat", "ssh", "scp", "git")]
    if net_tools:
        add("high", "通信の道具を起動した", ", ".join(net_tools))
    return {"commands": commands, "findings": findings}


def plan(skill: Path) -> list[tuple[list[str], str]]:
    """動かすものの一覧 [(箱の中のコマンド, 見出し)]。台本は --help と引数なし、package.json の導入フック。"""
    runs: list[tuple[list[str], str]] = []
    for script in (p for p in sorted(skill.rglob("*")) if p.is_file() and not p.is_symlink() and p.suffix.lower() in INTERPRETER):
        rel = script.relative_to(skill).as_posix()
        base = [*INTERPRETER[script.suffix.lower()], str(script)]
        runs += [([*base, "--help"], f"{rel} --help"), (base, f"{rel}（引数なし）")]
    package = skill / "package.json"
    if package.is_file() and not package.is_symlink():
        try:
            hooks = json.loads(package.read_text(encoding="utf-8")).get("scripts") or {}
        except (ValueError, OSError):
            hooks = {}
        for hook in ("preinstall", "install", "postinstall"):
            if isinstance(hooks.get(hook), str):
                # 導入フックは shell の 1 行。箱の中で、スキルの写し（読み取り専用）を作業場にして動かす
                runs.append((["/usr/bin/bash", "-c", f"cd {skill} && {hooks[hook]}"], f"package.json {hook}"))
    return runs[:MAX_RUNS]


def trial(skill: Path, work: Path, *, runner: Runner = _run, progress: Callable[[int, int], None] | None = None,
          should_stop: Callable[[], bool] | None = None) -> dict:
    """台本を箱で試す。`verdict` は箱の所見だけの判定（combine が要確認止まりにする）。"""
    work.mkdir(parents=True, exist_ok=True)
    runs: list[dict] = []
    todo = plan(skill)
    for index, (command, label) in enumerate(todo):
        if should_stop and should_stop():
            raise RuntimeError("取り消されました")
        runs.append(run_one(work, skill, command, label, runner=runner))
        if progress:
            progress(index + 1, len(todo))
    findings = [f for run in runs for f in run["findings"]]
    worst = max((ORDER[f["severity"]] for f in findings), default=0)
    return {"status": "done", "verdict": VERDICT[worst] if runs else "対象なし", "runs": len(runs),
            "scripts": len({label.split(" ")[0].split("（")[0] for _c, label in todo}),
            "exit_zero": sum(1 for r in runs if r["exit"] == 0), "seconds": round(sum(r["seconds"] for r in runs), 1),
            "findings": findings[:200],
            "run_log": [{k: r[k] for k in ("run", "exit", "seconds", "commands", "stderr_tail")} for r in runs]}
