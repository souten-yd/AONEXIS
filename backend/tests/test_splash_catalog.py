"""Splash のモデルを、画面の目録から取得して、そのまま登録できること。

目的:
(1) 目録の行の版・大きさ・ハッシュがそろい、載るか・勧めるメモリーの上限・版の古い Splash での断りが、起動のときの見積りと食い違わないこと
(2) 取得が、ほかのランタイムと同じ道（続きから・大きさと sha256 の照合・検査・取り消し）を通り、手元にある物を取り直さないこと
(3) 照合の前・途中の失敗・取り消しでは、Splash の置き場と、今ある登録・モデルが変わらないこと。前の版も残ること
(4) Splash が動いていても待たずに終わること。登録できない値・足りない空き・二重の取得は、取る前に断ること
(5) Splash の無い機械では、何も増えないこと
根拠: 2027-01-01 の要望（Splash にも目録を付け、画面から取れるようにする）。Splash は、版を指定しないと、前に入れた版をオフラインで
使い続ける（1.9.0 の install/hub.py を読んだ結果）ので、版の指定も見る。(4) は同じ日の別の組の評価: Splash が止まるのを待つ Job が共通の枠を塞ぎ、
起動を断る前にほかのモデルを降ろした。答えている間の準備は、実物で問題なかった。
対象: feature:models, file:backend/app/models_mgmt/splash_catalog.py, file:backend/app/models_mgmt/splash.py, file:backend/app/models_mgmt/hf.py, file:backend/app/models_mgmt/resume.py, file:backend/app/models_mgmt/catalog_details.py
評価: 小さい偽の repo（通信は httpx の差し替え）と、本物と同じ引数だけを受けて同じ形の記録を書く偽の「準備」を、実際に別のプロセスで動かして見る。
本物の Splash と本物の重みは使わない。
"""
from __future__ import annotations

import asyncio
import dataclasses
import gc
import hashlib
import json
import os
import re
import stat
import struct
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from app.models_mgmt import hf, resume, router, runtime_catalog, splash, splash_catalog, vram_gate
from app.models_mgmt.splash_catalog import File, Model, Source
from app.platforms.base import Memory
from app.platforms.linux import LinuxPlatform
from tests.conftest import CSRF_HEADERS
from tests.test_splash_runtime import ALIAS, GIB, INSTANCES, MODEL, host  # noqa: F401 - fixture

ACQUIRE = "/api/v1/models/acquire-jobs"
NEW, DRAFT = "a" * 40, "b" * 40

# 本物の models.py の prepare と同じ引数だけを受け、同じ決まりの場所に、組み立ての記録と選択のリンクを書く
FAKE_MODELS = '''
import argparse, hashlib, json, os, pathlib, sys, time
parser = argparse.ArgumentParser(allow_abbrev=False)
for name in ("model", "revision", "draft-revision"): parser.add_argument("--" + name, required=True)
parser.add_argument("--language-only", action="store_true", required=True)
parser.add_subparsers(dest="command", required=True).add_parser("prepare").add_argument("--json-progress", action="store_true", required=True)
args = parser.parse_args()
here = pathlib.Path(__file__).parent
(here / "ran.json").write_text(json.dumps({"argv": sys.argv[1:], "env": dict(os.environ), "pid": os.getpid()}))
mode = (here / "mode").read_text() if (here / "mode").exists() else ""
if mode == "fail":
    print(json.dumps({"event": "error", "kind": "model", "message": "unsupported tensor"}), flush=True); sys.exit(1)
if mode == "hang": time.sleep(60)
assert os.environ["HF_HUB_OFFLINE"] == "1"
hub, models = pathlib.Path(os.environ["HF_HOME"]) / "hub", pathlib.Path(os.environ["SPLASH_DATA_DIR"]) / "models"
def snapshot(repo, revision): return hub / ("models--" + repo.replace("/", "--")) / "snapshots" / revision
repo, variant = args.model.split(":")
target = sorted(p for p in snapshot(repo, args.revision).rglob("*.gguf") if variant in p.name)
draft = sorted(snapshot("maker/draft", args.draft_revision).iterdir())
assert target and len(draft) == 2 and all(p.resolve().is_file() for p in [*target, *draft])
files = {**{"target/" + p.name: {"path": str(p)} for p in target}, **{"draft/" + p.name: {"path": str(p)} for p in draft}}
name = hashlib.sha256((args.model + args.revision).encode()).hexdigest()
folder = models / ".resolved" / name
folder.mkdir(parents=True, exist_ok=True)
(folder / "model.json").write_text(json.dumps({"model": args.model, "vision_format": "none", "files": files,
    "sources": {"target": {"repo": repo, "revision": args.revision}, "draft": {"repo": "maker/draft", "revision": args.draft_revision}}}))
link = models / ".selections" / hashlib.sha256(json.dumps([args.model, args.revision, True, None, args.draft_revision], separators=(",", ":")).encode()).hexdigest()
link.parent.mkdir(exist_ok=True)
link.symlink_to(folder)
print(json.dumps({"event": "prepared"}), flush=True)
'''

CHUNK = 1024 * 1024               # hf が 1 度に書く量
GGUF = b"GGUF" + struct.pack("<IQQ", 3, 0, 0)
WEIGHTS, TABLE, CONFIG = GGUF + b"w" * (CHUNK + 5000), GGUF + b"t" * 3000, b'{"draft": true}'
_HEAD = b'{"sample":{"dtype":"U8","shape":[1],"data_offsets":[0,1]}}'
_HEAD += b" " * (-len(_HEAD) % 8)
DRAFT_WEIGHTS = len(_HEAD).to_bytes(8, "little") + _HEAD + b"\0"


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def small(commit: str = NEW) -> Model:
    """手元のモデル（MODEL）と同じ名前で、版だけが新しい目録の行。"""
    return Model("splash-small", "qwen4", "UD-Q4", Source("maker/Some-Model-GGUF", commit, (
        File("UD-Q4/Some-UD-Q4-00001-of-00002.gguf", len(WEIGHTS), sha(WEIGHTS)), File("UD-Q4/Some-UD-Q4-00002-of-00002.gguf", len(TABLE), sha(TABLE)))),
        Source("maker/draft", DRAFT, (
            File("config.json", len(CONFIG), hashlib.sha1(b"blob %d\0" % len(CONFIG) + CONFIG).hexdigest()),
            File("model.safetensors", len(DRAFT_WEIGHTS), sha(DRAFT_WEIGHTS)))),
        weights=22, experts=19, draft_gib=1, licence="Apache-2.0")


class Job:
    """取得の Job の代わり。seen に進み具合の文が残る。"""
    def __init__(self):
        self.seen, self.pause_requested = [], False

    def set_progress(self, text, *_a):
        self.seen.append(text)

    def log(self, text):
        self.seen.append(text)


@pytest.fixture()
def site(host, monkeypatch):  # noqa: F811
    """小さい偽の repo と、偽の「準備」がある Mac。asked に取りに行った URL、serve に返す中身。"""
    made = SimpleNamespace(asked=[], ranges=[], model=small(), base=host.base, hub=host.base / "models" / "hf" / "hub",
                           install=host.base / "runtimes" / "splash-1.9.0" / "install",
                           serve={"Some-UD-Q4-00001-of-00002.gguf": WEIGHTS, "Some-UD-Q4-00002-of-00002.gguf": TABLE, "config.json": CONFIG,
                                  "model.safetensors": DRAFT_WEIGHTS})
    (made.install / "models.py").write_text(FAKE_MODELS)

    def answer(request: httpx.Request) -> httpx.Response:
        if "/resolve/" not in request.url.path:
            return httpx.Response(404)                     # 安全の印は取れない
        made.asked.append(request.url.path)
        data, start = made.serve[request.url.path.rsplit("/", 1)[-1]], re.fullmatch(r"bytes=(\d+)-", request.headers.get("range", ""))
        made.ranges.append(int(start[1]) if start else 0)
        return httpx.Response(206, content=data[int(start[1]):]) if start else httpx.Response(200, content=data)

    monkeypatch.setattr(splash_catalog, "MODELS", (made.model,))
    monkeypatch.setattr(hf, "_client", lambda *_a, **_k: httpx.AsyncClient(transport=httpx.MockTransport(answer)))
    made.get = lambda job=None, **kwargs: asyncio.run(splash_catalog.acquire(job or Job(), "splash-small", revision=made.model.source.commit, **kwargs))
    made.staging = splash_catalog._staging(made.model)
    return made


def tree(folder: Path) -> dict[str, str]:
    """フォルダの中の全部（リンクは指す先、ファイルは中身のハッシュ）。"""
    return {str(path.relative_to(folder)): os.readlink(path) if path.is_symlink() else sha(path.read_bytes())
            for path in sorted(folder.rglob("*")) if path.is_symlink() or path.is_file()}


# ---- 目録 ------------------------------------------------------------------------------------

def test_every_row_is_pinned_and_says_what_this_mac_can_hold(host):  # noqa: F811
    """目的: 版・大きさ・ハッシュ・確認日がそろい、専門家の層を SSD から読める MoE は既定の上限から、全部を載せるモデルは入る大きさを勧め、
    選べる上限（20 GB）で足りない物は「載らない」として取得を断ること。無検閲は、白名単の作り手だけ。"""
    rows = {entry.id: entry for entry in runtime_catalog.entries_for("splash")}
    assert len(rows) == len(splash_catalog.MODELS) == 12
    for model in splash_catalog.MODELS:
        for source in (model.source, model.draft):
            assert re.fullmatch(r"[0-9a-f]{40}", source.commit)
            assert all(file.size and re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", file.digest) for file in source.files)
        names = [Path(file.path).name for file in (*model.source.files, *model.draft.files)]
        assert len(names) == len(set(names)) and rows[model.id].revision == model.source.commit and rows[model.id].checked
    dense = {name: (entry.memory_gib, entry.fit) for name, entry in rows.items() if entry.memory_gib != 12}
    assert dense == {"splash-qwen3.8-27b-ud-iq4-xs": (20, "tight"), "splash-qwen3.8-27b-ud-iq3-xxs": (18, "tight"),
                     "splash-bonsai-2.5-27b-pq2-0": (16, "tight"), "splash-muse-glimmer-1.5-30b-int4-q4-k": (24, "no")}
    assert {entry.fit for name, entry in rows.items() if name not in dense} == {"fits"}
    assert {entry.maker for entry in rows.values() if entry.uncensored} == {"SC117", "AtomicChat"}
    assert "動きません" in runtime_catalog.refusal(rows["splash-muse-glimmer-1.5-30b-int4-q4-k"])
    assert runtime_catalog.refusal(rows[splash_catalog.RECOMMENDED]) == "" and rows[splash_catalog.RECOMMENDED].recommended
    for entry in rows.values():                                 # 勧める値は、起動のときの見積りも通る
        assert bool(splash.memory_problem({"max_memory": f"{entry.memory_gib}G"})) == (entry.fit == "no")
    host.memory = lambda: None                                  # 量が分からないときは、載るとも載らないとも言わない
    assert {entry.fit for entry in runtime_catalog.entries_for("splash")} == {"unknown"}


def test_the_room_a_row_asks_for_is_what_the_start_gate_wants(host, monkeypatch):  # noqa: F811
    """目的: 行に出す「要る空き」が、起動の入口（vram_gate）が実際に通す空きと同じで、全メモリーの 6 割を超える行は、ほかのアプリを閉じるよう言うこと。"""
    from app.resources import pressure

    for name in (splash_catalog.RECOMMENDED, "splash-bonsai-2.5-27b-pq2-0", "splash-qwen3.8-27b-ud-iq4-xs"):
        entry = runtime_catalog.get_entry("splash", name)
        need = int(re.search(r"空きが (\d+) GB 要る", entry.hint)[1])
        assert ("ほかのアプリを閉じる" in entry.hint) == (entry.fit == "tight") == (need > 32 * 0.6)
        for free, passes in ((need, True), (need - 1, False)):
            monkeypatch.setattr(vram_gate, "room_bytes", lambda free=free: (pressure.room(free * GIB), 21 * GIB))
            assert asyncio.run(vram_gate.wait_for_room("splash", "x", {"max_memory": f"{entry.memory_gib}G"}, timeout=0)).ok is passes


def test_a_big_mac_is_told_to_hold_everything(host, monkeypatch):  # noqa: F811
    """目的: 48GB の Mac では、MoE も全部がメモリーに載る上限を勧めること。"""
    host.memory, host.gpu_memory_limit = (lambda: Memory(total=48 * GIB, available=40 * GIB)), (lambda: 36 * GIB)
    monkeypatch.setattr(vram_gate, "room_bytes", lambda: (36 * GIB, 37 * GIB))
    rows = {entry.id: entry for entry in runtime_catalog.entries_for("splash")}
    for model in splash_catalog.MODELS:
        assert rows[model.id].memory_gib >= model.weights + model.draft_gib + splash_catalog.KEEP_GIB
    assert rows[splash_catalog.RECOMMENDED].memory_gib == 32 and "no" not in {entry.fit for entry in rows.values()}


def test_a_model_that_needs_a_newer_splash_is_refused_first(host, monkeypatch, admin_client):  # noqa: F811
    """目的: 古い Splash で動かないモデルは、取得の前に、要る版を言って断ること。新しい版なら断らないこと。"""
    wanted = "splash-nemochonk-nano-95b-a7b-ud-iq2-xxs"
    entry = runtime_catalog.get_entry("splash", wanted)
    assert not entry.supported and "1.9.3 以降" in entry.reason
    refused = admin_client.post(ACQUIRE, headers=CSRF_HEADERS, json={"runtime": "splash", "entry_id": wanted})
    assert refused.status_code == 422 and "1.9.3 以降" in refused.json()["detail"]
    name = splash_catalog._known(wanted).name
    monkeypatch.setattr(splash, "found_models", lambda: [{"model": name}])
    with pytest.raises(splash.SplashError, match="1.9.3 以降"):
        splash.save_instance("nemo", model=name, port=18080)
    monkeypatch.setattr(splash, "_release", lambda: (host.base, host.base, "1.10.0"))       # 文字の順ではなく、数の順で比べる
    assert runtime_catalog.get_entry("splash", wanted).supported


def test_nothing_is_offered_where_splash_is_missing(host, monkeypatch, admin_client):  # noqa: F811
    """目的: Linux と、Splash の入っていない Mac では、目録に出ず、取得もできないこと。"""
    monkeypatch.setattr(splash, "install_root", lambda: host.base / "nowhere")
    assert runtime_catalog.entries_for("splash") == [] and "splash" not in {row["id"] for row in runtime_catalog.api_payload()["runtimes"]}
    monkeypatch.setattr(splash, "host", LinuxPlatform())
    assert admin_client.post(ACQUIRE, headers=CSRF_HEADERS, json={"runtime": "splash", "entry_id": splash_catalog.RECOMMENDED}).status_code == 404


# ---- 取得して登録する ----------------------------------------------------------------------------

def test_a_model_is_fetched_prepared_and_registered(site):
    """目的: 目録の版のファイルだけを取り、Hugging Face のキャッシュの形に置き、版を指定して準備し、そのまま登録・起動の引数になること。"""
    job = Job()
    result = site.get(job, register={"runtime": "splash", "alias": "got", "port": 18090})
    assert result == {"repo": "maker/Some-Model-GGUF", "files": [f"{MODEL}@{NEW}"], "registered": "got"}
    assert len(site.asked) == 4 and all(f"/resolve/{NEW}/" in path or f"/resolve/{DRAFT}/" in path for path in site.asked)
    home = site.hub / "models--maker--Some-Model-GGUF"
    link = home / "snapshots" / NEW / "UD-Q4" / "Some-UD-Q4-00001-of-00002.gguf"
    assert os.readlink(link) == f"../../../blobs/{sha(WEIGHTS)}" and link.read_bytes() == WEIGHTS and (home / "refs" / "main").read_text() == NEW
    assert (site.hub / "models--maker--draft" / "snapshots" / DRAFT / "config.json").read_bytes() == CONFIG
    assert not site.staging.exists() and job.seen[-1] == "完了"
    ran = json.loads((site.install / "ran.json").read_text())
    assert ran["argv"] == ["--model", MODEL, "--revision", NEW, "--draft-revision", DRAFT, "--language-only", "prepare", "--json-progress"]
    assert ran["env"]["HF_HUB_CACHE"] == str(site.hub) and ran["env"]["HOME"] and "HF_TOKEN" not in ran["env"]
    made = splash.get_instance("got")
    assert made["max_memory"] == "12G" and made["model"] == f"{MODEL}@{NEW}"
    args = splash.launch_args("got", splash._read()["got"])
    pairs = dict(zip(args, args[1:]))
    assert (pairs["--model"], pairs["--revision"], pairs["--draft-revision"]) == (MODEL, NEW, DRAFT)
    asked = len(site.asked)
    assert site.get()["files"] == result["files"] and len(site.asked) == asked                  # もう使える物は、何もせずに終わる
    assert splash_catalog.local_state("splash-small") == {"state": "registered", "local_path": f"{MODEL}@{NEW}", "download_gib": 0.0}


def test_the_version_already_here_stays_as_it_is(site, admin_client):
    """目的: 同じ名前の新しい版を入れても、前の版・その登録・起動の引数・refs/main が変わらず、画面では版で見分けられること。"""
    splash.save_instance(ALIAS, model=MODEL, port=18080)
    before = splash.launch_args(ALIAS, splash._read()[ALIAS])
    main = site.hub / "models--maker--Some-Model-GGUF" / "refs" / "main"
    main.parent.mkdir(parents=True)
    main.write_text("c" * 40)
    kept = tree(site.base / "runtimes" / "splash-data")
    site.get()
    assert main.read_text() == "c" * 40 and splash.launch_args(ALIAS, splash._read()[ALIAS]) == before and "--revision" not in before
    assert kept.items() <= tree(site.base / "runtimes" / "splash-data").items()
    rows = {row["model"]: row for row in admin_client.get(INSTANCES).json()["found"]["models"]}
    assert set(rows) == {MODEL, f"{MODEL}@{NEW}"} and rows[MODEL]["registered"] == ALIAS and not rows[f"{MODEL}@{NEW}"]["registered"]
    assert rows[MODEL]["quantization"] == "UD-Q4" and NEW[:7] in rows[f"{MODEL}@{NEW}"]["quantization"]
    splash.save_instance("newer", model=f"{MODEL}@{NEW}", port=18081)
    assert splash._read()[ALIAS]["model"] == MODEL


def test_files_already_here_are_not_fetched_again(site):
    """目的: 同じ repo の同じ中身は取らず、ほかの repo の同じ中身（表・先読み）は、照合してから使うこと。元の repo のファイルはそのまま残ること。"""
    own = site.hub / "models--maker--draft" / "blobs"
    other = site.hub / "models--other--repo" / "blobs"
    for folder in (own, other):
        folder.mkdir(parents=True)
    (own / sha(DRAFT_WEIGHTS)).write_bytes(DRAFT_WEIGHTS)
    (other / sha(TABLE)).write_bytes(TABLE)
    site.get()
    assert sorted(path.rsplit("/", 1)[-1] for path in site.asked) == ["Some-UD-Q4-00001-of-00002.gguf", "config.json"]
    assert (other / sha(TABLE)).read_bytes() == TABLE
    assert (site.hub / "models--maker--Some-Model-GGUF" / "blobs" / sha(TABLE)).samefile(other / sha(TABLE))


def test_a_damaged_copy_in_another_repo_is_left_alone(site):
    """目的: ほかの repo の、名前と大きさだけが合う壊れた blob は使わずに普通に取り、そのファイルを移さず、中身も権限も変えないこと。"""
    other = site.hub / "models--other--repo" / "blobs" / sha(TABLE)
    other.parent.mkdir(parents=True)
    other.write_bytes(TABLE[:-1] + b"X")
    other.chmod(0o644)
    assert site.get()["files"] == [f"{MODEL}@{NEW}"] and len(site.asked) == 4
    assert other.read_bytes() == TABLE[:-1] + b"X" and stat.S_IMODE(other.stat().st_mode) == 0o644
    assert not list(site.staging.parent.glob(".quarantine/**/*.gguf"))


def test_a_cut_off_file_is_counted_and_fetched_again(site, monkeypatch):
    """目的: キャッシュに途中で切れた本体があるとき、「取得する量」に数え、取り直して使える形にすること。"""
    file = max(site.model.source.files, key=lambda item: item.size)
    monkeypatch.setattr(splash_catalog, "MODELS", (big := dataclasses.replace(site.model, source=dataclasses.replace(
        site.model.source, files=tuple(dataclasses.replace(item, size=3 * 10**9) if item is file else item for item in site.model.source.files))),))
    blob = splash_catalog._blob(big.source, file)
    blob.parent.mkdir(parents=True, exist_ok=True)
    blob.write_bytes(WEIGHTS[:10])
    assert splash_catalog.local_state("splash-small")["download_gib"] == 3.0
    monkeypatch.setattr(splash_catalog, "MODELS", (site.model,))
    assert site.get()["files"] == [f"{MODEL}@{NEW}"] and blob.stat().st_size == file.size


def test_the_room_for_everything_is_checked_before_the_first_byte(site, monkeypatch):
    """目的: 先読みは入っても本体が入らないときは、1 つも取らずに断ること。取ってある途中の分は、要る量から引くこと。"""
    total, asked = sum(map(len, site.serve.values())), []

    def room(_folder, needed):
        asked.append(needed)
        if needed > total - 2000:
            raise hf.HfError("空き容量が足りません")

    monkeypatch.setattr(hf, "_ensure_free_space", room)
    with pytest.raises(hf.HfError, match="空き容量"):
        site.get()
    assert site.asked == [] and asked == [total]
    (site.staging / "Some-UD-Q4-00001-of-00002.gguf.part").write_bytes(WEIGHTS[:2000])
    assert site.get()["files"] == [f"{MODEL}@{NEW}"] and asked[1:] == [total - 2000]


def test_leftovers_of_another_version_are_not_continued(site):
    """目的: 目録の版が変わった後に、前の版の途中のファイルへ続きをつながず、前の置き場を消すこと。"""
    old = site.staging.with_name(site.staging.name.replace(NEW[:12], "e" * 12))
    old.mkdir(parents=True)
    (old / "Some-UD-Q4-00001-of-00002.gguf.part").write_bytes(b"old" * 100)
    assert site.get()["files"] == [f"{MODEL}@{NEW}"] and not old.exists() and site.ranges == [0] * 4


@pytest.mark.parametrize("name", ["Some-UD-Q4-00001-of-00002.gguf", "config.json"])
def test_changed_contents_never_reach_splash(site, name):
    """目的: 大きさが同じでも中身が違えば止まり、Splash の置き場に 1 つも置かず、準備もせず、もう一度押せば取り直せること。"""
    good = site.serve[name]
    site.serve[name] = good[:-1] + b"X"
    kept = tree(site.base / "runtimes" / "splash-data")
    with pytest.raises(hf.HfError):
        site.get()
    assert not list(site.hub.glob(f"models--maker--Some-Model-GGUF/**/*")) and not (site.install / "ran.json").exists()
    assert tree(site.base / "runtimes" / "splash-data") == kept
    site.serve[name] = good
    assert site.get()["files"] == [f"{MODEL}@{NEW}"]


@pytest.mark.parametrize("pause", [True, False])
def test_a_stopped_download_continues_and_a_canceled_one_is_removed(site, monkeypatch, pause):
    """目的: 停止なら途中のファイルが残って続きから取れ、取り消しなら途中の置き場が消えること。どちらも、Splash の置き場は変わらないこと。"""
    job, real = Job(), site.serve["Some-UD-Q4-00001-of-00002.gguf"]
    job.pause_requested = pause

    class Broken(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield real[:CHUNK]
            raise asyncio.CancelledError

    async def half(client, url, headers):
        if not url.endswith("00001-of-00002.gguf"):
            return await opened(client, url, headers)
        response = httpx.Response(200, stream=Broken())
        return SimpleNamespace(__aexit__=nothing), response

    async def nothing(*_a):
        return None

    opened = hf._open_stream
    with monkeypatch.context() as patch:
        patch.setattr(hf, "_open_stream", half)
        with pytest.raises(asyncio.CancelledError):
            site.get(job)
    assert site.staging.exists() is pause and not (site.hub / "models--maker--Some-Model-GGUF").exists()
    site.asked.clear(), site.ranges.clear()
    params = {"splash": "splash-small", "revision": NEW, "register": None}
    assert asyncio.run(resume.huggingface_download_runner(params)(Job()))["files"] == [f"{MODEL}@{NEW}"]
    assert dict(zip((path.rsplit("/", 1)[-1] for path in site.asked), site.ranges))["Some-UD-Q4-00001-of-00002.gguf"] == (CHUNK if pause else 0)
    assert ("config.json" in str(site.asked)) is not pause


def test_canceling_a_stopped_download_removes_only_its_own_files(site):
    """目的: 停止した取得の取り消しが、その行の途中の置き場だけを消すこと。壊れた記録・目録に無い行では何も消さないこと。"""
    site.staging.mkdir(parents=True)
    (site.staging / "x.part").write_bytes(b"1")
    other = site.staging.parent / "splash-small-2@x" / "x.part"
    other.parent.mkdir()
    other.write_bytes(b"1")
    for name in ("../../hub", "splash-small-2"):
        resume._hf_cleanup({"splash": name})
    assert other.exists() and site.staging.exists()
    resume._hf_cleanup({"splash": "splash-small"})
    assert other.exists() and not site.staging.exists()


def test_a_running_splash_is_not_waited_for(site, monkeypatch):
    """目的: Splash が答えている間でも、待たずに取得と準備が終わり、Splash を止めず、前の登録も起動できること。"""
    splash.save_instance(ALIAS, model=MODEL, port=18080)
    monkeypatch.setattr(splash, "_running", lambda _alias: True)
    monkeypatch.setattr(splash, "stop_instance", None)              # 呼ばれたら落ちる

    async def soon():
        return await asyncio.wait_for(splash_catalog.acquire(Job(), "splash-small", revision=NEW), timeout=20)

    assert asyncio.run(soon())["files"] == [f"{MODEL}@{NEW}"]
    assert splash.start_instance(ALIAS) == (True, "")


def test_a_failed_or_stopped_preparation_leaves_the_rest_usable(site):
    """目的: 準備の失敗は Splash の言う理由を出し、途中の停止では準備のプロセスが残らず、もう一度始めれば取り直さずに終わること。"""
    splash.save_instance(ALIAS, model=MODEL, port=18080)
    (site.install / "mode").write_text("fail")
    with pytest.raises(hf.HfError, match="unsupported tensor"):
        site.get()
    (site.install / "mode").write_text("hang")
    (site.install / "ran.json").unlink()

    lost = []

    async def stop():
        asyncio.get_running_loop().set_exception_handler(lambda _loop, context: lost.append(context["message"]))
        job = Job()
        job.pause_requested = True
        task = asyncio.create_task(splash_catalog.acquire(job, "splash-small", revision=NEW))
        while not (site.install / "ran.json").exists() or not (site.install / "ran.json").read_text():
            await asyncio.sleep(0.02)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        del task
        gc.collect()
        await asyncio.sleep(0)

    asyncio.run(stop())
    assert lost == []                                               # 中断の知らせを、受け取られなかった例外として残さない
    with pytest.raises(ProcessLookupError):
        os.kill(json.loads((site.install / "ran.json").read_text())["pid"], 0)
    assert [row["model"] for row in splash.found_models()] == [MODEL]
    (site.install / "mode").unlink()
    asked = len(site.asked)
    assert site.get()["files"] == [f"{MODEL}@{NEW}"] and len(site.asked) == asked == 4


# ---- 画面の API -------------------------------------------------------------------------------

def test_the_screen_starts_the_shared_job(site, monkeypatch, admin_client):
    """目的: 画面の取得が、ほかのランタイムと同じ Job になり、行の id と版で作り直せること。カードの詳細・ファイルの一覧は通信しないこと。"""
    seen = {}
    monkeypatch.setattr(router.jobs, "create", lambda kind, title, *_a, **k: seen.update(k["resume"], kind=kind, title=title) or SimpleNamespace(id="j"))
    body = {"runtime": "splash", "entry_id": "splash-small", "register": {"alias": "got", "max_memory": "16G"}}
    assert admin_client.post(ACQUIRE, headers=CSRF_HEADERS, json=body).status_code == 201
    assert (seen["kind"], seen["splash"], seen["revision"], seen["register"]["max_memory"]) == ("model.hf_download", "splash-small", NEW, "16G")
    assert set(seen) == {"kind", "title", "repo", "revision", "splash", "register"}                # 使わない項目を記録に残さない
    assert resume.huggingface_download_title(seen) == seen["title"] == "モデル取得: Qwen4-35B-A3B UD-Q4"
    for wrong in ({"library_id": "x"}, {"files": ["a.gguf"]}, {"register": {"alias": "got", "context": 8192}}, {"register": {"alias": "Got"}}):
        assert admin_client.post(ACQUIRE, headers=CSRF_HEADERS, json={**body, **wrong}).status_code == 422
    monkeypatch.setattr(hf, "_client", None)                        # 呼ばれたら落ちる
    row, = admin_client.get("/api/v1/models/catalog/splash/details", params={"model": "splash:qwen4"}).json()["variants"]
    assert (row["state"], row["fit"], row["local_path"]) == ("available", "fits", "") and row["download_gib"] == 0.0
    listed = admin_client.get("/api/v1/models/catalog/splash/entries/splash-small/files").json()
    assert len(listed["files"]) == 4 and listed["total_bytes"] == sum(map(len, site.serve.values()))


def test_only_the_same_row_is_refused_while_it_is_fetched(site, monkeypatch, admin_client):
    """目的: 同じ行の二重の取得は断り、同じ repo の別の量子化は並べて取れること。"""
    other = dataclasses.replace(site.model, id="splash-small-2", variant="UD-Q2")
    monkeypatch.setattr(splash_catalog, "MODELS", (site.model, other))
    monkeypatch.setattr(router.jobs, "create", lambda *_a, **_k: SimpleNamespace(id="j"))
    monkeypatch.setattr(router.jobs, "resume_records", lambda _kind: [{"repo": site.model.source.repo, "splash": "splash-small", "revision": NEW}])
    answers = [admin_client.post(ACQUIRE, headers=CSRF_HEADERS, json={"runtime": "splash", "entry_id": name}).status_code for name in ("splash-small", "splash-small-2")]
    assert answers == [409, 201]


@pytest.mark.parametrize(("values", "reason"), [
    ({"max_memory": "24G"}, "載りません"), ({"max_memory": "1G"}, "入りません"), ({"alias": ALIAS}, "同じ別名"), ({"alias": "auto"}, "使えません"), ({"port": 18080}, "ポート"),
])
def test_values_that_cannot_be_registered_are_refused_before_the_download(site, monkeypatch, admin_client, values, reason):
    """目的: 取得の後の登録で断られる値（載らない上限・重みより小さい上限・使われている別名とポート）は、取得を始める前に理由を言って断ること。"""
    splash.save_instance(ALIAS, model=MODEL, port=18080)
    monkeypatch.setattr(router.jobs, "create", None)                # 呼ばれたら落ちる
    body = {"runtime": "splash", "entry_id": "splash-small", "register": {"alias": "got", **values}}
    refused = admin_client.post(ACQUIRE, headers=CSRF_HEADERS, json=body)
    assert refused.status_code == 422 and reason in refused.json()["detail"] and set(splash._read()) == {ALIAS}


def test_an_old_record_is_not_continued_with_another_version(site):
    """目的: 停止している間に目録の版が変わったら、違う中身を混ぜずに、もう一度取得するよう言うこと。"""
    with pytest.raises(hf.HfError, match="目録の版が変わりました"):
        asyncio.run(splash_catalog.acquire(Job(), "splash-small", revision="d" * 40))
