"""知らないドメイン名で開かれた呼び出しを、中へ入れる前に断る（security/hosts.py）。

目的: 自分のドメインの向き先を家の機械へ変える頁（DNS rebinding）から、AONEXIS を使えないようにする。今までの開き方（番地・Tailscale・LAN の名前・
  コンパニオン・AONEXIS どうし・https の中継）は止めない。止めるときは、理由と直し方を出す。
評価: 本物の本体へ、名前を変えて HTTP と WebSocket を送った答え。
対象: file:backend/app/security/hosts.py file:backend/app/security/hosts_router.py file:backend/app/main.py
根拠: 2026-12-28 の設計。Host を見ていたのは「手元か」の判定の中だけで、向き先を変えた頁は Origin と CSRF の検査を通れた。
"""
from __future__ import annotations

import pytest
from starlette.websockets import WebSocketDisconnect

from app.config import get_config
from app.security import hosts
from tests.conftest import CSRF_HEADERS

API = "/api/v1"
EVIL = "evil.example.com"


@pytest.fixture(autouse=True)
def fresh(client, monkeypatch, tmp_path):
    # client は全部の試験で使い回す。前の試験の管理者のログインが残っていると、知らない名前を「管理者が開いた」として覚えてしまう。
    # 本物のブラウザの Cookie は名前ごとなので、向き先を変えた頁には付かない
    before = dict(client.cookies)
    client.cookies.clear()
    monkeypatch.setattr(hosts, "data_dir", lambda: tmp_path)
    monkeypatch.setattr(hosts, "_names", None)
    hosts._refused.clear()
    yield
    hosts._refused.clear()
    client.cookies.clear()
    client.cookies.update(before)


@pytest.mark.parametrize("host", [
    "127.0.0.1:8765", "localhost:8765", "LOCALHOST", "[::1]:8765", "192.168.1.20:8765", "100.64.0.5", "[fd7a::5]:8765", "minipc", "mini_pc:8765",
    "mini.local:8765", "mini.tail0000.ts.net", "mini.ts.net.", "mini.lan", "mini.home.arpa", "app.localhost:3000", "testserver"])
def test_the_ways_it_is_opened_at_home_keep_working(client, host):
    """目的: 番地・手元・Tailscale・LAN の名前では、何も足さずに開けること。評価: 名前ごとに、断られずに中の口の答えが返る。
    対象: hosts.known。根拠: 今使えている開き方を、更新で止めない。"""
    assert client.get(f"{API}/meta", headers={"Host": host}).status_code == 200


@pytest.mark.parametrize("host", [
    EVIL, f"{EVIL}:8765", "192.168.1.20.nip.example", "local.example.com", "x.ts.net.example.com", "notlocal", "a b", "localhost,evil.example.com",
    "user@localhost", "127.0.0.1:8765.evil.example.com", "localhost/evil", "例え.example", "127.0.0.1#evil.example.com", ""])
def test_other_names_are_refused_before_anything_runs(client, monkeypatch, host):
    """目的: 知らないドメインと、形の正しくない Host を、中の処理より先に断ること。似せた名前でも通らないこと。
    評価: ログインの口が呼ばれず 403。点の無い名前（notlocal）だけは通る。対象: hosts.name_of・KnownHosts。
    根拠: 名前の読み方が中継やブラウザとずれると、検査をすり抜ける。"""
    answer = client.get(f"{API}/meta", headers=[(b"host", host.encode())])
    if host == "notlocal":
        assert answer.status_code == 200
        return
    assert answer.status_code == 403 and answer.json()["detail"]["code"] == "host_unknown", host


def test_two_names_are_refused_whichever_comes_first(client):
    """目的: Host を 2 つ付けた要求を、どちらが先でも断ること。評価: 正しい名前と知らない名前の 2 通りの並び。対象: KnownHosts。
    根拠: 中継と本体で、読む方が違うことがある。"""
    for pair in ((b"localhost", EVIL.encode()), (EVIL.encode(), b"localhost"), (b"localhost", b"localhost")):
        assert client.get(f"{API}/meta", headers=[(b"host", name) for name in pair]).status_code == 403, pair


def test_a_rebound_page_cannot_log_in_or_open_a_socket(client):
    """目的: 向き先を変えた頁が、CSRF の見出しと同じ生まれの Origin を付けても、ログインも WebSocket もできないこと。
    評価: 正しい合言葉でのログインが 403 で Cookie が出ない。WebSocket は受ける前に 4403。対象: KnownHosts。根拠: ブラウザは同じ生まれとして見出しを付けられる。"""
    headers = {**CSRF_HEADERS, "Host": EVIL, "Origin": f"http://{EVIL}"}
    answer = client.post(f"{API}/auth/login", json={"username": "admin", "password": "test-password-123"}, headers=headers)
    assert answer.status_code == 403 and "set-cookie" not in answer.headers
    with pytest.raises(WebSocketDisconnect) as closed, client.websocket_connect(f"{API}/system/metrics/stream", headers=headers):
        pass
    assert closed.value.code == 4403


def test_the_page_says_why_and_how_to_fix_it(client):
    """目的: はじめての名前で開いた人に、理由と直し方が出ること。番地などは出さないこと。
    評価: 画面の文と見出し。名前に仕込んだ印が、画面の中で動かないこと。対象: hosts.refusal。根拠: 白い画面や番号だけでは、直せない。"""
    page = client.get("/", headers={"Host": EVIL})
    assert page.status_code == 403 and page.headers["content-type"].startswith("text/html")
    assert EVIL in page.text and "開ける名前" in page.text and "server.public_url" in page.text and "127.0.0.1" not in page.text
    assert "<script" not in client.get("/", headers=[(b"host", b"<script>x</script>.example.com")]).text


def test_the_public_url_and_keyed_doors_are_open(client, monkeypatch):
    """目的: 設定の server.public_url の名前では開けること。自分の鍵で守る口は、名前によらずその鍵で判断すること。
    評価: 名前を設定した後の答えと、鍵の口が 403（host_unknown）ではなく自分の断り方をすること。対象: hosts.public_name・OWN_KEY。
    根拠: Webhook・ゲートウェイ・コンパニオン・AONEXIS どうしは Cookie を使わず、中継の名前で呼ばれることがある。"""
    monkeypatch.setattr(get_config().server, "public_url", f"https://{EVIL}/")
    assert client.get(f"{API}/meta", headers={"Host": EVIL}).status_code == 200
    other = {"Host": "other.example.com"}
    assert client.get(f"{API}/health", headers=other).status_code == 200
    for path in ("/llm/v1/models", "/llm/v1/lend/offers", "/companion/device/state"):
        assert "host_unknown" not in client.get(f"{API}{path}", headers=other).text, path


def test_a_name_in_use_is_learned_only_from_an_administrators_login(admin_client):
    """目的: 更新の前から使っているドメインで、管理者のログインが続いていれば、そのまま使えること。ほかの Cookie では覚えないこと。
    評価: でたらめな Cookie・権限の無い利用者・管理者の順に開いた答えと、覚えた名前。起動し直しても残ること。
    対象: hosts._learn。根拠: 見る人だけの利用者が名前を足せると、その名前でほかの人を攻められる。"""
    from sqlalchemy import select

    from app.database import SessionLocal
    from app.models import AuditLog, Role, User
    from app.security.passwords import hash_password
    from app.security.sessions import create_session

    session = admin_client.cookies["cd_session"]
    admin_client.cookies.clear()

    def opened(cookie: str) -> int:
        return admin_client.get(f"{API}/meta", headers={"Host": EVIL, "Cookie": f"other=1; cd_session={cookie}"}).status_code

    with SessionLocal() as db:
        role = db.execute(select(Role).where(Role.name == "viewer")).scalar_one()
        viewer = db.execute(select(User).where(User.username == "host-viewer")).scalar_one_or_none() or User(
            username="host-viewer", password_hash=hash_password("test-password-123"), role_id=role.id, is_active=True)
        db.add(viewer)
        db.commit()
        weak = create_session(db, viewer, "", "")
        db.commit()
    assert [opened("x" * 43), opened(weak)] == [403, 403] and hosts.names() == [] and hosts.view()["refused"] == [EVIL]
    assert opened(session) == 200 and hosts.names() == [EVIL] and hosts.view()["refused"] == []
    assert opened("") == 200                    # 覚えた後は、ログインの画面も開ける
    hosts._names = None
    assert hosts.names() == [EVIL]
    with SessionLocal() as db:
        assert db.execute(select(AuditLog).where(AuditLog.action == "host.learned", AuditLog.resource_id == EVIL)).first()


def test_names_are_managed_by_administrators(admin_client):
    """目的: 設定から名前を足す・消すができ、おかしな名前と、際限のない数を断ること。
    評価: URL のまま足した答え・消した後に断ること・上限・形の違う物の答え。対象: hosts_router。根拠: 断られた人の直し方が、この画面。"""
    url = f"{API}/settings/hosts"
    admin_client.get("/", headers={"Host": EVIL, "Cookie": ""})
    assert admin_client.get(url).json() == {"public": "", "names": [], "refused": [EVIL]}
    assert admin_client.post(url, json={"name": f" https://{EVIL}:8443/x "}, headers=CSRF_HEADERS).json() == {"public": "", "names": [EVIL], "refused": []}
    assert admin_client.get(f"{API}/meta", headers={"Host": EVIL}).status_code == 200
    assert admin_client.delete(f"{url}/{EVIL}", headers=CSRF_HEADERS).json()["names"] == []
    assert admin_client.delete(f"{url}/{EVIL}", headers=CSRF_HEADERS).status_code == 404
    for wrong in ("a b.example.com", "http://", "192.168.1.5"):
        assert admin_client.post(url, json={"name": wrong}, headers=CSRF_HEADERS).status_code == 422, wrong
    hosts._save({f"n{i}.example.com" for i in range(hosts.MAX_NAMES)})
    assert admin_client.post(url, json={"name": EVIL}, headers=CSRF_HEADERS).status_code == 422


def test_the_api_list_is_for_administrators(client, admin_client):
    """目的: API の一覧を、ログインしていない相手へ出さないこと。評価: 前の場所では一覧が出ず、新しい口は管理者だけ。
    対象: main.app・hosts_router.api_list。根拠: 約 1,000 の口の形が、鍵なしで読めた。"""
    old = admin_client.get("/openapi.json")
    assert old.status_code == 404 or "paths" not in old.text
    assert f"{API}/auth/login" in admin_client.get(f"{API}/openapi.json").json()["paths"]
    admin_client.cookies.clear()
    assert client.get(f"{API}/openapi.json").status_code == 401
