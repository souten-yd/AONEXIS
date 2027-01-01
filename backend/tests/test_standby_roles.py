"""目的: 控えにする許可・役・止める物・予定（standby/peer.py・role.py・link.py・router.py）が、決めた相手にだけ、決めた時にだけ働くこと。控えを決めていない人の動きは何も変わらないこと。
評価: 設定が無ければ表のままで、何も止まらず、記録のファイルも作らない。許可が無い・取り消した・許可した人が管理者でなくなった相手は断る。鍵は 1 回だけ受け取り、応答・監査に出ない。
控えの間は表だけの仕事が止まり、戻ると始まる。書き込み止めは、ログインと相手の口を通し、期限で解ける。途中で解けた引き渡しは断る。写す時刻・間隔・眠らせる前の決まりを守る。平文の道へは送らない。
対象: feature:standby, file:backend/app/standby/peer.py, file:backend/app/standby/role.py, file:backend/app/standby/link.py, file:backend/app/standby/router.py, file:backend/app/security/permits.py
根拠: 2026-12-28 の依頼「既定は今までどおり active で、設定しなければ何も変わらない事（これが一番大事）」。docs/design-standby.md。
"""
from __future__ import annotations

import asyncio
import time
import uuid
from datetime import datetime

import pytest
from cryptography.fernet import Fernet

from app.addons.lending import LendError
from app.addons.remote import RemoteError
from app.config import data_dir
from app.models_mgmt import node_status, nodes
from app.security import crypto
from app.standby import incoming, link, peer, restart, role, swap
from tests.conftest import CSRF_HEADERS, only_in

BASE, ADMIN = "/api/v1/llm/v1/lend/standby", "/api/v1/standby"


@pytest.fixture(autouse=True)
def clean():
    def wipe() -> None:
        import shutil

        role.path().unlink(missing_ok=True)
        shutil.rmtree(data_dir() / "standby", ignore_errors=True)
        for module in (role, peer, link, restart):
            module.reset_for_tests()

    wipe()
    yield
    wipe()


@pytest.fixture
def key(admin_client):
    return admin_client.post("/api/v1/models/llm-gateway/key", headers=CSRF_HEADERS).json()["api_key"]


class Commander:
    """司令塔の役。ゲートウェイの鍵と、頼んだときに受け取った秘密の値を持つ。"""

    def __init__(self, client, key: str):
        self.client, self.key, self.secret, self.id, self.instance = client, key, "", "", uuid.uuid4().hex

    def call(self, method: str, path: str, **kw):
        return self.client.request(method, BASE + path, headers={"Authorization": f"Bearer {self.key}", **({peer.HEADER: self.secret} if self.secret else {})}, **kw)

    def ask(self):
        response = self.call("POST", "/ask", json={"name": "司令塔", "instance_id": self.instance})
        if response.status_code == 201:
            body = response.json()
            self.secret, self.id, self.code = body["secret"], body["permit_id"], body["code"]
        return response

    def approved(self) -> "Commander":
        assert self.ask().status_code == 201
        response = self.client.post(f"{ADMIN}/requests/{self.id}/approve", headers=CSRF_HEADERS)
        assert response.status_code == 200, response.text
        return self


@pytest.fixture
def commander(admin_client, key):
    return Commander(admin_client, key)


def code_of(response) -> str:
    return response.json()["detail"]["code"]


# ---------------------------------------------------------------- 決めていなければ、何も変わらない
def test_without_a_standby_nothing_changes(admin_client):
    """控えを決めていない機械: 表のまま・書き込みを断らない・眠らせる判断に足さない・画面を開いても記録を作らない。"""
    seen = admin_client.get(ADMIN).json()
    assert (seen["role"], seen["configured"], seen["commander"]["peer"], seen["standby"]["permit"], seen["kept"]) == ("active", False, None, None, [])
    assert admin_client.get(f"{ADMIN}/banner").json() == {"role": "active", "active_name": "", "frozen": False, "projects_at": "", "unmirrored": ""}
    assert role.is_active() and role.owns_machine_rows() and not role.refuses("POST", "/api/v1/chat/conversations") and peer.in_use() == []
    link.on_startup()
    assert role.is_active() and not link.sending_to("pc") and not link.before_sleep("pc")
    swap.at_startup()
    swap.started()
    assert not role.path().exists() and not (data_dir() / "standby").exists()


def test_only_active_runs_as_before_when_not_configured():
    """包んだ常駐の仕事は、すぐ始まり、終わりと例外をそのまま返し、止めると止まる。"""
    async def scenario() -> None:
        async def work() -> str:
            return "済み"

        async def fails() -> None:
            raise ValueError("理由")

        assert await role.only_active(work) == "済み"
        with pytest.raises(ValueError, match="理由"):
            await role.only_active(fails)
        stopped = []

        async def forever() -> None:
            try:
                await asyncio.sleep(60)
            finally:
                stopped.append(True)

        task = asyncio.create_task(role.only_active(forever))
        await asyncio.sleep(0.1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert stopped == [True]

    asyncio.run(scenario())


# ---------------------------------------------------------------- 役
def test_work_stops_while_standby_and_starts_again():
    """控えになると表だけの仕事が止まり、表に戻ると始めから動く。起動の直後は、相手の役を聞き終わるまで待つ。"""
    async def scenario() -> None:
        runs = []

        async def work() -> None:
            runs.append("始")
            try:
                await asyncio.sleep(60)
            finally:
                runs.append("止")

        role.hold(True)
        task = asyncio.create_task(role.only_active(work))
        await asyncio.sleep(0.1)
        assert runs == []
        role.hold(False)
        for change, wanted in ((lambda: None, ["始"]), (lambda: role.update(role="standby"), ["始", "止"]), (lambda: role.update(role="active"), ["始", "止", "始"]),
                               (lambda: role.freeze(True), ["始", "止", "始", "止"]), (lambda: role.freeze(False), ["始", "止", "始", "止", "始"])):
            await asyncio.to_thread(change)
            await asyncio.sleep(0.1)
            assert runs == wanted
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    asyncio.run(scenario())


def test_writes_are_refused_only_while_returning(admin_client, monkeypatch):
    """戻している間だけ書き込みを断る。読むこと・ログイン・相手の口は通す。期限が来れば、自分で解く。"""
    role.freeze(True)
    assert admin_client.post("/api/v1/chat/conversations", json={}, headers=CSRF_HEADERS).status_code == 423
    assert admin_client.get("/api/v1/chat/conversations").status_code == 200 and admin_client.get(f"{ADMIN}/banner").json()["frozen"]
    assert not role.refuses("POST", "/api/v1/auth/login") and not role.refuses("POST", "/api/v1/llm/v1/lend/standby/yield") and role.refuses("DELETE", "/api/v1/files")
    now = time.monotonic()
    only_in(monkeypatch, role, "time", monotonic=lambda: now + role.FREEZE_SECONDS + 1)
    assert not role.frozen() and role.is_active()


def test_rows_of_another_machine_are_not_run():
    """よその機械の DB を引き継いだ間は、登録したアプリと端末の予約（番号がこの機械の物ではない）を動かさない。"""
    role.update(home="mac")
    assert not role.owns_machine_rows()
    role.update(home=role.instance_id())
    assert role.owns_machine_rows()


# ---------------------------------------------------------------- 許可
def test_permission_is_asked_compared_and_given(commander, admin_client):
    """頼む → 同じ 6 桁 → 許可 → 控えになる。許可の前は何も渡さない。"""
    assert code_of(commander.call("GET", "/me")) == "standby_not_approved"
    assert commander.ask().status_code == 201
    assert commander.call("GET", "/me").json() == {"state": "pending", "code": commander.code}
    assert role.load()["role"] == "active"
    for method, path, body in (("PUT", "/key", {"key": "x"}), ("PUT", "/manifest", {}), ("POST", "/copies", {}), ("POST", "/freeze", {"on": True}), ("POST", "/yield", {"epoch": 9}), ("POST", "/snapshots", {})):
        assert code_of(commander.call(method, path, json=body)) == "standby_not_approved"
    waiting = admin_client.get(ADMIN).json()["standby"]["requests"]
    assert [row["code"] for row in waiting] == [commander.code]
    commander.client.post(f"{ADMIN}/requests/{commander.id}/approve", headers=CSRF_HEADERS)
    seen = commander.call("GET", "/me").json()
    assert (seen["state"], seen["role"], seen["epoch"], seen["copy"]) == ("approved", "standby", 1, None)
    assert admin_client.get(f"{ADMIN}/banner").json() == {"role": "standby", "active_name": "司令塔", "frozen": False, "projects_at": "", "unmirrored": ""}
    assert seen["addons"] == [] and not role.runs_elsewhere("some-addon")          # 控えは、自分の Add-on を「動かしている」と言わない
    commander.call("GET", "/me", params={"role": "active", "addons": "some-addon,other"})
    assert role.runs_elsewhere("some-addon") == "司令塔" and not role.runs_elsewhere("third")
    commander.call("GET", "/me", params={"role": "active"})                         # 言わなくなった（古い版・無効にした）
    assert not role.runs_elsewhere("some-addon")


def test_revoked_or_ownerless_permission_is_refused(commander, admin_client, monkeypatch):
    """取り消した・許可した人が管理者でなくなった相手は、すぐ断る。やめると表に戻り、預かった鍵と写しは消える。"""
    commander.approved()
    assert commander.call("PUT", "/key", json={"key": Fernet.generate_key().decode()}).status_code == 200
    (role.root("copies", "a") / "copy.json").write_text("{}")
    with monkeypatch.context() as patch:
        patch.setattr(peer, "manager", lambda _user: set())
        assert code_of(commander.call("GET", "/me")) == "standby_owner_unavailable"
    assert admin_client.delete(f"{ADMIN}/requests/{commander.id}", headers=CSRF_HEADERS).json()["role"] == "active"
    assert code_of(commander.call("GET", "/me")) == "standby_not_approved" and not swap.peer_key().exists() and incoming.copies() == []


def test_the_permission_is_kept_while_leading(commander, admin_client, monkeypatch):
    """表の間は許可を消せない（司令塔が、この機械が表だと知れなくなり、2 台とも表になる）。司令塔が控えだと言ったか、人が確かめたら消せる。"""
    commander.approved()
    role.update(role="active", epoch=2)
    url = f"{ADMIN}/requests/{commander.id}"
    commander.call("GET", "/me", params={"role": "active"})
    assert code_of(admin_client.delete(url, headers=CSRF_HEADERS)) == "peer_active" and code_of(admin_client.delete(f"{url}?force=true", headers=CSRF_HEADERS)) == "peer_active"
    monkeypatch.setattr(peer, "_seen", time.time() - peer.ALIVE - 1)
    assert code_of(admin_client.delete(url, headers=CSRF_HEADERS)) == "peer_unreachable" and role.load()["peer"]
    commander.call("GET", "/me", params={"role": "standby"})
    assert admin_client.delete(url, headers=CSRF_HEADERS).json()["role"] == "active" and role.load()["peer"] is None


def test_a_second_commander_replaces_the_first(commander, admin_client, key):
    """相手は 1 台だけ。新しく許可すると、前の相手の許可は消える。"""
    commander.approved()
    other = Commander(admin_client, key).approved()
    assert code_of(commander.call("GET", "/me")) == "standby_not_approved" and other.call("GET", "/me").json()["state"] == "approved"


def test_permission_screens_need_a_manager(client, commander):
    """画面の口は、管理者でなければ使えない。上の知らせは、ログインした人に見せる。"""
    client.cookies.clear()
    assert client.get(ADMIN).status_code == 401 and client.get(f"{ADMIN}/banner").status_code == 401
    assert client.post(f"{ADMIN}/takeover", json={"copy_id": "x"}, headers=CSRF_HEADERS).status_code == 401
    commander.key = "ちがう".encode().hex()
    assert commander.ask().status_code in (401, 403)


# ---------------------------------------------------------------- 鍵
def test_the_key_is_taken_once_and_never_shown(commander, admin_client, caplog):
    """鍵は 1 回だけ・0600。応答・監査・ログ・断りの文に中身が出ない。交代まで、この機械の鍵は変わらない。"""
    commander.approved()
    mine, theirs = crypto.current_key(), Fernet.generate_key().decode()
    first = commander.call("PUT", "/key", json={"key": theirs})
    again = commander.call("PUT", "/key", json={"key": theirs})
    broken = commander.call("PUT", "/key", json={"key": theirs[:-1] + "!"})
    assert first.json() == {"peer_key": crypto.key_id(theirs.encode())} and code_of(again) == "key_held" and code_of(broken) == "invalid_key"
    assert swap.peer_key().stat().st_mode & 0o777 == 0o600 and crypto.current_key() == mine
    shown = first.text + again.text + broken.text + admin_client.get(ADMIN).text + commander.call("GET", "/me").text + admin_client.get("/api/v1/audit").text + caplog.text
    assert theirs not in shown and theirs[:12] not in shown and mine.decode() not in shown


# ---------------------------------------------------------------- 写しを受ける
def manifest_of(**head) -> bytes:
    from app.standby import facts
    import json

    return json.dumps({"id": "a", "files": 0, **facts(), "key": peer.key_mark(), **head}).encode() + b"\n"


def offer(commander, manifest: bytes):
    """目録を 2 つに分けて送り（1 つめは返事が失われたとして送り直す）、受け取りを始めてもらう。"""
    half = len(manifest) // 2
    for offset, part in ((0, manifest[:half]), (0, manifest[:half]), (half, manifest[half:])):
        assert commander.call("PUT", "/manifest", params={"offset": offset}, content=part).json() == {"size": offset + len(part)}
    assert code_of(commander.call("PUT", "/manifest", params={"offset": len(manifest) + 1}, content=b"x")) == "manifest_gap"
    return commander.call("POST", "/copies")


def test_copies_are_taken_only_as_a_standby_of_the_same_version(commander):
    """版が違う・鍵をまだ受け取っていない・表になっている間は、理由を返して受けない。"""
    commander.approved()
    assert code_of(offer(commander, manifest_of(version="ほか"))) == "version_mismatch"
    assert code_of(offer(commander, manifest_of(schema="ほか"))) == "version_mismatch"
    assert code_of(offer(commander, manifest_of(key="0" * 32))) == "key_missing"
    assert offer(commander, manifest_of()).status_code == 202
    assert commander.call("GET", "/copies/a", params={"wait": 10}).json()["state"] == "receiving"
    assert code_of(commander.call("POST", "/copies/a/blocks", content=b"x" * 50)) == "block_broken" and code_of(commander.call("GET", "/copies/b")) == "copy_unknown"
    assert commander.call("POST", "/copies/a/finish").status_code == 202 and commander.call("GET", "/copies/a", params={"wait": 10}).json()["state"] == "ready"
    role.update(role="active")
    assert code_of(offer(commander, manifest_of(id="b"))) == "not_standby"


# ---------------------------------------------------------------- 引き渡し
def test_hand_over_needs_the_same_unbroken_freeze(commander):
    """表を渡すのは、書き込みを止めたままのときだけ。途中で解けていたら（書き込みがあり得る）断る。epoch の小さい相手には渡さない。"""
    commander.approved()
    role.update(role="active", epoch=4)
    assert code_of(commander.call("POST", "/snapshots")) == "not_frozen"
    mark = commander.call("POST", "/freeze", json={"on": True}).json()["frozen"]
    assert commander.call("POST", "/freeze", json={"on": True}).json()["frozen"] == mark and role.frozen()
    assert code_of(commander.call("POST", "/yield", json={"epoch": 4, "frozen": mark})) == "older_epoch"
    role.freeze(False)                                                               # 起動し直した・期限が切れた
    assert code_of(commander.call("POST", "/yield", json={"epoch": 5, "frozen": mark})) == "thawed" and role.load()["role"] == "active"
    role.freeze(False)
    mark = commander.call("POST", "/freeze", json={"on": True}).json()["frozen"]
    assert commander.call("POST", "/yield", json={"epoch": 5, "frozen": mark}).status_code == 200
    assert (role.load()["role"], role.load()["epoch"], role.frozen()) == ("standby", 5, False)


def resume(admin_client, **body) -> str:
    """「いまのデータのまま表にする」を押した結果: 役か、断りの理由。"""
    response = admin_client.post(f"{ADMIN}/resume", json=body, headers=CSRF_HEADERS)
    return response.json()["role"] if response.status_code == 200 else code_of(response)


def test_after_handing_over_it_can_lead_again_with_its_own_data(commander, admin_client, monkeypatch):
    """渡した直後に司令塔がまた止まったら、古い写しではなく、いまのデータのまま表に戻れる。新しい写しが来た後は、写しを使う。
    司令塔が表だと言っている間は断り、連絡が無いときは、危険を読んだ印（force）が要る。"""
    commander.approved()
    assert admin_client.post(f"{ADMIN}/resume", headers=CSRF_HEADERS).status_code == 409
    role.update(role="active", epoch=2)
    commander.call("POST", "/yield", json={"epoch": 3})
    assert admin_client.get(ADMIN).json()["standby"]["own_newer"]
    assert resume(admin_client, force=True) == "peer_active" and role.load()["role"] == "standby"      # 渡した直後は、司令塔が動いていると見る
    monkeypatch.setattr(peer, "_seen", time.time() - peer.ALIVE - 1)
    assert resume(admin_client) == "peer_unreachable" and role.load()["role"] == "standby"
    assert resume(admin_client, force=True) == "active" and role.load()["epoch"] == 4
    commander.call("POST", "/yield", json={"epoch": 5})
    offer(commander, manifest_of())
    commander.call("GET", "/copies/a", params={"wait": 10})
    commander.call("POST", "/copies/a/finish")
    assert commander.call("GET", "/copies/a", params={"wait": 10}).json()["state"] == "ready" and not peer.own_newer()


def test_when_both_are_standby_it_leads_without_asking(commander, admin_client):
    """戻す途中で司令塔が落ち、両方が控えになった。司令塔が控えだと言っているので、印は要らない。"""
    commander.approved()
    role.update(role="active", epoch=2)
    commander.call("POST", "/yield", json={"epoch": 3})
    commander.call("GET", "/me", params={"role": "active"})
    assert resume(admin_client) == "peer_active"
    commander.call("GET", "/me", params={"role": "standby"})
    assert resume(admin_client) == "active" and role.load()["epoch"] == 4


def test_the_copy_leads_only_after_the_commander_is_down(commander, admin_client, monkeypatch):
    """写しから表になるときも同じ: 司令塔が表だと言っている（言っていた）間は、印があっても断る。止まると知らせてきたら、待たずに始められる。連絡が無ければ印が要る。
    支度の間に司令塔が表として起きてきたら、入れ替えを決める前にやめる。"""
    commander.approved()
    offer(commander, manifest_of())
    commander.call("GET", "/copies/a", params={"wait": 10})                  # 準備の途中の「仕上げ」は何もしない。本物の送り手と同じに待つ
    commander.call("POST", "/copies/a/finish")
    copy = commander.call("GET", "/copies/a", params={"wait": 10}).json()["copy"]
    begun = []
    monkeypatch.setattr(restart, "begin", lambda _work, _prepare, commit: begun.append(commit))

    def press(**body) -> str:
        response = admin_client.post(f"{ADMIN}/takeover", json={"copy_id": copy, **body}, headers=CSRF_HEADERS)
        return "started" if response.status_code == 202 else code_of(response)

    commander.call("GET", "/me", params={"role": "active"})
    assert press() == "peer_active" and press(force=True) == "peer_active"
    commander.call("GET", "/me", params={"role": "stopped"})
    assert press() == "started"
    begun[0]()
    monkeypatch.setattr(peer, "_seen", time.time() - peer.ALIVE - 1)
    assert press() == "peer_unreachable" and press(force=True) == "started"
    begun[1]()
    commander.call("GET", "/me", params={"role": "active"})
    with pytest.raises(LendError, match="表として動いて"):
        begun[1]()


def test_the_direction_can_be_turned_around(commander, admin_client):
    """前の司令塔（いまは控え）は、新しい表の控えになれる。自分が表のまま控えを持っている間は断る。"""
    role.update(peer={"node": "mac", "name": "新しい表", "state": "approved"}, epoch=2)
    assert commander.ask().status_code == 201
    press = lambda: admin_client.post(f"{ADMIN}/requests/{commander.id}/approve", headers=CSRF_HEADERS)      # noqa: E731
    assert code_of(press()) == "has_standby" and role.load()["role"] == "active"
    role.update(role="standby")
    assert press().status_code == 200
    state = role.load()
    assert (state["role"], state["epoch"], state["peer"]) == ("standby", 2, {"permit_id": commander.id, "name": "司令塔"})


def test_the_leading_standby_is_not_put_to_sleep(commander):
    """代わりに表になっている間と、写しを受けている間は、眠らせない理由を返す。控えのときは返さない。"""
    commander.approved()
    assert peer.in_use() == [] and "司令塔の代わりに動いている" not in node_status.in_use()
    offer(commander, manifest_of())
    assert peer.in_use() == ["控えの写しを受け取っている"]
    incoming.reset_for_tests()
    role.update(role="active")
    assert "司令塔の代わりに動いている" in node_status.in_use()


@pytest.mark.parametrize("state, wanted", [("approved", ["控えを持つ表として動いている"]), ("pending", [])])
def test_the_one_that_has_a_standby_is_not_put_to_sleep(state, wanted):
    """控えを持つ表も、ほかの機械から眠らせない。まだ許可されていない頼みや、控えになった後では、理由にしない。"""
    role.update(peer={"node": "pc", "name": "推論 PC", "state": state})
    assert peer.in_use() == wanted and set(wanted) <= set(node_status.in_use())
    role.update(role="standby")
    assert peer.in_use() == []


# ---------------------------------------------------------------- 司令塔の側
def pair(monkeypatch, **node) -> dict:
    found = {"id": "pc", "name": "推論 PC", "base_url": "http://127.0.0.1:1/api/v1/llm", "created_at": 1, "trust": "home_lan", "trust_confirmed_at": "x", **node}
    monkeypatch.setattr(nodes, "get", lambda node_id: found if node_id == "pc" else None)
    role.update(peer={"node": "pc", "name": "推論 PC", "node_created_at": 1, "secret": crypto.encrypt_text("s"), "state": "approved"})
    return found


def test_plain_routes_are_refused(monkeypatch):
    """証明書のピン留めも VPN も無い道へは、頼みも鍵も写しも送らない。"""
    pair(monkeypatch, base_url="http://192.168.1.20:8000/api/v1/llm")
    monkeypatch.setattr(nodes, "is_hand", lambda _node: True)
    for ask in (lambda: link.request("pc"), link.copy_now, link.look):
        with pytest.raises(LendError, match="暗号化されていない"):
            asyncio.run(ask())


class Other:
    """相手（控えの側）の答え。約束は router.py と同じ: /yield は、番号が大きいときだけ控えになる。"""

    def __init__(self, monkeypatch, *, epoch: int = 2, leading: bool = True) -> None:
        self.role, self.epoch, self.lost, self.name = "active" if leading else "standby", epoch, False, "推論 PC"
        monkeypatch.setattr(link, "StandbyLink", lambda _node: self)
        monkeypatch.setattr(link, "_node", lambda: {"id": "pc", "name": "推論 PC"})

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        return None

    async def call(self, _method: str, path: str, *, json: dict | None = None, params: dict | None = None) -> dict:
        self.told = (params or {}).get("role")
        if self.lost:
            raise RemoteError("lender_unreachable", "応答しません", transient=True)
        if path == "/yield":
            if json["epoch"] <= self.epoch:
                raise RemoteError("older_epoch", "この機械の方が新しい表です", 409)
            self.role, self.epoch = "standby", json["epoch"]
        return {"state": "approved", "role": self.role, "epoch": self.epoch}


def test_stepping_down_takes_the_number_of_the_one_that_leads(monkeypatch):
    """相手が表になっていたら控えになり、番号も合わせる。だから、この後また表になっても、相手と同じ番号にならない。"""
    pair(monkeypatch)
    other = Other(monkeypatch)
    asyncio.run(link.look())
    assert (role.load()["role"], role.load()["epoch"]) == ("standby", 2)
    role.update(role="active", epoch=role.load()["epoch"] + 1)                        # どちらも表。番号の大きいこちらが残る
    asyncio.run(link.look())
    assert (role.load()["role"], other.role, other.epoch) == ("active", "standby", 3)


def test_the_commander_leads_only_after_the_other_steps_down(admin_client, monkeypatch):
    """取りに行かずに表になる: 届く相手は先に控えにする。届かなければ断り、危険を読んだ印があるときだけ進む。どの後も、番号は相手より大きいか、相手が控え。"""
    pair(monkeypatch)
    role.update(role="standby", epoch=2)
    other = Other(monkeypatch)
    assert resume(admin_client) == "active" and (other.role, other.epoch, role.load()["epoch"]) == ("standby", 3, 3)
    assert resume(admin_client) == "already_active"

    role.update(role="standby", epoch=3)
    other.role, other.epoch, other.lost = "active", 4, True
    role.update(epoch=4)
    assert resume(admin_client) == "peer_unreachable" and role.load()["role"] == "standby"
    assert resume(admin_client, force=True) == "active" and role.load()["epoch"] == 5
    other.lost = False                                                                # 実は動いていた。つながり次第、相手が譲る
    asyncio.run(link.look())
    assert (role.load()["role"], other.role) == ("active", "standby")

    role.update(role="standby")
    other.role = "active"
    answer = Other.call

    async def broken(self, method, path, **more):
        if path == "/yield":
            raise RemoteError("lender_unreachable", "切れた", transient=True)
        return await answer(self, method, path, **more)

    monkeypatch.setattr(Other, "call", broken)
    assert resume(admin_client, force=True) == "lender_unreachable" and role.load()["role"] == "standby"      # 動いているのに確かめられない間は、印があっても進まない


def test_the_leading_commander_says_it_is_stopping(monkeypatch):
    """表が止まるとき、控えに 1 回知らせる（待たずに引き継げる）。控えの間・控えを決めていないとき・届かないときは、何も起きない。"""
    asyncio.run(link.leaving())
    pair(monkeypatch)
    other = Other(monkeypatch)
    asyncio.run(link.leaving())
    assert other.told == "stopped"
    other.told, other.lost = None, True
    asyncio.run(link.leaving())
    role.update(role="standby")
    other.told = None
    asyncio.run(link.leaving())
    assert other.told is None


def test_projects_are_sent_only_when_chosen_and_here(monkeypatch):
    """既定は写さない。選んでも、プロジェクトがほかの機械にある間は送らない（この機械の別の物で、置いてある機械の物を退けないため）。"""
    pair(monkeypatch)
    asked = []

    class Made:
        def __init__(self, *, projects: bool) -> None:
            asked.append(projects)
            raise LendError(409, "stop", "ここまで")

    other = Other(monkeypatch, leading=False)
    other.peer_key = None
    monkeypatch.setattr(link, "Snapshot", Made)
    monkeypatch.setattr(link, "same_version", lambda _theirs: True)
    monkeypatch.setattr(link.crypto, "key_id", lambda _key: None)
    for change in (lambda: None, lambda: link.settings({"projects": True}), lambda: role.update(projects_at={"id": "x", "name": "推論 PC"})):
        change()
        with pytest.raises(LendError, match="ここまで"):
            asyncio.run(link.copy_now())
    assert asked == [False, True, False]


def test_schedule_follows_the_rules(monkeypatch):
    """間隔・仕事の終わり・決めた時刻。寝ている機械を起こすのは、決めた時刻だけ。続けて失敗しない。"""
    pair(monkeypatch)
    now = datetime(2026, 12, 28, 12, 0).timestamp()
    role.update(last_copy={"at": now - 3601})
    assert link._due(now, True) == "決めた間隔" and link._due(now, False) == ""
    link._asked = now - 60
    assert link._due(now, True) == ""
    link._asked = 0.0
    link.settings({"interval_min": 0})
    link._after_work = True
    assert link._due(now, True) == "仕事が終わった" and link._due(now, True) == ""
    link.settings({"daily": "11:30"})
    assert link._due(now, False) == "決めた時刻"
    role.update(last_copy={"at": now - 60})
    assert link._due(now, False) == ""
    role.update(last_copy={"at": now - 86400})
    assert link._due(now + 3600, False) == ""                                         # 1 時間より遅れたら、次の日


def test_before_sleep_copies_once_and_then_lets_it_sleep(monkeypatch):
    """眠らせる前に 1 回だけ写し始める。写せなくても、次は眠らせる。切っていれば何もしない。"""
    pair(monkeypatch)
    started = []
    monkeypatch.setattr(link, "start", lambda why: (started.append(why), setattr(link, "_asked", time.time())))
    assert link.before_sleep("ほか") is False
    assert link.before_sleep("pc") is True and link.before_sleep("pc") is False and started == ["眠らせる前"]
    link._asked = 0.0
    link.settings({"before_sleep": False})
    assert link.before_sleep("pc") is False


def test_the_commander_waits_for_the_standby_at_startup(monkeypatch):
    """控えがいる司令塔は、起動の直後、相手の役を聞き終わるまで表だけの仕事を始めない。聞けなければ、時間で始める。"""
    pair(monkeypatch)
    link.on_startup()
    assert not role.is_active()

    async def scenario() -> None:
        async def lost() -> None:
            await asyncio.sleep(60)

        monkeypatch.setattr(link, "look", lost)
        monkeypatch.setattr(link, "START_WAIT", 0.1)
        task = asyncio.create_task(link.loop())
        await asyncio.sleep(0.5)
        assert role.is_active()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    asyncio.run(scenario())


def test_settings_reject_wrong_times(admin_client):
    """時刻と間隔は、形の合う物だけを受ける。書かなかった項目は変えない。"""
    assert admin_client.put(f"{ADMIN}/settings", json={"daily": "25:00"}, headers=CSRF_HEADERS).status_code == 422
    changed = admin_client.put(f"{ADMIN}/settings", json={"daily": "03:10"}, headers=CSRF_HEADERS).json()["commander"]["settings"]
    assert changed == {"interval_min": 60, "after_work": True, "before_sleep": True, "daily": "03:10", "projects": False}
