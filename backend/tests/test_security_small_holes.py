"""細かい穴（2026-11-29 全体の監査 §2.6・§1.1）。

目的: git ノードの引数注入、OCR の言語指定、ssh の host、SMTP の出口、未ログインの /meta を塞ぐ。
根拠: 監査 7。ノード・通知は管理者が設定するが、守るデータを読んだ実行や取り込んだ文章が引数・宛先に混ざる形を断つ。
"""
import asyncio
import dataclasses
import shlex

import pytest

from app.workflows import git_node, nodes
from app.workflows.nodes import NodeError


@pytest.mark.parametrize("sub, args", [
    ("clone", ["--upload-pack=touch /tmp/x", "https://example.com/r.git"]),
    ("clone", ["--upload-pack", "sh", "r"]),
    ("clone", ["-u", "sh", "r"]),
    ("clone", ["-qu", "sh", "r"]),
    ("clone", ["-c", "core.sshCommand=sh", "r"]),
    ("clone", ["--config=core.sshCommand=sh", "r"]),
    ("fetch", ["-u", "sh", "origin"]),
    ("pull", ["--upload-pack=sh"]),
    ("push", ["--receive-pack=sh", "origin"]),
    ("push", ["--exec=sh"]),
    ("diff", ["--output=/home/x/.bashrc"]),
    ("log", ["--output", "/tmp/x"]),
    ("clone", ["ext::sh -c touch% /tmp/x"]),
    ("remote", ["add", "x", "fd::3"]),
    ("diff", ["--ext-diff"]),
    # git は長い引数を途中まで書いても受け付ける（2026-12-23 に再現: 省略形で別のコマンドが動いた）
    ("clone", ["--upload-pac=sh", "r"]), ("fetch", ["--upload-pac", "sh", "r"]), ("pull", ["--up=sh"]), ("push", ["--rec=sh"]),
    ("push", ["--exe=sh"]), ("diff", ["--outp=/tmp/x"]), ("clone", ["--conf=core.sshCommand=sh", "r"]), ("clone", ["--templ=/tmp/x", "r"]),
])
def test_git_dangerous_arguments_are_refused(sub, args):
    """引数の表で断るか、相手・行き先の検査で断る。どちらでも、動かす前に断る。"""
    with pytest.raises(git_node.Refused):
        git_node.prepare(sub, shlex.join(args), None)


@pytest.mark.parametrize("sub, args", [
    ("status", ["--short"]), ("log", ["--oneline", "-n", "5"]), ("commit", ["-m", "メッセージ", "--no-verify"]),
    ("checkout", ["-b", "feature"]), ("push", ["-u", "origin", "main"]), ("clone", ["--depth", "1", "https://example.com/r.git", "d"]),
    ("add", ["--", "-weird-file"]), ("reset", ["--hard", "HEAD~1"]), ("diff", ["--stat", "main..HEAD"]),
    ("diff", ["--text"]), ("clone", ["--recurse-submodules", "https://example.com/r.git"]), ("diff", ["--output-indicator-new=>"]),
])
def test_ordinary_git_arguments_still_pass_in_order(sub, args):
    """表に従って書き直しても、git の読み方は同じ（--名前 値 と -n 値 は、つないだ形になる）。"""
    _head, parsed = git_node.parse(sub, args)
    words = [*parsed.words, *([] if parsed.after is None else ["--", *parsed.after])]
    assert "".join(words).replace("=", "") == "".join(args).replace("=", "")


def test_every_abbreviation_of_a_git_argument_is_refused():
    """目的: git は長い引数の一意な省略形を受け付けるので、表に載せた綴りそのもの以外は全部断る（全数）。
    評価: 表の全部の引数を 1 文字ずつ短くした綴りが、別の引数の名前でない限り Refused。"""
    passed, seen = [], 0
    for sub, spec in git_node.COMMANDS.items():
        known = git_node.table(spec)
        for name in (name for name in known if len(name) > 2):
            for short in {name[:size] for size in range(2, len(name))} - set(known):
                seen += 1
                try:
                    git_node.parse(sub, [f"--{short}=x"])
                except git_node.Refused:
                    continue
                passed.append(f"{sub} --{short}")
    assert seen > 3000 and not passed


@pytest.fixture()
def git_place(tmp_path, monkeypatch):
    """許可ルート（root）の中に作業フォルダ（repo）と拒否の場所（root/.ssh）、外に secret.txt。"""
    from app.files import service as files

    base = tmp_path.resolve()
    root = base / "root"
    (root / "repo").mkdir(parents=True)
    (root / ".ssh").mkdir()
    (root / ".ssh" / "id").write_text("SECRET")
    (root / "note.txt").write_text("ok")
    (root / "repo" / "a.txt").write_text("a")
    (base / "secret.txt").write_text("SECRET")
    (base / "empty").mkdir()
    monkeypatch.setattr(files.Path, "home", classmethod(lambda cls: root))
    monkeypatch.setattr(files, "data_dir", lambda: base / "data")
    monkeypatch.setattr(files, "allowed_roots", lambda: [root])
    return root


@pytest.mark.parametrize("sub, args", [
    ("diff", ["--no-index", "/dev/null", "{base}/secret.txt"]), ("diff", ["/dev/null", "../.ssh/id"]),
    ("diff", ["--", "/dev/null", "../../secret.txt"]), ("commit", ["--allow-empty", "-F", "{base}/secret.txt"]),
    ("commit", ["-aF{base}/secret.txt"]), ("commit", ["--file={base}/secret.txt"]), ("commit", ["--fil", "../.ssh/id"]),
    ("tag", ["-a", "v1", "-F", "{root}/.ssh/id"]), ("add", ["--pathspec-from-file={base}/secret.txt"]),
    ("clone", ["file://{base}/empty", "x"]), ("clone", ["https://example.com/r.git", "{base}/new"]),
    ("clone", ["https://example.com/r.git", "{base}/empty"]), ("clone", ["https://example.com/r.git", "{root}/.ssh/new"]),
    ("clone", ["https://example.com/r.git", "../../deep/new"]), ("remote", ["add", "x", "{base}/empty"]),
])
def test_git_arguments_cannot_point_outside_what_files_allows(git_place, sub, args):
    """目的: git ノードで、Files が断るファイルを読む・許可ルートの外へ書く事ができない。
    根拠: 2026-12-23 に再現（diff で 2 つのファイルを比べる・commit -F で、外のファイルの中身が結果に出た）。
    評価: 動かす前に NodeError。"""
    filled = [a.format(base=git_place.parent, root=git_place) for a in args]
    with pytest.raises(git_node.Refused):
        git_node.prepare(sub, shlex.join(filled), str(git_place / "repo"))


@pytest.mark.parametrize("sub, args", [
    ("add", ["a.txt"]), ("add", ["."]), ("diff", ["a.txt", "../note.txt"]), ("commit", ["-m", "/etc/hosts を直す"]),
    ("commit", ["-am", "/etc/hosts"]), ("commit", ["-m/etc/hosts"]), ("commit", ["--message=/etc/hosts"]), ("commit", ["-F", "../note.txt"]),
    ("log", ["--grep=/etc/hosts", "-n", "5"]), ("push", ["-u", "origin", "feature/x"]), ("diff", ["main..HEAD", "main...HEAD"]),
    ("clone", ["https://example.com/r.git", "../new"]), ("clone", ["git@example.com:a/b.git"]), ("commit", ["-F", "-"]),
    ("reset", ["--hard", "HEAD~1"]), ("checkout", ["-b", "x", "origin/x"]),
])
def test_ordinary_git_paths_and_messages_still_pass(git_place, sub, args):
    git_node.prepare(sub, shlex.join(args), str(git_place / "repo"))


def test_node_commands_do_not_receive_the_database_password(monkeypatch):
    """目的: ノードが動かすコマンドに、DB の合言葉入りの URL を渡さない。評価: 子の環境に無く、PATH は残る。"""
    monkeypatch.setenv("CONTROL_DECK_DB_URL", "postgresql://u:pw@127.0.0.1/x")
    out = asyncio.run(nodes._run_command(["/usr/bin/env"], None, 10))["stdout"]
    assert "CONTROL_DECK_DB_URL" not in out and "PATH=" in out


def test_node_git_refuses_before_running(monkeypatch, tmp_path):
    ran = []
    monkeypatch.chdir(tmp_path)         # 開発機のリポジトリの設定に左右されない

    async def fake_run(argv, cwd, timeout, **_kwargs):
        ran.append(argv)
        return {"ok": True}

    monkeypatch.setattr(nodes, "_run_command", fake_run)
    with pytest.raises(NodeError):
        asyncio.run(nodes.node_git({"subcommand": "clone", "args": "--upload-pack='sh -c x' repo"}, {}))
    assert ran == []
    asyncio.run(nodes.node_git({"subcommand": "status", "args": "--short"}, {}))
    assert len(ran) == 1 and ran[0][0] == "git" and ran[0][-2:] == ["status", "--short"] and "core.fsmonitor=false" in ran[0]


@pytest.mark.parametrize("lang", ["-psm", "--tessdata-dir", "jpn;rm", "jpn eng", "../x", "", "j", "jpn+", "jpn+eng+-c"])
def test_ocr_lang_rejects_non_language_codes(lang):
    assert not nodes._OCR_LANG.fullmatch(lang)


@pytest.mark.parametrize("lang", ["jpn", "eng", "jpn+eng", "chi_sim", "jpn_vert+eng"])
def test_ocr_lang_accepts_language_codes(lang):
    assert nodes._OCR_LANG.fullmatch(lang)


def test_ssh_host_cannot_start_with_dash(monkeypatch):
    async def fake_run(argv, cwd, timeout):
        raise AssertionError("must not run")

    monkeypatch.setattr(nodes, "_run_command", fake_run)
    for host in ("-V", "-oProxyCommand"):
        with pytest.raises(NodeError):
            asyncio.run(nodes.node_ssh({"host": host, "command": "ls"}, {}))


def _email_settings(host):
    return {"host": host, "port": 587, "security": "starttls", "from_address": "a@example.com",
            "to_addresses": ["b@example.com"], "username": "", "password": ""}


@pytest.mark.parametrize("host", ["127.0.0.1", "169.254.169.254", "localhost", "10.0.0.5"])
def test_smtp_does_not_connect_to_internal_addresses(host, monkeypatch):
    """目的: SMTP も egress の関所を通す。許可していない内部の宛先へは接続を試みない。"""
    from app.alerts import notify
    from app.web_collector import egress

    attempts = []
    monkeypatch.setattr(notify.smtplib.SMTP, "_get_socket", lambda *a, **k: attempts.append(a) or (_ for _ in ()).throw(OSError("blocked in test")))
    with pytest.raises(egress.EgressRejected):
        notify._send_email(_email_settings(host), "t", "m")
    assert attempts == []


def test_smtp_lan_host_needs_the_admin_allow_list(monkeypatch):
    from app.alerts import notify
    from app.web_collector import egress

    seen = []
    monkeypatch.setattr(egress, "configured_lan_policy", lambda: egress.lan_policy(["192.168.68.10"]))

    def fake_connect(self, host, port, timeout):
        seen.append((host, port))
        raise OSError("stop")

    monkeypatch.setattr(notify.smtplib.SMTP, "_get_socket", fake_connect)
    # 許可した LAN の宛先は検査を通り、固定したアドレスへ接続しようとする（ここで OSError で止める）
    with pytest.raises(OSError):
        notify._send_email(_email_settings("192.168.68.10"), "t", "m")
    assert seen == [("192.168.68.10", 587)]
    with pytest.raises(egress.EgressRejected):
        notify._send_email(_email_settings("192.168.68.11"), "t", "m")


def test_smtp_ports_are_limited(monkeypatch):
    from app.alerts import notify
    from app.web_collector import egress

    settings = _email_settings("203.0.113.9")
    settings["port"] = 22
    with pytest.raises(egress.EgressRejected):
        notify._send_email(settings, "t", "m")
    assert dataclasses.is_dataclass(egress.Policy)


def test_meta_is_minimal_without_login_and_full_with_login(client, admin_client):
    from fastapi.testclient import TestClient

    from app.main import app

    anonymous = TestClient(app).get("/api/v1/meta")
    assert anonymous.status_code == 200
    body = anonymous.json()
    assert body["enabled_features"] == [] and body["plugin_navigation"] == []
    assert {"app_name", "accent_color", "default_theme"} <= set(body)
    full = admin_client.get("/api/v1/meta").json()
    assert full["enabled_features"], "ログイン済みには機能の一覧を返す"


def test_no_command_goes_through_a_shell_string():
    """本体は、文字列の命令をシェルへ渡す書き方を 1 つも使わない（命令は引数の並びで渡す）。"""
    import ast
    from pathlib import Path

    import app

    shells = {"os.system", "os.popen", "subprocess.getoutput", "subprocess.getstatusoutput", "asyncio.create_subprocess_shell"}
    found = []
    for path in sorted(Path(app.__file__).parent.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call) and (ast.unparse(node.func) in shells or any(
                    k.arg == "shell" and not (isinstance(k.value, ast.Constant) and k.value.value is False) for k in node.keywords)):
                found.append(f"{path.name}:{node.lineno}")
    assert found == []
