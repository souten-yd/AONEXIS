"""目的: api.github.com への問い合わせが共通の 1 か所（web_collector/github_api）を通り、(1) 同じ URL の返事を使い回して上限（認証なし 1 時間 60 回）を
減らし、(2) 上限の残りを記録して診断に出し、(3) 使い切ったら通信せず「何時に戻る」と名前つきで失敗し（古い返事があればそれで凌ぎ）、
(4) 設定のトークンは api.github.com にだけ付くこと。
評価: 偽物の GitHub（egress.pinned_fetch_sync の差し替え）だけを使い、本物へは出ない。使い回し・ETag の 304・403 の上限・戻る時刻・
更新の確認の文面・release-check の原因表示・トークンの扱い・診断の判定を確かめる。
対象: file:backend/app/web_collector/github_api.py, file:backend/app/maintenance/release_check.py, file:backend/app/diagnostics/selftest.py
根拠: 2026-12-19 0 時ごろ、GitHub の認証なしの上限を使い切り、本体・Add-on・Strata・Maya-S・Sly-Radiance の更新の確認が一斉に EgressHttpError で
失敗した（`./deck.sh release-check` が 7 件不合格）。残りも原因も見えなかった。認証なしの 304 は上限に数えられることを実測した（認証つきだけ免除）。
"""
import json
import time

import pytest

from app.web_collector import egress, github_api

URL = "https://api.github.com/repos/o/r/releases/latest"


class FakeGitHub:
    def __init__(self):
        self.calls = []
        self.remaining = 60
        self.exhausted = False
        self.etag = 'W/"v1"'
        self.reset = time.time() + 1800

    def __call__(self, url, *, hosts, limit, headers=None, timeout=20, max_redirects=5):
        self.calls.append(dict(headers or {}))
        rate = {"x-ratelimit-limit": "60", "x-ratelimit-remaining": str(self.remaining), "x-ratelimit-reset": str(int(self.reset))}
        if self.exhausted:
            raise egress.EgressHttpError(403, {**rate, "x-ratelimit-remaining": "0"})
        self.remaining -= 1
        if (headers or {}).get("If-None-Match") == self.etag:
            return 304, {**rate, "etag": self.etag}, b""
        return 200, {**rate, "etag": self.etag}, json.dumps({"tag_name": "v1"}).encode()


@pytest.fixture()
def fake(monkeypatch, tmp_path):
    monkeypatch.setattr(github_api, "data_dir", lambda: tmp_path)
    monkeypatch.setattr(github_api, "_token", lambda: "")
    gh = FakeGitHub()
    monkeypatch.setattr(egress, "pinned_fetch_sync", gh)
    monkeypatch.setattr(egress, "pinned_get_sync", lambda *a, **k: pytest.fail("api.github.com は github_api を通る"))
    return gh


def get(url=URL):
    return github_api.get_sync(url, hosts=egress.GITHUB_API, limit=1000, headers={"Accept": "application/vnd.github+json"})


def test_same_url_is_reused_within_ttl_and_across_processes(fake):
    assert json.loads(get())["tag_name"] == "v1"
    assert json.loads(get())["tag_name"] == "v1"
    assert len(fake.calls) == 1            # 2 回目は通信しない（ディスクの写し。プロセスをまたぐ）


def test_after_ttl_revalidates_with_etag_and_304_keeps_body(fake, monkeypatch):
    get()
    monkeypatch.setattr(github_api, "TTL_ANONYMOUS", 0)
    assert json.loads(get())["tag_name"] == "v1"
    assert fake.calls[1]["If-None-Match"] == fake.etag


def test_always_revalidate_for_release_check(fake):
    get()
    with github_api.always_revalidate():
        get()
    assert len(fake.calls) == 2


def test_rate_limit_is_recorded_and_exhaustion_is_named_with_reset_time(fake, monkeypatch):
    monkeypatch.setattr(github_api, "TTL_ANONYMOUS", 0)
    other = "https://api.github.com/repos/o/other/releases/latest"
    fake.exhausted = True
    with pytest.raises(github_api.GithubRateLimited) as info:
        get(other)
    assert isinstance(info.value, OSError) and isinstance(info.value, egress.EgressHttpError)
    assert github_api.clock(fake.reset) in str(info.value) and "上限" in str(info.value)
    assert github_api.note(RuntimeError("x") if False else info.value) == str(info.value)
    before = len(fake.calls)
    with pytest.raises(github_api.GithubRateLimited):
        get(other)
    assert len(fake.calls) == before       # 使い切った後は通信しない
    row = github_api.status()["modes"]["anonymous"]
    assert row["limited"] and row["remaining"] == 0


def test_stale_response_is_served_when_exhausted(fake, monkeypatch):
    get()
    monkeypatch.setattr(github_api, "TTL_ANONYMOUS", 0)
    fake.exhausted = True
    assert json.loads(get())["tag_name"] == "v1"
    assert github_api.status()["modes"]["anonymous"]["stale_served"]


def test_token_only_goes_to_github_api_and_has_own_budget(fake, monkeypatch):
    monkeypatch.setattr(github_api, "_token", lambda: "tok-secret")
    get()
    assert fake.calls[0]["Authorization"] == "Bearer tok-secret"
    assert "tok-secret" not in json.dumps(github_api.status())
    seen = {}
    monkeypatch.setattr(egress, "pinned_get_sync", lambda url, **k: seen.update(k) or b"x")
    github_api.get_sync("https://github.com/o/r/releases/download/v1/a.bin", hosts=egress.GITHUB_DOWNLOAD, limit=10,
                        headers={"User-Agent": "x"})
    assert "Authorization" not in (seen["headers"] or {})


def test_update_checks_show_the_named_reason(fake, monkeypatch):
    from app.maintenance import self_update

    fake.exhausted = True
    with pytest.raises(self_update.SelfUpdateError) as info:
        self_update._remote_release()
    assert "に戻ります" in str(info.value)


def test_release_check_prints_the_cause_not_a_bare_http_error(fake):
    from app.maintenance import release_check

    fake.exhausted = True
    text, passed = release_check.run([("本体の更新の確認", lambda: github_api.get_sync(URL, hosts=egress.GITHUB_API, limit=10).decode())])
    assert not passed and "原因: GitHub の問い合わせの上限" in text


def test_diagnostic_warns_on_exhaustion_and_low_remaining(fake, monkeypatch):
    from app.diagnostics import selftest

    assert selftest._github_rate()[0] is True
    fake.remaining = 5
    monkeypatch.setattr(github_api, "TTL_ANONYMOUS", 0)
    get()
    status, detail = selftest._github_rate()
    assert status == "warn" and "残り" in detail
    fake.exhausted = True
    with pytest.raises(github_api.GithubRateLimited):
        get("https://api.github.com/repos/o/zzz/releases/latest")
    status, detail = selftest._github_rate()
    assert status == "warn" and "に戻ります" in detail


def test_check_token_reports_without_exposing_value(monkeypatch, tmp_path):
    monkeypatch.setattr(github_api, "data_dir", lambda: tmp_path)
    monkeypatch.setattr(github_api, "_token", lambda: "tok-secret")
    body = json.dumps({"resources": {"core": {"limit": 5000, "remaining": 4999, "reset": int(time.time()) + 100}}}).encode()
    monkeypatch.setattr(egress, "pinned_fetch_sync", lambda *a, **k: (200, {}, body))
    ok, text = github_api.check_token()
    assert ok and "5000" in text and "tok-secret" not in text
