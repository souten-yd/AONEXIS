// 盤の並べ替えの試験。流し方: node --test frontend/src/features/home/board/model.test.mjs（Node の型の取り外しで .ts を読む）
import test from "node:test";
import assert from "node:assert/strict";
import { buildBoard, countCrossings, leadOf, orderLane, sinceText, spanText } from "./model.ts";

const machine = (id, extra = {}) => ({ id, name: id, here: id === "local", role: "node", kind: "linux", state: "working", reason: "", can_wake: false, gpu: null, cpu: null, memory: null, models: [], slots: { total: 0, busy: 0 }, uses: [], game: null, seen_at: null, since: null, ...extra });
const part = (id, m, start, end = null, extra = {}) => ({ id, title: id, via: null, status: end == null ? "running" : "done", machine: m, model: null, branch: null, progress: null, started_at: start, finished_at: end, ...extra });
const work = (id, m, start, parts = [], end = null, extra = {}) => ({ ...part(id, m, start, end), kind: "team", to: "/x", parts, ...extra });
const NOW = 10_000;
const three = [machine("local"), machine("pc"), machine("game")];
const busy = [
  work("team", "pc", NOW - 1080, [part("p-ui", "local", NOW - 960), part("p-test", "game", NOW - 900, NOW - 120), part("p-index", "pc", NOW - 660, null, { status: "waiting", ask: "範囲は？" }), part("p-api", "pc", NOW - 420)]),
  work("chat", "local", NOW - 540, [], null, { kind: "chat" }),
  work("img", "game", NOW - 300, [], null, { kind: "media" }),
];

test("忙しい 3 台: 見本と同じ並びになり、線が交わらない", () => {
  const b = buildBoard(three, busy, {}, NOW);
  assert.deepEqual(b.lanes.map((l) => l.tracks), [["chat", "p-ui"], ["p-index", "p-api", "team"], ["p-test", "img"]]);
  assert.equal(countCrossings(b), 0);
  assert.equal(b.active, true);
});

test("横は出来事の順番: 古い順に 0 から、終わっていない行は endCol が null", () => {
  const b = buildBoard(three, busy, {}, NOW);
  assert.equal(b.tracks.team.col, 0);
  assert.equal(b.tracks["p-ui"].col, 1);
  assert.equal(b.tracks["p-test"].endCol, b.columns - 1);
  assert.equal(b.tracks["p-api"].endCol, null);
  assert.equal(b.oldest, NOW - 1080);
});

test("同じ列の枝は、幹から遠い行ほど先に分かれた物", () => {
  const w = [work("t", "local", 0, [part("a", "local", 30), part("b", "local", 10), part("c", "local", 20)])];
  const b = buildBoard([machine("local")], w, {}, NOW);
  assert.deepEqual(b.lanes[0].tracks, ["b", "c", "a", "t"]);
  assert.equal(countCrossings(b), 0);
});

test("枝が上の列へ多く出る幹は、同じ列の枝を下に置く", () => {
  const w = [work("t", "pc", 0, [part("u1", "local", 5), part("u2", "local", 6), part("s1", "pc", 7), part("s2", "pc", 8)])];
  const b = buildBoard(three, w, {}, NOW);
  assert.deepEqual(b.lanes[1].tracks, ["t", "s2", "s1"]);
  assert.deepEqual(b.lanes[0].tracks, ["u1", "u2"]);
  assert.equal(countCrossings(b), 0);
});

test("始まりの時刻が無い枝・知らない機械・同じ id でも崩れない", () => {
  const w = [{ ...work("t", "pc", null, [{ id: "x", title: "x", status: "running", machine: "nowhere", model: null, branch: null, progress: null }, part("x", "pc", 1)]), started_at: null }, work("t", "pc", 3)];
  const b = buildBoard(three, w, {}, NOW);
  assert.deepEqual(Object.keys(b.tracks).sort(), ["t", "x"]);
  assert.equal(b.tracks.x.machine, "pc");
  assert.ok(b.tracks.x.start > b.tracks.t.start);
  assert.equal(buildBoard([], [], {}, NOW).lanes.length, 0);
});

test("終わった枝は幹の終わりより前に戻る", () => {
  const w = [work("t", "local", 0, [part("a", "local", 5, 500)], 100)];
  const b = buildBoard([machine("local")], w, {}, NOW);
  assert.ok(b.tracks.a.end < b.tracks.t.end);
  assert.ok(b.tracks.a.endCol < b.tracks.t.endCol);
});

test("orderLane は同じ入力にいつも同じ答え", () => {
  const b1 = buildBoard(three, busy, {}, NOW), b2 = buildBoard(three, [...busy].reverse(), {}, NOW);
  assert.deepEqual(b1.lanes.map((l) => l.tracks), b2.lanes.map((l) => l.tracks));
  assert.equal(typeof orderLane, "function");
});

test("見出し: 待っている事 → つながらない → 進行中 → 静か", () => {
  const board = buildBoard(three, busy, {}, NOW);
  const base = { attention: [], attentionTotal: 0, board, running: 3, startTo: "/assistant" };
  assert.equal(leadOf(base).title, "質問が 1 件、待っています");
  assert.equal(leadOf(base).ask, "範囲は？");
  assert.equal(leadOf({ ...base, attention: [{ title: "承認", to: "/a", act: "確認" }], attentionTotal: 1 }).action.to, "/a");
  assert.equal(leadOf({ ...base, attention: [{ title: "a", to: "/a", act: "開く" }], attentionTotal: 3 }).action.to, null);
  const down = buildBoard([machine("local"), machine("pc", { state: "unreachable", name: "推論 PC", role: "standby" })], [work("c", "local", 1, [], null)], {}, NOW);
  assert.equal(leadOf({ ...base, board: down, running: 1 }).title, "推論 PC につながりません");
  const calm = leadOf({ ...base, board: buildBoard(three, [], {}, NOW), running: 0 });
  assert.equal(calm.title, "静かです");
  assert.equal(calm.action.to, "/assistant");
});

test("時間の言葉", () => {
  assert.equal(spanText(59), "たった今");
  assert.equal(spanText(7800), "2 時間 10 分");
  assert.equal(sinceText(machine("pc", { state: "unreachable", seen_at: NOW - 840 }), NOW), "最後に話せたのは 14 分前");
  assert.equal(sinceText(machine("pc", { state: "working" }), NOW), "");
});

test("機械の外で動く物・出し切れない枝・配る先が未定", async () => {
  const { trackMeta } = await import("./model.ts");
  const w = [{ ...work("t", "local", NOW - 600, [part("a", "", NOW - 300, null, { status: "queued" }), part("b", "local", NOW - 200, null, { via: "OpenRouter", model: "flash" })]), parts_total: 30 }];
  const b = buildBoard(three, w, {}, NOW);
  assert.equal(b.tracks.a.machine, "local");
  assert.equal(b.tracks.t.more, 28);
  assert.match(trackMeta(b.tracks.t, NOW).tail, /ほか 28$/);
  assert.equal(trackMeta(b.tracks.b, NOW, "Mac mini").machine, "OpenRouter");
});

test("電源が切れているだけの機械は警告にしない。作業が残る時と、起こせない控えが答えない時だけ警告", async () => {
  const { leadOf, downWorry, stateText } = await import("./model.ts");
  const mk = (over) => three.map((m) => ({ ...m, state: "ready", role: m.id === "pc" ? "standby" : m.id === "game" ? "gaming" : "command", ...(over[m.id] ?? {}) }));
  const lead = (ms, w = [], standby = null) => leadOf({ attention: [], attentionTotal: 0, board: buildBoard(ms, w, {}, NOW), running: w.length, startTo: "/assistant", standby });
  // ゲーム用の機械がつながらない → 静か
  const game = mk({ game: { state: "unreachable" } });
  assert.equal(lead(game).tone, "calm");
  assert.equal(stateText(game[2], false), "切れているか、離れています");
  // 起こせる控えが寝ている・つながらない → 静か
  assert.equal(lead(mk({ pc: { state: "unreachable", can_wake: true } })).tone, "calm");
  assert.equal(lead(mk({ pc: { state: "off", can_wake: true } })).tone, "calm");
  // 起こせない控えが答えない → 警告
  const pc = mk({ pc: { state: "unreachable", can_wake: false } });
  assert.equal(lead(pc).tone, "warn");
  assert.equal(downWorry(pc[1], new Set()), true);
  // 動いている作業が残っている機械がつながらない → 警告
  assert.equal(lead(game, [work("t", "game", NOW - 600)]).tone, "warn");
  // 写しが滞っている → 警告
  assert.match(lead(mk({}), [], { active: "local", standby: "pc", copied_at: NOW - 9e5, state: "late" }).title, /写しが遅れています/);
  // 動いている機械は、作業が無くても理由を添える
  assert.match(lead(mk({ pc: { state: "working", uses: ["端末で動いている作業 9 件"] } })).sub, /使われています/);
});
