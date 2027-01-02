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
  const quiet = { ...base, board: buildBoard(three, [], {}, NOW), running: 0 };
  assert.equal(leadOf({ ...quiet, attention: [{ title: "承認", to: "/a", act: "確認" }], attentionTotal: 1 }).action.to, "/a");
  assert.equal(leadOf({ ...quiet, attention: [{ title: "a", to: "/a", act: "開く" }], attentionTotal: 3 }).action.to, null);
  const down = buildBoard([machine("local"), machine("pc", { state: "unreachable", name: "推論 PC", role: "standby" })], [work("c", "local", 1, [], null)], {}, NOW);
  assert.equal(leadOf({ ...base, board: down, running: 1 }).title, "推論 PC から応答がありません");
  const calm = leadOf({ ...base, board: buildBoard(three, [], {}, NOW), running: 0 });
  assert.equal(calm.title, "静かです");
  assert.equal(calm.action.to, "/assistant");
});

test("時間の言葉", () => {
  assert.equal(spanText(59), "たった今");
  assert.equal(spanText(7800), "2 時間 10 分");
  assert.equal(sinceText(machine("pc", { state: "unreachable", seen_at: NOW - 840 }), NOW), "最後に見たのは 14 分前");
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
  assert.equal(stateText(game[2], false), "応答がありません");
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

// ---- 評価のあとの直し（言葉が事実と違う所） ----
const M = await import("./model.ts");
const idle = (over = {}) => three.map((m) => ({ ...m, state: "ready", role: m.id === "pc" ? "standby" : m.id === "game" ? "gaming" : "command", ...(over[m.id] ?? {}) }));
const say = (ms, w = [], o = {}) => M.leadOf({ attention: [], attentionTotal: 0, board: buildBoard(ms, w, {}, NOW), running: w.filter((x) => x.status === "running").length, startTo: "/assistant", ...o });
const q = (id, m, extra = {}) => work(id, m, NOW - 60, [], null, { status: "queued", ...extra });

test("要対応を読めなかった時・要約そのものを読めなかった時: 読み込み中のままにせず、作業を始められる", () => {
  const a = say(idle(), [], { missAttention: true });
  assert.equal(a.title, "要対応を読めませんでした");
  assert.equal(a.action.label, "作業を始める");
  const f = say(idle(), [], { failed: true });
  assert.equal(f.title, "様子を読めませんでした");
  assert.equal(f.action.to, "/assistant");
  // 質問は読めている: 質問を先に、読めなかった事は添える
  const b = say(three, busy, { missAttention: true, attentionTotal: 5 });
  assert.equal(b.title, "質問が 1 件、待っています");
  assert.match(b.sub, /要対応は読めませんでした/);
});

test("順番待ちだけ・外の AI だけの時に「静かです」と言わない", () => {
  const a = say(idle(), [q("a", "pc"), q("b", "pc"), q("c", "local")]);
  assert.equal(a.title, "3 件が順番待ち");
  assert.notEqual(a.tone, "calm");
  assert.doesNotMatch(`${a.title}${a.sub}`, /静かです|待っていることはありません|動いている作業はありません/);
  const b = say(idle(), [work("r", "local", NOW - 60), q("a", "pc")]);
  assert.equal(b.title, "1 件の作業が 1 台で進行中");
  assert.equal(b.sub, "1 件が順番待ち");
  const c = say(idle(), [], { cloud: 2 });
  assert.equal(c.title, "外の AI で 2 件が実行中");
  assert.notEqual(c.tone, "calm");
});

test("台数: 実行中で、機械の中で動き、どの機械か分かる物だけ数える", () => {
  assert.equal(say(idle(), [work("a", "local", NOW - 60, [], null, { via: "OpenRouter" })]).title, "1 件の作業が外の AI で進行中");
  assert.equal(say(idle(), [work("a", "", NOW - 60)]).title, "1 件の作業が進行中");
  assert.equal(say(idle(), [work("a", "gone", NOW - 60)]).title, "1 件の作業が進行中");
  assert.equal(say(idle(), [work("a", "local", NOW - 60), work("b", "pc", NOW - 50, [], null, { via: "OpenRouter" }), q("c", "game")]).title, "2 件の作業が 1 台と外の AI で進行中");
  // 心配の判断の集合は別: 未定の作業は手元の列に寄せたまま
  assert.deepEqual([...M.busyMachines(buildBoard(idle(), [work("a", "", NOW - 60)], {}, NOW))], ["local"]);
  assert.equal(M.runningMachines(buildBoard(idle(), [work("a", "", NOW - 60)], {}, NOW)).size, 0);
});

test("要対応があっても質問は消えない: 件数に足し、質問を先に出し、ボタンは「答える」。同じ行き先は 2 度数えない", () => {
  const one = [{ key: "app:1", title: "更新があります", to: "/u", act: "開く" }];
  const a = say(three, busy, { attention: one, attentionTotal: 1 });
  assert.equal(a.title, "2 件が待っています");
  assert.equal(a.count, 2);
  assert.equal(a.ask, "範囲は？");
  assert.deepEqual(a.action, { label: "答える", to: "/x" });
  assert.equal(a.list, "要対応 1 件");
  assert.match(a.sub, /^質問 1・ほか 1/);
  const same = say(three, busy, { attention: [{ key: "ask:1", title: "範囲は？", to: "/x", act: "開く" }], attentionTotal: 1 });
  assert.equal(same.count, 1);
  assert.equal(same.title, "質問が 1 件、待っています");
  // 許可待ちは「許可」と言う。1 件だけの要対応は、その場で閉じられる（許可待ちは閉じない）
  const ok = [{ key: "approval:2", title: "PR のマージ", to: "/?approvals=1", act: "確認" }];
  assert.equal(say(idle(), [], { attention: ok, attentionTotal: 1 }).title, "許可待ちが 1 件あります");
  assert.equal(say(idle(), [], { attention: ok, attentionTotal: 1 }).dismiss, null);
  assert.deepEqual(say(idle(), [], { attention: one, attentionTotal: 1 }).dismiss, { key: "app:1", title: "更新があります" });
  assert.match(say(three, busy, { attention: [...ok, ...one], attentionTotal: 2 }).sub, /^質問 1・許可 1・ほか 1/);
});

test("控えの側で開いた時: 司令塔が答えない・写しが遅れているのに「静かです」と言わない", () => {
  const me = machine("local", { state: "ready", role: "standby", name: "推論 PC" }), mac = machine("pc", { state: "unreachable", role: "node", name: "Mac mini" });
  const standby = { active: "pc", standby: "local", copied_at: NOW - 90_000, state: "late" };
  assert.equal(M.roleOf(mac, standby), "command");
  const a = say([me, mac], [], { standby });
  assert.equal(a.title, "Mac mini から応答がありません");
  assert.match(a.sub, /写しも遅れています/);
  assert.equal(say([me, { ...mac, state: "ready" }], [], { standby }).title, "この機械への写しが遅れています");
});

test("休ませた記録の無い機械に作業が残る時は「応答がありません」、記録があれば「休んでいます」", () => {
  const a = say(idle({ pc: { state: "asleep", can_wake: true, name: "推論 PC" } }), [work("a", "pc", NOW - 60)]);
  assert.equal(a.title, "推論 PC から応答がありません");
  assert.match(a.sub, /動いている作業が残っています/);
  assert.equal(a.tone, "warn");
  const b = say(idle({ pc: { state: "asleep", rest: "resting", can_wake: true, name: "推論 PC" } }), [work("a", "pc", NOW - 60)]);
  assert.equal(b.title, "推論 PC は休んでいます");
});

test("「起こす」を出す条件は 1 つ: 起こせて、寝ている・電源オフ・つながらない。使わない設定の機械には出さない", () => {
  const m = (state, extra = {}) => machine("pc", { state, can_wake: true, ...extra });
  for (const s of ["asleep", "unreachable"]) assert.equal(M.canWake(m(s)), true, s);
  for (const s of ["ready", "working", "gaming", "waking", "off"]) assert.equal(M.canWake(m(s)), false, s);      // off は使わない設定（理由の文は見ない）
  for (const hold of ["power", "server_down"]) assert.equal(M.canWake(m("unreachable", { hold })), false, hold);      // 起こしても意味が無い時
  assert.equal(M.stateText(m("off"), false), "使わない設定");
  assert.equal(M.stateText(m("unreachable", { hold: "server_down" }), false), "AONEXIS が動いていない");
  assert.equal(M.stateShort(m("unreachable", { hold: "power" }), false), "電源の操作中");
  assert.equal(M.canWake(m("asleep", { can_wake: false })), false);
  assert.equal(M.canWake(m("off", { reason: "使わない設定です" })), false);
  assert.equal(M.canWake(machine("local", { state: "asleep", can_wake: true })), false);
});

test("作業が多い時: 機械ごとに上限まで。幹と質問待ちは残し、終わった物から隠す", () => {
  const w = [work("t", "pc", NOW - 900, Array.from({ length: 8 }, (_, i) => part(`p${i}`, "pc", NOW - 800 + i, i < 3 ? NOW - 100 + i : null, i === 7 ? { status: "waiting", ask: "?" } : {}))),
    ...Array.from({ length: 6 }, (_, i) => work(`s${i}`, "local", NOW - 500 + i))];
  const full = buildBoard(three, w, {}, NOW);
  const { board, hidden } = M.capBoard(full, 4);
  assert.equal(board.lanes[1].tracks.length, 3);                       // 上限 4 = 行 3 +「ほか」
  assert.equal(hidden.pc, 6);
  assert.ok(board.tracks.t && board.tracks.p7, "幹と質問待ちは残る");
  assert.ok(!board.tracks.p0 && !board.tracks.p1 && !board.tracks.p2, "終わった物から隠す");
  assert.equal(hidden.local, 3);
  assert.equal(Object.keys(full.tracks).length, 15, "元の盤は変えない");
  assert.equal(M.capBoard(full, 4, new Set(["pc"])).board.lanes[1].tracks.length, 9);      // 開いた機械は絞らない
  for (const t of Object.values(board.tracks)) assert.ok(t.col < board.columns);
});

test("行の終わりの言葉: 失敗にも時刻、終わったばかりは「たった今、完了」", () => {
  const b = buildBoard(three, [work("a", "pc", NOW - 900, [], NOW - 7200 + 900, { status: "failed" }), work("b", "pc", NOW - 300, [], NOW - 10)], {}, NOW);
  assert.match(M.trackMeta(b.tracks.a, NOW).tail, /前に失敗$/);
  assert.equal(M.trackMeta(b.tracks.b, NOW).tail, "たった今、完了");
});

// ---- v0.489 の直し ----
test("「ほか n」は失敗を最後まで残す。隠れた時は数を言う", () => {
  const mk = (fails) => [...Array.from({ length: 4 }, (_, i) => work(`d${i}`, "pc", NOW - 500 + i, [], NOW - 60)), ...Array.from({ length: fails }, (_, i) => work(`F${i}`, "pc", NOW - 550 + i, [], NOW - 30, { status: "failed" })),
    ...Array.from({ length: 8 }, (_, i) => work(`r${i}`, "pc", NOW - 400 + i)), work("Q", "pc", NOW - 100, [], null, { status: "waiting", ask: "q" })];
  const a = M.capBoard(buildBoard(three, mk(1), {}, NOW), 4);
  assert.ok(a.board.tracks.F0 && a.board.tracks.Q, "失敗と質問待ちは出る");
  assert.equal(a.failed.pc, 0);
  assert.equal(a.hidden.pc, 11);
  const b = M.capBoard(buildBoard(three, mk(6), {}, NOW), 4);      // 失敗だけで上限を超える: 隠れた数を言う
  assert.equal(b.board.lanes[1].tracks.length, 3);
  assert.equal(b.failed.pc, 4);
  assert.equal(b.hidden.pc, 16);
});

test("質問を 2 度数えない: 同じ行き先の要対応・幹と枝が両方とも質問待ち", () => {
  const at = (key, to) => ({ key, to, title: key, act: "開く" });
  const team = (parts, extra = {}) => [work("t", "local", NOW - 600, parts, null, { to: "/team/1", ...extra })];
  const p = (id, ask) => part(id, "pc", NOW - 300, null, { status: "waiting", ask, to: "/team/1" });
  const one = say(three, team([], { status: "waiting", ask: "q1" }), { attention: [at("nexarch:1", "/team/1")], attentionTotal: 1 });
  assert.deepEqual([one.title, one.count, one.list], ["質問が 1 件、待っています", 1, ""]);
  const two = say(three, team([p("p1", "a"), p("p2", "b")]), { attention: [at("nexarch:1", "/team/1")], attentionTotal: 1 });
  assert.deepEqual([two.title, two.count], ["質問が 2 件、待っています", 2]);
  const both = say(three, team([p("p1", "a")], { status: "waiting", ask: "全体" }));
  assert.deepEqual([both.title, both.count, both.ask], ["質問が 1 件、待っています", 1, "a"]);
  // 別の行き先の要対応・許可待ちは足す
  const mix = say(three, team([], { status: "waiting", ask: "q" }), { attention: [at("approval:1", "/team/1"), at("app:2", "/logs")], attentionTotal: 2 });
  assert.deepEqual([mix.title, mix.count, mix.list], ["3 件が待っています", 3, "要対応 2 件"]);
});

test("応答の無い機械に順番待ちだけの時は「動いている作業が残っています」と言わない", () => {
  const ms = idle({ pc: { state: "asleep", can_wake: true, name: "推論 PC" } });
  const a = say(ms, [q("a", "pc")]);
  assert.equal(a.title, "推論 PC から応答がありません");
  assert.doesNotMatch(a.sub, /動いている作業/);
  assert.match(a.sub, /1 件が順番待ち/);
  assert.match(say(ms, [work("r", "pc", NOW - 60)]).sub, /動いている作業が残っています/);
});

// ---- スマホの 1 画面（Dense.tsx） ----
test("スマホの 1 画面: 行を n 本に絞る時、質問待ち → 失敗 → 進行中の幹 → 枝 → 順番待ち → 終わった物の順に残し、並びは盤のまま", () => {
  const w = [work("t", "pc", NOW - 900, [part("p0", "pc", NOW - 800), part("p1", "local", NOW - 700, null, { status: "waiting", ask: "?" })]),
    work("d", "local", NOW - 600, [], NOW - 60), work("q", "pc", NOW - 500, [], null, { status: "queued" }), work("f", "local", NOW - 400, [], NOW - 30, { status: "failed" }), work("r", "game", NOW - 300)];
  const b = buildBoard(three, w, {}, NOW);
  assert.deepEqual(M.pickRows(b, 9), { ids: ["t", "p0", "p1", "d", "q", "f", "r"], hidden: 0, failed: 0 });      // 入るなら全部
  assert.deepEqual(M.pickRows(b, 4), { ids: ["t", "p1", "f", "r"], hidden: 3, failed: 0 });
  assert.deepEqual(M.pickRows(b, 1), { ids: ["p1"], hidden: 6, failed: 1 });      // 失敗が隠れたら、その数を言う
  assert.equal(M.pickRows(b, 5).ids.join(), "t,p0,p1,f,r");
  assert.equal(Object.keys(b.tracks).length, 7, "元の盤は変えない");
});

test("入力待ちの CLI: 行は残すが、質問・進行中・動いている機械に数えない。多い時は終わった物の次に隠す", async () => {
  const { busyMachines, capBoard, pickRows, runningMachines, trackMeta } = await import("./model.ts");
  const idle = work("cli", "pc", NOW - 3600, [], null, { kind: "code", status: "idle" });
  const b = buildBoard(three, [idle], {}, NOW);
  assert.equal(b.active, false);
  assert.equal(busyMachines(b).size + runningMachines(b).size, 0);
  const lead = leadOf({ attention: [], attentionTotal: 0, board: b, running: 0, startTo: "/a" });
  assert.equal(lead.count, 0);
  assert.notEqual(lead.tone, "wait");
  assert.equal(trackMeta(b.tracks.cli, NOW).tail, "1 時間前に開きました");
  const many = buildBoard([machine("pc")], [idle, work("ask", "pc", 1, [], null, { status: "waiting" }), work("run", "pc", 2), work("q", "pc", 3, [], null, { status: "queued" }), work("old", "pc", 4, [], 50)], {}, NOW);
  assert.deepEqual(pickRows(many, 3).ids, ["ask", "run", "q"]);
  assert.deepEqual(Object.keys(capBoard(many, 4).board.tracks).sort(), ["ask", "q", "run"]);
});

test("動いていた行は、多い時も入力待ちの CLI や順番待ちより後に隠す（見出しが「動いている作業が残っています」と言うのに、その行が見えないのを防ぐ）", async () => {
  const { capBoard, pickRows } = await import("./model.ts");
  const rows = [work("was", "pc", 1, [], null, { kind: "terminal", seen_at: NOW - 600 }), ...["a", "b", "c"].map((id, i) => work(id, "pc", 10 + i, [], null, { kind: "code", status: "idle", seen_at: NOW - 600 })), work("q", "pc", 20, [], null, { status: "queued" })];
  const b = buildBoard([machine("pc", { state: "unreachable", rest: "silent" })], rows, {}, NOW);
  assert.deepEqual(pickRows(b, 1).ids, ["was"]);
  assert.deepEqual(Object.keys(capBoard(b, 2).board.tracks), ["was"]);
});

test("休んでいる機械の行: 最後に見た様子と時刻で残る。進行中・質問・順番待ちに数えず、様子の言葉は表のまま", async () => {
  const { runningMachines, trackMeta } = await import("./model.ts");
  const rest = [machine("local"), machine("pc", { state: "asleep", rest: "resting", can_wake: true })];
  const rows = ["idle", "waiting", "queued"].map((status, i) => work(`w${i}`, "pc", NOW - 3600 - i, [], null, { kind: "code", status, seen_at: NOW - 600 }));
  const b = buildBoard(rest, rows, {}, NOW);
  assert.equal(b.active, false);
  assert.equal(runningMachines(b).size, 0);
  assert.equal(trackMeta(b.tracks.w0, NOW).tail, "休んでいます・10 分前の様子");
  const lead = leadOf({ attention: [], attentionTotal: 0, board: b, running: 0, startTo: "/a" });
  assert.equal(lead.count, 0);
  assert.ok(!["wait", "warn"].includes(lead.tone));
});

test("動いていた機械が応答しなくなった行: 止まったかもしれないと言い、機械の心配に残す。起きているのに読めない時は、時刻だけ", async () => {
  const { busyMachines, trackMeta } = await import("./model.ts");
  const row = work("run", "pc", NOW - 3600, [], null, { kind: "terminal", seen_at: NOW - 600 });
  const lost = buildBoard([machine("local"), machine("pc", { state: "unreachable", rest: "silent" })], [row], {}, NOW);
  assert.equal(trackMeta(lost.tracks.run, NOW).tail, "止まったかもしれません・10 分前");
  assert.ok(busyMachines(lost).has("pc"));
  const lead = leadOf({ attention: [], attentionTotal: 0, board: lost, running: 0, startTo: "/a" });
  assert.equal(lead.tone, "warn");
  assert.ok(lead.sub.includes("動いている作業が残っています"));
  const up = buildBoard([machine("local"), machine("pc")], [row], {}, NOW);
  assert.equal(trackMeta(up.tracks.run, NOW).tail, "10 分前の様子");
});

test("見ていない間に終わった行は、完了とも失敗とも言わない", async () => {
  const { trackMeta } = await import("./model.ts");
  const b = buildBoard(three, [work("g", "pc", NOW - 3600, [], NOW - 120, { status: "gone", progress: { done: null, total: null, text: "機械が再起動しました" } })], {}, NOW);
  assert.equal(trackMeta(b.tracks.g, NOW).tail, "機械が再起動しました・2 分前");
  assert.equal(b.tracks.g.end, NOW - 120);
  assert.equal(b.active, false);
});
