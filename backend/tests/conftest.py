import logging
import os
import tempfile
import shutil
import shlex
import sys
import threading
from pathlib import Path

import pytest

os.environ.setdefault("CONTROL_DECK_TRANSLATE_LOOP", "0")  # 翻訳キューの常駐の係は試験では起こさない（試験が直接回す）
os.environ.setdefault("CONTROL_DECK_ATLAS_LOOP", "0")  # Atlas の台帳の常駐の係も試験では起こさない（試験が直接回す）

# app import 前にテスト用の隔離環境を設定する
_tmp = tempfile.mkdtemp(prefix="cd-test-")
_config = Path(_tmp) / "config.yaml"
_sandbox = Path(_tmp) / "sandbox"
_sandbox.mkdir()
_config.write_text(
    f"""
data_dir: {_tmp}/data
testharness_store: {_tmp}/testharness-store
server:
  host: 127.0.0.1
  port: 18765
files:
  allowed_roots:
    - {_sandbox}
  mount_roots: []
commander:
  workdir_roots:
    - {_sandbox}
""",
    encoding="utf-8",
)
os.environ["CONTROL_DECK_CONFIG"] = str(_config)
# 全体の試験は session の TestClient（lifespan）を 1 本持ち続ける。機械全体に効く常駐（maintenance_loop は起動の 300 秒後に
# 特許の期限の通知 tick・DB の掃除・一時置き場の掃除を走らせる、ほか fan・自動更新・モデルの自動起動）は、
# 試験の途中で共有の状態を書き換え、全体の中だけ揺れる原因になる（台帳 #40・#4 ほか）。試験では起こさない。
os.environ.setdefault("CONTROL_DECK_NO_MACHINE_TASKS", "1")
os.environ["CONTROL_DECK_NEWS_AUTO"] = "0"  # ニュースの定期取得は外へ通信するので試験では動かさない
os.environ.setdefault("CONTROL_DECK_RENDER_WORKERS", "0")  # 描画の別プロセス（spawn）は試験では起こさない。専用の試験だけが 1 にする
os.environ["CONTROL_DECK_DB_URL"] = f"sqlite:///{_tmp}/test.db"
# 2026-11-28: 全 backend の生 tmux 呼出しを明示的な -L へ通す。
# TMUX_TMPDIR だけでは親 TMUX のソケットを引き継ぐため足りない。
# argv を mock する試験は変更せず、実行時だけ PATH の wrapper が隔離する。
_tmux_dir = Path(_tmp) / "tmux-sock"
_tmux_dir.mkdir()
os.environ["TMUX_TMPDIR"] = str(_tmux_dir)
os.environ.pop("TMUX", None)
os.environ.pop("TMUX_PANE", None)
_tmux_real = shutil.which("tmux")
if _tmux_real:
    _bin = Path(_tmp) / "bin"
    _bin.mkdir()
    _wrapper = _bin / "tmux"
    _socket = "nexarch-test-" + str(os.getpid())
    os.environ["CONTROL_DECK_TEST_TMUX_SOCKET"] = _socket
    # 呼出し側から別ソケットへ抜けたり全サーバーを停止する命令は許さない。
    # 調べるのは tmux(1) の大域の引数（命令の前）と命令の名前だけ。命令の後の
    # -S・-L（capture-pane -S -60・select-pane -L）は別の意味なので通す。
    _wrapper.write_text(
        "#!/bin/sh\n"
        "unset TMUX TMUX_PANE\n"
        # \; で続けた命令にも kill-server は通さない
        'for arg do\n  case "$arg" in kill-server|kill-ser|kill-serv|kill-serve) exit 97;; esac\ndone\n'
        "skip=0\n"
        'for arg do\n'
        '  if [ \"$skip\" = 1 ]; then skip=0; continue; fi\n'
        '  case "$arg" in\n'
        # 大域の旗はまとめて書ける（-uL 名前）。L・S を含む旗は値の有無によらず断る（安全側）
        '    --) break;;\n'
        '    -*L*|-*S*) exit 97;;\n'
        '    -*[cfT]) skip=1;;\n'
        '    -*) ;;\n'
        '    *) break;;\n'
        '  esac\n'
        'done\n'
        + "export TMUX_TMPDIR=" + shlex.quote(str(_tmux_dir)) + "\n"
        + "exec " + shlex.quote(_tmux_real) + " -L " + shlex.quote(_socket) + ' "$@"\n',
        encoding="utf-8",
    )
    _wrapper.chmod(0o700)
    os.environ["PATH"] = str(_bin) + os.pathsep + os.environ.get("PATH", "")
# 2026-11-29: 試験が本番の systemd --user に cdapp-1.service などを書いて起動していた（一時ディレクトリが消えると 209/STDOUT で
# failed のまま残る）。ユニットの置き場を試験用に分け、systemctl・systemd-run は状態を変える命令を何もせず成功で返す
# （読み取りの is-active・show・status・cat・list-* だけ本物へ通す）。tmux の wrapper と同じ作り。
_unit_dir = Path(_tmp) / "systemd-user"
_unit_dir.mkdir()
os.environ["CONTROL_DECK_USER_UNIT_DIR"] = str(_unit_dir)
_wrapper_dir = Path(_tmp) / "bin"
_wrapper_dir.mkdir(exist_ok=True)
for _name in ("systemctl", "systemd-run"):
    _real = shutil.which(_name)
    if not _real:
        continue
    _script = _wrapper_dir / _name
    _script.write_text(
        "#!/bin/sh\n"
        + (# --scope -- 命令 は命令をそのまま動かす（端末の起動が使う）。それ以外（--unit の常駐・--on-active の予約）は何もしない
           'scope=0\nfor arg do\n  case "$arg" in\n    --scope) scope=1;;\n    --) if [ "$scope" = 1 ]; then shift; exec "$@"; fi; break;;\n    *) ;;\n  esac\n  shift\ndone\nexit 0\n'
           if _name == "systemd-run" else
           'for arg do\n'
           '  case "$arg" in\n'
           '    -*) ;;\n'
           '    is-active|is-enabled|is-failed|show|status|cat|list-units|list-unit-files|list-timers|list-sockets|show-environment|is-system-running)\n'
           + '      exec ' + shlex.quote(_real) + ' "$@";;\n'
           '    *) exit 0;;\n'
           '  esac\ndone\nexit 0\n'),
        encoding="utf-8",
    )
    _script.chmod(0o700)
if str(_wrapper_dir) not in os.environ.get("PATH", "").split(os.pathsep):
    os.environ["PATH"] = str(_wrapper_dir) + os.pathsep + os.environ.get("PATH", "")
# macOS の launchctl も同じ（読み取りの print だけ本物へ通し、登録・停止は何もせず成功で返す）。
_launchctl = _wrapper_dir / "launchctl"
_launchctl.write_text('#!/bin/sh\ncase "$1" in print) exec /bin/launchctl "$@";; *) exit 0;; esac\n', encoding="utf-8")
_launchctl.chmod(0o700)
os.environ["CONTROL_DECK_LAUNCHCTL"] = str(_launchctl)
# macOS の再起動・画面を消す命令は、差し替え忘れた試験が本当に動かさないよう断る。
if sys.platform == "darwin":
    from app.platforms import macos as _macos

    _macos_run = _macos._run

    def _refuse_power(*argv: str, timeout: float = 5.0):
        if Path(argv[0]).name in ("osascript", "pmset", "caffeinate"):
            raise AssertionError(f"試験から電源・画面の命令を呼びました: {argv[0]}")
        return _macos_run(*argv, timeout=timeout)

    _macos._run = _refuse_power
    _macos.APP_TOOLS.clear()                  # この Mac の本物の Tailscale を読みに行かない
    # PDF と OCR の試験は同梱の道具で流す（本番の PATH と同じく最後に足す）。Homebrew は足さない（隔離していない tmux が見えてしまう）
    os.environ["PATH"] += os.pathsep + _macos.MacPlatform.tool_dirs[-1]
    os.environ["AONEXIS_PYTHON"] = sys.executable
# 添付の置き場も本番（/dev/shm/control-deck-terminal-<uid>）と分ける（attachments._default_root）。
os.environ["CONTROL_DECK_ATTACHMENTS_DIR"] = str(Path(_tmp) / "attachments")

from fastapi.testclient import TestClient  # noqa: E402

from app.bootstrap import create_admin, init_db, seed_roles  # noqa: E402
from app.database import SessionLocal  # noqa: E402
from app.main import app  # noqa: E402

CSRF_HEADERS = {"X-Requested-With": "ControlDeck"}


def only_in(patch, module, name: str, **replaced) -> None:
    """module が見る time（または asyncio）の関数だけを差し替える。

    `setattr(module.time, "sleep", …)` は、標準の time そのものを全部のプロセスで差し替える。同じプロセスで動いているアプリの常駐
    （拍・見張り・収集）まで、待たずに空回りしたり、進んだ時計で次の予定を立てて止まったりする（tests/test_no_global_clock.py が止める）。"""
    import types

    patch.setattr(module, name, types.SimpleNamespace(**{**vars(getattr(module, name)), **replaced}))


def only_these_devices(patch, devices) -> None:
    """broker が見る機器を、試験の間だけ devices に固定する。

    `broker.devices.replace([...])` で置くだけでは、`client` のアプリの 2 秒ごとの取り直し（resources/devices.refresh_loop）が、本物の
    機械の読みで上書きする。GPU の無い CI では仮の GPU が消え、起動が断られた（2027-01-01）。元へ戻すのは monkeypatch がする。"""
    from app.resources.broker import broker

    patch.setattr(broker.devices, "_devices", {item.id: item for item in devices})
    patch.setattr(broker.devices, "replace", lambda _observed: None)


@pytest.fixture(autouse=True)
def _no_node_rounds():
    """`client` のアプリは、試験の終わりまで同じプロセスで動き続ける。その 30 秒ごとの機械の見張り（nodes.health_loop）が、
    別の試験の偽の機械にも重なって手を出し、電源を切る頼みが 2 回になった（2027-01-01 の CI）・試験が付けた「ゲーム中」の印が消えた
    （2027-01-02 の CI）。全部の試験で、裏の見回りだけを休ませる。試験が自分で回す health_loop と probe は、そのまま動く。
    差し替えは自分の道具でする（共通の monkeypatch を先に使うと、戻す順番が変わり、os.stat などを差し替えた試験が片付けで落ちる）。"""
    import sys
    import threading

    from app.models_mgmt import node_ops, nodes

    async def rest() -> None:
        return None

    def skip(real):
        return lambda: rest() if sys._getframe(1).f_code is nodes.health_loop.__code__ and threading.current_thread() is not threading.main_thread() else real()

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(nodes, "probe_all", skip(nodes.probe_all))
        patch.setattr(node_ops, "idle_tick", skip(node_ops.idle_tick))
        yield


class _LoggerTable(dict):
    """全 logger の一覧。pytest は試験の段ごとにこれを写さずに回すので、その間にアプリの裏の thread が部品を
    読み込む（logger が増える）と、合格した試験が片付けだけ落ちた（2026-12-27）。回す時に写しを渡す。"""

    def values(self):
        return list(super().values())


logging.Logger.manager.loggerDict = _LoggerTable(logging.Logger.manager.loggerDict)


@pytest.fixture
def linux_host(monkeypatch):
    """Linux の箱・予約の引数を確かめる試験を、macOS で流しても Linux の窓口の答えにする。"""
    from app.platforms import host
    from app.platforms.linux import LinuxPlatform

    linux = LinuxPlatform()
    monkeypatch.setattr(type(host), "box_python", linux.box_python)          # property なので class の側
    for name in ("tool", "shared_loopback", "unit_timers", "unit_closes", "repo_python"):
        monkeypatch.setattr(host, name, getattr(linux, name))


@pytest.fixture
def closing_units(monkeypatch):
    """Project Lab の引数を確かめる試験を、どの OS で流しても、一時ユニットの指定だけで閉じ込める形にする（箱の形は test_project_lab_run_box）。"""
    from app.platforms import host

    monkeypatch.setattr(host, "tool", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(type(host), "unit_closes", True)
    monkeypatch.setattr(type(host), "unit_hides", lambda self, places, keep: [])


@pytest.fixture
def linux_catalog(monkeypatch):
    """モデルの目録（並び・使える物）を、どの OS で流しても Linux の答えにする。"""
    from app.features import host_support
    from app.models_mgmt import runtime_catalog
    from app.platforms.linux import LinuxPlatform

    linux = LinuxPlatform()
    monkeypatch.setattr(runtime_catalog, "host", linux)
    monkeypatch.setattr(host_support, "host", linux)


@pytest.fixture
def discrete_gpu(monkeypatch):
    """GPU のメモリが RAM と別の機械（Linux の推論 PC）として、Strata の目録と登録を判定させる。"""
    from app.models_mgmt import model_fit, runtime_catalog, strata_catalog, strata_gateway
    from app.platforms.linux import LinuxPlatform

    for module in (model_fit, runtime_catalog, strata_catalog, strata_gateway):
        monkeypatch.setattr(module, "host", LinuxPlatform())


@pytest.fixture
def socket_dir():
    """Unix ソケットを置く短い場所。tmp_path は長く、macOS の上限（104 バイト）を超える。"""
    folder = Path(tempfile.mkdtemp(prefix="cd-s-", dir="/tmp")).resolve()
    yield folder
    shutil.rmtree(folder, ignore_errors=True)


@pytest.fixture(scope="session")
def client():
    init_db()
    db = SessionLocal()
    try:
        seed_roles(db)
        create_admin(db, "admin", "test-password-123")
    finally:
        db.close()
    with TestClient(app) as c:
        yield c


@pytest.fixture()
def admin_client(client):
    r = client.post(
        "/api/v1/auth/login",
        json={"username": "admin", "password": "test-password-123"},
        headers=CSRF_HEADERS,
    )
    assert r.status_code == 200, r.text
    return client


@pytest.fixture(autouse=True)
def _notify_at_noon():
    """通知のお休みモード（既定 22:00〜07:00）で、夜に流した試験だけ落ちないよう、時計を昼に固定する。

    monkeypatch を使わない: autouse で monkeypatch を先に作ると、片付けの順が変わり、os.fstat などを差し替えた
    試験の tmp_path の削除が差し替えたままの関数で走って壊れる（test_remote_desktop_toggle・test_system_services）。"""
    from datetime import datetime

    from app.alerts import events

    original = events.local_now
    events.local_now = lambda: datetime(2026, 11, 23, 12, 0)
    yield
    events.local_now = original


@pytest.fixture(autouse=True)
def _platform_as_it_was():
    """platforms.host に差し替えた値を、次の試験へ持ち越さない。class の値を instance で差し替えると、monkeypatch は戻すときに
    instance へ書くので、後の試験が class を差し替えても効かなくなる（2026-12-28、全試験で 2 件落ちた）。monkeypatch は使わない（上と同じ理由）。"""
    from app.platforms import host

    before = dict(vars(host))
    yield
    vars(host).clear()
    vars(host).update(before)


@pytest.fixture(autouse=True)
def _not_a_planned_update_restart(request):
    """「直前の再起動は本体の更新か」を既定で「いいえ」にする（前の試験が作った updates/backup-* で変わらないように）。
    判定そのものを確かめる試験は印 planned_restart_real を付ける。
    monkeypatch は使わない（先に作ると後片付けの順が変わり、tmp_path を消すときに他の試験の os.lstat の差し替えが残る）。"""
    if request.node.get_closest_marker("planned_restart_real"):
        yield
        return
    from app.maintenance import restarts

    real = restarts.planned_update_restart
    restarts.planned_update_restart = lambda now=None: False
    try:
        yield
    finally:
        restarts.planned_update_restart = real


@pytest.fixture(autouse=True)
def _short_model_turn():
    """大きなモデルの起動の順番（models_mgmt/model_turn）の待ちを短くし、覚えていることを試験をまたいで持ち越さない。
    monkeypatch は使わない（上と同じ理由）。"""
    from app.models_mgmt import model_turn

    short = {"START_WAIT_SECONDS": 2.0, "ANSWER_WAIT_SECONDS": 0.2, "UNREADABLE_WAIT_SECONDS": 0.2,
             "MIN_STAY_SECONDS": 0.0, "POLL_SECONDS": 0.02}
    original = {name: getattr(model_turn, name) for name in short}
    for name, value in short.items():
        setattr(model_turn, name, value)
    model_turn.reset()
    yield
    for name, value in original.items():
        setattr(model_turn, name, value)
    model_turn.reset()


@pytest.fixture(autouse=True)
def _memory_stage_only_from_the_test():
    """メモリの段（resources/pressure）を、試験が渡した読みだけで決める。裏で動き続けるアプリの 2 秒ごとの見張りは、
    別の試験が差し替えた空き（0 GB など）を読んで「危険」にし、次の試験のモデルの起動を断る（2027-01-01、CI で 3 件）。
    段が変わっていれば、次の試験へ持ち越さない。monkeypatch は使わない（上と同じ理由）。"""
    from app.resources import pressure

    original = pressure.read
    pressure.read = lambda: None
    yield
    pressure.read = original
    if pressure.stage() != pressure.EASY:
        pressure.reset()


@pytest.fixture(autouse=True)
def _fresh_feature_cache():
    """feature 一覧の覚え書きを test をまたいで持ち越さない。

    本番では状態を変えたときに捨てるが、test は registry を直接触るので、
    前の test の値が次へ漏れる。
    """
    from app.features import registry

    registry.invalidate_feature_cache()
    yield
    registry.invalidate_feature_cache()


@pytest.fixture(autouse=True)
def _no_real_private_catalog():
    """非公開の Add-on の目録（features/private_catalog）が、試験の中で本物の gh・GitHub を呼ばないようにする。
    開発の PC は所有者でログインしているので、止めないと機能の一覧が機械ごとに変わる。確かめる試験は自分で _gh を差し替える。
    monkeypatch は使わない（上と同じ理由）。"""
    from app.features import private_catalog, registry

    original = private_catalog._gh

    def blocked(args, **options):
        raise private_catalog.PrivateCatalogError("試験は本物の gh を呼ばない")

    private_catalog._gh, private_catalog._found = blocked, None
    private_catalog._asking.clear()
    yield
    private_catalog._gh, private_catalog._found = original, None
    private_catalog._asking.clear()
    for key in set(registry.FEATURES) - registry._PUBLIC_FEATURES:      # 途中で見えなくなった物も、FEATURES には残っている
        registry.FEATURES.pop(key, None)
    registry.KNOWN_FEATURES = registry.KNOWN_FEATURES - registry._private_features
    registry._private_features = set()


@pytest.fixture(autouse=True)
def _no_real_hf_successor_lookup():
    """新しい世代の探索（models_mgmt/successors）が、試験の中で本物の huggingface.co へ出ないようにする
    （2026-12-19 に共通の GitHub の口を差し替え忘れて本物へ出た事故の再発防止）。確かめる試験は自分で _fetch を差し替える。
    monkeypatch は使わない（上と同じ理由）。"""
    from app.models_mgmt import successors

    original = successors._fetch

    def blocked(url, limit=0):
        raise RuntimeError("試験は本物の通信をしない（successors._fetch を差し替えてください）")

    successors._fetch = blocked
    yield
    successors._fetch = original


@pytest.fixture(autouse=True)
def _no_companion_auto_refresh():
    """時計の目録の問い合わせで GitHub へ取りに行かない（確かめる試験だけ有効にする）。"""
    from app.companion import apps

    original = apps.AUTO_REFRESH
    apps.AUTO_REFRESH = False
    apps._checked.clear()
    apps._job = None
    yield
    apps.AUTO_REFRESH = original
    apps._checked.clear()
    apps._job = None


@pytest.fixture(autouse=True)
def _no_auto_browser():
    """静的で足りないページの「自動のブラウザ」を試験では起こさない（Chrome を勝手に起動しない）。
    使う試験（test_web_browser.py・test_js_render.py）は monkeypatch で明示的に有効にする。"""
    from app.web_collector import browser

    original = browser.is_enabled
    browser.is_enabled = lambda: False
    yield
    browser.is_enabled = original


@pytest.fixture(autouse=True)
def _fresh_job_slots():
    """ジョブの実行の枠（最大 MAX_CONCURRENT）を試験ごとに空にする。

    試験ごとに新しい event loop（asyncio.run）を使うため、前の試験で終わらずに loop ごと捨てられたジョブがあると
    `_running_count` が戻らず、4 つたまると以後のジョブが永久に queued のままになった（全体の実行でだけ落ちる
    test_protection・test_workflow_pauses・test_rag_db_nodes の原因。2026-11-29 Claude が特定）。
    待ち行列は前の試験の loop のものなので捨てる。monkeypatch は使わない（上の片付けの順の理由と同じ）。"""
    from app.jobs import service

    service._running_count = 0
    service._pending.clear()
    yield


@pytest.fixture(autouse=True)
def _isolate_noesis_links():
    """Noesis のつなぎ先（data_dir/news/hub.json）と読み先の統計（hub_route）を試験ごとに元へ戻す。

    つなぎ先を作る試験（test_multi_noesis・test_news_hub_link・test_news_noesis_view など）が 2 件のまま残すと、後の試験の
    hub_route.read が「つなぎ先が 2 台」と見て、遅いとき 2 台目へも投げる（hedge）。noesis_tools の試験は偽ハブの呼び出し数を数えるので、
    全体の実行で負荷の高いときだけ 1 回多く数えて落ちた（台帳 #58・#59）。試験の前の状態へ戻し、持ち越さない。
    monkeypatch は使わない（上の片付けの順の理由と同じ）。"""
    from app.news import hub_link, hub_route

    path = hub_link._path()
    before = path.read_bytes() if path.exists() else None
    hub_route.reset()
    yield
    try:
        if before is None:
            path.unlink(missing_ok=True)
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(before)
    finally:
        hub_route.reset()


def pytest_configure(config):
    config.addinivalue_line("markers", "planned_restart_real: 本体の更新の再起動の判定を本物で確かめる試験")
    config.addinivalue_line("markers", "real_cli_box: CLI の箱（egress proxy・box_forward・マウントの検査）を本物で確かめる試験")


@pytest.fixture(autouse=True)
def _reset_shutdown_state():
    """終了の印を試験ごとに戻す。lifespan を閉じた試験（TestClient）が印を立てたままだと、後の試験の
    チーム通知（team_watch.send）やリーダーの wait が「終了中」と見て何もしなくなる（2026-11-29）。
    Job の側の印も戻す（残ると、ほかの機械から任された仕事を「手一杯」と断る。2026-12-28 CI で 9 件）。"""
    from app.jobs import service as jobs

    jobs.begin_startup()
    yield
    jobs.begin_startup()


class _FakeBoxRun:
    last = None
    """CLI の箱（podman・systemd）を使わない身代わり。コマンドをそのまま返し、箱の外の中継・proxy は起こさない。
    箱そのものの試験は test_cli_box.py（`real_cli_box` の印を付けた試験は本物を使う）。"""

    def __init__(self, cli_id, cwd, *, readonly=False, account_env=None, skills=False, skill_context=None):
        import tempfile
        from pathlib import Path

        self.cli_id, self.cwd, self.readonly, self.account_env = cli_id, cwd, readonly, account_env
        self.skills, self.skill_context = skills, skill_context
        self.sock_dir = Path(tempfile.mkdtemp(prefix="fake-clibox-"))
        self.relays: list[dict] = []
        _FakeBoxRun.last = self

    def relay_url(self, api):
        return f"http://127.0.0.1:18900{api}"

    def start_relay(self, **kwargs):
        self.relays.append(kwargs)

    def finish(self, command, *, exe, env=None, writable_files=(), readonly_extra=()):
        env = dict(env or {})
        if self.relays:
            from app.maintenance import sandbox

            env["FAKE_BOX_TOKEN"] = self.relays[-1]["token"]
            env["FAKE_BOX_URL"] = f"{sandbox._upstream_url()}{self.relays[-1]['api']}"   # 本物の中継と同じ上流
        if self.relays and env.get("CONTROL_DECK_ADDON_MCP_TOKEN") == "box":
            # 本物の箱では箱の外の中継が本物の token を付ける。身代わりでは試験の偽の CLI が直に本番の口を呼ぶ
            from app.config import get_config

            relay = self.relays[-1]
            env["CONTROL_DECK_ADDON_MCP_TOKEN"] = relay["token"]
            env["CONTROL_DECK_ADDON_MCP_URL"] = f"http://127.0.0.1:{get_config().server.port}{relay['api']}"
        return list(command), env, self.cleanup

    def cleanup(self):
        import shutil

        shutil.rmtree(self.sock_dir, ignore_errors=True)


@pytest.fixture(autouse=True)
def _fake_cli_box(request):
    if request.node.get_closest_marker("real_cli_box"):
        yield
        return
    import shutil as _shutil
    from app.maintenance import cli_box

    original, original_which = cli_box.Run, _shutil.which
    cli_box.Run = _FakeBoxRun
    # podman の有無に依らず箱の分岐へ進む（team_runner の podman の確認）
    _shutil.which = lambda name, *a, **k: (original_which(name, *a, **k) or ("/usr/bin/podman" if name == "podman" else None))
    try:
        yield
    finally:
        cli_box.Run = original
        _shutil.which = original_which


def pytest_sessionfinish(session, exitstatus):
    """全部通ったら、この実行の一時の置き場（/tmp/cd-test-*）を消す。失敗したときは調べるために残す
    （残り物は `./deck.sh tests sweep` が古いものから消す）。根拠: 2026-12-01 /tmp に cd-test-* が 172 個たまっていた。"""
    if exitstatus == 0:
        shutil.rmtree(_tmp, ignore_errors=True)


@pytest.fixture()
def registered_default_model(monkeypatch):
    """既定のランタイムに登録モデルが 1 つある状態にする（実機のとおり）。

    宛先を指定しない要求の既定の宛先は ControlDeck のゲートウェイで、そこで選んだランタイムのモデルへ解決される。
    以前の既定は Ollama の 127.0.0.1:11434 で、モデルが無くても素通しされた（Ollama の撤去・2026-12-19）。モデルを登録していない
    試験環境では、その既定の宛先が「転送先のモデルが登録されていません」で 404 になるので、宛先を指定しない送信をする試験はこれを使う。
    """
    from app.models_mgmt import gateway

    monkeypatch.setattr(gateway, "resolve_instance", lambda model="", **_kw: {
        "alias": model or "test", "runtime": "llama.cpp", "port": 8123})


@pytest.fixture(autouse=True)
def no_index_work_left():
    """取り込みの 2 秒後に検索の索引を作り直す裏の仕事（search_index.after_write）を、次の試験へ持ち越さない。

    次の試験は、知識の置き場を消して同じ名前の DB を作る。その最中に前の試験の分が開くと、消えた DB と新しい DB の -wal を取り違え、
    今作ったコレクションが消える（2027-01-01 の全体試験で 1 件。順番と速さで変わり、単独では出ない）。"""
    yield
    from app.knowledge import search_index

    for timer in threading.enumerate():
        if isinstance(timer, threading.Timer) and timer.function is search_index._run_pending:
            timer.cancel()
            timer.join(30)                  # もう動き出していれば、終わるまで待つ
    search_index._pending.clear()
