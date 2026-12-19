"""子エージェント（Task・reviewer など）の動きを、親の Task の道具の `child` にまとめる。

目的: AI アシスタントの画面で、子が何をしているか（道具の実行・今の文章・todo）を Claude Code のように
Task の行の下へ入れ子で出す（2026-12-20 利用者「なんで AI アシスタントのレビュー状況が出ないの？」）。
chat_server.run_turn が子のセッションのイベントをここへ渡し、`export()` の結果を道具の行へ付けて流す。

形（道具の行の `child`）:
  steps: [{id, name, title, status(running|completed|failed), started_at, ended_at?}]  最後の 30 件まで
  steps_dropped: 溢れて捨てた古い件数
  text: 子の今の文章の末尾（400 字まで）
  thinking: 子が考えている最中なら true（思考の本文は出さない）
  todos: 子が書いた todo の一覧（あれば）
量の抑え: イベントは文字ごとに届くので、流すのは 1 秒に 1 回（呼び出し側が `due()` で見る）。
秘密: 題と文章は診断と同じ伏せ方（diagnostics.report.redact）に通す。出力の本文は持たない。
"""
from __future__ import annotations

from typing import Any

from app.diagnostics.report import redact

STEPS_LIMIT = 30
TEXT_LIMIT = 400
TITLE_LIMIT = 120
TODO_LIMIT = 20
TODO_TEXT_LIMIT = 120
FLUSH_SECONDS = 1.0
SUBAGENT_TOOLS = ("subagent", "task")
TODO_TOOLS = ("todowrite", "todo_write")
_TITLE_KEYS = ("command", "filePath", "path", "pattern", "url", "query", "description", "prompt")


def step_title(name: str, spec: Any) -> str:
    """道具の入力を短い題にする（Read のパス・Bash の命令の先頭・grep の語）。"""
    if not isinstance(spec, dict):
        return ""
    keys = (("subagent_type",) if name in SUBAGENT_TOOLS else ()) + _TITLE_KEYS
    for key in keys:
        value = spec.get(key)
        if isinstance(value, str) and value.strip():
            return redact(value.strip().split("\n")[0])[:TITLE_LIMIT]
    return ""


class ChildTrack:
    """1 つの子のセッションの動き。親の Task の道具（tool）に結び付く。"""

    def __init__(self, tool: dict):
        self.tool = tool
        self.steps: list[dict] = []
        self.index: dict[str, dict] = {}
        self.dropped = 0
        self.text = ""
        self.thinking = False
        self.todos: list[dict] | None = None
        self.dirty = False
        self.last_flush = 0.0
        self.last_event_at = 0.0
        self._hidden: set[str] = set()      # todo の道具（行に出さない）

    def _add(self, step_id: str, name: str, now: float) -> dict:
        step = {"id": step_id, "name": name, "title": "", "status": "running", "started_at": now}
        self.steps.append(step)
        self.index[step_id] = step
        while len(self.steps) > STEPS_LIMIT:
            gone = self.steps.pop(0)
            self.index.pop(gone["id"], None)
            self.dropped += 1
        return step

    def on_event(self, kind: str, data: dict, now: float) -> None:
        self.last_event_at = now
        self.dirty = True
        step_id = str(data.get("id") or "")
        if kind == "session.tool.input.started" and step_id:
            name = str(data.get("name") or "")
            if name in TODO_TOOLS:
                self._hidden.add(step_id)
            elif step_id not in self.index:
                self._add(step_id, name, now)
        elif kind == "session.tool.called" and step_id:
            spec = data.get("input")
            if step_id in self._hidden:
                self._set_todos((spec or {}).get("todos") if isinstance(spec, dict) else None)
            else:
                step = self.index.get(step_id)
                if step is not None:
                    step["title"] = step_title(step["name"], spec)
        elif kind in ("session.tool.success", "session.tool.failed") and step_id:
            step = self.index.get(step_id)
            if step is None and step_id not in self._hidden:
                step = self._add(step_id, "", now)          # 始まりを取りこぼした
            if step is not None and step["status"] == "running":
                step["status"] = "completed" if kind.endswith("success") else "failed"
                step["ended_at"] = now
        elif kind == "session.text.delta":
            self.thinking = False
            self.text += str(data.get("delta") or "")
            if len(self.text) > TEXT_LIMIT * 2:
                self.text = self.text[-TEXT_LIMIT:]
        elif kind == "session.reasoning.delta":
            self.thinking = True

    def _set_todos(self, todos: Any) -> None:
        if not isinstance(todos, list):
            return
        out = []
        for item in todos[:TODO_LIMIT]:
            if isinstance(item, dict):
                out.append({"content": redact(str(item.get("content") or ""))[:TODO_TEXT_LIMIT],
                            "status": str(item.get("status") or "pending")})
        self.todos = out

    def finish(self, ok: bool, now: float) -> None:
        """子が終わった。動いたままの道具の行を閉じる。"""
        for step in self.steps:
            if step["status"] == "running":
                step["status"] = "completed" if ok else "failed"
                step["ended_at"] = now
        self.thinking = False
        self.dirty = True

    def due(self, now: float) -> bool:
        return self.dirty and now - self.last_flush >= FLUSH_SECONDS

    def export(self, now: float) -> dict:
        """道具の行へ `child` を付け、最後に動いた時刻（戻さない）も進める。付けた child を返す。"""
        child: dict[str, Any] = {"steps": [dict(step) for step in self.steps], "steps_dropped": self.dropped,
                                 "text": redact(self.text)[-TEXT_LIMIT:], "thinking": self.thinking}
        if self.todos is not None:
            child["todos"] = [dict(item) for item in self.todos]
        self.tool["child"] = child
        if self.last_event_at and self.tool.get("status") == "running":
            self.tool["last_active_at"] = max(float(self.tool.get("last_active_at") or 0), self.last_event_at)
        self.dirty = False
        self.last_flush = now
        return child
