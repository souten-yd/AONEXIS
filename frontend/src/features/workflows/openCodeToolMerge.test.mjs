// 目的: 子エージェントの行が、古い更新・順番の入れ替わりで「動いている/止まっている」を行き来しないこと。
// 根拠: 2026-12-19 利用者のスマホで「N 分動きがありません［止める］」が出たり消えたりした。
import assert from "node:assert/strict";
import { test } from "node:test";
import { mergeTool } from "./openCodeToolMerge.ts";

const base = { id: "t1", name: "task", status: "running", started_at: 100 };

test("an older last_active_at never overwrites a newer one", () => {
  const live = { ...base, last_active_at: 1000 };
  assert.equal(mergeTool(live, { ...base, last_active_at: 400 }).last_active_at, 1000);
});

test("an update without last_active_at keeps the known one (no fall back to started_at)", () => {
  assert.equal(mergeTool({ ...base, last_active_at: 900 }, { ...base }).last_active_at, 900);
});

test("a newer last_active_at moves forward", () => {
  assert.equal(mergeTool({ ...base, last_active_at: 900 }, { ...base, last_active_at: 950 }).last_active_at, 950);
});

test("a running update arriving after completion does not reopen the row", () => {
  const done = { ...base, status: "completed", ended_at: 500, output: "終わった" };
  const merged = mergeTool(done, { ...base, last_active_at: 450 });
  assert.equal(merged.status, "completed");
  assert.equal(merged.ended_at, 500);
  assert.equal(merged.output, "終わった");
});

test("running to completed still goes through", () => {
  assert.equal(mergeTool({ ...base, last_active_at: 400 }, { ...base, status: "completed", ended_at: 450 }).status, "completed");
});

test("alternating stale and fresh updates never make the idle time jump back", () => {
  let row = { ...base };
  const seen = [];
  for (const at of [1000, 400, 1010, undefined, 600, 1020]) {
    row = mergeTool(row, at === undefined ? { ...base } : { ...base, last_active_at: at });
    seen.push(row.last_active_at);
  }
  assert.deepEqual(seen, [1000, 1000, 1010, 1010, 1010, 1020]);
});

const step = (id, status, started_at, extra = {}) => ({ id, name: "read", title: id, status, started_at, ...extra });

test("child steps merge by id and a finished step is never reopened", () => {
  const prev = { ...base, last_active_at: 10, child: { steps: [step("a", "completed", 1, { ended_at: 2 }), step("b", "running", 3)], text: "古い" } };
  const next = { ...base, last_active_at: 20, child: { steps: [step("a", "running", 1), step("b", "completed", 3, { ended_at: 4 }), step("c", "running", 5)], text: "新しい", steps_dropped: 2 } };
  const merged = mergeTool(prev, next).child;
  assert.deepEqual(merged.steps.map((s) => [s.id, s.status]), [["a", "completed"], ["b", "completed"], ["c", "running"]]);
  assert.equal(merged.text, "新しい");
  assert.equal(merged.steps_dropped, 2);
});

test("an older update does not roll back the child text or steps", () => {
  const prev = { ...base, last_active_at: 20, child: { steps: [step("a", "completed", 1, { ended_at: 2 })], text: "新しい", todos: [{ content: "x", status: "pending" }] } };
  const next = { ...base, last_active_at: 10, child: { steps: [step("a", "running", 1)], text: "古い" } };
  const merged = mergeTool(prev, next).child;
  assert.equal(merged.text, "新しい");
  assert.equal(merged.steps[0].status, "completed");
  assert.equal(merged.todos.length, 1);
});

test("an update without child keeps the known child", () => {
  const prev = { ...base, child: { steps: [step("a", "running", 1)], text: "t" } };
  assert.equal(mergeTool(prev, { ...base }).child.text, "t");
});

test("モデルの順番待ちの印は付き、次の更新で無くなれば消える（待ちが終わったのに「待ち」と出し続けない）", () => {
  const waiting = { slots: 1, busy: 3, waiting: 2 };
  const queued = mergeTool({ ...base }, { ...base, waiting });
  assert.deepEqual(queued.waiting, waiting);
  assert.equal(mergeTool(queued, { ...base }).waiting, undefined);
});
