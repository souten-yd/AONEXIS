"""No network or repository changes from read-only self-update preflight."""
from pathlib import Path

import os

import pytest

from app.maintenance import self_update
from app.platforms.linux import LinuxPlatform


@pytest.fixture(autouse=True)
def _linux_host(monkeypatch):
    """更新の共通の流れを Linux の命令で確かめる（Mac の部品は test_macos_self_update.py）。"""
    monkeypatch.setattr(self_update, "host", LinuxPlatform())


def test_self_update_refuses_non_hex_commit():
    with pytest.raises(self_update.SelfUpdateError):
        self_update.start("../../etc/passwd")


def test_preflight_rejects_non_official_origin(monkeypatch, tmp_path):
    (tmp_path / ".git").mkdir()
    monkeypatch.setattr(self_update, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(self_update.os, "geteuid", lambda: 1000)
    monkeypatch.setattr(self_update, "_git", lambda *args, **kwargs: "file:///tmp/untrusted")
    with pytest.raises(self_update.SelfUpdateError, match="公式"):
        self_update._preflight()


def test_preflight_rejects_dirty_main(monkeypatch, tmp_path):
    (tmp_path / ".git").mkdir()
    monkeypatch.setattr(self_update, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(self_update.os, "geteuid", lambda: 1000)

    def fake_git(*args, **kwargs):
        if args[:3] == ("remote", "get-url", "origin"):
            return "https://github.com/souten-yd/ControlDeck.git"
        if args[:2] == ("branch", "--show-current"):
            return "main"
        if args[:2] == ("status", "--porcelain"):
            return " M backend/app/main.py"
        return ""

    monkeypatch.setattr(self_update, "_git", fake_git)
    with pytest.raises(self_update.SelfUpdateError, match="未コミット"):
        self_update._preflight()


def test_remote_main_rejects_non_sha(monkeypatch):
    monkeypatch.setattr(self_update.github_api, "get_sync", lambda *a, **kw: b'{"tag_name":"ControlDeck_v0.11"}')
    monkeypatch.setattr(self_update, "_git", lambda *args, **kw: "refs/heads/main")
    with pytest.raises(self_update.SelfUpdateError):
        self_update._remote_main()


def test_release_uses_peeled_tag_commit(monkeypatch):
    monkeypatch.setattr(self_update.github_api, "get_sync", lambda *a, **kw:
        b'{"tag_name":"ControlDeck_v0.12","draft":false,"prerelease":false}')
    monkeypatch.setattr(self_update, "_git", lambda *a, **kw:
        "a" * 40 + "\trefs/tags/ControlDeck_v0.12\n" + "b" * 40 + "\trefs/tags/ControlDeck_v0.12^{}")
    assert self_update._remote_release() == ("ControlDeck_v0.12", "b" * 40)


@pytest.mark.parametrize("body", ['{"tag_name":"main"}',
    '{"tag_name":"ControlDeck_v0.12","prerelease":true}',
    '{"tag_name":"../../bad"}'])
def test_release_rejects_untrusted_tag_or_prerelease(monkeypatch, body):
    monkeypatch.setattr(self_update.github_api, "get_sync", lambda *a, **kw: body.encode())
    with pytest.raises(self_update.SelfUpdateError):
        self_update._remote_release()


def test_failed_health_rolls_back_and_keeps_private_backup(monkeypatch, tmp_path):
    old, new = 'a' * 40, 'b' * 40
    calls, states = [], []
    monkeypatch.setattr(self_update, 'REPO_ROOT', tmp_path)
    monkeypatch.setattr(self_update, '_state_path', lambda: tmp_path / 'update.json')
    monkeypatch.setattr(self_update, '_history_path', lambda: tmp_path / 'history.json')
    monkeypatch.setattr(self_update, '_preflight', lambda: old)
    monkeypatch.setattr(self_update, '_remote_release', lambda: ('ControlDeck_v0.12', new))
    monkeypatch.setattr(self_update, '_write_state', lambda s: states.append(s))
    monkeypatch.setattr(self_update, '_prepare', lambda: calls.append(('prepare',)))
    def git(*args, **kwargs):
        calls.append(args)
        return new if args[0] == 'rev-parse' else ''
    def command(argv, **kwargs):
        calls.append(tuple(argv))
        if 'backup' in argv:
            assert Path(argv[-1]).stat().st_mode & 0o777 == 0o700
    checks = 0
    def health():
        nonlocal checks
        checks += 1
        if checks == 1:
            raise self_update.SelfUpdateError('unhealthy')
    monkeypatch.setattr(self_update, '_git', git)
    monkeypatch.setattr(self_update, '_cmd', command)
    monkeypatch.setattr(self_update, '_health_check', health)
    with pytest.raises(self_update.SelfUpdateError, match='unhealthy'):
        self_update.apply(new)
    assert ('reset', '--hard', old) in calls
    assert checks == 2
    assert states[-1]['phase'] == 'failed'
    backup_index = next(i for i, c in enumerate(calls) if 'backup' in c)
    merge_index = calls.index(('merge', '--ff-only', new))
    assert backup_index < merge_index
    assert [h['phase'] for h in self_update.history()] == ['failed'], '失敗した更新が履歴に残っていない'



def test_finished_updates_are_kept_in_history(monkeypatch, tmp_path):
    """終わった更新を、自動か手動か・Release 名つきで新しい順に残す（設定画面と、自動更新の後の知らせが読む）。

    根拠: 2026-11-20 利用者「自動更新が動いていない気がする」。実際は動いていたが、通知先が無く画面にも
    前回の更新が出ないので気づけなかった。"""
    monkeypatch.setattr(self_update, '_state_path', lambda: tmp_path / 'update.json')
    monkeypatch.setattr(self_update, '_history_path', lambda: tmp_path / 'history.json')
    # 履歴を残し始める前の版から上がった直後は、状態ファイルの 1 回だけ見せる
    self_update._write_state({'phase': 'succeeded', 'automatic': False, 'release_tag': 'ControlDeck_v0.95',
                              'old_sha': 'a' * 40, 'new_sha': 'b' * 40, 'finished_at': 100})
    assert [h['release_tag'] for h in self_update.history()] == ['ControlDeck_v0.95']
    for tag, automatic, at in (('ControlDeck_v0.96', True, 200), ('ControlDeck_v0.97', False, 300)):
        self_update._record_history({'phase': 'running', 'automatic': automatic, 'release_tag': tag})
        self_update._record_history({'phase': 'succeeded', 'automatic': automatic, 'release_tag': tag,
                                     'old_sha': 'a' * 40, 'new_sha': 'c' * 40, 'finished_at': at})
    items = self_update.history()
    assert [(h['release_tag'], h['automatic']) for h in items] == [('ControlDeck_v0.97', False), ('ControlDeck_v0.96', True)]
    for i in range(40):
        self_update._record_history({'phase': 'failed', 'error': 'x', 'finished_at': 400 + i})
    assert len(self_update.history()) == self_update.HISTORY_LIMIT


def test_release_names_map_commits_to_the_newest_tag(monkeypatch):
    """更新の画面はコミットではなく Release の名前で出す（2026-11-20 利用者「数値の羅列で何から何へか分からない」）。"""
    a, b, c = 'a' * 40, 'b' * 40, 'c' * 40
    listing = "\n".join([
        f"{a}\trefs/tags/ControlDeck_v0.9",          # 注釈つき: タグ自身
        f"{b}\trefs/tags/ControlDeck_v0.9^{{}}",     # 指すコミット
        f"{c}\trefs/tags/ControlDeck_v0.95",
        f"{c}\trefs/tags/ControlDeck_v0.100",        # 同じコミットなら版の大きい方
        f"{a}\trefs/tags/not-a-release",
    ])
    monkeypatch.setattr(self_update, '_git', lambda *args, **kw: listing)
    names = self_update._release_names()
    assert names == {b: 'ControlDeck_v0.9', c: 'ControlDeck_v0.100'}


def test_status_names_the_current_and_latest_release(monkeypatch):
    head, latest = 'a' * 40, 'b' * 40
    monkeypatch.setattr(self_update, '_saved_state', lambda: {})
    monkeypatch.setattr(self_update, '_preflight', lambda: head)
    monkeypatch.setattr(self_update, '_remote_release', lambda: ('ControlDeck_v0.96', latest))
    monkeypatch.setattr(self_update, '_release_names', lambda: {head: 'ControlDeck_v0.95', latest: 'ControlDeck_v0.96'})
    result = self_update.status()
    assert (result['current_release_tag'], result['release_tag'], result['update_available']) == (
        'ControlDeck_v0.95', 'ControlDeck_v0.96', True)


@pytest.mark.parametrize("action", ["update", "rollback"])
def test_linux_runs_the_same_commands_as_before(monkeypatch, tmp_path, action):
    """Linux で流す命令の argv が、Mac の対応を足す前（v0.451）と 1 字も変わらないこと。

    根拠: 本番は Linux で、自動で更新される。更新の口を platforms へ移したときに命令が変わると、次の更新から止まる。"""
    sha, commands = 'c' * 40, []
    monkeypatch.setattr(self_update, 'REPO_ROOT', tmp_path)
    monkeypatch.setattr(self_update, '_state_path', lambda: tmp_path / 'update.json')
    monkeypatch.setattr(self_update, '_history_path', lambda: tmp_path / 'history.json')
    monkeypatch.setattr(self_update, '_hold_latest', lambda _: None)
    monkeypatch.setattr(self_update, 'status', lambda: {"error": "", "can_update": True, "remote_sha": sha, "update_available": True})
    monkeypatch.setattr(self_update, '_cmd', lambda argv, **kw: commands.append((argv, kw)) or str(os.getpid()))
    monkeypatch.setenv('CONTROL_DECK_CONFIG', str(tmp_path / 'config.yaml'))
    if action == "update":
        self_update.start(sha, automatic=True)
    else:
        self_update.start_rollback(sha)
    self_update._restart_web()
    self_update._prepare()
    unit, flag, description = (("control-deck-update-", "--apply", "Automatic ControlDeck update") if action == "update"
                               else ("control-deck-rollback-", "--rollback", "Explicit ControlDeck rollback"))
    service = "control-deck-web.service"
    assert commands == [
        (["systemctl", "--user", "show", "-p", "MainPID", "--value", service], {"check": False}),
        (["systemd-run", "--user", "--collect", "--unit", unit + sha[:12], "--working-directory", str(tmp_path / "backend"),
          f"--setenv=CONTROL_DECK_CONFIG={(tmp_path / 'config.yaml').resolve()}", "--description", description,
          str(tmp_path / ".venv" / "bin" / "python"), "-m", "app.maintenance.self_update", flag, sha],
         {"timeout": 15, "cwd": tmp_path / "backend"}),
        (["systemctl", "--user", "restart", service], {"timeout": 120}),
        (["systemctl", "--user", "is-active", service], {"timeout": 15}),
        (["bash", str(tmp_path / "deck.sh"), "update-prepare"], {"timeout": 1800}),
    ]
    assert self_update.host.backup_command(tmp_path, tmp_path / "out") == ["bash", str(tmp_path / "deck.sh"), "backup", str(tmp_path / "out")]
