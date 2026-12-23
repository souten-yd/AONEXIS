"""Files のルートに /data1tb・/data2tb（データディスクの根）を足したときの守り。

目的:
- 根が存在すれば開始位置（presets）と許可ルートに出て、存在しなければ出ない。
- 根から辿っても、ControlDeck の data（DB・鍵・守る資料 knowledge の patents・standards・Add-on の認証情報）は
  読むのも書くのも拒否。明示のルート（Add-on のライブラリ）の中だけは通る。
- 本番の checkout（app-strata・app-latest）は読めるが書けない（再起動・自動更新の後に任意のコードが動くのを防ぐ）。
- 秘密の拒否（~/.ssh など）は新しい根でも効く。判定は symlink・.. の解決の後で、根の外へ出られない。
根拠: 利用者の依頼（2026-11-30）「Files にて /data1tb、/data2tb をルートとして選択できるように」、
および「守る資料の置き場・DB・鍵は拒否のまま」。
"""
import os

import pytest

from app.files import service


@pytest.fixture()
def disk(tmp_path, monkeypatch):
    """/data1tb の代わりの tmp。data は <disk>/ControlDeck/data、home は別の場所。"""
    disk = (tmp_path / "data1tb").resolve()
    (disk / "ControlDeck" / "data" / "knowledge" / "patents").mkdir(parents=True)
    (disk / "ControlDeck" / "app-strata").mkdir()
    (disk / "LLM").mkdir()
    other = (tmp_path / "data2tb").resolve()
    other.mkdir()
    home = (tmp_path / "home").resolve()
    (home / ".ssh").mkdir(parents=True)
    monkeypatch.setattr(service.Path, "home", classmethod(lambda cls: home))
    monkeypatch.setattr(service, "data_dir", lambda: disk / "ControlDeck" / "data")
    cfg = service.get_config()
    monkeypatch.setattr(cfg.files, "mount_roots", [str(disk), str(other), str(tmp_path / "missing")])
    monkeypatch.setattr(cfg.files, "allowed_roots", [str(home)])
    monkeypatch.setattr(service, "addon_library_roots", lambda: [])
    return disk


def test_existing_mount_roots_are_selectable_and_missing_are_not(disk, tmp_path):
    paths = [r["path"] for r in service.presets()]
    assert str(disk) in paths and str(tmp_path / "data2tb") in paths
    assert not any("missing" in p for p in paths)
    assert str(tmp_path / "missing") not in [str(r) for r in service.allowed_roots()]
    assert service.list_dir(str(disk))["entries"]


@pytest.mark.parametrize("relative", [
    "ControlDeck/data/control-deck.db", "ControlDeck/data/secret.key", "ControlDeck/data/knowledge/patents/doc.json",
    "ControlDeck/data/knowledge/standards/x.pdf", "ControlDeck/data/feature-data/a/credentials.json"])
def test_data_dir_is_denied_for_read_and_write_through_the_new_root(disk, relative):
    target = disk / "ControlDeck" / "data" / relative.split("data/", 1)[1]
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("x")
    with pytest.raises(service.FileAccessError):
        service.resolve(str(target))
    with pytest.raises(service.FileAccessError):
        service.read_text(str(target))
    with pytest.raises(service.FileAccessError):
        service.resolve(str(target.parent / "new.txt"), must_exist=False)
    with pytest.raises(service.FileAccessError):
        service.resolve(str(target.parent))


def test_explicit_addon_library_inside_data_stays_reachable(disk, monkeypatch):
    library = disk / "ControlDeck" / "data" / "feature-data" / "media" / "assets"
    library.mkdir(parents=True)
    (library / "a.png").write_text("x")
    monkeypatch.setattr(service, "addon_library_roots", lambda: [library])
    assert service.resolve(str(library / "a.png")).name == "a.png"
    sibling = library.parent / "credentials.json"
    sibling.write_text("x")
    with pytest.raises(service.FileAccessError):
        service.resolve(str(sibling))


def test_production_checkout_is_read_only(disk):
    f = disk / "ControlDeck" / "app-strata" / "x.py"
    f.write_text("x")
    assert service.read_text(str(f)) == "x"
    with pytest.raises(service.FileAccessError):
        service.resolve(str(f), write=True)
    with pytest.raises(service.FileAccessError):
        service.resolve(str(f.parent / "new.py"), must_exist=False)
    # ほかの置き場は書ける
    assert service.resolve(str(disk / "LLM" / "m.gguf"), must_exist=False)


def test_symlink_and_dotdot_cannot_reach_data_or_leave_the_roots(disk, tmp_path):
    link = disk / "LLM" / "to-data"
    os.symlink(disk / "ControlDeck" / "data", link)
    (disk / "ControlDeck" / "data" / "control-deck.db").write_text("x")
    with pytest.raises(service.FileAccessError):
        service.resolve(str(link / "control-deck.db"))
    with pytest.raises(service.FileAccessError):
        service.resolve(str(disk / "LLM" / ".." / "ControlDeck" / "data" / "control-deck.db"))
    outside = tmp_path / "outside"
    outside.mkdir()
    esc = disk / "LLM" / "esc"
    os.symlink(outside, esc)
    with pytest.raises(service.FileAccessError):
        service.resolve(str(esc))
    with pytest.raises(service.FileAccessError):
        service.resolve(str(disk / ".." / "outside"))


def test_home_secret_deny_still_applies_with_mount_roots(disk, tmp_path):
    with pytest.raises(service.FileAccessError):
        service.resolve(str(tmp_path / "home" / ".ssh"))
    # 根を home の下にも置いた場合でも拒否は残る
    cfg = service.get_config()
    cfg.files.mount_roots.append(str(tmp_path / "home"))
    with pytest.raises(service.FileAccessError):
        service.resolve(str(tmp_path / "home" / ".ssh"))


# ---- data を含む許可ルート（ホームなど。Mac の導入の既定）。2026-12-23 の点検で再現して塞いだ物 ----

@pytest.fixture()
def home_root(tmp_path, monkeypatch):
    """許可ルートがホームで、data がその中（~/ControlDeck/data）にある構成。"""
    home = (tmp_path / "home").resolve()
    data = home / "ControlDeck" / "data"
    data.mkdir(parents=True)
    (home / ".config" / "gh").mkdir(parents=True)
    (home / ".config" / "gh" / "hosts.yml").write_text("SECRET")
    monkeypatch.setattr(service.Path, "home", classmethod(lambda cls: home))
    monkeypatch.setattr(service, "data_dir", lambda: data)
    cfg = service.get_config()
    monkeypatch.setattr(cfg.files, "mount_roots", [])
    monkeypatch.setattr(cfg.files, "allowed_roots", [str(home)])
    monkeypatch.setattr(service, "addon_library_roots", lambda: [])
    return home


def _data_places() -> set[str]:
    """ソースに書かれた data の下の置き場（`data_dir() / "a" / "b"`）を全部。"""
    import re
    from pathlib import Path

    app = Path(service.__file__).resolve().parents[1]
    found = set()
    for path in app.rglob("*.py"):
        for tail in re.findall(r'data_dir\(\)((?:\s*/\s*"[^"{}]+")+)', path.read_text(encoding="utf-8")):
            found.add("/".join(re.findall(r'"([^"]+)"', tail)))
    return found


def test_every_place_in_data_is_denied_unless_listed_as_open(home_root):
    """目的: data の中は、開けてよいと決めた所のほかは全部断る。新しい秘密の置き場を足しても、そのままでは読めない（全数）。
    根拠: 2026-12-23 の点検で、ホームが許可ルートのとき、名前の一覧に無い秘密（ログイン・バックアップ・鍵）が読めた。
    対象: ソースに書かれた data の下の置き場すべて。評価: 読み・書きとも断る。開けてよい所は下の決まった 4 つだけ
    （research は 2026-12-23 に外した。調べ物の鍵 keys.json がある）。"""
    assert set(service._DATA_OPEN) == {"models", "archives", "workflow-artifacts", "ai-commander/team-outputs"}
    places = _data_places()
    assert len(places) > 80, "置き場を数えられていない"
    data = home_root / "ControlDeck" / "data"
    opened = []
    for place in sorted(places | {"ai-commander/accounts/a/.credentials.json", "updates/backup-1/b.tar.gz", "services/a.service",
                                  "integrations/opencode/chat-servers/a/serve.env", "news/hub.json", "addon-grants/a.json", "research/keys.json"}):
        if any(place == name or place.startswith(name + "/") for name in service._DATA_OPEN):
            continue
        for kwargs in ({"must_exist": False}, {"must_exist": False, "write": False}):
            try:
                service.resolve(str(data / place), **kwargs)
                opened.append(place)
            except service.FileAccessError:
                continue
            except FileNotFoundError:
                opened.append(place)
    assert not opened
    with pytest.raises(service.FileAccessError):
        service.list_dir(str(data))


def test_models_and_results_in_data_stay_usable(home_root):
    """目的: 塞いだ後も、data の中のモデルと成果物は今までどおり選べる。"""
    data = home_root / "ControlDeck" / "data"
    for name in service._DATA_OPEN:
        (data / name).mkdir(parents=True)
        service.write_text(str(data / name / "a.txt"), "x")
        assert service.read_text(str(data / name / "a.txt")) == "x"


def test_folder_holding_a_denied_place_cannot_be_taken_as_a_whole(home_root):
    """目的: 拒否の場所を中に含むフォルダを、写す・動かす・名前を変える・消す・固める事で、中の秘密を外へ出せない。
    根拠: 2026-12-23 に再現（~/.config を写すと、写した先の gh の鍵が読めた。data の名前を変えると secret.key が読めた）。
    評価: どの操作も断り、元のファイルはそのまま。拒否の場所を含まないフォルダは今までどおり。"""
    from app.files import archives

    app = home_root / "ControlDeck"
    (app / "data" / "secret.key").write_text("K")
    (home_root / "out").mkdir()
    for folder in (home_root / ".config", app, app / "data"):
        for act in (lambda: service.copy(str(folder), str(home_root / "out")), lambda: service.move(str(folder), str(home_root / "out")),
                    lambda: service.rename(str(folder), "renamed"), lambda: service.delete(str(folder)),
                    lambda: service.move_to_trash(str(folder), 1),
                    lambda: archives.create(str(folder), str(home_root / "out" / "x.zip"))):
            with pytest.raises(service.FileAccessError):
                act()
    assert (app / "data" / "secret.key").read_text() == "K" and not list((home_root / "out").iterdir())
    (home_root / "docs" / "sub").mkdir(parents=True)
    assert service.copy(str(home_root / "docs"), str(home_root / "out")).endswith("docs")
    assert archives.create(str(home_root / "docs"), str(home_root / "out" / "d.zip")).entries == 2


def test_recursive_file_operations_use_the_tree_check():
    """目的: フォルダを中身ごと扱う処理が、入口だけの検査（resolve）に戻らない（全数）。
    対象: files.service・files.archives の、利用者のパスを受けて shutil / rename で中身ごと扱う関数。"""
    import ast
    import inspect

    from app.files import archives

    checked = set()
    for module in (service, archives):
        for node in ast.parse(inspect.getsource(module)).body:
            if not isinstance(node, ast.FunctionDef):
                continue
            code = ast.unparse(node)
            takes_path = any(a.arg in ("path", "src_path", "source_path") for a in node.args.args)
            if takes_path and any(word in code for word in ("shutil.", ".rename(", "_source_entries(")):
                assert "resolve_tree(" in code, node.name
                checked.add(node.name)
    assert checked == {"copy", "move", "rename", "delete", "move_to_trash", "create"}


def test_local_research_skips_denied_places_under_home(home_root):
    """目的: 調べ物のコードの読み取りがホームを指しても、拒否の場所の中身を集めない。"""
    from app.workflows import local_research

    (home_root / "proj").mkdir()
    (home_root / "proj" / "main.py").write_text("x = 1")
    (home_root / "ControlDeck" / "data" / "nodes.json").write_text("SECRET")
    paths = {row["path"] for row in local_research._safe_candidates(home_root)[0]}
    assert paths == {"proj/main.py"}


def test_backups_and_config_are_protected(home_root, monkeypatch):
    """目的: 本体のバックアップ（DB と鍵を含む）と DB の合言葉は読めず、設定は書けない（書けると許可ルートを広げられる）。"""
    repo = home_root / "repo"
    (repo / "backups").mkdir(parents=True)
    (repo / "config").mkdir()
    for name in ("backups/b.tar.gz", "config/database.env", "config/config.yaml"):
        (repo / name).write_text("x")
    monkeypatch.setattr(service, "REPO_ROOT", repo)
    monkeypatch.setattr(service, "config_path", lambda: repo / "config" / "config.yaml")
    for name in ("backups/b.tar.gz", "config/database.env"):
        with pytest.raises(service.FileAccessError):
            service.resolve(str(repo / name))
    assert service.resolve(str(repo / "config" / "config.yaml"))
    with pytest.raises(service.FileAccessError):
        service.write_text(str(repo / "config" / "config.yaml"), "x")


def test_every_copy_of_the_database_password_is_protected(home_root, monkeypatch):
    """目的: DB の合言葉の控え（切ったときの database.env.disabled-…）と書きかけの一時ファイルも、開けない・書けない・中身ごと写せない。
    根拠: 2026-12-23 の評価で、名前の違う控えが Files で読めた。評価: 設定の置き場が repo の中でも外でも断り、隣の普通の設定は読める。"""
    repo, outside = home_root / "repo", home_root / ".config" / "control-deck-x"
    names = ("database.env", "database.env.disabled-20261223", ".database.env.tmp1", "old.Database.ENV", "database.env~")
    for folder in (repo / "config", outside):
        folder.mkdir(parents=True)
        for name in (*names, "config.yaml", "note.txt"):
            (folder / name).write_text("x")
    monkeypatch.setattr(service, "REPO_ROOT", repo)
    monkeypatch.setattr(service, "config_path", lambda: outside / "config.yaml")
    for folder in (repo / "config", outside):
        for name in names:
            for write in (False, True):
                with pytest.raises(service.FileAccessError):
                    service.resolve(str(folder / name), write=write)
        assert service.resolve(str(folder / "note.txt"))
        with pytest.raises(service.FileAccessError):
            service.copy(str(folder), str(home_root))
    (outside / "database.env").unlink()
    with pytest.raises(service.FileAccessError):
        service.write_text(str(outside / "database.env"), "x")
