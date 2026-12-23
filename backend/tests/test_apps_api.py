"""アプリ内Webビュー（/appview reverse proxy）のテスト。"""

from tests.conftest import CSRF_HEADERS


def test_appview_proxy_unknown_app_returns_404(admin_client):
    r = admin_client.get("/appview/99999/")
    assert r.status_code == 404


def test_appview_referer_fallback_redirects_absolute_paths(admin_client):
    r = admin_client.get(
        "/static/css/app.css",
        headers={"referer": "https://example.ts.net/appview/5/"},
        follow_redirects=False,
    )
    assert r.status_code == 307
    assert r.headers["location"] == "/appview/5/static/css/app.css"


def test_appview_referer_fallback_ignores_api_and_assets(admin_client):
    r = admin_client.get(
        "/api/v1/health",
        headers={"referer": "https://example.ts.net/appview/5/"},
        follow_redirects=False,
    )
    assert r.status_code == 200  # Control Deck 自身のAPIはリダイレクトしない


def test_updating_an_app_with_a_health_check_does_not_500(admin_client, tmp_path):
    """model_dump は入れ子のモデルも dict にする。set_health_check は
    HealthCheckConfig を受ける契約なので、dump 側から渡すと必ず落ちる。
    実際に「PC起動時に自動起動」を入れて更新すると 500 になっていた。"""
    script = tmp_path / "app.sh"
    script.write_text("#!/bin/sh\nsleep 1\n", encoding="utf-8")
    created = admin_client.post("/api/v1/apps", headers=CSRF_HEADERS, json={
        "name": "health-check-update",
        "application_type": "shell_script",
        "script_path": str(script),
        "health_check": {"type": "none"},
    })
    assert created.status_code in (200, 201), created.text
    app_id = created.json()["id"]

    # 画面はフォーム全体を送るので、auto_start だけ変えても health_check が同送される
    updated = admin_client.patch(f"/api/v1/apps/{app_id}", headers=CSRF_HEADERS, json={
        "auto_start": True,
        "health_check": {"type": "none"},
    })
    assert updated.status_code == 200, updated.text
    assert updated.json()["auto_start"] is True
    assert updated.json()["health_check"]["type"] == "none"


def test_updating_an_app_without_a_health_check_leaves_it_alone(admin_client, tmp_path):
    script = tmp_path / "keep.sh"
    script.write_text("#!/bin/sh\nsleep 1\n", encoding="utf-8")
    created = admin_client.post("/api/v1/apps", headers=CSRF_HEADERS, json={
        "name": "health-check-keep",
        "application_type": "shell_script",
        "script_path": str(script),
        "health_check": {"type": "none"},
    })
    app_id = created.json()["id"]

    updated = admin_client.patch(f"/api/v1/apps/{app_id}", headers=CSRF_HEADERS, json={"description": "touched"})
    assert updated.status_code == 200, updated.text
    assert updated.json()["health_check"]["type"] == "none"


def test_appview_does_not_let_an_app_replace_the_login(admin_client):
    """登録したアプリの返事の Set-Cookie で、AONEXIS のログイン（cd_session）を消す・すり替えることはできない。アプリ自身の Cookie は 1 つずつ通る。

    名前の無い Cookie（「=cd_session=…」）は、送り返すときに名前つきと同じ綴りになるので落とす。Clear-Site-Data は同じ生まれの全部を消すので落とす。"""
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    from app.database import SessionLocal
    from app.models import ManagedApplication

    class App(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            for value in ("cd_session=stolen; Path=/", "a=1; Expires=Wed, 01 Jan 2031 00:00:00 GMT", " cd_session =; Max-Age=0", "b=2",
                          "=cd_session=stolen; Path=/", " = cd_session=stolen", "cd_session", "cd_session=stolen", ";cd_session=stolen", "\tcd_session\t=stolen"):
                self.send_header("Set-Cookie", value)
            self.send_header("Clear-Site-Data", '"cookies", "storage"')
            self.end_headers()
            self.wfile.write(b"ok")

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), App)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with SessionLocal() as db:
            row = ManagedApplication(name="cookie-app", application_type="web", web_port=server.server_port)
            db.add(row)
            db.commit()
            app_id = row.id
        answer = admin_client.get(f"/appview/{app_id}/")
    finally:
        server.shutdown()
        server.server_close()
    assert answer.text == "ok" and "clear-site-data" not in answer.headers
    cookies = answer.headers.get_list("set-cookie")
    assert [c for c in cookies if "cd_session" in c and ("stolen" in c or "Max-Age=0" in c)] == []
    assert [c.split(";")[0] for c in cookies if not c.startswith("cd_session")] == ["a=1", "b=2"]
    assert admin_client.get("/api/v1/auth/me").status_code == 200
