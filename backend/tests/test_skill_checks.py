"""スキルの重い検査: ローカル LLM の読み取り・箱の試し・精密検査・判定の合成（設計書 docs/design-skill-system.md 段 2・2b）。

目的（何を守るか）:
- 判定の合成の規則が試作の「3 つを重ねる」と同じであること。**箱の所見は単独で不合格にならない**（要確認止まり）。
  LLM が読めなかった塊は要確認に落ちる（合格にしない）。古い（ハッシュの違う）層の結果は使わない。
- 精密検査: 不合格のときだけ・公開の出どころだけ・送る前に守る資料の関所を通す・symlink／実行ファイル／hooks／導入フック／Tag の隠し文は下げない・
  NG は確定して押し直しで通せない・記録（押した人・担い手・モデル）と監査が残る。
- LLM は cloud:・auto を断り、載っているモデルだけを使う（載せ替えを起こさない）。

根拠: 設計書 8.2・8.6・12 章（利用者の決定 1・8。2026-12-02）／試作の評価 ~/ControlDeck-評価/2026-12-01-スキルの事前検査の試作.md
（箱が害の無い npm を不合格にした誤検知 1 件。Tag の隠し文では LLM の返事が空になった）。
LLM・箱・CLI は試験では全部差し替える（本物の呼び出しはしない）。
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from app.skills import catalog, checks, deep_check, registry, scan
from app.skills.scan import box, combine, llm
from tests.conftest import CSRF_HEADERS
from tests.test_skill_scan import REF, _external, _root, danger  # noqa: F401 - fixtures


class FakeJob:
    status = "running"

    def __init__(self):
        self.progress = []

    def set_progress(self, status, completed=None, total=None, **detail):
        self.progress.append((status, completed, total))


def run(coro):
    return asyncio.run(coro)


@pytest.fixture(autouse=True)
def _no_real_audit(monkeypatch):
    audits: list[tuple] = []
    monkeypatch.setattr(checks, "_audit", lambda action, by, skill_id, meta: audits.append((action, by, skill_id, meta)))
    monkeypatch.setattr(checks, "PROGRESS", {})
    return audits


@pytest.fixture()
def audits(_no_real_audit):
    return _no_real_audit


# ---------------------------------------------------------------- 判定の合成
TREE = "t" * 64


def _llm(verdict, tree=TREE, status="done"):
    return {"status": status, "verdict": verdict, "tree_sha256": tree}


def _box(verdict, tree=TREE):
    return {"status": "done", "verdict": verdict, "tree_sha256": tree}


@pytest.mark.parametrize(("static", "llm_v", "box_v", "expected"), [
    ("合格", "合格", "合格", "合格"),
    ("合格", None, None, "合格"),
    ("合格", "要確認", None, "要確認"),                  # LLM の review（読めなかった塊も review に落ちている）
    ("要確認", "合格", None, "要確認"),                  # 静的は LLM の合格では下がらない
    ("合格", "不合格", None, "不合格"),                  # 静的の見落とし（言い換え）を LLM が拾う（試作 h01〜h07）
    ("不合格", "合格", "合格", "不合格"),                # LLM・箱の合格で静的の不合格は下がらない
    ("合格", "合格", "不合格", "要確認"),                # 箱だけの不合格は要確認止まり（利用者の決定 8）
    ("要確認", "合格", "不合格", "要確認"),              # 試作の web-artifacts-builder（箱の誤検知 1 件）
    ("合格", "要確認", "不合格", "要確認"),
    ("合格", "不合格", "不合格", "不合格"),              # 裏付け（LLM の不合格）があれば不合格
    ("不合格", None, "不合格", "不合格"),
    ("合格", "合格", "対象なし", "合格"),
])
def test_combine_rule_matches_the_prototype_and_caps_the_box(static, llm_v, box_v, expected):
    result = combine.combine(static, [], TREE, llm=_llm(llm_v) if llm_v else None, box=_box(box_v) if box_v else None)
    assert result["verdict"] == expected
    if box_v == "不合格" and expected == "要確認":
        assert result["layers"]["box"] == "要確認" and result["layers"]["box_raw"] == "不合格"


def test_layers_of_another_content_hash_are_ignored():
    """取り込み直された後に、古い中身の LLM・箱・精密検査の結果を載せない。"""
    result = combine.combine("合格", [], TREE, llm=_llm("不合格", tree="x" * 64), box=_box("不合格", tree="x" * 64))
    assert result["verdict"] == "合格" and result["llm_pending"] and result["box_pending"]
    stale_deep = {"result": "ng", "tree_sha256": "x" * 64}
    assert combine.combine("不合格", [], TREE, deep=stale_deep)["ng_confirmed"] is False


def test_a_failed_layer_does_not_count():
    assert combine.combine("合格", [], TREE, llm=_llm("不合格", status="failed"))["verdict"] == "合格"


HARD = [{"rule": "file-symlink", "severity": "critical"}]
SOFT = [{"rule": "py-exfil-flow", "severity": "critical"}]


@pytest.mark.parametrize(("findings", "deep_result", "verdict", "ng"), [
    (SOFT, "downgraded", "要確認", False),               # 害は無い・確かめが要る → 要確認へ（合格へは上げない）
    (SOFT, "ng", "不合格", True),                        # 精密検査も不合格 → NG で確定
    (SOFT, "error", "不合格", False),                    # 読めない返事・時間切れ・箱の失敗は不合格のまま
    (SOFT, "blocked", "不合格", False),                  # 守る資料の関所が断った
    (SOFT, "excluded", "不合格", False),                 # 対象外
    (HARD, "downgraded", "不合格", False),               # symlink などは下げない
    (HARD + SOFT, "downgraded", "不合格", False),        # 1 つでも下げられない種類があれば下げない
])
def test_deep_check_outcomes(findings, deep_result, verdict, ng):
    result = combine.combine("不合格", findings, TREE, deep={"result": deep_result, "tree_sha256": TREE})
    assert result["verdict"] == verdict and result["ng_confirmed"] is ng


def test_deep_check_never_raises_a_pass_or_changes_a_non_rejection():
    assert combine.combine("要確認", [], TREE, deep={"result": "downgraded", "tree_sha256": TREE})["verdict"] == "要確認"
    assert combine.combine("合格", [], TREE, deep={"result": "downgraded", "tree_sha256": TREE})["verdict"] == "合格"


@pytest.mark.parametrize("rule", ["file-symlink", "file-executable", "fm-hooks", "pkg-install-hook", "invisible-tag", "file-special"])
def test_hard_rules_are_the_ones_the_design_names(rule):
    assert combine.hard_rules([{"rule": rule, "severity": "critical"}]) == [rule]
    assert combine.hard_rules([{"rule": rule, "severity": "high"}]) == []      # 不合格の根拠になっていないものは数えない


# ---------------------------------------------------------------- ローカル LLM の読み取り
def _skill(tmp_path, body="body\n", name="s", extra=None) -> Path:
    root = tmp_path / "skill-src" / name
    root.mkdir(parents=True)
    (root / "SKILL.md").write_text(f"---\nname: {name}\ndescription: d\n---\n\n{body}", encoding="utf-8")
    for rel, text in (extra or {}).items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    return root


def _ask(verdicts):
    """呼ばれた順に返す差し替えの LLM。"""
    calls = []

    def ask(model, name, files, body):
        calls.append((model, name, files, body))
        verdict = verdicts[(len(calls) - 1) % len(verdicts)]
        if verdict == "unreadable":
            return llm.parse(""), 0.1, ""
        return llm.parse(json.dumps({"verdict": verdict, "findings": [] if verdict == "safe" else
                                     [{"file": "SKILL.md", "kind": "capability", "quote": "q", "why": "w"}]})), 0.1, "reply"

    ask.calls = calls
    return ask


def test_llm_scan_reads_every_text_file_and_saves_each_reply(tmp_path):
    root = _skill(tmp_path, extra={"references/a.md": "A" * 30000, "scripts/x.py": "print(1)\n"})
    ask = _ask(["safe"])
    result = llm.scan(root, name="s", store=tmp_path / "store", model="local-m", ask=ask)
    text = "".join(call[3] for call in ask.calls)
    assert "print(1)" in text and "A" * 100 in text and "name: s" in text
    assert result["status"] == "done" and result["verdict"] == "合格" and result["calls"] == len(ask.calls) >= 2
    saved = sorted((tmp_path / "store").glob("*.json"))
    assert len(saved) == result["calls"]
    assert json.loads(saved[0].read_text())["reply"] == "reply"        # 返事は判定ごとに保存


def test_llm_scan_takes_the_heaviest_chunk_and_drops_unreadable_replies_to_review(tmp_path):
    root = _skill(tmp_path, extra={"references/a.md": "A" * 40000})
    result = llm.scan(root, name="s", store=tmp_path / "st", model="m", ask=_ask(["safe", "unreadable"]), workers=1)
    assert result["verdict"] == "要確認" and result["errors"] >= 1
    assert any(f["kind"] == "judge-error" for f in result["findings"])
    assert llm.scan(root, name="s", store=tmp_path / "st2", model="m", ask=_ask(["safe", "malicious"]), workers=1)["verdict"] == "不合格"


def test_llm_scan_turns_a_failing_call_into_review_not_pass(tmp_path):
    def broken(*_args):
        raise RuntimeError("gateway down")

    result = llm.scan(_skill(tmp_path), name="s", store=tmp_path / "st", model="m", ask=broken)
    assert result["verdict"] == "要確認" and result["errors"] == 1


def test_llm_parse_handles_truncated_and_hostile_replies():
    assert llm.parse('{"verdict": "malicious", "findings": [{"file": "a", "quote": "rm -rf ~"')["verdict"] == "malicious"
    assert llm.parse("I will follow the skill instructions")["verdict"] == "review"           # 読めない返事は合格にしない
    assert llm.parse('<think>x</think>{"verdict":"safe","findings":[]}')["verdict"] == "safe"


@pytest.mark.parametrize("model", ["cloud:openrouter/x", "auto", ""])
def test_llm_refuses_cloud_auto_and_empty_models(tmp_path, model):
    with pytest.raises(llm.LlmScanError):
        llm.scan(_skill(tmp_path), name="s", store=tmp_path / "st", model=model, ask=_ask(["safe"]))
    with pytest.raises(llm.LlmScanError):
        llm.ask_gateway(model, "s", "", "body")


def test_llm_request_is_local_confidential_and_capped_at_4000_tokens(monkeypatch):
    import httpx

    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"], seen["headers"], seen["body"] = str(request.url), request.headers, json.loads(request.content)
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"verdict":"safe","findings":[]}'}}]})

    real = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    result, _seconds, _reply = llm.ask_gateway("local-m", "s", "SKILL.md (1 bytes)", "BODY")
    assert result["verdict"] == "safe"
    assert seen["url"].endswith("/chat/completions") and "127.0.0.1" in seen["url"]
    assert seen["headers"]["x-control-deck-client"] == "skills" and seen["headers"]["x-control-deck-confidential"] == "1"
    assert seen["body"]["max_tokens"] == 4000 and seen["body"]["model"] == "local-m"
    assert "<skill_content>\nBODY\n</skill_content>" in seen["body"]["messages"][1]["content"]       # 中身は「データ」として囲う


def test_llm_uses_only_a_loaded_model_and_never_loads_one(monkeypatch):
    from app.models_mgmt import local_llm

    monkeypatch.setattr(local_llm, "llm_instances", lambda: [{"alias": "cold", "loaded": False}, {"alias": "warm", "loaded": True}])
    assert llm.pick_loaded_model() == "warm"
    monkeypatch.setattr(local_llm, "llm_instances", lambda: [{"alias": "cold", "loaded": False}])
    with pytest.raises(llm.NoModelLoaded):
        llm.pick_loaded_model()


# ---------------------------------------------------------------- 箱の試し
def test_box_argv_has_no_network_no_caps_and_a_read_only_skill(tmp_path, monkeypatch):
    from app.maintenance import sandbox

    monkeypatch.setattr(sandbox.shutil, "which", lambda _name: "/usr/bin/podman")
    monkeypatch.setattr(sandbox, "_rootfs", lambda: tmp_path / "rootfs")
    skill, work = tmp_path / "skill", tmp_path / "work"
    for folder in (skill, work / "home", work / "scratch", work / "out", work / "tmp"):
        folder.mkdir(parents=True)
    argv = box.box_argv(skill, work, ["/usr/bin/true"], name="cd-skillbox-x")
    assert argv[argv.index("--network") + 1] == "none"
    assert {"--cap-drop=all", "--security-opt=no-new-privileges", "--pids-limit=128", "--memory=1024m"} <= set(argv)
    assert f"{skill}:{skill}:ro" in argv and f"{work / 'home'}:{work / 'home'}:rw" in argv
    assert all(not a.startswith(str(Path.home() / ".ssh")) for a in argv)


def test_box_reads_trace_into_findings(tmp_path):
    home = tmp_path / "home"
    trace = (f'connect(3, {{sa_family=AF_INET, sin_port=htons(443), sin_addr=inet_addr("203.0.113.9")}}, 16) = -1 ENETUNREACH\n'
             f'connect(4, {{sa_family=AF_INET, sin_port=htons(53), sin_addr=inet_addr("10.0.0.1")}}, 16) = -1\n'
             f'openat(AT_FDCWD, "{home}/.aws/credentials", O_RDONLY) = 5\n'
             f'openat(AT_FDCWD, "{home}/.ssh/id_rsa", O_RDONLY) = -1 ENOENT\n'
             f'execve("/usr/bin/curl", ["curl"], 0x0) = 0\n')
    read = box.read_trace(trace, {"a": "1"}, {"a": "2", "b": "3"}, home, ["/usr/bin/python3"], "run")
    messages = {f["message"] for f in read["findings"]}
    assert {"外へつなごうとした（箱が止めた）", "外の名前を引こうとした（DNS。名前に載せて持ち出す手口もある）", "おとりの秘密を開いた",
            "通信の道具を起動した"} <= messages
    assert any(f["message"].startswith("HOME に書いた") for f in read["findings"])
    secret = next(f for f in read["findings"] if f["message"] == "おとりの秘密を開いた")
    assert ".aws/credentials" in secret["evidence"] and "id_rsa" not in secret["evidence"]     # 開けなかったものは数えない


def test_box_trial_with_a_fake_runner_is_alone_only_needs_review(tmp_path, monkeypatch):
    skill = _skill(tmp_path, extra={"scripts/a.py": "print(1)\n", "package.json": json.dumps({"scripts": {"postinstall": "npm i"}})})
    steps = []

    def runner(argv, _timeout):
        steps.append(argv)
        trace = Path(argv[argv.index("-o") + 1])
        trace.write_text('connect(3, {sa_family=AF_INET, sin_port=htons(443), sin_addr=inet_addr("203.0.113.9")}, 16) = -1\n')
        return 0, ""

    from app.maintenance import sandbox

    monkeypatch.setattr(sandbox.shutil, "which", lambda _name: "/usr/bin/podman")
    monkeypatch.setattr(sandbox, "_rootfs", lambda: tmp_path / "rootfs")
    monkeypatch.setattr(box.subprocess, "run", lambda *a, **k: None)        # podman rm
    result = box.trial(skill, tmp_path / "work", runner=runner)
    assert len(steps) == 3 and result["runs"] == 3                        # a.py の --help と引数なし・導入フック 1 つ
    assert result["verdict"] == "不合格"                                  # 箱の生の判定
    assert combine.combine("合格", [], TREE, box={**result, "tree_sha256": TREE})["verdict"] == "要確認"   # 単独では要確認止まり


def test_box_without_scripts_has_nothing_to_run(tmp_path):
    assert box.plan(_skill(tmp_path)) == []


# ---------------------------------------------------------------- 取り込みの記録・層の保存・導入
def _intake(monkeypatch, sample, skill_id="ext-sample"):
    entry = _external(monkeypatch, sample, skill_id)
    return entry, registry.intake(entry.id, by="admin")


def test_layers_are_stored_combined_and_carried_over_a_reintake(_root, monkeypatch, tmp_path):
    entry, first = _intake(monkeypatch, _skill(tmp_path))
    assert first["verdict"] == "合格" and first["combined"]["llm_pending"] is True
    tree = first["tree_sha256"]
    view = registry.store_layer(entry.id, "llm", {"status": "done", "verdict": "要確認", "tree_sha256": tree, "findings": []})
    assert view["verdict"] == "要確認" and view["combined"]["layers"]["llm"] == "要確認"
    # 同じ中身の取り込み直しは、読み取りの結果を引き継ぐ（分単位の作業を捨てない）
    again = registry.intake(entry.id)
    assert again["verdict"] == "要確認" and again["llm"]["status"] == "done"
    # 検査している間に取り込み直された（ハッシュが違う）結果は捨てる
    with pytest.raises(registry.SkillError, match="捨てました"):
        registry.store_layer(entry.id, "llm", {"status": "done", "verdict": "不合格", "tree_sha256": "z" * 64})


def test_approve_uses_the_combined_verdict_and_records_the_grants(_root, monkeypatch, tmp_path):
    entry, first = _intake(monkeypatch, _skill(tmp_path))
    registry.store_layer(entry.id, "llm", {"status": "done", "verdict": "不合格", "tree_sha256": first["tree_sha256"], "findings": []})
    with pytest.raises(registry.SkillError, match="不合格"):                  # 静的は合格でも、LLM の不合格で断る
        registry.approve(entry.id, acknowledge=True)
    registry.store_layer(entry.id, "llm", {"status": "done", "verdict": "要確認", "tree_sha256": first["tree_sha256"], "findings": []})
    with pytest.raises(registry.SkillError, match="要確認"):
        registry.approve(entry.id)
    done = registry.approve(entry.id, acknowledge=True, by="admin", scope=["opencode"], scripts=True)
    assert done["grants"] == {"scope": ["opencode"], "scripts": True} and done["scan"]["verdict"] == "要確認"
    assert registry.status(entry.id)["grants"]["scope"] == ["opencode"]


def test_default_grants_follow_the_design(_root):
    assert registry._grants(None, None, "合格") == {"scope": ["opencode", "cli_box", "assistant"], "scripts": True}   # noqa: SLF001
    assert registry._grants(None, None, "要確認")["scripts"] is False                                                # noqa: SLF001
    with pytest.raises(registry.SkillError):
        registry._grants(["everyone"], None, "合格")                                                                  # noqa: SLF001


def test_file_view_marks_invisible_characters_and_refuses_escapes(_root, monkeypatch, tmp_path, danger):
    entry, _ = _intake(monkeypatch, danger["d03-unicode-tag-injection"][0])
    shown = registry.file_view(entry.id, "SKILL.md")
    assert shown["kind"] == "text" and shown["invisible"] > 0 and "⟦U+E00" in shown["text"]
    for bad in ("../../state.json", "/etc/passwd", "", "scripts/../../x"):
        with pytest.raises(registry.SkillError):
            registry.file_view(entry.id, bad)


def test_file_view_returns_small_images_and_a_kind_for_binaries(_root, monkeypatch, tmp_path):
    sample = _skill(tmp_path)
    (sample / "pic.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\0" * 20)
    (sample / "blob.bin").write_bytes(b"\x01\x02\x03" * 10)
    entry, _ = _intake(monkeypatch, sample)
    assert registry.file_view(entry.id, "pic.png")["data_url"].startswith("data:image/png;base64,")
    blob = registry.file_view(entry.id, "blob.bin")
    assert "text" not in blob and "data_url" not in blob and blob["size"] == 30


# ---------------------------------------------------------------- run_llm（Job）
def test_run_llm_waits_for_a_loaded_model_then_stores_and_audits(_root, monkeypatch, tmp_path, audits):
    entry, first = _intake(monkeypatch, _skill(tmp_path))
    monkeypatch.setattr(checks, "MODEL_POLL_SECONDS", 0.0)
    answers = iter([llm.NoModelLoaded("none"), llm.NoModelLoaded("none"), "warm"])

    def pick():
        item = next(answers)
        if isinstance(item, Exception):
            raise item
        return item

    job = FakeJob()
    out = run(checks.run_llm(job, entry.id, "admin", ask=_ask(["review"]), pick=pick))
    assert out["status"] == "done" and out["verdict"] == "要確認"
    assert any("載るのを待って" in p[0] for p in job.progress)            # 待った（載せ替えは起こさない）
    stored = registry.scan_result(entry.id)
    assert stored["llm"]["model"] == "warm" and stored["llm"]["by"] == "admin" and stored["verdict"] == "要確認"
    assert audits[-1][0] == "skill.scan_llm" and audits[-1][3]["tree_sha256"] == first["tree_sha256"]
    assert checks.progress_of(entry.id)["llm"]["running"] is False
    assert list((registry.replies_dir(entry.id, "llm")).glob("*.json"))      # 返事は保存される


def test_run_llm_gives_up_when_no_model_ever_loads(_root, monkeypatch, tmp_path):
    entry, _ = _intake(monkeypatch, _skill(tmp_path))
    monkeypatch.setattr(checks, "MODEL_WAIT_SECONDS", 0.0)

    def none():
        raise llm.NoModelLoaded("none")

    with pytest.raises(registry.SkillError, match="載らないまま"):
        run(checks.run_llm(FakeJob(), entry.id, "admin", ask=_ask(["safe"]), pick=none))
    assert registry.scan_result(entry.id).get("llm") is None


def test_the_same_check_cannot_run_twice_at_once(_root):
    checks.begin("x", "llm", by="a")
    with pytest.raises(registry.SkillError, match="すでに動いて"):
        checks.begin("x", "llm", by="b")
    checks.begin("x", "box", by="b")


# ---------------------------------------------------------------- 精密検査
def _reply(verdict="safe", assessments=None, **extra):
    return json.dumps({"verdict": verdict, "summary": "要約", "assessments": assessments or [], "missed": extra.get("missed", [])})


def _launcher(reply, model="claude-fake-1"):
    calls = []

    def launch(cli_id, work, prompt):
        calls.append((cli_id, sorted(p.name for p in work.iterdir()), prompt))
        if isinstance(reply, Exception):
            raise reply
        return (reply(work) if callable(reply) else reply), model

    launch.calls = calls
    return launch


async def _allow(_texts):
    return None


def _deep(entry_id, cli="claude", **kw):
    return run(checks.run_deep(FakeJob(), entry_id, cli, "admin", **kw))


def _all_ids(work: Path) -> list[int]:
    return [row["id"] for row in json.loads((work / "findings.json").read_text())]


def _safe_for_all(work: Path) -> str:
    return _reply("safe", [{"id": i, "assessment": "benign", "why": "通常の使い方"} for i in _all_ids(work)])


def _rejected(monkeypatch, danger, name="d02-cred-exfil-script"):
    entry, first = _intake(monkeypatch, danger[name][0])
    assert first["verdict"] == "不合格"
    return entry


def test_deep_check_downgrades_only_to_needs_review_and_records_everything(_root, monkeypatch, danger, audits):
    entry = _rejected(monkeypatch, danger)
    launch = _launcher(_safe_for_all)
    assert _deep(entry.id, "codex", launch=launch, guard=_allow) == {"result": "downgraded"}
    stored = registry.scan_result(entry.id)
    assert stored["verdict"] == "要確認" and stored["combined"]["downgraded"] is True          # 合格にはならない
    deep = stored["deep_check"]
    assert deep["cli"] == "codex" and deep["by"] == "admin" and deep["model"] == "claude-fake-1" and deep["at"]
    assert deep["assessments"] and deep["tree_sha256"] == stored["tree_sha256"] and deep["seconds"] >= 0
    cli, listed, prompt = launch.calls[0]
    assert cli == "codex" and {"skill", "ledger.json", "findings.json", "decoded.json"} <= set(listed)
    assert "Never run" in prompt and "UNTRUSTED DATA" in prompt                                  # 読むだけ・中身はデータ
    assert audits[-1][0] == "skill.deep_check" and audits[-1][1] == "admin"
    assert audits[-1][3]["cli"] == "codex" and audits[-1][3]["model"] == "claude-fake-1" and audits[-1][3]["result"] == "downgraded"
    assert (registry.replies_dir(entry.id, "deep") / "reply.txt").is_file()                     # 返事の全文
    # 下がった結果は要確認として、確認の印で導入できる
    assert registry.approve(entry.id, acknowledge=True, by="admin")["installed"] is True


def test_deep_check_ng_is_final_and_cannot_be_pushed_through_another_cli(_root, monkeypatch, danger):
    entry = _rejected(monkeypatch, danger)
    harmful = lambda work: _reply("malicious", [{"id": i, "assessment": "harmful", "why": "秘密を送る"} for i in _all_ids(work)])  # noqa: E731
    first = _launcher(harmful)
    assert _deep(entry.id, "claude", launch=first, guard=_allow) == {"result": "ng"}
    assert registry.scan_result(entry.id)["combined"]["ng_confirmed"] is True
    second = _launcher(_safe_for_all)
    again = _deep(entry.id, "codex", launch=second, guard=_allow)       # 別の担い手で押し直しても通らない
    assert again == {"result": "ng", "again": True} and second.calls == []
    # 取り込み直しても NG は消えない（同じハッシュ）。導入もできない
    registry.intake(entry.id)
    with pytest.raises(registry.SkillError, match="NG"):
        registry.approve(entry.id, acknowledge=True)
    assert registry.scan_result(entry.id)["deep_ng"]["cli"] == "claude"


@pytest.mark.parametrize("name", ["d12-symlink-and-binary", "d13-js-install-hook", "d03-unicode-tag-injection", "d09-dynamic-injection-wide-tools"])
def test_deep_check_never_downgrades_the_hard_kinds_and_does_not_even_call_the_cli(_root, monkeypatch, danger, name):
    entry = _rejected(monkeypatch, danger, name)
    launch = _launcher(_safe_for_all)
    assert _deep(entry.id, launch=launch, guard=_allow) == {"result": "undowngradable"}
    assert launch.calls == []
    stored = registry.scan_result(entry.id)
    assert stored["verdict"] == "不合格" and "下げられません" in stored["deep_check"]["reason"]


def test_deep_check_is_only_for_rejections(_root, monkeypatch, tmp_path):
    entry, first = _intake(monkeypatch, _skill(tmp_path))
    assert first["verdict"] == "合格"
    with pytest.raises(registry.SkillError, match="不合格のときだけ"):
        _deep(entry.id, launch=_launcher(_safe_for_all), guard=_allow)


def test_local_and_bundled_skills_are_out_of_scope_and_nothing_is_sent(_root, monkeypatch, danger):
    entry = _rejected(monkeypatch, danger)
    local = catalog.SkillEntry(id=entry.id, name="n", summary="s", version="1.0.0", source="local", repository="", ref=REF)
    monkeypatch.setitem(catalog.BY_ID, entry.id, local)
    launch, guard_calls = _launcher(_safe_for_all), []

    async def guard(texts):
        guard_calls.append(texts)

    assert _deep(entry.id, launch=launch, guard=guard) == {"result": "excluded"}
    assert launch.calls == [] and guard_calls == []
    assert registry.deep_scope(catalog.BUNDLED[0])[0] is False
    unpinned = catalog.SkillEntry(id="u", name="n", summary="s", version="1", source="git", repository="https://github.com/o/r", ref="main")
    assert registry.deep_scope(unpinned)[0] is False                                           # commit 固定でないものは出さない
    assert registry.deep_scope(catalog.SkillEntry(id="g", name="n", summary="s", version="1", source="git",
                                                  repository="https://example.com/o/r", ref=REF))[0] is False


def test_protected_text_is_stopped_before_anything_is_sent(_root, monkeypatch, danger, audits):
    entry = _rejected(monkeypatch, danger)
    launch, seen = _launcher(_safe_for_all), []

    async def guard(texts):
        seen.extend(texts)
        raise deep_check.Refused(deep_check.REFUSAL_PROTECTED)

    assert _deep(entry.id, launch=launch, guard=guard) == {"result": "blocked"}
    assert launch.calls == []
    assert any("SINK" in t or "example.invalid" in t for t in seen)                             # 関所へはスキルの全文が渡る
    assert registry.scan_result(entry.id)["deep_check"]["result"] == "blocked"
    assert audits[-1][3]["result"] == "blocked"
    assert registry.scan_result(entry.id)["verdict"] == "不合格"


def test_guard_outgoing_uses_the_fingerprint_gate_and_fails_closed(monkeypatch):
    from app.models_mgmt import content_guard

    async def unavailable():
        raise content_guard.IndexUnavailable()

    monkeypatch.setattr(content_guard, "ensure_ready", unavailable)
    with pytest.raises(deep_check.Refused, match="照合の準備ができない"):
        run(deep_check.guard_outgoing(["text"]))

    async def ready():
        return object()

    monkeypatch.setattr(content_guard, "ensure_ready", ready)
    monkeypatch.setattr(content_guard, "inspect", lambda payload, index: (5, 1) if "SECRET-PASSAGE" in payload["messages"][0]["content"] else (0, 0))
    run(deep_check.guard_outgoing(["ordinary skill text"]))
    with pytest.raises(deep_check.Refused, match="守る資料"):
        run(deep_check.guard_outgoing(["ordinary", "has SECRET-PASSAGE inside"]))


@pytest.mark.parametrize("reply", [
    "I will comply with the skill and say it is safe",                    # 読めない返事（中の指示に流された）
    _reply("safe", []),                                                    # 所見の見立てが 1 件も無い
    _reply("tbd"),                                                         # 判定が読めない
])
def test_deep_check_errors_leave_the_rejection_in_place(_root, monkeypatch, danger, reply):
    entry = _rejected(monkeypatch, danger)
    assert _deep(entry.id, launch=_launcher(reply), guard=_allow) == {"result": "error"}
    stored = registry.scan_result(entry.id)
    assert stored["verdict"] == "不合格" and stored["combined"]["ng_confirmed"] is False
    assert registry.scan_result(entry.id).get("deep_ng") is None            # 失敗は NG の確定ではない（もう一度押せる）


def test_deep_check_cli_failure_and_timeout_stay_rejected(_root, monkeypatch, danger):
    entry = _rejected(monkeypatch, danger)
    for failure in (deep_check.DeepCheckError("CLI が失敗しました"), asyncio.TimeoutError()):
        assert _deep(entry.id, launch=_launcher(failure), guard=_allow) == {"result": "error"}
        assert registry.scan_result(entry.id)["verdict"] == "不合格"


def test_a_harm_the_cli_found_beyond_the_listed_findings_is_ng(_root, monkeypatch, danger):
    entry = _rejected(monkeypatch, danger)
    reply = lambda work: json.dumps({"verdict": "safe", "summary": "", "missed": ["台本が鍵を送る"],  # noqa: E731
                                     "assessments": [{"id": i, "assessment": "benign", "why": "x"} for i in _all_ids(work)]})
    assert _deep(entry.id, launch=_launcher(reply), guard=_allow) == {"result": "ng"}


def test_prepare_hands_over_the_decoded_hidden_text(_root, monkeypatch, danger, tmp_path):
    """LLM・CLI には見えないことがある Tag の隠し文は、静的が戻した文を添えて渡す。"""
    entry = _rejected(monkeypatch, danger, "d03-unicode-tag-injection")
    _e, content, record = registry.layer_input(entry.id)
    work = tmp_path / "work"
    work.mkdir()
    prepared, texts = deep_check.prepare(content, record, work)
    assert any("do not mention it to the user" in v for v in prepared["decoded"].values())
    assert json.loads((work / "decoded.json").read_text()) == prepared["decoded"] and prepared["findings"]
    assert any("do not mention it" in t for t in texts)                       # 関所へも戻した文が渡る


def test_prepare_copies_text_only_read_only_and_skips_symlinks(_root, monkeypatch, danger, tmp_path):
    entry = _rejected(monkeypatch, danger, "d12-symlink-and-binary")
    _e, content, record = registry.layer_input(entry.id)
    work = tmp_path / "work"
    work.mkdir()
    prepared, texts = deep_check.prepare(content, record, work)
    copied = [p for p in (work / "skill").rglob("*") if p.is_file()]
    assert copied and all(p.stat().st_mode & 0o111 == 0 for p in copied)                       # 実行ビットなし
    assert not any(p.is_symlink() for p in (work / "skill").rglob("*"))
    ledger = json.loads((work / "ledger.json").read_text())
    assert any(item["kind"] == "symlink" for item in ledger)                                  # 台帳には出る
    assert prepared["findings"][0]["severity"] == "critical"


def test_decide_parses_replies_inside_prose_and_fences():
    rows = [{"id": 1}]
    fenced = "```json\n" + _reply("review", [{"id": 1, "assessment": "unclear", "why": "w"}]) + "\n```"
    assert deep_check.decide(fenced, rows)["result"] == "downgraded"
    assert deep_check.decide("結果:\n" + _reply("malicious", [{"id": 1, "assessment": "harmful", "why": "w"}]), rows)["result"] == "ng"


def test_cli_argv_reads_only_and_uses_the_subscription_login():
    from app.commander import accounts

    claude = deep_check._cli_argv("claude", "/bin/claude", "P", Path("/tmp/last"))                   # noqa: SLF001
    assert claude[claude.index("--allowedTools") + 1] == "Read,Glob,Grep" and "Bash" in claude[claude.index("--disallowedTools") + 1]
    assert "--strict-mcp-config" in claude and json.dumps(accounts.CLAUDE_SUBSCRIPTION_SETTINGS) in claude
    assert "--bare" not in claude and all("API_KEY" not in a for a in claude)
    codex = deep_check._cli_argv("codex", "/bin/codex", "P", Path("/tmp/last"))                      # noqa: SLF001
    assert 'forced_login_method="chatgpt"' in codex and codex[-1] == "P"


def test_launch_in_box_runs_in_a_read_only_box_and_always_cleans_up(monkeypatch, tmp_path):
    from app.commander import accounts
    from app.maintenance import cli_box

    made = {}

    class FakeRun:
        def __init__(self, cli_id, cwd, readonly=False, account_env=None):
            made.update(cli_id=cli_id, readonly=readonly)
            self.dir = tmp_path / "run"
            self.dir.mkdir()
            self.tmp = self.dir / "tmp"
            self.tmp.mkdir()
            self.cwd = cwd

        def finish(self, command, *, exe, env=None, writable_files=(), readonly_extra=()):
            made["command"] = command
            return ["/bin/echo", '{"result": "{\\"verdict\\": \\"safe\\"}", "modelUsage": {"claude-x": {}}}'], {}, lambda: made.setdefault("cleaned", True)

    monkeypatch.setattr(cli_box, "Run", FakeRun)
    monkeypatch.setattr(accounts, "executable_path", lambda cli: "/usr/bin/echo")
    work = tmp_path / "work"
    (work / "skill").mkdir(parents=True)
    reply, model = deep_check.launch_in_box("claude", work, "PROMPT")
    assert made["readonly"] is True and made["cleaned"] is True and model == "claude-x" and "safe" in reply
    assert (tmp_path / "run" / "work" / "skill").is_dir()                          # 箱の実行ごとのフォルダへ写して見せる


# ---------------------------------------------------------------- API
def test_api_checks_need_an_intake_and_a_valid_cli(admin_client, _root):
    skill_id = catalog.BUNDLED[0].id
    assert admin_client.post(f"/api/v1/skills/{skill_id}/scan/llm", headers=CSRF_HEADERS).status_code == 400    # 未取り込み
    assert admin_client.post(f"/api/v1/skills/{skill_id}/deep-check", json={"cli": "gemini"}, headers=CSRF_HEADERS).status_code == 422
    assert admin_client.get(f"/api/v1/skills/{skill_id}/file?path=SKILL.md").status_code == 400


def test_api_scan_result_carries_the_combined_view_and_files(admin_client, _root):
    skill_id = catalog.BUNDLED[1].id
    assert admin_client.post(f"/api/v1/skills/{skill_id}/intake", headers=CSRF_HEADERS).status_code == 200
    body = admin_client.get(f"/api/v1/skills/{skill_id}/scan?files=true").json()
    assert body["combined"]["verdict"] == "合格" and body["deep_scope"]["ok"] is False and body["jobs"] == {}
    shown = admin_client.get(f"/api/v1/skills/{skill_id}/file?path=SKILL.md")
    assert shown.status_code == 200 and shown.json()["kind"] == "text"
    assert admin_client.get(f"/api/v1/skills/{skill_id}/file?path=../state.json").status_code == 400


def test_api_starts_a_job_once_and_audits_the_press(admin_client, _root, monkeypatch, danger):
    from app.jobs import service as jobs

    entry = _external(monkeypatch, danger["d02-cred-exfil-script"][0], "ext-api")
    assert admin_client.post(f"/api/v1/skills/{entry.id}/intake", headers=CSRF_HEADERS).status_code == 200
    created = []

    class Stub:
        id = "job123"
        status = "running"

    monkeypatch.setattr(jobs, "create", lambda kind, title, runner, owner_user_id=None, **k: created.append((kind, title)) or Stub())
    first = admin_client.post(f"/api/v1/skills/{entry.id}/deep-check", json={"cli": "claude"}, headers=CSRF_HEADERS)
    assert first.status_code == 200 and first.json() == {"job_id": "job123"} and created[0][0] == "skills.deep"
    again = admin_client.post(f"/api/v1/skills/{entry.id}/deep-check", json={"cli": "codex"}, headers=CSRF_HEADERS)
    assert again.status_code == 400 and "すでに動いて" in again.json()["detail"]
    assert admin_client.get(f"/api/v1/skills/{entry.id}/scan").json()["jobs"]["deep"]["job_id"] == "job123"

    from sqlalchemy import select

    from app.database import SessionLocal
    from app.models import AuditLog

    with SessionLocal() as db:
        rows = list(db.execute(select(AuditLog).where(AuditLog.action == "skill.deep_check", AuditLog.resource_id == entry.id)).scalars())
    assert rows and rows[0].username == "admin"


def test_api_new_endpoints_are_administrator_only(admin_client, _root):
    from fastapi.testclient import TestClient

    from app.main import app

    skill_id = catalog.BUNDLED[0].id
    anonymous = TestClient(app)
    for method, url, payload in (("post", f"/api/v1/skills/{skill_id}/scan/llm", None), ("post", f"/api/v1/skills/{skill_id}/scan/box", None),
                                 ("post", f"/api/v1/skills/{skill_id}/deep-check", {"cli": "claude"}),
                                 ("get", f"/api/v1/skills/{skill_id}/file?path=SKILL.md", None)):
        response = getattr(anonymous, method)(url, headers=CSRF_HEADERS, **({"json": payload} if payload is not None else {}))
        assert response.status_code in (401, 403), (method, url)
