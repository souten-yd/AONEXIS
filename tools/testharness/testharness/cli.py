"""`python -m testharness run|sweep|report`（設計 2.1・2.2・2.5）。ControlDeck では `./deck.sh tests …` がこれを呼ぶ。

  run [--suite 名前|all] [--timeout 分] [--case-timeout 秒] [--] [試験の引数…]   囲いの中で流して台帳へ記録
  sweep [--dry-run]                                                          前の実行の残り物を止める
  report [--run <id>]                                                        最新の実行の報告
  run --base                                                                 main を取り出して流す（振り分けの「main の結果」を作る）
  failures [--open] / triage <id> --owner --note / quarantine <id> --days --reason / fixed <id> --commit   失敗の台帳（T2）
  status [--json] / gate                                                     要約（ControlDeck が読む）・関門の判定し直し
  suites                                                                     toml の suite の一覧

共通: `--config <testharness.toml>`（省略はカレントから上へ探す）。終了コード: 全部合格 0・失敗 1・時間切れ 124・中断 130・設定の誤り 2。
"""
from __future__ import annotations

import argparse
import dataclasses
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from testharness import affected as affectedtool, catalogtool, config as cfgmod, cordon, ledger, procs, readers, sweep as sweeper, triage
from testharness.config import Config, Suite
from testharness.store import Store


def _git(root: Path, *args: str) -> str:
    try:
        done = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, timeout=15, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return done.stdout.strip() if done.returncode == 0 else ""


def expand(text: str, tokens: dict[str, str]) -> str:
    for key, value in tokens.items():
        text = text.replace("{" + key + "}", value)
    return text


def build_command(suite: Suite, passthrough: list[str], tokens: dict[str, str]) -> list[str]:
    args = []
    for item in passthrough:
        if not item.startswith("-"):
            for prefix in suite.strip_prefix:
                if item.startswith("./" + prefix):
                    item = item[2 + len(prefix):]
                elif item.startswith(prefix):
                    item = item[len(prefix):]
        args.append(item)
    return [expand(part, tokens) for part in suite.command] + args


def _pytest_node(case_id: str, cwd: Path) -> str:
    """JUnit の `tests.test_x.TestA::name` を pytest の `tests/test_x.py::TestA::name` へ。ファイルが見つからなければそのまま。"""
    head, sep, name = case_id.partition("::")
    parts = head.split(".")
    for cut in range(len(parts), 0, -1):
        path = "/".join(parts[:cut]) + ".py"
        if (cwd / path).is_file():
            return "::".join([path, *parts[cut:], name]) if sep else path
    return case_id


def rerun_command(suite: Suite, base: list[str], failed_ids: list[str], cwd: Path | None = None) -> list[str]:
    """失敗の流し直しの command。mode = ids（失敗の id を引数へ）・grep（arg の後ろへ「|」でつなぐ）・whole（丸ごと）。"""
    mode = suite.rerun.get("mode", "whole")
    if mode == "ids":
        return [*base, *(_pytest_node(i, cwd) if cwd else i for i in failed_ids)]
    if mode == "grep":
        import re
        return [*base, suite.rerun.get("arg", "--grep"), "|".join(re.escape(i.rsplit("::", 1)[-1]) for i in failed_ids)]
    return list(base)


def run_suite(cfg: Config, suite: Suite, passthrough: list[str], *, timeout_s: float, case_timeout: int, actor: str, echo=None,
              force_pgroup: bool = False, kind: str = "run", branch: str | None = None, rerun_ids: list[str] | None = None) -> tuple[str, str]:
    """1 つの suite を囲いの中で流して台帳へ入れる。（run_id, outcome）を返す。
    kind: run=ふつう / rerun=失敗だけの流し直し（rerun_ids）/ base=main を流した実行（branch に基準のブランチ名を渡す）。"""
    store, policy = Store(cfg.store), cfg.policy
    run_id = procs.new_run_id()
    tmp_root = cordon.make_tmp_root(run_id, policy.tmp_prefix)
    out_dir = tmp_root / "out"
    out_dir.mkdir()
    tokens = {"python": sys.executable, "root": str(cfg.root), "out": str(out_dir), "tmp": str(tmp_root), "run_id": run_id,
              "case_timeout": str(case_timeout)}
    ports = {name: cordon.allocate_port(store, run_id) for name in suite.ports}
    cwd = (cfg.root / suite.cwd).resolve()
    argv = build_command(suite, passthrough, tokens)
    if rerun_ids is not None:
        argv = rerun_command(suite, build_command(suite, [], tokens), rerun_ids, cwd)
    env = {k: v for k, v in os.environ.items() if k not in suite.env_unset}
    env.update({k: expand(v, tokens) for k, v in suite.env_set.items()})
    env.update({name: str(port) for name, port in ports.items()})
    if suite.own_tmpdir:
        env["TMPDIR"] = str(tmp_root)
    env.update({"TESTHARNESS_RUN_ID": run_id, "TESTHARNESS_ACTOR": actor, "CD_TEST_ACTOR": actor})
    log = echo or print
    conn = ledger.connect(store)
    scope = f"{policy.scope_prefix}{run_id}"
    ledger.start_run(conn, run_id, suite.name, repo=cfg.repo, commit=_git(cfg.root, "rev-parse", "HEAD"),
                     branch=branch or _git(cfg.root, "rev-parse", "--abbrev-ref", "HEAD"), actor=actor, command=" ".join(argv),
                     kind=kind, full=(kind != "rerun" and not passthrough))
    cordon.register_live(store, run_id, scope=scope, tmp_root=str(tmp_root))
    result = None
    started = time.time()
    output = out_dir / "output.log"
    try:
        swept = sweeper.sweep(store, policy, extra_shapes=suite.sweep_match, log=log)     # 前の実行の残り物（自分の実行は印があるので止めない）
        ledger.record_sweeps(conn, run_id, swept.entries)
        use_scope = (not force_pgroup) and cordon.systemd_scope_available(policy.scope_prefix)
        log(f"[試験] 実行 {run_id}  suite={suite.name}  囲い={'scope' if use_scope else 'pgroup'}  上限 {timeout_s / 60:.0f} 分  置き場 {tmp_root}"
            + "".join(f"  {name}={port}" for name, port in ports.items()))
        result = cordon.run_cordoned(argv, run_id=run_id, scope_prefix=policy.scope_prefix, cwd=cwd, env=env, timeout=timeout_s,
                                     dump_on_timeout=suite.dump_on_timeout, echo=echo, force_pgroup=force_pgroup, log_path=output,
                                     on_start=lambda pgid: cordon.update_live(store, run_id, pgid=pgid))
        note = result.note
        cases: list[readers.CaseResult] = []
        try:
            cases = readers.read_results(expand(suite.result, tokens), readers.ReadContext(suite.name, result.exit_code, result.duration, cwd, out_dir, output))
        except Exception as exc:     # 壊れた結果でも実行の記録は残す（握り潰さず note へ）
            note = (note + f" 結果を読めない: {exc}").strip()
        outcome = result.outcome
        if outcome == "failed" and not any(c.outcome == "failed" for c in cases):
            outcome = "error"        # 終了コードは非 0 だが失敗した試験が無い（起動・収集・環境の失敗）
        if result.leftovers:
            ledger.record_sweeps(conn, run_id, [sweeper.SweepEntry("scope", s.cmd or str(s.pid), "実行の後に残っていた（囲いが止めた）", s.signal, s.pid)
                                                 for s in result.leftovers])
            log(f"[囲い] 実行の後に残っていた {len(result.leftovers)} 本を止めました")
        ledger.finish_run(conn, run_id, outcome=outcome, exit_code=result.exit_code, duration=result.duration, cases=cases,
                          cordon=result.cordon, note=note)
        ledger.keep_failure_artifacts(conn, store, run_id, tail=result.tail, results=sorted(out_dir.glob("*.xml")), cases=cases,
                                      roots=[cwd, cwd.parent, cfg.root], globs=list(suite.artifacts), cwd=cwd, since=started, force=outcome != "passed")
        removed = ledger.prune_artifacts(conn, store)
        if removed:
            log(f"[台帳] 古い成果物 {len(removed)} 件を消しました")
        return run_id, outcome
    finally:
        cordon.unregister_live(store, run_id)
        for port in ports.values():
            cordon.release_port(store, port)
        if result is not None and result.outcome == "passed":
            shutil.rmtree(tmp_root, ignore_errors=True)
        conn.close()


def triage_run(cfg: Config, suite: Suite, run_id: str, *, remaining_s: float, case_timeout: int, actor: str, log) -> None:
    """失敗した試験の振り分け（設計 2.3）: 流し直し 1 回 → main と比べる → 失敗の台帳へ。"""
    conn = ledger.connect(Store(cfg.store))
    try:
        failed = [r["case_id"] for r in conn.execute("SELECT case_id FROM cases WHERE run_id=? AND outcome='failed'", (run_id,))]
        if failed:
            outcomes: dict[str, str] = {}
            if remaining_s > 10:
                log(f"[振り分け] 失敗 {len(failed)} 件を 1 回だけ流し直します（rerun={suite.rerun.get('mode', 'whole')}）")
                rid, _ = run_suite(cfg, suite, [], timeout_s=min(remaining_s, 1800), case_timeout=case_timeout, actor=actor, echo=log,
                                   kind="rerun", rerun_ids=failed)
                outcomes = {r["case_id"]: r["outcome"] for r in conn.execute("SELECT case_id, outcome FROM cases WHERE run_id=?", (rid,))}
            flaky = triage.apply_rerun(conn, run_id, outcomes)
            log(f"[振り分け] 揺れ {len(flaky)} 件・流し直しでも落ちた {len(failed) - len(flaky)} 件")
            result = triage.classify(conn, run_id, base_branch=cfg.base_branch, stale_days=cfg.base_stale_days)
            log(f"[振り分け] 前から {result['pre_existing']}・この変更で新しく落ちた {result['new_here']}・判定できない {result['unknown']}")
        triage.record_failures(conn, run_id)
    finally:
        conn.close()


def _worktree_for_base(cfg: Config) -> tuple[Config, Path, list[Path]]:
    """基準のブランチ（origin/<base_branch> があればそれ）の git worktree を一時の置き場へ作り、その中の設定を返す。"""
    top = _git(cfg.root, "rev-parse", "--show-toplevel")
    if not top:
        raise cfgmod.ConfigError("git のリポジトリではないので --base は使えません")
    ref = next((r for r in (f"origin/{cfg.base_branch}", cfg.base_branch) if _git(cfg.root, "rev-parse", "--verify", "--quiet", r)), "")
    if not ref:
        raise cfgmod.ConfigError(f"基準のブランチ {cfg.base_branch!r} が見つかりません")
    holder = Path(tempfile.mkdtemp(prefix=cfg.policy.tmp_prefix + "base-"))
    wt = holder / "wt"
    done = subprocess.run(["git", "-C", top, "worktree", "add", "--detach", str(wt), ref], capture_output=True, text=True, check=False)
    if done.returncode != 0:
        shutil.rmtree(holder, ignore_errors=True)
        raise cfgmod.ConfigError(f"git worktree を作れません: {done.stderr.strip()}")
    links: list[Path] = []
    for rel in cfg.base_links:
        src = Path(top) / rel
        if src.exists() and not (wt / rel).exists():
            (wt / rel).parent.mkdir(parents=True, exist_ok=True)
            (wt / rel).symlink_to(src)
            links.append(wt / rel)
    rel_root = Path(cfg.root).resolve().relative_to(Path(top).resolve())
    return dataclasses.replace(cfg, root=wt / rel_root), holder, links


def _drop_worktree(cfg: Config, holder: Path, links: list[Path]) -> None:
    for link in links:                      # symlink を先に外す（worktree の削除が借りた置き場の中身を消さないように）
        try:
            link.unlink()
        except OSError:
            pass
    top = _git(cfg.root, "rev-parse", "--show-toplevel")
    if top:
        subprocess.run(["git", "-C", top, "worktree", "remove", "--force", str(holder / "wt")], capture_output=True, check=False)
    shutil.rmtree(holder, ignore_errors=True)


def cmd_run(cfg: Config, args: argparse.Namespace, passthrough: list[str]) -> int:
    names = list(cfg.suites) if args.suite == "all" else [args.suite]
    for name in names:
        if name not in cfg.suites:
            print(f"suite {name!r} はありません（{', '.join(cfg.suites)}）", file=sys.stderr)
            return 2
    if args.suite == "all" and passthrough:
        print("--suite all では試験の引数を渡せません（suite ごとに引数が違うため。別々に流してください）", file=sys.stderr)
        return 2
    actor = os.environ.get("TESTHARNESS_ACTOR") or os.environ.get("CD_TEST_ACTOR") or "unknown"
    total_min = args.timeout if args.timeout is not None else cfg.timeout
    deadline = time.monotonic() + total_min * 60
    nightly = bool(getattr(args, "nightly", False))
    base = (getattr(args, "base", None) is not None and not getattr(args, "affected", False)) or nightly
    if nightly and passthrough:
        print("--nightly は全部の実行です（試験の引数は渡せません）", file=sys.stderr)
        return 2
    plan: dict[str, list[str]] | None = None
    if getattr(args, "affected", False):
        if base or getattr(args, "full", False):
            print("--affected は --full・--nightly と一緒に使えません", file=sys.stderr)
            return 2
        sel = _select(cfg, args)
        print(affectedtool.explain(sel))
        if not sel.full:
            plan = sel.by_suite
            if args.suite != "all":
                plan = {k: v for k, v in plan.items() if k == args.suite}
            names = [n for n in names if plan.get(n)]
            if not names:
                print("選んだ試験が無いので流しません（判定: 合格。ただし何も流していません）")
                return 0
    run_cfg, holder, links = cfg, None, []
    if base:
        try:
            run_cfg, holder, links = _worktree_for_base(cfg)
        except cfgmod.ConfigError as exc:
            print(f"設定の誤り: {exc}", file=sys.stderr)
            return 2
        print(f"[試験] 基準のブランチ {cfg.base_branch} を {run_cfg.root} へ取り出して流します（結果は台帳へ。失敗の振り分けはしません）")
    worst, ids = 0, []
    try:
        for name in names:
            suite = cfg.suites[name]
            remaining = deadline - time.monotonic()
            if suite.timeout:
                remaining = min(remaining, suite.timeout * 60)
            if remaining <= 5:
                print(f"[試験] 全体の上限に達したので {name} は流しません", file=sys.stderr)
                worst = max(worst, 124)
                break
            case_timeout = args.case_timeout or cfg.case_timeout
            files = (plan or {}).get(name) if plan is not None else None
            run_id, outcome = run_suite(run_cfg, suite, [*(files or []), *passthrough], timeout_s=remaining, case_timeout=case_timeout, actor=actor,
                                        kind="base" if base else "affected" if files else "run", branch=cfg.base_branch if base else None)
            ids.append(run_id)
            if base:
                if outcome in ("passed", "failed"):
                    conn = ledger.connect(Store(cfg.store))
                    triage.finish_pending(conn, name)
                    conn.close()
            if not base or nightly:
                triage_run(run_cfg, suite, run_id, remaining_s=deadline - time.monotonic(), case_timeout=case_timeout, actor=actor, log=print)
                conn = ledger.connect(Store(cfg.store))
                outcome = ledger.latest_run(conn, run_id)["outcome"]       # 流し直しで全部「揺れ」なら失敗ではなくなる
                conn.close()
            worst = max(worst, {"passed": 0, "failed": 1, "error": 1, "timeout": 124, "interrupted": 130}.get(outcome, 1))
            if outcome == "interrupted":
                break
        if plan is not None and sel.strategy == "staged" and worst != 124 and worst != 130:
            worst = _widen_on_failure(run_cfg, cfg, args, sel, ids, worst, deadline, actor, passthrough)
        _record_blocks(cfg, run_cfg, ids)
    finally:
        if holder is not None:
            _drop_worktree(cfg, holder, links)
    conn = ledger.connect(Store(cfg.store))
    try:
        for run_id in ids:
            print()
            print(ledger.report(conn, run_id, verdict=base))
        if base and not nightly:
            return worst
        gate = triage.evaluate(conn, ids, base_branch=cfg.base_branch, max_age_hours=cfg.affected.full_max_age_hours)
        print()
        print(_gate_text(conn, gate))
        # 失敗した試験があっても、関門が通る（前から・隔離中）なら 1 を返さない。時間切れ・中断・実行の失敗はそのまま返す。
        failed_only = all(ledger.latest_run(conn, i)["outcome"] in ("passed", "failed") for i in ids) if ids else True
        if not failed_only:
            # 結果の無い実行（収集の失敗・時間切れ・中断）は新旧の判定の対象外。最後の行が「合格」と読めないようにする
            print("判定: 不合格（実行が最後まで終わっていません。時間切れ・中断・実行の失敗は新旧の判定の前に直す）")
        if worst == 1 and failed_only:
            worst = 0 if gate.passed else 1
        elif worst == 0 and not gate.passed:
            worst = 1
        return worst
    finally:
        conn.close()


def _validity(cfg: Config):
    """ブロックの合格の記録が有効か（指紋が同じで期限内）を返す関数。台帳が読めなければ「全部記録なし」。"""
    try:
        conn = ledger.connect(Store(cfg.store))
        passes = ledger.latest_block_passes(conn)
        conn.close()
    except Exception:  # noqa: BLE001 - 台帳が読めなくても選べる（安全側＝記録なし）
        passes = {}
    now, limit = time.time(), cfg.affected.record_max_age_days * 86400

    def valid(block: str, fingerprint: str) -> bool:
        return any(r["fingerprint"] == fingerprint and now - r["passed_at"] <= limit for r in passes.get(block, ()))
    return valid


def _record_blocks(cfg: Config, run_cfg: Config, ids: list[str], log=print) -> None:
    """終わった実行から、ブロックごとの合格（いつ・どの中身で・どの試験の範囲で）を台帳へ足す。"""
    if not (cfg.affected.py_roots or cfg.affected.js_roots) or not ids:
        return
    state = affectedtool.load_state(run_cfg)
    if state is None:
        log("[記録] 機能の地図を読めないのでブロックの合格は記録しません")
        return
    conn = ledger.connect(Store(cfg.store))
    try:
        cases: list[tuple[str, str]] = []
        full, suites = False, set()
        for run_id in ids:
            run = ledger.latest_run(conn, run_id)
            if run is None or run["outcome"] not in ("passed", "failed"):
                continue
            full = full or bool(run["full"])
            suites.add(run["suite"])
            cases += [(r["case_id"], r["outcome"]) for r in conn.execute("SELECT case_id, outcome FROM cases WHERE run_id=?", (run_id,))]
        last = ledger.latest_run(conn, ids[-1])
        rows = affectedtool.passes_for(state, cases, full=full, suites=suites)
        meta = {"run_id": ids[-1], "kind": last["kind"] if last else "", "commit": last["commit_sha"] if last else "", "branch": last["branch"] if last else ""}
        ledger.record_block_passes(conn, [{**r, **meta} for r in rows])
        log(f"[記録] ブロック {len(rows)}/{len(state['fps'])} 件の合格を記録しました（指紋・時刻・流した試験の範囲）")
    finally:
        conn.close()


def _select(cfg: Config, args: argparse.Namespace) -> affectedtool.Selection:
    """`--affected`・`tests affected` 共通。--files があればそれを変えたファイルとして使い、無ければ git の差分。"""
    explicit = getattr(args, "files", None)
    base = getattr(args, "base", None)
    base = base if isinstance(base, str) and base else cfg.base_branch
    if explicit:
        changed, mb = sorted(dict.fromkeys(explicit)), ""
    else:
        changed, mb = affectedtool.changed_files(cfg.root, base)
    sel = affectedtool.select(cfg, changed, why_none=mb, mb=mb if changed is not None and not explicit else "", valid=_validity(cfg),
                              strategy=getattr(args, "strategy", None))
    sel.base_ref = mb if changed is not None else ""
    return sel


def cmd_affected(cfg: Config, args: argparse.Namespace) -> int:
    sel = _select(cfg, args)
    if args.json:
        print(json.dumps(sel.to_json(), ensure_ascii=False))
    elif args.explain:
        print(affectedtool.explain(sel))
    else:
        print(f"全部" if sel.full else f"選んだ試験 {len(sel.tests)} / {len(sel.universe)} 件（変更 {len(sel.changed)} 件）")
        for reason in sel.full_reasons:
            print(f"  理由: {reason}")
        for rel in sorted(sel.tests):
            print(f"  {rel}")
    return 0


def _widen_on_failure(run_cfg: Config, cfg: Config, args, sel, ids: list[str], worst: int, deadline: float, actor: str, passthrough) -> int:
    """(b) 流した試験が落ちたら、使う側のブロックを 1 段広げて、まだ流していない試験を流す（落ちなくなる・広げる先が無くなるまで）。"""
    ran = {t for tests in sel.by_suite.values() for t in tests}
    round_ids = list(ids)
    for _ in range(20):
        conn = ledger.connect(Store(cfg.store))
        failed = any(conn.execute("SELECT 1 FROM cases WHERE run_id=? AND outcome='failed' LIMIT 1", (r,)).fetchone() for r in round_ids)
        conn.close()
        if not failed:
            return worst
        new = affectedtool.expand_failed(sel, ran)
        if not new:
            print("[広げる] 落ちた試験があるが、広げる先のブロックが無い")
            return worst
        ran |= set(new)
        print(f"[広げる] (b) 試験が落ちたので、使う側のブロックの試験 {len(new)} 件を足して流します")
        universe = affectedtool.test_universe(cfg)
        grouped: dict[str, list[str]] = {}
        for rel in new:
            grouped.setdefault(universe[rel], []).append(rel)
        round_ids = []
        for name, files in grouped.items():
            remaining = deadline - time.monotonic()
            if remaining <= 5:
                return max(worst, 124)
            run_id, outcome = run_suite(run_cfg, cfg.suites[name], [*files, *passthrough], timeout_s=remaining, case_timeout=args.case_timeout or cfg.case_timeout,
                                        actor=actor, kind="affected")
            ids.append(run_id)
            round_ids.append(run_id)
            triage_run(run_cfg, cfg.suites[name], run_id, remaining_s=deadline - time.monotonic(), case_timeout=args.case_timeout or cfg.case_timeout, actor=actor, log=print)
            worst = max(worst, 0 if outcome == "passed" else worst)
    return worst


def _gate_text(conn, gate: triage.Gate) -> str:
    lines = ["関門（失敗の振り分け）:"]
    for title, bucket in (("この変更で新しく落ちた", gate.new_failures), ("main の結果が無く判定できない", gate.unknown),
                          ("揺れの新顔", gate.flaky_new), ("期限切れの隔離", gate.expired)):
        for item in bucket[:10]:
            lines.append(f"  {title}: #{item['id']} {item['suite']} {item['case_count']} 件  {item['message']}")
            lines.extend(f"      例: {c}" for c in item["case_ids"][:2])
    pend = triage.pending(conn)
    for p in pend:
        lines.append(f"  待ち: {p['suite']} は main で流すと新旧を判定できます（{p['reason']}）→ `tests run --base --suite {p['suite']}`")
    lines.extend(f"  {n}" for n in gate.notices)
    lines.append(gate.line())
    return "\n".join(lines)


def _store_conn(cfg: Config):
    return ledger.connect(Store(cfg.store))


def cmd_failures(cfg: Config, args: argparse.Namespace) -> int:
    conn = _store_conn(cfg)
    try:
        print(triage.format_failures(triage.list_failures(conn, only_open=args.open)))
    finally:
        conn.close()
    return 0


def cmd_edit(cfg: Config, args: argparse.Namespace) -> int:
    conn = _store_conn(cfg)
    try:
        if args.command == "triage":
            triage.triage(conn, args.id, owner=args.owner, note=args.note)
            print(f"#{args.id} を triaged にしました")
        elif args.command == "quarantine":
            until = triage.quarantine(conn, args.id, days=args.days, reason=args.reason)
            print(f"#{args.id} を隔離しました（期限 {time.strftime('%Y-%m-%d %H:%M', time.localtime(until))}）")
        else:
            triage.fixed(conn, args.id, commit=args.commit)
            print(f"#{args.id} を fixed にしました（{args.commit}）")
    except triage.TriageError as exc:
        print(f"エラー: {exc}", file=sys.stderr)
        return 2
    finally:
        conn.close()
    return 0


def cmd_status(cfg: Config, args: argparse.Namespace) -> int:
    conn = _store_conn(cfg)
    try:
        data = triage.status(conn, repo=cfg.repo, store=str(cfg.store))
    finally:
        conn.close()
    if args.json:
        print(json.dumps(data, ensure_ascii=False))
        return 0
    last = data["latest_run"]
    print(f"リポジトリ {cfg.repo}  最新の実行: " + (f"{last['suite']} {last['outcome']}（失敗 {last['failed']}・揺れ {last['flaky']}・全 {last['total']}）" if last else "なし"))
    for title, key in (("新しい失敗", "new_failures"), ("揺れの上位", "flaky_top"), ("期限切れの隔離", "quarantine_expired"),
                       ("期限の近い隔離", "quarantine_expiring"), ("3 日動かない失敗", "stalled")):
        print(f"{title}: {len(data[key])} 件")
        for item in data[key][:5]:
            print(f"  #{item['id']} [{item['status']}] {item['suite']} {item['message']}")
    return 0


def cmd_gate(cfg: Config, args: argparse.Namespace) -> int:
    conn = _store_conn(cfg)
    try:
        ids = [r["run_id"] for r in conn.execute("SELECT run_id FROM runs r WHERE COALESCE(kind,'run') IN ('run','affected') AND started=(SELECT MAX(started) FROM runs WHERE suite=r.suite AND COALESCE(kind,'run') IN ('run','affected'))")]
        solved = triage.reclassify_unknown(conn, ids, base_branch=cfg.base_branch, stale_days=cfg.base_stale_days)
        if solved:
            print(f"main の結果で {solved} 件の新旧を判定し直しました")
        gate = triage.evaluate(conn, ids, base_branch=cfg.base_branch, max_age_hours=cfg.affected.full_max_age_hours)
        print(_gate_text(conn, gate))
        return 0 if gate.passed else 1
    finally:
        conn.close()


def cmd_sweep(cfg: Config, args: argparse.Namespace) -> int:
    store = Store(cfg.store)
    conn = ledger.connect(store)
    try:
        extra = tuple(m for suite in cfg.suites.values() for m in suite.sweep_match)
        result = sweeper.sweep(store, cfg.policy, extra_shapes=extra, dry_run=args.dry_run)
        if not args.dry_run:
            ledger.record_sweeps(conn, None, result.entries)
        print(f"残り物を{'止める予定' if args.dry_run else '止めた'}: {len(result.entries)} 件")
        for pid, text, reason in result.kept:
            print(f"  （止めない）{pid}: {text}（{reason}）")
    finally:
        conn.close()
    return 0


def cmd_report(cfg: Config, args: argparse.Namespace) -> int:
    conn = ledger.connect(Store(cfg.store))
    try:
        print(ledger.report(conn, args.run))
    finally:
        conn.close()
    return 0


def _catalog_load(cfg: Config):
    if not cfg.catalog.tests:
        print("設定の誤り: testharness.toml に [catalog] tests がありません", file=sys.stderr)
        return None, None
    files = catalogtool.collect(cfg)
    return files, catalogtool.load_ids(cfg, files)


def cmd_catalog(cfg: Config, args: argparse.Namespace) -> int:
    """目録（catalog・unfilled・orphans・dupes・coverage）。集計は catalogtool.py。"""
    files, ids = _catalog_load(cfg)
    if files is None:
        return 2
    cmd = args.command
    if cmd == "catalog":
        rows = files
        if args.unfilled:
            rows = [f for f in rows if not f.purpose]
        if args.informal:
            rows = [f for f in rows if f.implicit]
        if args.target:
            rows = [f for f in rows if any(args.target in t for t in (*f.targets, *f.inferred))]
        if args.filter:
            rows = [f for f in rows if args.filter in f.path or args.filter in f.purpose or args.filter in f.evaluation]
        if args.json:
            print(json.dumps({"summary": catalogtool.summary(files, ids, cfg.root), "files": [dataclasses.asdict(f) for f in rows]}, ensure_ascii=False))
            return 0
        s = catalogtool.summary(files, ids, cfg.root)
        print(f"試験ファイル {s['files']}・試験 {s['tests']}・目的の未記入 {s['unfilled']}（形式外 {s['informal']}・対象なし {s['no_targets']}・対象が消えた {s['orphans']}）")
        for f in rows:
            mark = "未記入" if not f.purpose else ("形式外" if f.implicit else "記入済")
            print(f"[{mark}] {f.path}（{len(f.tests)} 件）" + (f" 対象: {', '.join(f.targets)}" if f.targets else ""))
            if f.purpose and args.long:
                print(f"    目的: {f.purpose}")
                if f.evaluation:
                    print(f"    評価: {f.evaluation}")
        return 0
    if cmd == "orphans":
        bad = catalogtool.orphans(cfg.root, files, ids)
        n_un = catalogtool.unchecked(files, ids)
        if args.json:
            print(json.dumps([{"path": p, "target": t, "reason": r} for p, t, r in bad], ensure_ascii=False))
            return 0
        print(f"対象が消えた試験: {len(bad)} 件（統廃合の候補。照合できなかった対象 {n_un} 件）")
        for path, target, reason in bad:
            print(f"  {path}: {target}（{reason}）")
        return 1 if bad and args.strict else 0
    if cmd == "dupes":
        rows = catalogtool.dupes(files, cfg.catalog.similar)
        if args.json:
            print(json.dumps(rows[:args.top], ensure_ascii=False))
            return 0
        print(f"重複の候補: {len(rows)} 組（上位 {min(args.top, len(rows))}。候補だけ。消すのは人が決める）")
        for r in rows[:args.top]:
            print(f"  {r['score']:.2f} {r['a']}  <->  {r['b']}（{' / '.join(r['reasons'])}）")
        return 0
    rows = catalogtool.coverage(files, ids)
    if not ids.get("feature"):
        print("機能の一覧が無い（[catalog] ids_command が feature を出していない）", file=sys.stderr)
        return 2
    none = [r for r in rows if not r["declared"] and not r["inferred"]]
    if args.json:
        print(json.dumps(rows, ensure_ascii=False))
        return 0
    print(f"機能 {len(rows)} 件・試験の無い機能 {len(none)} 件（対象に書いた=宣言・コードからの推定=推定）")
    for r in rows:
        if args.missing and (r["declared"] or r["inferred"]):
            continue
        print(f"  {r['id']}: 宣言 {len(r['declared'])}・推定 {len(r['inferred'])}")
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--config", default=argparse.SUPPRESS, help="testharness.toml（省略はカレントから上へ探す）")
    parser = argparse.ArgumentParser(prog="testharness", description="試験の囲い・掃除・台帳（汎用）", parents=[common])
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", parents=[common], help="囲いの中で流して台帳へ記録する")
    run.add_argument("--suite", default="all", help="toml の suite 名（既定 all＝全部を順に）")
    run.add_argument("--timeout", type=float, default=None, help="全体の上限（分。既定は toml の timeout）")
    run.add_argument("--case-timeout", type=int, default=None, help="1 件が止まったときのスタック出力までの秒（{case_timeout}）")
    run.add_argument("--base", nargs="?", const="", default=None, metavar="REF",
                     help="（単独）基準のブランチ（base_branch）を取り出して流し、台帳の「main の結果」を作る（振り分けはしない）／（--affected と）差分の基準の ref")
    run.add_argument("--affected", action="store_true", help="変更に関係する試験だけを選んで流す（kind=affected。解析できない変更・共通の土台は全部へ倒す）")
    run.add_argument("--files", nargs="+", default=None, help="--affected: git の差分でなく、このファイルを変えたものとして選ぶ")
    run.add_argument("--strategy", choices=("staged", "simple"), default=None, help="--affected の方式（既定は toml の strategy）")
    run.add_argument("--full", action="store_true", help="全部を流す（既定と同じ。--nightly と組む）")
    run.add_argument("--nightly", action="store_true", help="毎晩の全部の実行: main を取り出して全部流し、台帳へ main の全部の実行を残す（振り分け・関門もする）")
    af = sub.add_parser("affected", parents=[common], help="変更に関係する試験の選び方（流さない）")
    af.add_argument("--base", default=None, metavar="REF", help="差分の基準（既定は base_branch）")
    af.add_argument("--files", nargs="+", default=None, help="git の差分でなく、このファイルを変えたものとして選ぶ")
    af.add_argument("--strategy", choices=("staged", "simple"), default=None, help="方式（既定は toml の strategy）")
    af.add_argument("--explain", action="store_true", help="どの試験をなぜ選んだか")
    af.add_argument("--json", action="store_true")
    fl = sub.add_parser("failures", parents=[common], help="失敗の台帳の一覧")
    fl.add_argument("--open", action="store_true", help="fixed を除く")
    tr = sub.add_parser("triage", parents=[common], help="失敗に担当・メモを付ける（new → triaged）")
    tr.add_argument("id", type=int)
    tr.add_argument("--owner")
    tr.add_argument("--note")
    qu = sub.add_parser("quarantine", parents=[common], help="期限つきで隔離する")
    qu.add_argument("id", type=int)
    qu.add_argument("--days", type=float, default=triage.QUARANTINE_DAYS)
    qu.add_argument("--reason", default="")
    fx = sub.add_parser("fixed", parents=[common], help="直した（fixed）")
    fx.add_argument("id", type=int)
    fx.add_argument("--commit", default="")
    st = sub.add_parser("status", parents=[common], help="要約（AONEXIS が読む）")
    st.add_argument("--json", action="store_true")
    sub.add_parser("gate", parents=[common], help="最新の実行の関門を判定し直す（main を流した後など）")
    sw = sub.add_parser("sweep", parents=[common], help="前の実行の残り物を止める")
    sw.add_argument("--dry-run", action="store_true", help="止めずに一覧だけ")
    rep = sub.add_parser("report", parents=[common], help="最新の実行の報告")
    rep.add_argument("--run", default=None, help="run_id（既定は最新）")
    sub.add_parser("suites", parents=[common], help="suite の一覧")
    ct = sub.add_parser("catalog", parents=[common], help="試験の目録（目的・評価・対象）の一覧・絞り込み")
    ct.add_argument("--filter", default="", help="パス・目的・評価に含む語")
    ct.add_argument("--target", default="", help="対象（宣言・推定）に含む語。例: feature:diagnostics")
    ct.add_argument("--unfilled", action="store_true", help="目的の未記入だけ")
    ct.add_argument("--informal", action="store_true", help="目的が形式外（ラベル無し）のものだけ")
    ct.add_argument("--long", action="store_true", help="目的・評価も出す")
    ct.add_argument("--json", action="store_true")
    orp = sub.add_parser("orphans", parents=[common], help="対象が消えた試験（統廃合の候補）")
    orp.add_argument("--json", action="store_true")
    orp.add_argument("--strict", action="store_true", help="1 件でもあれば終了コード 1")
    dp = sub.add_parser("dupes", parents=[common], help="重複の候補（候補だけ）")
    dp.add_argument("--top", type=int, default=20)
    dp.add_argument("--json", action="store_true")
    cv = sub.add_parser("coverage", parents=[common], help="機能ごとの試験の数・試験の無い機能")
    cv.add_argument("--missing", action="store_true", help="試験の無い機能だけ")
    cv.add_argument("--json", action="store_true")
    passthrough: list[str] = []
    if "--" in argv:
        index = argv.index("--")
        argv, passthrough = argv[:index], argv[index + 1:]
    args, unknown = parser.parse_known_args(argv)
    passthrough = unknown + passthrough
    try:
        cfg = cfgmod.load(Path(args.config) if getattr(args, "config", None) else None)
    except cfgmod.ConfigError as exc:
        print(f"設定の誤り: {exc}", file=sys.stderr)
        return 2
    if args.command == "run":
        return cmd_run(cfg, args, passthrough)
    if passthrough:
        parser.error(f"知らない引数: {passthrough}")
    if args.command == "affected":
        return cmd_affected(cfg, args)
    if args.command == "failures":
        return cmd_failures(cfg, args)
    if args.command in ("triage", "quarantine", "fixed"):
        return cmd_edit(cfg, args)
    if args.command == "status":
        return cmd_status(cfg, args)
    if args.command == "gate":
        return cmd_gate(cfg, args)
    if args.command in ("catalog", "orphans", "dupes", "coverage"):
        return cmd_catalog(cfg, args)
    if args.command == "suites":
        for suite in cfg.suites.values():
            print(f"{suite.name}: {' '.join(suite.command)}  (cwd={suite.cwd}, result={suite.result})")
        return 0
    return cmd_sweep(cfg, args) if args.command == "sweep" else cmd_report(cfg, args)
