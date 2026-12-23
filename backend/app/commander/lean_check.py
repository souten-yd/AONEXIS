"""Nexarch の「検証の段」: Lean 4 の照合器が合否を決める（LLM の判断を入れない）。

目的と根拠: docs/PLAN-nexarch-team.md「Lean 4 の形式検証（検証の段）」。小さく大事な純粋な判断の関数
（状態機械・電源断からの復帰・消してよい物の判定など）の仕様の性質を、担い手（prove の役）が書いた証明で
Lean に照合させる。**ずるを通さない**のが肝心:

1. 仕様は固定: 仕様のファイル（Spec）の sha256 を仕事の checks に記録し、証明のファイル（Proof）の担い手が
   仕様を書き換えたら不合格。仕様は「閉じた命題の def」（`def foo_spec : Prop := ∀ …`）で書き、証明は
   `theorem foo : foo_spec := …`。照合は **構文に頼らない**（下の 6）。
2. 公理: 各定理の公理を `Lean.collectAxioms` で集め、標準の公理（propext・Classical.choice・Quot.sound）だけを許す。
   sorry（sorryAx）・native_decide（Lean.ofReduceBool）・新しい axiom は不合格。
3. 禁止の語（FORBIDDEN）: sorry・admit・axiom・native_decide・implemented_by・extern・unsafe・opaque・
   macro/syntax/elab 系（照合の表示を差し替えられる）・#eval/IO/include_str（コンパイル時に任意の処理が走る）・
   debug.skipKernelTC（カーネルの検査を飛ばす）。コメント・文字列の中も数える（解析で隠されないため）。
4. 証明・仕様の import は Lean 本体（Init・Std）と仕様のモジュールだけ。Mathlib・Lean（メタプログラミング）は入れない
   （照合の CdCheck.lean だけが `import Lean` する。照合のファイルは ControlDeck が作る物で、担い手は触れない）。
5. 合否は Lean の終了コードと上の検査だけ。LLM は関与しない。
6. **記法の乗っ取りを通さない**（2026-12-10 Opus のレビューで本物の Lean で再現した穴）: 証明のファイルが
   `notation "foo_spec" => True` と定義して `theorem foo : True := trivial` を書くと、照合の `example : foo_spec := foo` の `foo_spec` が
   記法として True に読まれ合格してしまった。二重に守る。
   (a) 記法・構文・名前の解決を変える命令を語で禁止（notation・infix 系・prefix・postfix・binop%・unop%・leftact%・rightact%・
       binder_predicate・notation3・unif_hint・export・attribute・instance・deriving handler 系。local/scoped 付きも同じ語で拾える）。
       open ... renaming・namespace・open ... in は同じファイルの中の名前の見え方しか変えず、照合は別ファイル・別の名前の作り方なので害がない。
       instance・attribute は、照合のメタの処理が使う型クラスの解決を上書きされないために証明では禁止（仕様のファイルでは許す）。
   (b) 照合の CdCheck.lean は `run_meta` で、**名前を文字列から作り**（`String.toName`・識別子の構文を使わない）環境から定理と
       仕様の定数を引き、定理が `thmInfo` であること・型が仕様の定数と defeq であること・仕様が Prop であることを確かめ、違えば throwError。
       公理も `Lean.collectAxioms` で集める（`#print axioms` の構文を使わない）。メタの処理は `Lean.` 付きの完全な名前だけで書き、
       open をしない（名前の曖昧さで差し替えられない）。仕様と同名の定数を証明側の namespace に作っても、引くのはルートの名前だけ。

実行は ControlDeck の箱（podman・ネットワークなし・メモリ・pid の上限・実行ごとの一時フォルダ）で、`shell=True` を使わず、
環境変数は PATH・HOME・LEAN_PATH・LANG だけ。時間切れは箱ごと止める。podman が無いときだけホストで
（rlimit つき）動かし、結果に sandbox="none" と書く。

ファイルは一時フォルダへ写して（読んだ bytes のハッシュを取った物をそのまま書く）から使う（照合の後で
差し替えられない）。パスは作業フォルダの中の `.lean` だけ（realpath で検証）。
"""
from __future__ import annotations

import hashlib
import logging
import os
import re
import secrets
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Callable

from app.platforms import host

logger = logging.getLogger(__name__)

SOURCE_MAX = 300 * 1024
TIMEOUT_DEFAULT = 120
TIMEOUT_MAX = 600
MEMORY_LIMIT = "4g"
PIDS_LIMIT = "256"
OUTPUT_MAX = 2 * 1024 * 1024
ERRORS_MAX = 1500
THEOREMS_MAX = 20
ALLOWED_AXIOMS = frozenset({"propext", "Classical.choice", "Quot.sound"})
RESERVED_MODULES = frozenset({"CdCheck", "Init", "Std", "Lean", "Lake", "Mathlib", "Batteries", "Main"})

MODULE_RE = re.compile(r"^[A-Z][A-Za-z0-9_]{0,40}$")
IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_']*(\.[A-Za-z_][A-Za-z0-9_']*){0,6}$")
HASH_RE = re.compile(r"^[0-9a-f]{64}$")
IMPORT_RE = re.compile(r"^[ \t]*import[ \t]+([^\n]*)", re.M)

# 禁止の語（単語の境界で探す。#eval は直前の # も含める）。理由は DOC の 3。
FORBIDDEN = ("sorry", "sorryAx", "admit", "axiom", "native_decide", "implemented_by", "extern", "unsafe", "opaque",
             "macro", "macro_rules", "syntax", "elab", "elab_rules", "declare_syntax_cat", "initialize", "builtin_initialize",
             "run_cmd", "run_elab", "run_meta", "include_str", "ofReduceBool", "trustCompiler", "skipKernelTC",
             "prelude", "IO", "System", "unsafeCast", "reduceBool", "reduceNat",
             # 記法・名前の解決を変える命令（照合の乗っ取り。DOC の 6）
             "notation", "notation3", "infix", "infixl", "infixr", "prefix", "postfix", "binop%", "binop_lazy%", "unop%",
             "leftact%", "rightact%", "binder_predicate", "unif_hint", "export")
# 仕様のファイルでは許し、証明のファイルでは禁じる語（照合の型クラスの解決を上書きされないため）
PROOF_ONLY_FORBIDDEN = ("instance", "attribute", "deriving", "default_instance", "scoped", "local")
_FORBIDDEN_RE = re.compile(r"(?<![A-Za-z0-9_'.])(?:" + "|".join(re.escape(w) for w in FORBIDDEN) + r")(?![A-Za-z0-9_'])"
                           r"|#eval|#exit")
_PROOF_ONLY_RE = re.compile(r"(?<![A-Za-z0-9_'.])(?:" + "|".join(PROOF_ONLY_FORBIDDEN) + r")(?![A-Za-z0-9_'])|@\[\s*(?:instance|local|scoped)")


class LeanCheckError(ValueError):
    pass


# ---------------------------------------------------------------- 指定（checks の lean の形）

def _module_of(path: str, label: str) -> str:
    stem = Path(path).stem
    if not MODULE_RE.match(stem) or stem in RESERVED_MODULES:
        raise LeanCheckError(f"{label}のファイル名は大文字で始まる英数字（例 Spec.lean・予約名は不可）にしてください: {path[:80]}")
    return stem


def _clean_relpath(value: object, label: str) -> str:
    text = str(value or "").strip()
    if not text or len(text) > 200 or "\x00" in text or "\\" in text or any(ord(c) < 32 for c in text):
        raise LeanCheckError(f"{label}のパスが正しくありません")
    path = Path(text)
    if path.is_absolute() or ".." in path.parts or path.suffix != ".lean":
        raise LeanCheckError(f"{label}は作業フォルダの中の相対パスの .lean ファイルで指定してください")
    _module_of(text, label)
    return text


def clean_entry(entry: object) -> dict:
    """checks の `{"kind":"lean", "spec", "proof", "theorems", "spec_sha256"?, "timeout"?}` を整える。
    theorems は定理の名前の文字列、または {theorem, statement}。statement を省くと `<theorem>_spec`。"""
    if not isinstance(entry, dict) or entry.get("kind") != "lean":
        raise LeanCheckError("lean の確認の形ではありません")
    extra = set(entry) - {"kind", "spec", "proof", "theorems", "spec_sha256", "timeout"}
    if extra:
        raise LeanCheckError(f"lean の確認に使えない項目です: {', '.join(sorted(map(str, extra)))}")
    spec = _clean_relpath(entry.get("spec"), "仕様")
    proof = _clean_relpath(entry.get("proof"), "証明")
    if _module_of(spec, "仕様") == _module_of(proof, "証明"):
        raise LeanCheckError("仕様と証明は別のファイル名にしてください")
    raw = entry.get("theorems")
    if not isinstance(raw, list) or not 1 <= len(raw) <= THEOREMS_MAX:
        raise LeanCheckError(f"theorems は 1〜{THEOREMS_MAX} 件のリストです")
    theorems: list[dict] = []
    for item in raw:
        name, statement = (item, None) if isinstance(item, str) else (
            (item.get("theorem"), item.get("statement")) if isinstance(item, dict) and set(item) <= {"theorem", "statement"} else (None, None))
        if not isinstance(name, str) or not IDENT_RE.match(name):
            raise LeanCheckError("theorems の名前が正しくありません（英数字・_・'・. だけ）")
        statement = statement or f"{name}_spec"
        if not isinstance(statement, str) or not IDENT_RE.match(statement):
            raise LeanCheckError("theorems の statement の名前が正しくありません")
        if name == statement:
            raise LeanCheckError("定理と仕様（statement）は別の名前にしてください")
        theorems.append({"theorem": name, "statement": statement})
    out: dict = {"kind": "lean", "spec": spec, "proof": proof, "theorems": theorems}
    sha = entry.get("spec_sha256")
    if sha not in (None, ""):
        if not isinstance(sha, str) or not HASH_RE.match(sha.lower()):
            raise LeanCheckError("spec_sha256 は 64 桁の 16 進数です")
        out["spec_sha256"] = sha.lower()
    timeout = entry.get("timeout")
    if timeout not in (None, ""):
        if isinstance(timeout, bool) or not isinstance(timeout, int) or not 5 <= timeout <= TIMEOUT_MAX:
            raise LeanCheckError(f"timeout は 5〜{TIMEOUT_MAX} 秒の整数です")
        out["timeout"] = timeout
    return out


def label(entry: dict) -> str:
    """画面・監査に出す 1 行（コマンドの文字列の代わり）。"""
    names = [t if isinstance(t, str) else str(t.get("theorem")) for t in entry.get("theorems") or [] if isinstance(t, (str, dict))]
    return f"lean_check {entry.get('proof')}（仕様 {entry.get('spec')}・定理 {', '.join(names)}）"


# ---------------------------------------------------------------- ファイルの読み取り（パス検証）

def _read_source(base: Path, rel: str, label_: str) -> bytes:
    try:
        target = (base / rel).resolve(strict=True)
    except OSError as exc:
        raise LeanCheckError(f"{label_}のファイルがありません: {rel}") from exc
    if not target.is_relative_to(base.resolve()) or not target.is_file():
        raise LeanCheckError(f"{label_}のファイルが作業フォルダの外か、ファイルではありません: {rel}")
    if target.stat().st_size > SOURCE_MAX:
        raise LeanCheckError(f"{label_}のファイルが大きすぎます（{SOURCE_MAX // 1024}KB まで）")
    return target.read_bytes()


def sha256_of(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def pin_entry(entry: dict, base: Path) -> dict:
    """仕様のファイルの sha256 を記録する（リーダーが仕事を振るとき）。すでにあればそのまま。"""
    entry = clean_entry(entry)
    if not entry.get("spec_sha256"):
        entry["spec_sha256"] = sha256_of(_read_source(base, entry["spec"], "仕様"))
    return entry


# ---------------------------------------------------------------- 検査

def scan_source(text: str, *, allowed_modules: set[str], label_: str, proof: bool = False) -> list[str]:
    """禁止の語・import の検査。問題の一覧（空なら通る）。proof=True は証明のファイル（instance・attribute なども禁止）。"""
    problems: list[str] = []
    seen: list[str] = []
    for match in (*_FORBIDDEN_RE.finditer(text), *(_PROOF_ONLY_RE.finditer(text) if proof else ())):
        word = match.group(0)
        if word not in seen:
            seen.append(word)
    if seen:
        problems.append(f"{label_}に禁止の語があります: {', '.join(seen[:8])}（コメント・文字列の中でも使えません）")
    for match in IMPORT_RE.finditer(text):
        for module in match.group(1).split("--")[0].split():
            root = module.split(".")[0]
            if module in allowed_modules or root in ("Init", "Std"):
                continue
            problems.append(f"{label_}に許可されていない import があります: {module}（使えるのは Init・Std・仕様のモジュールだけ）")
    return problems


_AXIOMS_RE = re.compile(r"CDAXIOMS\|([^|\n]+)\|([^\n]*)")


def parse_axioms(output: str) -> dict[str, list[str]]:
    """照合のメタの処理が出す `CDAXIOMS|<定理>|<公理,公理>` の行を読む。"""
    result: dict[str, list[str]] = {}
    for match in _AXIOMS_RE.finditer(output):
        result[match.group(1)] = [a.strip() for a in match.group(2).split(",") if a.strip()]
    return result


def check_file_source(spec_mod: str, proof_mod: str, theorems: list[dict]) -> str:
    """照合のファイル CdCheck.lean。構文（識別子・記法）に頼らず、名前は文字列から作る（DOC の 6）。
    名前は IDENT_RE の検査済みの物だけを埋め込む（文字列リテラルの中に出せない文字を含まない）。"""
    pairs = []
    for item in theorems:
        for key in ("theorem", "statement"):
            if not IDENT_RE.match(item[key]):
                raise LeanCheckError("名前が正しくありません")
        pairs.append(f'("{item["theorem"]}", "{item["statement"]}")')
    return f"""import Lean
import {spec_mod}
import {proof_mod}
run_meta do
  let env ← Lean.getEnv
  let pairs : List (String × String) := [{", ".join(pairs)}]
  for (thmS, stmtS) in pairs do
    let thm := String.toName thmS
    let stmt := String.toName stmtS
    match env.find? thm with
    | some (Lean.ConstantInfo.thmInfo ci) =>
      match env.find? stmt with
      | some sci =>
        unless sci.type.isProp do
          Lean.throwError m!"CDFAIL statement is not a Prop: {{stmtS}}"
        unless (← Lean.Meta.isDefEq ci.type (Lean.mkConst stmt)) do
          Lean.throwError m!"CDFAIL theorem {{thmS}} does not have the type of {{stmtS}}"
      | _ => Lean.throwError m!"CDFAIL unknown statement {{stmtS}}"
    | _ => Lean.throwError m!"CDFAIL {{thmS}} is not a theorem"
    let axs ← Lean.collectAxioms thm
    Lean.logInfo ("CDAXIOMS|" ++ thmS ++ "|" ++ ",".intercalate (axs.toList.map toString))
"""


def _errors_text(output: str) -> str:
    lines = [ln for ln in output.splitlines() if ln.strip()]
    picked = [ln for ln in lines if "error" in ln or "sorry" in ln or "warning" in ln] or lines
    return "\n".join(picked)[:ERRORS_MAX]


# ---------------------------------------------------------------- 実行

Runner = Callable[[list[str], Path, int], tuple[int, str]]   # (lean への引数, 作業フォルダ, 秒) -> (終了コード（-1=時間切れ）, 出力)


def _toolchain() -> Path | None:
    from app.features import lean_toolchain

    return lean_toolchain.toolchain_dir() if lean_toolchain.installed() else None


def _data_cache() -> Path:
    from app.config import data_dir

    base = Path(data_dir()).resolve() / "cache" / "lean-check"
    base.mkdir(parents=True, exist_ok=True)
    return base


def _make_runner(toolchain: Path) -> tuple[Runner, str]:
    """箱（podman）の runner。無ければホストの rlimit つき。(runner, sandbox の名前)。"""
    from app.commander.team_runner import kill_group

    lean = str(toolchain / "bin" / "lean")
    podman = host.tool("podman")

    def run(args: list[str], work: Path, timeout: int) -> tuple[int, str]:
        env = {"PATH": "/usr/bin:/bin", "HOME": str(work), "LEAN_PATH": str(work), "LANG": "C.UTF-8"}
        name = ""
        if podman:
            from app.maintenance import sandbox

            name = f"cd-lean-{secrets.token_hex(4)}"
            argv = sandbox.container_argv([lean, *args], workdir=work, writable=[work], readonly=[toolchain], env=env,
                                          network="none", name=name)
            argv[3:3] = [f"--memory={MEMORY_LIMIT}", f"--memory-swap={MEMORY_LIMIT}", f"--pids-limit={PIDS_LIMIT}"]
            host_env = {k: os.environ[k] for k in ("PATH", "HOME", "XDG_RUNTIME_DIR", "LANG", "DBUS_SESSION_BUS_ADDRESS") if os.environ.get(k)}
            preexec = None
        else:
            import resource

            argv, host_env = [lean, *args], env

            def preexec() -> None:   # noqa: ANN202
                resource.setrlimit(resource.RLIMIT_AS, (16 << 30, 16 << 30))
                resource.setrlimit(resource.RLIMIT_CPU, (timeout + 10, timeout + 10))
        started = time.monotonic()
        with tempfile.NamedTemporaryFile() as out_file:
            proc = subprocess.Popen(argv, cwd=str(work), stdout=out_file, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,  # noqa: S603
                                    env=host_env, start_new_session=True, preexec_fn=preexec)  # noqa: PLW1509
            timed_out = False
            while proc.poll() is None:
                if time.monotonic() - started > timeout:
                    timed_out = True
                    break
                if os.fstat(out_file.fileno()).st_size > OUTPUT_MAX:
                    timed_out = True
                    break
                time.sleep(0.1)
            if timed_out:
                kill_group(proc, 0)
                if name and podman:
                    subprocess.run([podman, "rm", "-f", "-t", "1", name], capture_output=True, timeout=30, check=False)  # noqa: S603
            proc.wait()
            out_file.seek(0)
            text = out_file.read(OUTPUT_MAX).decode("utf-8", errors="replace")
        return (-1 if timed_out else proc.returncode), text

    return run, ("podman" if podman else "none")


def check_sources(spec_name: str, spec_bytes: bytes, proof_name: str, proof_bytes: bytes, theorems: list[dict], *,
                  expected_sha256: str = "", timeout: int = TIMEOUT_DEFAULT, runner: Runner | None = None,
                  sandbox_name: str = "") -> dict:
    """仕様と証明の中身を照合する（同期）。{status, reasons, errors, axioms, seconds, sandbox}。

    status: passed / failed（コードの不合格＝ずる・誤り・時間切れ）/ error（Lean が使えない・内部の問題。担い手の責任ではない）。"""
    started = time.monotonic()

    def done(status: str, reasons: list[str], errors: str = "", axioms: dict | None = None) -> dict:
        return {"status": status, "reasons": reasons, "errors": errors[:ERRORS_MAX], "axioms": axioms or {},
                "seconds": round(time.monotonic() - started, 2), "sandbox": sandbox_name}

    spec_mod, proof_mod = _module_of(spec_name, "仕様"), _module_of(proof_name, "証明")
    digest = sha256_of(spec_bytes)
    if expected_sha256 and digest != expected_sha256.lower():
        return done("failed", ["仕様のファイルが固定した内容と違います（仕様＝定理の主張は書き換えられません。証明のファイルだけ直してください）"])
    if not expected_sha256:
        return done("error", ["仕様の sha256 が固定されていません（リーダーが仕事を振るときに記録します）"])
    try:
        spec_text, proof_text = spec_bytes.decode("utf-8"), proof_bytes.decode("utf-8")
    except UnicodeDecodeError:
        return done("failed", ["ファイルが UTF-8 ではありません"])
    problems = scan_source(spec_text, allowed_modules=set(), label_="仕様") + scan_source(
        proof_text, allowed_modules={spec_mod}, label_="証明", proof=True)
    if problems:
        return done("failed", problems)
    real = runner is None
    if runner is None:
        toolchain = _toolchain()
        if toolchain is None:
            from app.features import lean_toolchain

            return done("error", [f"Lean が入っていません。{lean_toolchain.GUIDE}"])
        if host.needs_box and not host.tool("podman"):
            return done("error", ["作業を閉じ込める箱が使えないので、Lean の検証を動かしません"])
        runner, sandbox_name = _make_runner(toolchain)
    check_source = check_file_source(spec_mod, proof_mod, theorems)
    work = Path(tempfile.mkdtemp(prefix="run-", dir=_data_cache() if real else None))
    try:
        work.chmod(0o755)
        (work / f"{spec_mod}.lean").write_bytes(spec_bytes)
        (work / f"{proof_mod}.lean").write_bytes(proof_bytes)
        (work / "CdCheck.lean").write_text(check_source, encoding="utf-8")
        left = lambda: max(5, int(timeout - (time.monotonic() - started)))  # noqa: E731
        for module, extra in ((spec_mod, "仕様"), (proof_mod, "証明")):
            code, output = runner(["-o", f"{module}.olean", f"{module}.lean"], work, left())
            if code == -1:
                return done("failed", [f"{extra}の検査が {timeout} 秒の時間切れです（または出力が大きすぎます）"], output)
            if code != 0:
                return done("failed", [f"{extra}の Lean の検査が通りません（終了コード {code}）"], output)
            if "sorry" in output:
                return done("failed", [f"{extra}に sorry があります（宣言は未完成）"], output)
        code, output = runner(["CdCheck.lean"], work, left())
        if code == -1:
            return done("failed", [f"照合が {timeout} 秒の時間切れです"], output)
        if code != 0:
            return done("failed", ["定理が仕様の主張（statement）と合いません（型が違う・名前が無い）"], output)
        axioms = parse_axioms(output)
        reasons: list[str] = []
        for item in theorems:
            found = axioms.get(item["theorem"])
            if found is None:
                reasons.append(f"{item['theorem']} の公理の表示を確認できません")
                continue
            bad = [a for a in found if a not in ALLOWED_AXIOMS]
            if bad:
                reasons.append(f"{item['theorem']} が許されない公理に頼っています: {', '.join(bad)}")
        if reasons:
            return done("failed", reasons, output, axioms)
        return done("passed", [], "", axioms)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def run_entry(entry: dict, base: Path, *, runner: Runner | None = None) -> dict:
    """checks の lean の確認を 1 つ実行して、team_checks の 1 行（cmd・exit_code・seconds・tail）の形で返す。

    exit_code: 0=合格 / 1=コードの不合格（ずる・誤り・仕様の書き換え・時間切れ） / 127=実行できない（Lean 未導入・パス・形の誤り。
    team_checks.classify_failure が「確認の誤り」として担い手へ再挑戦させずリーダーへ渡す）。"""
    started = time.monotonic()
    cmd = label(entry) if isinstance(entry, dict) and entry.get("proof") else "lean_check"

    def row(code: int, tail: str, detail: dict | None = None) -> dict:
        return {"cmd": cmd, "exit_code": code, "seconds": round(time.monotonic() - started, 2), "tail": tail[-2000:],
                **({"lean": detail} if detail else {})}

    try:
        entry = clean_entry(entry)
        spec_bytes = _read_source(base, entry["spec"], "仕様")
        proof_bytes = _read_source(base, entry["proof"], "証明")
    except LeanCheckError as exc:
        return row(127, f"実行できませんでした: {exc}")
    cmd = label(entry)
    result = check_sources(entry["spec"], spec_bytes, entry["proof"], proof_bytes, entry["theorems"],
                           expected_sha256=entry.get("spec_sha256", ""), timeout=int(entry.get("timeout") or TIMEOUT_DEFAULT),
                           runner=runner, sandbox_name="mock" if runner else "")
    detail = {"status": result["status"], "sandbox": result["sandbox"], "axioms": result["axioms"]}
    if result["status"] == "passed":
        return row(0, "Lean の照合に合格（公理: " + ", ".join(sorted({a for v in result["axioms"].values() for a in v}) or ["なし"]) + "）", detail)
    text = "\n".join(result["reasons"]) + (("\n" + result["errors"]) if result["errors"] else "")
    return row(127 if result["status"] == "error" else 1, text, detail)


def check_text(spec_name: str, spec_text: str, proof_name: str, proof_text: str, theorems: list[dict], *,
               timeout: int = TIMEOUT_DEFAULT, runner: Runner | None = None) -> dict:
    """本文を直接渡して照合する（リーダーの lean_check の text モード。仕様はその場の内容で固定する）。"""
    spec_bytes = spec_text.encode("utf-8")
    entry = clean_entry({"kind": "lean", "spec": spec_name, "proof": proof_name, "theorems": theorems})
    return check_sources(entry["spec"], spec_bytes, entry["proof"], proof_text.encode("utf-8"), entry["theorems"],
                         expected_sha256=sha256_of(spec_bytes), timeout=timeout, runner=runner,
                         sandbox_name="mock" if runner else "")
