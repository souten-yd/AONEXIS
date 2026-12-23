"""目的: 機能の一覧が毎回の要求で探られず、少しの間覚えられること。
評価: status の一覧は短時間キャッシュされ、同じ要求のたびに systemctl を起動しない（/api/v1/meta の遅れの防止）。
対象: feature:features-registry, file:backend/app/features
"""
import pytest

from app.platforms.linux import LinuxPlatform
from app.platforms.macos import MacPlatform


@pytest.mark.parametrize("platform", [LinuxPlatform(), MacPlatform()], ids=["linux", "mac"])
def test_the_feature_list_is_not_probed_on_every_request(monkeypatch, platform):
    """一覧は少しの間だけ覚えておく。

    status() は feature ごとに systemctl を起動する。7 件で subprocess が 10 回、
    実測 430ms かかっていた。/api/v1/meta がこれを呼び、画面は meta を待ってから
    描き始めるので、開くたびに 0.4 秒何も出ない時間ができていた。
    数えるのはその OS の一覧に出る物だけ（Mac 専用の mlx は Linux で探りに行かない）。
    """
    from app.features import host_support, registry

    monkeypatch.setattr(host_support, "host", platform)
    shown = sorted(fid for fid, spec in registry.FEATURES.items() if spec.get("host", platform.name) == platform.name)
    assert ("mlx" in shown) is (platform.name == "macos")
    registry.invalidate_feature_cache()
    calls = []

    def counted(feature_id):
        calls.append(feature_id)
        return {"id": feature_id, "enabled": True}

    monkeypatch.setattr(registry, "status", counted)
    first = registry.list_features()
    second = registry.list_features()
    assert first == second
    assert calls == shown, "2 回目も探りに行っている"

    # 呼び出し側が書き換えても、覚えた値が壊れないこと
    second[0]["enabled"] = False
    assert registry.list_features()[0]["enabled"] is True

    # 状態を変えたら次は探り直す
    registry.invalidate_feature_cache()
    registry.list_features()
    assert calls == shown * 2
    registry.invalidate_feature_cache()
