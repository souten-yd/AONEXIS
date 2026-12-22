"""Playwright のブラウザ（機能と拡張の項目「Playwright のブラウザ」）。

2 つの版の Playwright がそれぞれ別のブラウザの置き場を使う（2026-11-23 の事故: 同じ置き場を共有していたとき、
別の版（Playwright MCP の playwright-core 1.66）で `install ffmpeg` したら、その版が知らない版のブラウザ（E2E の chromium-1228 など）が
片付けられて、E2E が動かなくなった。`playwright install` は自分の版が知らない版のブラウザを消す）。

| 用途 | 版 | 置き場（data/cache/ 以下） | 入れるもの |
|---|---|---|---|
| E2E（`./deck.sh e2e`・箱の E2E） | frontend の @playwright/test | ms-playwright | chromium・chromium-headless-shell・webkit・ffmpeg |
| Workflow のブラウザ操作ノード | 本体の venv の playwright | ms-playwright-py | chromium |

3 つ目: 箱の Python 用（機能「箱の Python の Playwright」。末尾の box_* 関数。data/tools/box-playwright 一式）。
箱（OpenCode の作業場・CLI の箱）はネットワークが無く、ホストの venv も見えないので、版固定・sha256 固定の wheel とブラウザを
`egress` 経由で取得して専用の置き場へ展開し、読み取り専用でマウントする。E2E の置き場（ms-playwright）には触れない。

（Playwright MCP とその置き場 ms-playwright-mcp は 2026-12-20 に廃止。置き場が残っていても何も読まない・消さない。）
導入は利用者が機能と拡張で押したときだけ走る（外部から取得するので自動では走らせない）。
状態は「置き場の中身」と「それぞれの版が求める revision（browsers.json）」を比べて決める。
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from app.features import host_support

REPO_ROOT = Path(__file__).resolve().parents[3]

E2E_BROWSERS = ("chromium", "chromium-headless-shell", "webkit", "ffmpeg")
PY_BROWSERS = ("chromium",)

E2E_STORE = "ms-playwright"
PY_STORE = "ms-playwright-py"

FEATURE_NAME = "Playwright のブラウザ（画面の試験・Workflow）"
GUIDE = f"設定 → 機能と拡張 → {FEATURE_NAME} を導入してください"


class PlaywrightBrowsersError(RuntimeError):
    pass


def _data() -> Path:
    from app.config import data_dir

    return Path(data_dir())


def store_path(store: str, data: Path | None = None) -> Path:
    return (data if data is not None else _data()).resolve() / "cache" / store


def python_browsers_path() -> Path:
    """本体の Python の playwright（Workflow のブラウザ操作）が使う置き場。"""
    return store_path(PY_STORE)


@dataclass(frozen=True)
class Component:
    id: str
    label: str
    store: Path
    browsers: tuple[str, ...]
    core: Path | None        # その版の playwright-core（cli.js と browsers.json の場所）。無ければ None
    browsers_json: Path | None
    argv: tuple[str, ...]    # 導入のコマンド（shell は使わない）


def _python_driver() -> Path | None:
    try:
        import importlib.util

        spec = importlib.util.find_spec("playwright")
    except (ImportError, ValueError):
        return None
    if spec is None or not spec.submodule_search_locations:
        return None
    return Path(next(iter(spec.submodule_search_locations))) / "driver" / "package"


def components(data: Path | None = None, *, repo_root: Path | None = None,
               python_driver: Path | None | str = "auto") -> list[Component]:
    root = repo_root or REPO_ROOT
    node = shutil.which("node") or "node"
    frontend = root / "frontend" / "node_modules" / "playwright-core"
    driver = _python_driver() if python_driver == "auto" else python_driver

    def node_core(core: Path, names: tuple[str, ...]) -> tuple[Path | None, Path | None, tuple[str, ...]]:
        # Mac は Node.js が無いことがある。画面の試験の分は飛ばし、Workflow 用のブラウザの導入まで失敗させない
        if host_support.is_mac() and shutil.which("node") is None:
            return None, None, ()
        if (core / "browsers.json").is_file() and (core / "cli.js").is_file():
            return core, core / "browsers.json", (node, str(core / "cli.js"), "install", *names)
        return None, None, ()

    e2e_core, e2e_json, e2e_argv = node_core(frontend, E2E_BROWSERS)
    py_json = driver / "browsers.json" if driver and (driver / "browsers.json").is_file() else None
    return [
        Component("e2e", "画面の試験（E2E）", store_path(E2E_STORE, data), E2E_BROWSERS, e2e_core, e2e_json, e2e_argv),
        Component("python", "Workflow のブラウザ操作", store_path(PY_STORE, data), PY_BROWSERS, None, py_json,
                  (sys.executable, "-m", "playwright", "install", *PY_BROWSERS) if py_json else ()),
    ]


def _required(component: Component) -> dict[str, str]:
    """その版が求める revision（名前 → revision）。"""
    try:
        listed = json.loads(component.browsers_json.read_text(encoding="utf-8"))["browsers"]  # type: ignore[union-attr]
    except (OSError, ValueError, KeyError, AttributeError):
        return {}
    return {str(item["name"]): str(item["revision"]) for item in listed
            if isinstance(item, dict) and item.get("name") in component.browsers and item.get("revision")}


def _present(store: Path, name: str, revision: str) -> bool:
    # Playwright は導入が終わったブラウザのフォルダに INSTALLATION_COMPLETE を置く。フォルダ名は名前の - を _ にする。
    return (store / f"{name.replace('-', '_')}-{revision}" / "INSTALLATION_COMPLETE").is_file()


def component_status(component: Component) -> dict:
    """applicable=False: その版が入っていない（frontend の依存・Python の playwright が無い）ので飛ばす。"""
    required = _required(component)
    applicable = bool(required) and bool(component.argv)
    present = [f"{n}-{r}" for n, r in required.items() if _present(component.store, n, r)]
    missing = [f"{n}-{r}" for n, r in required.items() if not _present(component.store, n, r)]
    return {"id": component.id, "label": component.label, "applicable": applicable, "store": str(component.store),
            "present": present, "missing": missing if applicable else []}


def overview(data: Path | None = None, **kwargs) -> dict:
    items = [component_status(c) for c in components(data, **kwargs)]
    active = [i for i in items if i["applicable"]]
    missing = [f"{i['label']}: {', '.join(i['missing'])}" for i in active if i["missing"]]
    return {"components": items, "available": bool(active), "missing": missing,
            "complete": bool(active) and not missing,
            "any_present": any(i["present"] for i in items)}


def e2e_missing(data: Path | None = None, *, store: Path | None = None, **kwargs) -> list[str]:
    """E2E のブラウザで足りないもの。frontend の依存が無い（比べられない）ときは空。
    store: 利用者が PLAYWRIGHT_BROWSERS_PATH で置き場を変えているとき、その置き場で比べる。"""
    component = components(data, **kwargs)[0]
    if store is not None:
        component = Component(**{**component.__dict__, "store": store})
    return component_status(component)["missing"]


def _env(store: Path) -> dict[str, str]:
    env = {**os.environ, "PLAYWRIGHT_BROWSERS_PATH": str(store)}
    env.pop("PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD", None)
    return env


def install_missing(data: Path | None = None, *, run=subprocess.run, **kwargs) -> list[str]:
    """足りない分を、それぞれの版・それぞれの置き場へ入れる（導入も更新も同じ）。入れた部品の id を返す。

    外部から取得する。呼ぶのは利用者のボタン操作のジョブだけ。argv で実行し shell は使わない。"""
    done: list[str] = []
    for component in components(data, **kwargs):
        status = component_status(component)
        if not status["applicable"] or not status["missing"]:
            continue
        component.store.mkdir(parents=True, exist_ok=True)
        try:
            result = run(list(component.argv), env=_env(component.store), capture_output=True, text=True,
                         timeout=1800, check=False, stdin=subprocess.DEVNULL)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise PlaywrightBrowsersError(f"{component.label}のブラウザの導入に失敗しました（{exc}）") from exc
        if result.returncode != 0:
            tail = [ln for ln in (result.stderr or result.stdout or "").strip().splitlines() if ln.strip()]
            raise PlaywrightBrowsersError(
                f"{component.label}のブラウザの導入に失敗しました" + (f"（{tail[-1][-200:]}）" if tail else ""))
        done.append(component.id)
    return done


def main(argv: list[str]) -> int:
    """`python -m app.features.playwright_browsers e2e-check <data_dir> [置き場]`: deck.sh e2e が使う。足りなければ 1。"""
    if len(argv) >= 3 and argv[1] == "e2e-check":
        missing = e2e_missing(Path(argv[2]), store=Path(argv[3]) if len(argv) > 3 and argv[3] else None)
        if missing:
            print(f"E2E のブラウザが足りません（{', '.join(missing)}）。{GUIDE}", file=sys.stderr)
            return 1
        return 0
    print("使い方: e2e-check <data_dir>", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))


# ---------------------------------------------------------------- 箱の Python の Playwright（機能 box-playwright）
#
# 目的: 箱の中の `python3` で `from playwright.sync_api import sync_playwright` ができ、ローカルの HTML を撮れること
# （Papercraft の capture.py など）。
# 置き場: data/tools/box-playwright/{site-packages, browsers, state.json}。ここ全体を箱へ読み取り専用で見せ、
# PYTHONPATH=site-packages を渡す（PLAYWRIGHT_BROWSERS_PATH は sitecustomize.py が Python のプロセスの中だけで browsers へ向けるので、
# 箱の中の node の E2E が使う ms-playwright とは混ざらない）。`playwright install` は走らせない（他の版のブラウザを消すため）。
# 取得は egress の固定ホストだけ。版・url・sha256・大きさは下の目録に固定（更新は人が動作を確かめて書き換える）。

BOX_FEATURE_ID = "box-playwright"
BOX_FEATURE_NAME = "箱の Python の Playwright（画面の撮影・Papercraft の capture.py）"
BOX_STATE_FILE = "state.json"
BOX_PYTHON_TAG = "cp312"          # 箱の python3 は /usr/bin/python3（ホストの OS のもの）。目録の greenlet はこの版用
BOX_MAX_ZIP = 300 * 1024 * 1024

BOX_CATALOG = {
    "wheels": (
        {"name": "playwright", "version": "1.62.0", "size": 47748926, "hosts": ("files.pythonhosted.org",),
         "filename": "playwright-1.62.0-py3-none-manylinux1_x86_64.whl",
         "url": "https://files.pythonhosted.org/packages/43/6b/b24aebc2b04bffcb342bccf96e287c78b363e1615bed5cea97500cc0393a/playwright-1.62.0-py3-none-manylinux1_x86_64.whl",
         "sha256": "ba33bae6a13b3d9d354c751cb618af357d20fe1d57767cbcce52079bbef17ad3"},
        {"name": "greenlet", "version": "3.5.5", "size": 621439, "hosts": ("files.pythonhosted.org",),
         "filename": "greenlet-3.5.5-cp312-cp312-manylinux_2_24_x86_64.manylinux_2_28_x86_64.whl",
         "url": "https://files.pythonhosted.org/packages/78/ac/5c5b959999b6f09c3026b5dfe171575bc3121c5236ce74f495096f25b203/greenlet-3.5.5-cp312-cp312-manylinux_2_24_x86_64.manylinux_2_28_x86_64.whl",
         "sha256": "147b25a42e5ca5be3d42356e8f608b37af715a1c196e9bf9d1627f3341adfe1d"},
        {"name": "pyee", "version": "13.0.1", "size": 15659, "hosts": ("files.pythonhosted.org",),
         "filename": "pyee-13.0.1-py3-none-any.whl",
         "url": "https://files.pythonhosted.org/packages/a0/c4/b4d4827c93ef43c01f599ef31453ccc1c132b353284fc6c87d535c233129/pyee-13.0.1-py3-none-any.whl",
         "sha256": "af2f8fede4171ef667dfded53f96e2ed0d6e6bd7ee3bb46437f77e3b57689228"},
        {"name": "typing-extensions", "version": "4.16.0", "size": 45571, "hosts": ("files.pythonhosted.org",),
         "filename": "typing_extensions-4.16.0-py3-none-any.whl",
         "url": "https://files.pythonhosted.org/packages/49/d3/b8441a820a491ddfc024b0b0cf0393375b75ea13866d9c66727e54c2fc80/typing_extensions-4.16.0-py3-none-any.whl",
         "sha256": "481caa481374e813c1b176ada14e97f1f67a4539ce9cfeb3f350d78d6370c2e8"},
    ),
    # playwright 1.62.0 の browsers.json の chromium-headless-shell（revision 1234・Chrome for Testing 151.0.7922.34）。
    # `chromium.launch(headless=True)` が使うのはこれ。cdn.playwright.dev は storage.googleapis.com へ転送する
    "browser": {"name": "chromium-headless-shell", "revision": "1234", "version": "151.0.7922.34", "size": 120231126,
                "url": "https://cdn.playwright.dev/builds/cft/151.0.7922.34/linux64/chrome-headless-shell-linux64.zip",
                "hosts": ("cdn.playwright.dev", "storage.googleapis.com"),
                "sha256": "3cfc2bd00d1bafcf8a68dc74c9c92bb7150ddc8d26ade948a776316e1cec4f14",
                "folder": "chrome-headless-shell-linux64", "executable": "chrome-headless-shell"},
}

_SITECUSTOMIZE = (
    "# AONEXIS が生成（箱の Python の Playwright）。Python のプロセスだけ、専用のブラウザの置き場を使う。\n"
    "import os\n"
    "os.environ['PLAYWRIGHT_BROWSERS_PATH'] = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'browsers')\n"
)


def box_root(data: Path | None = None) -> Path:
    return (data if data is not None else _data()).resolve() / "tools" / "box-playwright"


def _box_browser_dir(root: Path) -> Path:
    spec = BOX_CATALOG["browser"]
    return root / "browsers" / f"{spec['name'].replace('-', '_')}-{spec['revision']}"


def _box_browser_exe(root: Path) -> Path:
    spec = BOX_CATALOG["browser"]
    return _box_browser_dir(root) / spec["folder"] / spec["executable"]


def box_state(root: Path | None = None) -> dict:
    try:
        raw = json.loads(((root or box_root()) / BOX_STATE_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return raw if isinstance(raw, dict) else {}


def _box_write_state(root: Path, state: dict) -> None:
    temp = root / (BOX_STATE_FILE + ".tmp")
    temp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temp, root / BOX_STATE_FILE)


def box_installed(root: Path | None = None) -> bool:
    root = root or box_root()
    return (box_state(root).get("wheels") is not None and (root / "site-packages" / "playwright" / "__init__.py").is_file()
            and _box_browser_exe(root).is_file())


def box_active(root: Path | None = None) -> bool:
    """入っていて、無効化されていない（箱へ渡す）。"""
    root = root or box_root()
    return box_installed(root) and box_state(root).get("enabled", True) is not False


def _catalog_versions() -> dict[str, str]:
    return {**{w["name"]: w["version"] for w in BOX_CATALOG["wheels"]}, "chromium-headless-shell": BOX_CATALOG["browser"]["version"]}


def box_diff(root: Path | None = None) -> list[dict]:
    """入っている版と目録の版の差分（更新の許可の前に画面へ出す）。入っていなければ空。"""
    root = root or box_root()
    state = box_state(root)
    if not box_installed(root):
        return []
    have = {**{w["name"]: w["version"] for w in state.get("wheels", [])}, **({"chromium-headless-shell": state["browser"]["version"]}
                                                                          if isinstance(state.get("browser"), dict) else {})}
    return [{"name": name, "from": have.get(name, ""), "to": version}
            for name, version in _catalog_versions().items() if have.get(name) != version]


def box_status(root: Path | None = None) -> dict:
    root = root or box_root()
    state = box_state(root)
    ok = box_installed(root)
    return {
        "installed": ok, "enabled": ok and state.get("enabled", True) is not False, "root": str(root),
        "version": next((w["version"] for w in state.get("wheels", []) if w.get("name") == "playwright"), "") if ok else "",
        "diff": box_diff(root),
        # 画面の「くわしく」用（エキスパート）: 入れた物の版・sha256・大きさ・取得元
        "packages": [{"name": w["name"], "version": w["version"], "sha256": w["sha256"], "size": w["size"], "url": w["url"]}
                     for w in (state.get("wheels", []) if ok else [])]
                    + ([{"name": state["browser"]["name"], "version": state["browser"]["version"], "sha256": state["browser"]["sha256"],
                         "size": state["browser"]["size"], "url": state["browser"]["url"]}] if ok and isinstance(state.get("browser"), dict) else []),
        "catalog": [{"name": w["name"], "version": w["version"], "sha256": w["sha256"], "size": w["size"]} for w in BOX_CATALOG["wheels"]]
                   + [{k: BOX_CATALOG["browser"][k] for k in ("name", "version", "sha256", "size")}],
        "size_bytes": sum(w["size"] for w in BOX_CATALOG["wheels"]) + BOX_CATALOG["browser"]["size"],
        "python_ok": _box_python_ok(),
    }


def _box_python_ok() -> bool:
    """箱の python3（/usr/bin/python3）の版が目録の wheel（cp312）と合うか。"""
    try:
        out = subprocess.run(["/usr/bin/python3", "-I", "-c", "import sys;print('cp%d%d' % sys.version_info[:2])"],
                             capture_output=True, text=True, timeout=10, check=False, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return False
    return out.returncode == 0 and out.stdout.strip() == BOX_PYTHON_TAG


def box_env(root: Path | None = None) -> dict[str, str]:
    """箱へ渡す環境変数（入っていて有効なときだけ。無ければ空＝箱の argv は変わらない）。
    PLAYWRIGHT_BROWSERS_PATH は渡さない: 箱の node の E2E が使う ms-playwright とぶつかるので、site-packages/sitecustomize.py が
    Python のプロセスの中だけで専用の browsers を指す。"""
    root = root or box_root()
    if not box_active(root):
        return {}
    return {"PYTHONPATH": str(root / "site-packages")}


def _box_fetch(url: str, destination: Path, max_bytes: int, hosts: tuple[str, ...]) -> None:
    """egress の固定ホストの取得。呼ぶのは利用者のボタン操作のジョブだけ。試験では差し替える。"""
    from app.security.offline import ensure_external_allowed
    from app.web_collector import egress

    ensure_external_allowed("箱の Playwright の取得")
    total = 0
    with egress.pinned_stream_sync(url, hosts=hosts, headers={"User-Agent": "ControlDeck"}, timeout=120) as response, \
            destination.open("xb") as stream:
        for chunk in response.iter_bytes(1024 * 1024):
            total += len(chunk)
            if total > max_bytes:
                raise PlaywrightBrowsersError("取得したファイルが大きすぎます")
            stream.write(chunk)


def _box_unpack(fetch, spec: dict, archive: Path, target: Path, size_cap: int) -> None:
    """取得 → 大きさ・sha256 の確認 → 安全に展開（逃げ出し・リンク・不正な名前を断る）。再利用: android_sdk の検査。"""
    from app.features import android_sdk

    try:
        fetch(spec["url"], archive, size_cap, tuple(spec["hosts"]))
        if archive.stat().st_size != spec["size"]:
            raise PlaywrightBrowsersError(f"{spec.get('name', '')}の大きさが目録と一致しません（取り込みを中止しました）")
        android_sdk.verify_sha256(archive, spec["sha256"])
        android_sdk.safe_extract(archive, target)
    except android_sdk.AndroidSdkError as exc:
        raise PlaywrightBrowsersError(str(exc)) from exc


def box_install(root: Path | None = None, *, fetch=None) -> dict:
    """導入も更新も同じ（目録の版へそろえる）。新しい置き場を .staging に作り、全部そろってから入れ替える。
    外部から取得する。呼ぶのは利用者のボタン操作のジョブだけ。"""
    root = root or box_root()
    if root.name != "box-playwright" or root.parent.name != "tools":
        raise PlaywrightBrowsersError("入れる先が管理領域の外です")
    if not _box_python_ok():
        raise PlaywrightBrowsersError(f"箱の python3 が {BOX_PYTHON_TAG} ではないので、目録の wheel は使えません")
    fetch = fetch or _box_fetch
    previous = box_state(root)
    root.parent.mkdir(parents=True, exist_ok=True)
    staging = root.parent / ".box-playwright.staging"
    if staging.exists():
        shutil.rmtree(staging)
    staging.mkdir(parents=True)
    try:
        for wheel in BOX_CATALOG["wheels"]:
            _box_unpack(fetch, wheel, staging / wheel["filename"], staging / "site-packages", 200 * 1024 * 1024)
            (staging / wheel["filename"]).unlink()
        browser = BOX_CATALOG["browser"]
        _box_unpack(fetch, browser, staging / "browser.zip", _box_browser_dir(staging), BOX_MAX_ZIP)
        (staging / "browser.zip").unlink()
        exe = _box_browser_exe(staging)
        if not exe.is_file():
            raise PlaywrightBrowsersError("ブラウザの中身が想定と違います（実行ファイルが無い）")
        exe.chmod(0o755)
        (_box_browser_dir(staging) / "INSTALLATION_COMPLETE").write_text("", encoding="utf-8")
        (staging / "site-packages" / "sitecustomize.py").write_text(_SITECUSTOMIZE, encoding="utf-8")
        if not (staging / "site-packages" / "playwright" / "__init__.py").is_file():
            raise PlaywrightBrowsersError("playwright の中身が想定と違います")
        _box_write_state(staging, {
            "enabled": previous.get("enabled", True) is not False,
            "wheels": [{k: w[k] for k in ("name", "version", "sha256", "size", "url")} for w in BOX_CATALOG["wheels"]],
            "browser": {k: browser[k] for k in ("name", "version", "sha256", "size", "url")},
        })
        old = root.parent / ".box-playwright.old"
        if old.exists():
            shutil.rmtree(old)
        if root.exists():
            root.rename(old)
        staging.rename(root)
        shutil.rmtree(old, ignore_errors=True)
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    return box_status(root)


def box_set_enabled(enabled: bool, root: Path | None = None) -> dict:
    """無効化（箱へ渡さない・ファイルは残す）と有効化。"""
    root = root or box_root()
    if not box_installed(root):
        raise PlaywrightBrowsersError("箱の Python の Playwright は入っていません")
    _box_write_state(root, {**box_state(root), "enabled": bool(enabled)})
    return box_status(root)


def box_uninstall(root: Path | None = None) -> None:
    """data/tools/box-playwright だけを消す（E2E・Workflow・MCP の置き場には触れない）。"""
    root = root or box_root()
    if root.name != "box-playwright" or root.parent.name != "tools":
        raise PlaywrightBrowsersError("削除対象が管理領域の外です")
    if root.exists():
        shutil.rmtree(root)
