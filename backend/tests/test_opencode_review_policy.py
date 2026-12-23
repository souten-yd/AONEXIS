"""OpenCode の自動レビューの条件（reviewer は条件付き・同時 1 では子を起こさない）と、裏の子の待ち上限。

目的:
- 呼ぶ条件: 差分が大きいとき（目安 200 行超。provider.REVIEW_DIFF_LINES と auto-review.md の数字が同じ）と、認証・権限・データの移行・
  削除・秘密に触れる変更のときだけ。それ以外は親が git diff を自分で読む。再レビューは前回の major 以上を直した差分だけ・1 回まで・
  minor/info だけなら再レビューしない（指示の文面）。
- 親のモデルが同時 1 で、子のモデルの設定が別のモデルを指していないときは、reviewer を子で起こさず（agent を登録しない）、親が自分で読む指示にする。
  別のモデルへ回せる（child_mode・役割で最終検証を別に選ぶ・同時 2 以上）なら今までどおり reviewer を使う。権限プラグインの上限と食い違わない。
- Superpowers の子を並べる skill（subagent-driven-development・dispatching-parallel-agents）は、同時 1 のときだけ権限の規則で拒む。
- 裏の子の待ち上限は 60 分（4 時間は固まった子が親を最大 4 時間止めた）。超えたら子を止めた旨を返す。
根拠: 2026-12-20 利用者「評価を最優先で進め、無駄な機能を排除して」。本番 3 週間の実測（reviewer 52 件のうち完了 33・失敗 8・中断 7、
minor/info だけが 17 件で時間の 25%、Maya の時間の約 5〜6 割が子）。
対象: file:backend/app/integrations/opencode/provider.py, file:backend/app/integrations/opencode/auto-review.md, file:backend/app/integrations/opencode/auto-review-solo.md, file:backend/app/integrations/opencode/chat_server.py
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from app.integrations.opencode import child_models, chat_server, provider
from tests.test_opencode_workflow import _v2, isolated  # noqa: F401

DIR = Path(provider.__file__).parent


def _limit(monkeypatch, n):
    monkeypatch.setattr(child_models, "shared_limit", lambda model: n)


def test_review_is_asked_only_for_big_or_risky_changes_and_rereview_is_limited():
    text = (DIR / "auto-review.md").read_text()
    assert f"{provider.REVIEW_DIFF_LINES} 行超" in text, "指示の数字と定数が同じ"
    for word in ("認証", "権限", "データの移行", "削除", "秘密"):
        assert word in text
    assert "git diff" in text and "小さい変更では reviewer を呼ばない" in text
    assert "直した差分だけ" in text and "1 回まで" in text and "再レビューしない" in text
    assert "必ずレビューを受ける" not in text and "advisor" not in text and "adversarial" not in text


def test_solo_instruction_tells_the_parent_to_read_the_diff_itself():
    text = (DIR / "auto-review-solo.md").read_text()
    assert "git diff" in text and "reviewer` は使えない" in text and "task" not in text


def test_parent_with_one_slot_does_not_start_reviewer(isolated, monkeypatch):  # noqa: F811
    _limit(monkeypatch, 1)
    provider.save_workflow({"superpowers": True})
    payload, _ = _v2(isolated)
    assert "reviewer" not in payload["agents"]
    assert any(path.endswith("auto-review-solo.md") for path in payload["instructions"])
    assert not any(path.endswith("/auto-review.md") for path in payload["instructions"])
    rules = payload["permissions"]
    for name in provider.SUPERPOWERS_PARALLEL_SKILLS:
        assert {"action": "skill", "resource": name, "effect": "deny"} in rules, name


def test_parent_with_room_keeps_reviewer_and_skills(isolated, monkeypatch):  # noqa: F811
    _limit(monkeypatch, 3)
    provider.save_workflow({"superpowers": True})
    payload, _ = _v2(isolated)
    assert payload["agents"]["reviewer"]["mode"] == "subagent"
    assert any(path.endswith("/auto-review.md") for path in payload["instructions"])
    assert not any(rule.get("action") == "skill" for rule in payload["permissions"])


def test_reviewer_runs_when_the_child_model_points_elsewhere(isolated, monkeypatch):  # noqa: F811
    """child_mode=model で別のモデルを指しているなら、同時 1 の親でも子は別のモデルで動く（取り合わない）→ reviewer を使う。"""
    monkeypatch.setattr(child_models, "shared_limit", lambda model: 1 if model == "qwen-flash-next" else 3)
    monkeypatch.setattr(child_models, "choices", lambda: [
        {"alias": "maya-s", "label": "maya-s", "kind": "node", "machine": "game", "cost": "free", "tier": "local"}])
    monkeypatch.setattr(child_models, "_tier", lambda m: "local")
    monkeypatch.setattr(child_models, "usable_now", lambda m: True)
    provider.save_workflow({"child_mode": "model", "child_model": "maya-s", "superpowers": True})
    payload, _ = _v2(isolated, model="qwen-flash-next")
    assert payload["agents"]["reviewer"]["model"] == "controldeck/maya-s"
    assert not any(rule.get("action") == "skill" for rule in payload["permissions"])


def test_reviewer_runs_when_final_check_is_another_model(isolated, monkeypatch):  # noqa: F811
    monkeypatch.setattr(child_models, "shared_limit", lambda model: 1 if model == "qwen-flash-next" else 3)
    provider.save_workflow({"roles": {"final_check": "maya-s"}})
    payload, _ = _v2(isolated, model="qwen-flash-next")
    assert payload["agents"]["reviewer"]["model"] == "controldeck/maya-s"


def test_auto_review_off_adds_no_review_instruction_in_either_form(isolated, monkeypatch):  # noqa: F811
    _limit(monkeypatch, 1)
    provider.save_workflow({"auto_review": False})
    payload, _ = _v2(isolated)
    assert not any("auto-review" in path for path in payload.get("instructions") or [])


def test_background_wait_limit_is_60_minutes_and_says_why():
    assert chat_server.BACKGROUND_MAX_SECONDS == 3600.0
    source = (DIR / "chat_server.py").read_text()
    assert re.search(r"stop_children\(f\"裏の子が \{int\(BACKGROUND_MAX_SECONDS // 60\)\} 分たっても終わらないため、止めました", source)


def test_superpowers_has_no_setting_to_soften_its_forced_skill_rule():
    """目的: Superpowers の「1% でも当てはまれば skill を必ず呼べ」を、プラグインの設定でやわらげる方法は無い（プラグインは設定を読まない・
    改造しない方針）。代わりに agent-notes.md で、小さな作業には当てはめないと伝える。"""
    notes = (DIR / "agent-notes.md").read_text()
    assert "小さな作業" in notes and "skill" in notes
