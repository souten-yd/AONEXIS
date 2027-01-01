"""受け取り箱: ほかの機械の Add-on が作った成果物（asset）を、この機械に写して持つ。

目的:
- 通信が切れても続きから受け、大きさと SHA-256 が合った物だけに本当の名前を付ける。同じ物は 1 回だけ取る。書きかけを完成品に見せない。
- 置き場は設定に従い、外付けが抜ける・固まる・書けないときは内蔵へ自分で切り替えて、受け取りも画面も止めない。守る資料は内蔵だけ。
- 掃除は古い順で、残す印の物と、自分の記録に無い物は消さない。別の人の物は見えず、HTML などは画面の中で開かない。
根拠: 2026-12-27 利用者「AONEXIS には、MAC 側に成果物が渡るようにして。推論 PC で生成した場合は一時フォルダに移動するとか Project Lab フォルダに移動するとか」
      「MAC 本体の寿命を向上させるため、書き換えが多いルートは外部接続の SSD を使うこと」。約束は docs/addon-lending.md の「受け取り」。
対象: feature:addons, api:GET /api/v1/addon-inbox, api:GET /api/v1/addon-inbox/settings, api:PUT /api/v1/addon-inbox/settings, api:GET /api/v1/addon-inbox/{item_id}/content, api:PUT /api/v1/addon-inbox/{item_id}/keep, api:POST /api/v1/addon-inbox/{item_id}/project, api:DELETE /api/v1/addon-inbox/{item_id}, api:POST /api/v1/addons/agent-mcp/call, file:backend/app/addons/inbox.py, file:backend/app/addons/inbox_router.py
評価: 貸す側は httpx の作り物（約束どおりの見出しと Range）。外付けは一時フォルダで代え、抜けた・固まったは確かめる関数を替えて起こす。残った物は、隠しファイルまで数える。
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import shutil
import threading
import time
from contextlib import asynccontextmanager
from types import SimpleNamespace
from urllib.parse import quote

import httpx
import pytest

from app import external_drive
from app.addons import inbox
from app.jobs import service as jobs
from app.platforms import host
from app.project_lab import service as project_lab
from tests.conftest import CSRF_HEADERS
from tests.test_web_robots_setting import login_as

API = "/api/v1/addon-inbox"
MB = 1024 * 1024
BODY = os.urandom(3 * MB + 77)


class Lender:
    """貸す側の代わり。plan は、頼まれた順の振る舞い（無くなれば正しく返す）。asked は、頼まれた続きの位置。"""

    def __init__(self, body: bytes = BODY, name: str = "夜の街.png", kind: str = "image/png", plan=(), sha: str = "", size: int | None = None):
        self.body, self.name, self.kind, self.plan, self.asked = body, name, kind, list(plan), []
        self.sha, self.size = sha or hashlib.sha256(body).hexdigest(), size

    @asynccontextmanager
    async def fetch(self, offset: int):
        self.asked.append(offset)
        step = self.plan.pop(0) if self.plan else {}
        if step.get("error"):
            raise httpx.ConnectError("届かない")
        start = 0 if step.get("from_head") else offset
        send = self.body[start:][: step.get("cut")]
        total = len(self.body) if self.size is None else self.size

        async def stream():
            for at in range(0, len(send), 64 * 1024):
                await asyncio.sleep(0)
                yield send[at: at + 64 * 1024]
            if "cut" in step:
                raise httpx.ReadError("途中で切れた")

        headers = {"X-Content-SHA256": self.sha, "X-File-Name": quote(self.name), "Content-Type": self.kind, "Content-Length": str(total - start)}
        if start:
            headers["Content-Range"] = f"bytes {start}-{total - 1}/{total}"
        async with httpx.AsyncClient(transport=httpx.MockTransport(
                lambda _: httpx.Response(step.get("status", 206 if start else 200), headers=headers, content=stream()))) as client:
            async with client.stream("GET", "http://lender.test/asset") as response:
                yield response


@pytest.fixture(autouse=True)
def box(monkeypatch, tmp_path):
    """毎回、空の受け取り箱と、空の Project Lab で始める。待ち時間は無くす。"""
    monkeypatch.setattr(inbox, "_root", lambda: tmp_path / "inbox")
    monkeypatch.setattr(inbox, "WAIT_MAX_S", 0)
    monkeypatch.setattr(inbox, "RESERVE", 0)
    monkeypatch.setattr(external_drive, "_stuck", {})
    projects = tmp_path / "projects"
    (projects / "demo").mkdir(parents=True)
    monkeypatch.setattr(project_lab, "project_root", projects.resolve)
    return tmp_path / "inbox"


@pytest.fixture()
def drive(monkeypatch, tmp_path):
    """外付けの代わり。plug(False) で抜けた、wait を付けると固まった、になる。"""
    root = tmp_path / "SSD"
    root.mkdir()
    state = SimpleNamespace(path=str(root), folder=root / "AONEXIS" / "received", wait=None,
                            plug=lambda there: (root.with_name("away") if there else root).rename(root if there else root.with_name("away")))

    def mounted(path: str) -> bool:
        if state.wait is not None:
            state.wait.wait(20)
        return root.is_dir()

    monkeypatch.setattr(external_drive, "mounted", mounted)
    monkeypatch.setattr(type(host), "external_drives", lambda self: [{"path": state.path, "name": "SSD"}])
    inbox.save_settings({"external": state.path})
    yield state
    if state.wait is not None:
        state.wait.set()


def take(lender: Lender, asset: str = "asset_1", *, owner: int | None = 1, job: str = "", secret: bool = False) -> dict:
    return asyncio.run(inbox.receive(addon_id="media-forge", asset_id=asset, owner_user_id=owner, job_id=job, local_only=secret, fetch=lender.fetch))


def files(folder) -> list[str]:
    return sorted(path.name for path in folder.iterdir()) if folder.is_dir() else []


def aged(days: float, name: str = "") -> None:
    """記録を古くする（name があれば、その物だけ）。"""
    for record in inbox._records():  # noqa: SLF001
        if not name or record["name"] == name:
            inbox._save({**record, "created_at": record["created_at"] - days * 86400})  # noqa: SLF001


# ------------------------------------------------------------ 受け取り
def test_a_cut_transfer_continues_from_where_it_stopped(box):
    """目的: 途中で 2 回切れても、届いた所の続きから頼み、元と同じ中身になること。次に頼まれたら、もう取りに行かないこと。
    評価: 頼んだ位置、できた物の中身と権限、書きかけが残らないこと。 対象: receive・find。 根拠: 約束の「切れたら続きから」「もう受け取っていれば取りに行かない」。"""
    lender = Lender(plan=[{"cut": MB + 5}, {"error": True}, {"cut": MB}])
    got = take(lender)
    assert lender.asked == [0, MB + 5, MB + 5, 2 * MB + 5]
    path = box / "files" / "夜の街.png"
    assert got == {"path": str(path), "name": "夜の街.png", "size": len(BODY), "sha256": lender.sha, "content_type": "image/png"}
    assert path.read_bytes() == BODY and path.stat().st_mode & 0o777 == 0o600 and files(box / "files") == ["夜の街.png"]
    assert take(lender) == got and len(lender.asked) == 4
    assert inbox.find("media-forge", "asset_1") == {**got, "owner_user_ids": [1]} and inbox.find("sonic-forge", "asset_1") is None


def test_a_lender_that_restarts_from_the_head_is_written_from_the_head(box):
    """目的: 続きを頼んでも相手が 200 で頭から返したら、書き足さずに頭から書き直すこと。 評価: 中身が 1 回分だけであること。
    対象: receive。 根拠: 約束の「相手が 200 で頭から返したら書き直す」。"""
    lender = Lender(plan=[{"cut": 2 * MB}, {"from_head": True, "cut": MB}, {}])
    assert open(take(lender)["path"], "rb").read() == BODY and lender.asked == [0, 2 * MB, MB]


@pytest.mark.parametrize("wrong", [{"sha": "0" * 64}, {"size": len(BODY) - 9}])
def test_a_body_that_differs_from_its_claim_is_never_shown(box, wrong):
    """目的: SHA-256 か大きさが合わない物は、1 回だけ取り直し、それでも違えば何も残さずに断ること。
    評価: 誤りの種類、頼んだ回数、フォルダと一覧が空のこと。 対象: receive。 根拠: 約束の「大きさと SHA-256 が合ってから本当の名前」。"""
    lender = Lender(**wrong)
    with pytest.raises(inbox.InboxError) as refused:
        take(lender)
    assert refused.value.code == "asset_checksum" and lender.asked == [0, 0]
    assert files(box / "files") == files(box / "records") == [] and inbox.listing(None)["items"] == []


def test_a_lender_that_stays_away_is_given_up_and_continued_next_time(box):
    """目的: 切れたままの相手は、決めた回数で諦め、次に頼まれたら、届いていた所の続きから受けること。 評価: 頼んだ回数と、次の位置。
    対象: receive。 根拠: 約束の「回数と間をあける上限つき」。"""
    away = Lender(plan=[{"cut": 2 * MB}, *[{"error": True}] * 50])
    with pytest.raises(inbox.InboxError) as refused:
        take(away)
    assert refused.value.code == "asset_interrupted" and len(away.asked) == inbox.TRIES and inbox.listing(None)["items"] == []
    back = Lender()
    assert open(take(back)["path"], "rb").read() == BODY and back.asked == [2 * MB] and files(box / "files") == ["夜の街.png"]


@pytest.mark.parametrize("status, code, asked", [(404, "asset_unavailable", 1), (503, "asset_interrupted", inbox.TRIES)])
def test_only_a_passing_failure_is_tried_again(box, status, code, asked):
    """目的: 無い・断られたはすぐ止め、混雑や停止（5xx）だけ間をあけて頼み直すこと。 評価: 誤りの種類と回数。 対象: receive。 根拠: 約束の「通信」。"""
    lender = Lender(plan=[{"status": status}] * 50)
    with pytest.raises(inbox.InboxError) as refused:
        take(lender)
    assert (refused.value.code, len(lender.asked)) == (code, asked) and files(box / "files") == []


def test_the_same_asset_asked_twice_at_once_is_fetched_once(box):
    """目的: 同じ物を同時に 2 か所から頼んでも、取りに行くのは 1 回で、同じ物を返すこと。
    評価: 頼んだ回数。 対象: receive。 根拠: 依頼の「同時に同じ asset を頼まれても 1 回」。"""
    lender = Lender()

    async def both():
        ask = {"addon_id": "media-forge", "asset_id": "asset_1", "owner_user_id": 1, "job_id": "", "local_only": False, "fetch": lender.fetch}
        return await asyncio.gather(inbox.receive(**ask), inbox.receive(**ask))
    first, second = asyncio.run(both())
    assert first == second and lender.asked == [0] and files(box / "files") == ["夜の街.png"]


def test_a_cancelled_transfer_is_continued_by_the_next_request(box):
    """目的: 途中で取り消しても書きかけが見えず、次に頼んだ人が続きから受け取れること。前が守る資料なら、続きも守る資料のままであること。
    評価: 一覧、次に頼んだ位置、中身。 対象: receive。 根拠: 約束の「切れたら続きから」。"""
    lender = Lender()

    async def stop():
        task = asyncio.create_task(inbox.receive(addon_id="media-forge", asset_id="asset_1", owner_user_id=1, job_id="", local_only=True, fetch=lender.fetch))
        while not any(path.stat().st_size >= MB for path in (box / "files").glob(".*.part")):
            await asyncio.sleep(0)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        return task.cancelled()
    assert asyncio.run(stop()) and inbox.listing(None)["items"] == []
    assert open(take(lender, owner=2)["path"], "rb").read() == BODY and lender.asked[0] == 0 and lender.asked[1] >= MB
    assert inbox.listing(2)["items"][0]["local_only"] is True


@pytest.mark.parametrize("raw, kind, saved", [
    ("../../etc/passwd", "image/png", "passwd.png"), ("..\\..\\a\u202egnp.exe", "video/mp4", "agnp.exe"), ("", "audio/x-wav", "asset_1.wav"),
    ("第1.5話", "image/png", "第1.5話.png"), (".hidden", "text/html", "hidden.html"), ("あ" * 300 + ".png", "image/png", "あ" * 60 + ".png"), ("take.flac", "audio/flac", "take.flac")])
def test_a_name_from_the_other_machine_is_only_a_file_name(box, raw, kind, saved):
    """目的: 相手の言う名前で、フォルダの外へ出ない・隠れない・長すぎない・拡張子が付くこと。 評価: できた名前と、置いたフォルダ。
    対象: receive の名前。 根拠: 依頼の「名前はファイル名としてだけ使い、危ない文字・長さ・重なりを直す」。"""
    assert take(Lender(b"x", raw, kind))["path"] == str(box / "files" / saved)


@pytest.mark.parametrize("raw, kind, called, saved", [
    ("asset_1.png", "image/png", "夕焼け", "夕焼け.png"), ("", "audio/wav", "効果音 2026-12-28 14時05分", "効果音 2026-12-28 14時05分.wav"),
    ("0f3a9c1e-7b2d-4c55-9e10-aabbccddeeff.webp", "image/webp", "夜/街.webp", "夜／街.webp"), ("asset_1.png", "image/png", "題 v1.5", "題 v1.5.png"),
    ("夜の街.png", "image/png", "別の題", "夜の街.png"), ("asset_1.bin", "application/octet-stream", "まとめ", "まとめ.bin"), ("asset_1.png", "image/png", " . ", "asset_1.png")])
def test_a_nameless_asset_gets_the_title(box, raw, kind, called, saved):
    """目的: 相手の付けた名前が id のままなら、頼んだ側の付けた題名で置くこと。人の付けた名前は変えないこと。拡張子は中身どおり。
    評価: できた名前。 対象: receive の called。 根拠: 2026-12-28 の使い勝手の評価（受け取った物の名前が asset_… のまま）。"""
    got = asyncio.run(inbox.receive(addon_id="media-forge", asset_id="asset_1", owner_user_id=1, job_id="", local_only=False,
                                    fetch=Lender(b"x", raw, kind).fetch, called=called))
    assert got["path"] == str(box / "files" / saved)


def test_the_same_name_gets_a_number(box):
    """目的: 別の物が同じ名前でも、上書きしないこと。 評価: 両方の中身。 対象: receive の名前。 根拠: 依頼の「重なりを直す」。"""
    first, second = take(Lender(b"one", "a.png"), "asset_1"), take(Lender(b"two", "a.png"), "asset_2")
    assert (first["name"], second["name"]) == ("a.png", "a (2).png")
    assert [open(row["path"], "rb").read() for row in (first, second)] == [b"one", b"two"]


def test_too_little_space_is_refused_before_writing(box, monkeypatch):
    """目的: 空きが足りないときは、中身を書き始める前に、大きさと空きを言って断ること。 評価: 文、残った物。 対象: receive。 根拠: 依頼の「空きが足りないときは始める前に断る」。"""
    monkeypatch.setattr(inbox.shutil, "disk_usage", lambda _: SimpleNamespace(free=MB))
    monkeypatch.setattr(inbox._Part, "write", lambda *_: pytest.fail("書き始めた"))  # noqa: SLF001
    with pytest.raises(inbox.InboxError, match="空きが足りません（この成果物は 3 MB、空きは 1 MB）") as refused:
        take(Lender())
    assert refused.value.code == "asset_no_space" and files(box / "files") == files(box / "records") == []


# ------------------------------------------------------------ 外付け
def test_a_missing_drive_falls_back_and_new_items_return_to_it(box, drive):
    """目的: 外付けが抜けたら、内蔵で受けて画面に理由を出し、戻ったら新しい物から外付けへ置くこと。前の物も見つかり、抜けている間も一覧から消えないこと。
    評価: 置いた場所、一覧の「開けるか」と断り、find。 対象: receive・listing・find・sweep。 根拠: 依頼の 3（外付けの場所）。"""
    outside = take(Lender(name="1.png"), "asset_1")
    assert outside["path"] == str(drive.folder / "1.png") and inbox.listing(None)["notice"] == ""
    drive.plug(False)
    assert take(Lender(name="2.png"), "asset_2")["path"] == str(box / "files" / "2.png")
    page = inbox.listing(None)
    assert page["notice"].startswith("外付けが見えないので内蔵に置いています")
    assert {row["name"]: (row["where"], row["available"]) for row in page["items"]} == {"1.png": ("external", False), "2.png": ("internal", True)}
    aged(99, "1.png")
    assert inbox.sweep() == {"removed": 0} and inbox.find("media-forge", "asset_1") is None       # 見えない間は、消したことにしない
    with pytest.raises(inbox.InboxError, match="つないでから"):
        inbox.remove(inbox._records(inbox._key("media-forge", "asset_1"))[0]["id"])  # noqa: SLF001
    drive.plug(True)
    assert inbox.find("media-forge", "asset_1")["path"] == outside["path"] and inbox.find("media-forge", "asset_2")
    assert take(Lender(name="3.png"), "asset_3")["path"] == str(drive.folder / "3.png")


def test_a_frozen_drive_stops_neither_the_server_nor_the_transfer(box, drive, monkeypatch):
    """目的: 外付けの読み書きが返って来なくても（macOS の許可待ち）、短く見切って内蔵で受け、その間もほかの応答を止めないこと。
    評価: event loop が止まった最長の時間、かかった時間、2 回目は待たないこと。 対象: receive・listing。 根拠: 依頼の「確かめは短く打ち切る」「event loop を止めない」。"""
    monkeypatch.setattr(external_drive, "PROBE_S", 0.4)
    monkeypatch.setattr(external_drive.on_drive, "__kwdefaults__", {"wait": 0.4})
    drive.wait = threading.Event()

    async def scenario():
        gaps, last = [0.0], time.monotonic()
        lender = Lender()
        task = asyncio.create_task(inbox.receive(addon_id="media-forge", asset_id="asset_1", owner_user_id=1, job_id="", local_only=False, fetch=lender.fetch))
        while not task.done():
            await asyncio.sleep(0.01)
            gaps.append(time.monotonic() - last)
            last = time.monotonic()
        return task.result(), max(gaps)
    began = time.monotonic()
    got, gap = asyncio.run(scenario())
    assert got["path"] == str(box / "files" / "夜の街.png") and gap < 0.3 and time.monotonic() - began < 3
    began = time.monotonic()
    assert inbox.listing(None)["notice"] and time.monotonic() - began < 0.3
    drive.wait.set()
    external_drive._stuck[drive.path].join(5)  # noqa: SLF001
    drive.wait = None
    assert inbox.listing(None)["notice"] == ""


def test_a_drive_lost_in_the_middle_is_replaced_by_the_internal_disk(box, drive, monkeypatch):
    """目的: 書いている途中で外付けが抜けても、内蔵で頭から受け直し、頼んだ人へ正しい物を返すこと。 評価: 置いた場所と中身、頼んだ位置。
    対象: receive。 根拠: 依頼の「駄目なら内蔵へ自分で切り替え」。"""
    write = inbox._Part.write  # noqa: SLF001

    def lost(part, data):
        if part.record["drive"] and part.done:
            drive.plug(False)
        write(part, data)
    monkeypatch.setattr(inbox._Part, "write", lost)  # noqa: SLF001
    lender = Lender()
    got = take(lender)
    assert got["path"] == str(box / "files" / "夜の街.png") and open(got["path"], "rb").read() == BODY and lender.asked == [0, 0]


def test_a_full_drive_is_replaced_by_the_internal_disk(box, drive, monkeypatch):
    """目的: 外付けの空きだけが足りないときは、断らずに内蔵で受けること。 評価: 置いた場所、外付けに残った物。 対象: receive。 根拠: 依頼の 3。"""
    monkeypatch.setattr(inbox.shutil, "disk_usage", lambda path: SimpleNamespace(free=0 if drive.path in str(path) else 1 << 40))
    assert take(Lender())["path"] == str(box / "files" / "夜の街.png") and files(drive.folder) == []


def test_protected_material_stays_inside(box, drive):
    """目的: 守る資料の成果物は、外付けにも、設定で選んだ Project Lab にも自動では置かないこと。前に外付けへ置いた物が守る資料になったら、外付けから消すこと。
    頼んだ Job が守る資料なら、呼び方によらず同じ扱いになること。 評価: 置いた場所、外付けに残った物。 対象: receive・to_project。 根拠: 約束の「守る資料の成果物は外付けへ置かない」。"""
    inbox.save_settings({"place": "project", "project_id": "demo"})
    assert take(Lender(name="1.png"), "asset_1", secret=True)["path"] == str(box / "files" / "1.png")
    inbox.save_settings({"place": "temp"})
    assert take(Lender(name="2.png"), "asset_2")["path"] == str(drive.folder / "2.png")
    assert take(Lender(name="2.png"), "asset_2", secret=True)["path"] == str(box / "files" / "2.png") and files(drive.folder) == []
    job = jobs.Job(id="inbox-secret", kind="k", title="t", local_only=True)
    jobs._jobs[job.id] = job  # noqa: SLF001
    try:
        assert take(Lender(name="3.png"), "asset_3", job=job.id)["path"] == str(box / "files" / "3.png")
    finally:
        del jobs._jobs[job.id]  # noqa: SLF001


def test_a_folder_that_leads_out_of_the_drive_is_not_used(box, drive, tmp_path):
    """目的: 外付けの置き場が別の場所を指すリンクなら、そこへは書かず内蔵へ置くこと。 評価: 置いた場所と、リンクの先。 対象: receive。 根拠: AGENTS.md の Path の検査。"""
    (tmp_path / "elsewhere").mkdir()
    (tmp_path / "SSD" / "AONEXIS").symlink_to(tmp_path / "elsewhere")
    assert take(Lender())["path"] == str(box / "files" / "夜の街.png") and files(tmp_path / "elsewhere") == []


# ------------------------------------------------------------ 置き先
def test_the_place_follows_the_setting(box, tmp_path):
    """目的: 既定では、Project Lab から頼んだ物はそのプロジェクトの assets へ、ほかは一時フォルダへ置くこと。選んだプロジェクトへ置く設定、無くなったプロジェクトでは一時フォルダに残ること。
    評価: 置いた場所、Project Lab の成果物の一覧に出ること。 対象: receive・save_settings。 根拠: 利用者の言葉「一時フォルダに移動するとか Project Lab フォルダに移動するとか」。"""
    job = jobs.Job(id="inbox-lab", kind="k", title="t", project_id="demo")
    jobs._jobs[job.id] = job  # noqa: SLF001
    try:
        got = take(Lender(name="1.png"), "asset_1", job=job.id)
    finally:
        del jobs._jobs[job.id]  # noqa: SLF001
    demo = tmp_path / "projects" / "demo"
    assert got["path"] == str((demo / "assets" / "1.png").resolve()) and files(box / "files") == []
    assert [row["name"] for row in project_lab.project_detail("demo")["artifacts"]] == ["1.png"]
    assert take(Lender(name="2.png"), "asset_2", job="unknown")["path"] == str(box / "files" / "2.png")
    inbox.save_settings({"place": "project", "project_id": "demo"})
    assert take(Lender(name="3.png"), "asset_3")["path"].endswith("/demo/assets/3.png")
    shutil.rmtree(demo)
    assert take(Lender(name="4.png"), "asset_4")["path"] == str(box / "files" / "4.png")
    with pytest.raises(project_lab.ProjectLabError):
        inbox.save_settings({"place": "project", "project_id": "../x"})


def test_a_tool_called_from_a_project_marks_its_job(admin_client, monkeypatch):
    """目的: Project Lab のプロジェクトで動く AI が Add-on の道具を呼ぶと、その Job にプロジェクトが付き、結果を待つ時にはもう分かること（置き先を決める手がかり）。
    評価: 結果を待つ関数へ渡った Job。プロジェクトの無い呼び出しでは付かないこと。 対象: POST /addons/agent-mcp/call。 根拠: 依頼の 2「job_id から Job を引いて」。"""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from sqlalchemy import select

    from app.addons import agent_mcp, execution
    from app.database import SessionLocal
    from app.models import User

    seen = []

    async def target(*_args):
        return "sonic-forge", "speech.generate"

    async def schema(*_args, **_options):
        return {}

    async def create(*_args, **_options):
        return jobs.Job(id="inbox-tool", kind="k", title="t")

    async def wait(job):
        seen.append(job.project_id)
        return {}
    for name, stub in {"agent_mcp_target": target, "agent_schema": schema, "create_agent_tool_job": create, "wait_agent_tool_job": wait}.items():
        monkeypatch.setattr(execution, name, stub)
    with SessionLocal() as db:
        user_id = db.execute(select(User.id).where(User.username == "admin")).scalar_one()
    app = FastAPI()         # 本体は OpenCode が入っているときだけ、この口を開く
    app.include_router(agent_mcp.router)
    for project in ("demo", None):
        token = agent_mcp.issue_opencode_token(user_id, "inbox-test", project_id=project)
        got = TestClient(app).post("/addons/agent-mcp/call", json={"name": "speech", "arguments": {}},
                                   headers={"Authorization": f"Bearer {token}", "X-Requested-With": "ControlDeck"})
        assert got.status_code == 200, got.text
    assert seen == ["demo", None]


@pytest.mark.parametrize("outside", [False, True])
def test_moving_to_a_project_keeps_what_is_there(box, drive, tmp_path, outside):
    """目的: Project Lab へ移すとき、同じ名前があれば番号を付け、一時フォルダからは無くなり、もう受け取った物として見つかること。一覧に出ない名前は直すこと。
    評価: 両方の中身、find、2 回目は断ること。内蔵と外付けの両方から。 対象: to_project。 根拠: 依頼の 5「Project Lab へ移す」。"""
    if not outside:
        inbox.save_settings({"external": ""})
    assets = tmp_path / "projects" / "demo" / "assets"
    assets.mkdir()
    (assets / "夜の街.png").write_bytes(b"mine")
    take(Lender())
    item = inbox._records()[0]["id"]  # noqa: SLF001
    inbox.to_project(item, "demo")
    assert files(assets) == ["夜の街 (2).png", "夜の街.png"] and (assets / "夜の街.png").read_bytes() == b"mine"
    assert (assets / "夜の街 (2).png").read_bytes() == BODY and files(box / "files") == files(drive.folder) == []
    assert inbox.find("media-forge", "asset_1")["path"] == str((assets / "夜の街 (2).png").resolve())
    with pytest.raises(inbox.InboxError, match="もう Project Lab に"):
        inbox.to_project(item, "demo")
    take(Lender(b"{}", "secret-token.json", "application/json"), "asset_2")
    assert inbox.to_project(inbox._records()[0]["id"], "demo")["name"].startswith("received-")  # noqa: SLF001


# ------------------------------------------------------------ 掃除
def test_sweeping_removes_only_its_own_old_items(box, monkeypatch):
    """目的: 日数を過ぎた物と、大きさの上限を超えた分を古い順に消し、残す印の物・受け取ったばかりの物・記録に無い物・Project Lab へ移した物は消さないこと。
    評価: 残ったファイル。 対象: sweep。 根拠: 依頼の 4。"""
    for number in range(1, 7):
        take(Lender(bytes([number]) * MB, f"{number}.png"), f"asset_{number}")
    ids = {record["name"]: record["id"] for record in inbox._records()}  # noqa: SLF001
    (box / "files" / "mine.txt").write_text("利用者が置いた物")
    os.utime(box / "files" / "mine.txt", (0, 0))
    inbox.set_keep(ids["1.png"], True)
    inbox.to_project(ids["2.png"], "demo")
    for number, days in ((1, 90), (2, 90), (3, 15), (4, 5), (5, 4)):
        aged(days, f"{number}.png")
    assert inbox.sweep() == {"removed": 1} and files(box / "files") == ["1.png", "4.png", "5.png", "6.png", "mine.txt"]
    real = inbox.settings()
    monkeypatch.setattr(inbox, "settings", lambda: {**real, "max_gb": 2 / 1024})
    assert inbox.sweep() == {"removed": 1} and files(box / "files") == ["1.png", "5.png", "6.png", "mine.txt"]
    monkeypatch.setattr(inbox, "settings", lambda: {**real, "max_gb": 0})
    assert inbox.sweep() == {"removed": 1} and files(box / "files") == ["1.png", "6.png", "mine.txt"]       # 6 は受け取ったばかり
    assert inbox.find("media-forge", "asset_2") is not None


def test_sweeping_a_half_received_item_waits_a_day(box):
    """目的: 途中で止まった書きかけは、1 日は続きのために残し、過ぎたら消すこと。 評価: 残ったファイル。 対象: sweep。 根拠: 書きかけを溜めないため。"""
    with pytest.raises(inbox.InboxError):
        take(Lender(plan=[{"cut": MB}, *[{"error": True}] * 50]))
    assert inbox.sweep() == {"removed": 0} and len(files(box / "files")) == 1
    aged(1.1)
    assert inbox.sweep() == {"removed": 1} and files(box / "files") == files(box / "records") == []


# ------------------------------------------------------------ 口
def test_another_persons_items_are_not_visible(admin_client):
    """目的: 一覧・中身・残す・移す・消すのどれでも、別の人の物は「無い」と答え、管理者には全員の物が見えること。同じ物を別の人が頼んだら、自分の分を持つこと。
    評価: 状態コードと一覧。 対象: /addon-inbox の口。 根拠: 依頼の「自分の物だけ。管理者は全部」。"""
    me = login_as(admin_client, "operator")
    take(Lender(name="mine.png"), owner=me)
    take(Lender(name="theirs.png"), owner=me + 1000)
    records = {record["name"]: record["id"] for record in inbox._records()}  # noqa: SLF001
    assert [row["name"] for row in admin_client.get(API).json()["items"]] == ["mine.png"]
    theirs = f"{API}/{records['theirs.png']}"
    assert [admin_client.get(theirs + "/content").status_code, admin_client.put(theirs + "/keep", json={"keep": True}, headers=CSRF_HEADERS).status_code,
            admin_client.post(theirs + "/project", json={"project_id": "demo"}, headers=CSRF_HEADERS).status_code,
            admin_client.get(f"{API}/..%2f..%2fsettings/content").status_code] == [404] * 4
    assert admin_client.put(f"{API}/settings", json={"keep_days": 1}, headers=CSRF_HEADERS).status_code == 403
    assert admin_client.delete(theirs, headers=CSRF_HEADERS).status_code in (403, 404) and inbox.find("media-forge", "asset_1")
    login_as(admin_client, "administrator")
    assert sorted(row["name"] for row in admin_client.get(API).json()["items"]) == ["mine.png", "theirs.png"]


def test_media_is_seekable_and_pages_are_only_saved(admin_client):
    """目的: 画像・音・動画は途中からも読めて画面の中で開け、HTML と SVG は保存だけになること。機械の中の場所を画面へ出さないこと。
    評価: 状態コードと見出し。 対象: GET content。 根拠: 依頼の「Range つき。HTML や SVG は中で動かさない」。"""
    login_as(admin_client, "administrator")
    for number, (name, kind) in enumerate((("a.mp4", "video/mp4"), ("b.html", "text/html"), ("c.svg", "image/svg+xml"))):
        take(Lender(b"0123456789", name, kind), f"asset_{number}")
    page = admin_client.get(API)
    items = {row["name"]: row for row in page.json()["items"]}
    assert str(inbox._root()) not in page.text and [items[name]["viewable"] for name in ("a.mp4", "b.html", "c.svg")] == [True, False, False]  # noqa: SLF001
    part = admin_client.get(f"{API}/{items['a.mp4']['id']}/content", headers={"Range": "bytes=2-4"})
    assert (part.status_code, part.content, part.headers["content-range"]) == (206, b"234", "bytes 2-4/10")
    assert part.headers["content-disposition"].startswith("inline")
    for name in ("b.html", "c.svg"):
        got = admin_client.get(f"{API}/{items[name]['id']}/content")
        assert got.headers["content-disposition"].startswith("attachment") and got.headers["x-content-type-options"] == "nosniff"
        assert "sandbox" in got.headers["content-security-policy"]


def test_settings_moves_and_removals_are_recorded(admin_client, drive):
    """目的: 設定・移す・消すが監査に残り、つないでいない場所や範囲の外の値は断ること。Project Lab へ移した物を一覧から外しても、プロジェクトの物は残ること。
    評価: 監査の並び、状態コード、残ったファイル。 対象: PUT settings・POST project・DELETE。 根拠: 依頼の 5・6。"""
    from sqlalchemy import select

    from app.database import SessionLocal
    from app.models import AuditLog

    login_as(admin_client, "administrator")
    put = lambda body: admin_client.put(f"{API}/settings", json=body, headers=CSRF_HEADERS)  # noqa: E731
    saved = put({"external": drive.path, "keep_days": 7})
    assert saved.status_code == 200 and saved.json()["keep_days"] == 7 and saved.json()["drives"][0]["name"] == "SSD" and saved.json()["notice"] == ""
    assert [put(body).status_code for body in ({"external": "/etc"}, {"keep_days": 0}, {"place": "project", "project_id": "nothing"}, {"place": "x"})] == [422, 422, 404, 422]
    take(Lender(name="1.png"), "asset_1")
    take(Lender(name="2.png"), "asset_2")
    ids = {row["name"]: row["id"] for row in admin_client.get(API).json()["items"]}
    assert admin_client.put(f"{API}/{ids['2.png']}/keep", json={"keep": True}, headers=CSRF_HEADERS).json()["keep"] is True
    assert admin_client.post(f"{API}/{ids['1.png']}/project", json={"project_id": "demo"}, headers=CSRF_HEADERS).json()["where"] == "project"
    assert [admin_client.delete(f"{API}/{ids[name]}", headers=CSRF_HEADERS).status_code for name in ("1.png", "2.png")] == [200, 200]
    assert files(project_lab.project_root() / "demo" / "assets") == ["1.png"] and files(drive.folder) == [] and admin_client.get(API).json()["items"] == []
    with SessionLocal() as db:
        rows = db.execute(select(AuditLog).where(AuditLog.resource_type == "addon_inbox").order_by(AuditLog.id)).scalars().all()
    assert [row.action for row in rows][-4:] == ["addon_inbox.settings", "addon_inbox.move", "addon_inbox.delete", "addon_inbox.delete"]
    assert [json.loads(row.metadata_json)["file_removed"] for row in rows[-2:]] == [False, True]


def test_only_connected_writable_external_disks_can_be_chosen(monkeypatch):
    """目的: 選べる外付けは、今つながっている、読むだけでない、別に足したディスクだけであること（起動ディスク・復旧用・開いた .dmg・ほかの場所は出さない）。
    評価: Mac と Linux の一覧。 対象: MacPlatform.external_drives・LinuxPlatform.external_drives。 根拠: 依頼の 3「選べる場所の決まり」。"""
    import plistlib

    import psutil

    from app.platforms import macos
    from app.platforms.linux import LinuxPlatform

    def disks(**mounts):
        monkeypatch.setattr(psutil, "disk_partitions", lambda all=False: [SimpleNamespace(mountpoint=path, opts=opts) for path, opts in mounts.items()])

    info = {"/Volumes/SSD": {"Internal": False, "BusProtocol": "USB", "VolumeName": "SSD"}, "/Volumes/Recovery": {"Internal": True},
            "/Volumes/App": {"Internal": False, "BusProtocol": "Disk Image"}}
    monkeypatch.setattr(macos, "_run", lambda *argv, **_: (0, plistlib.dumps(info[argv[-1]]).decode()) if argv[-1] in info else (1, ""))
    disks(**{"/": "rw", "/Volumes/SSD": "rw,nosuid", "/Volumes/Recovery": "rw", "/Volumes/App": "rw", "/Volumes/Locked": "ro,nosuid", "/Volumes/Gone": "rw"})
    assert macos.MacPlatform().external_drives() == [{"path": "/Volumes/SSD", "name": "SSD"}]
    disks(**{"/": "rw", "/home": "rw", "/media/me/SSD": "rw,nosuid", "/mnt/cd": "ro", "/data1tb": "rw,noatime"})
    monkeypatch.setattr("app.config.get_config", lambda: SimpleNamespace(files=SimpleNamespace(mount_roots=["/data1tb"])))
    assert [row["path"] for row in LinuxPlatform().external_drives()] == ["/media/me/SSD", "/data1tb"]


@pytest.mark.parametrize("called,kind,saved", [
    ("speech.wav", "audio/wav", "speech.wav"), ("朝の声", "audio/wav", "朝の声.wav"), ("第1.5話", "audio/wav", "第1.5話.wav"),
    ("港.png", "image/png", "港.png"), ("曲.mp3", "audio/wav", "曲.mp3.wav"),
])
def test_an_extension_is_never_added_twice(called, kind, saved):
    """目的: id のままの物に題名を付けるとき、もう付いている拡張子を重ねないこと。題名の中の点や、中身と違う拡張子は、拡張子とみなさないこと。
    根拠: 2027-01-01 に推論 PC から届いた音が speech.wav.wav になった（Python の表は .wav を audio/x-wav と言う）。 対象: inbox._file_name。"""
    from app.addons import inbox

    assert inbox._file_name("asset_1", "asset_1", kind, called) == saved
