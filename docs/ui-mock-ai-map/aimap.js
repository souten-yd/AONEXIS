/* AI の早見表の見本。DATA は GET /api/v1/models/ai-map（docs/design-ai-map.md の 5）と同じ形。
   見本のために足した物: places[].mark（印の 1〜2 字）。名前・モデルは見本用の作り物。 */
const m = (model, place) => ({ model, place });
const ed = (where, to) => ({ to, anchor: null, where });
const row = (id, label, o) => ({ id, label, expert: false, enabled: null, mode: "fixed", inherit_from: null, chosen: null, now: null, fallback: [], details: [], outside: "never", limit: null, edit: ed("入り切り", "/settings/aitasks"), warn: null, ...o });
const d = (...a) => { const out = []; for (let i = 0; i < a.length; i += 2) out.push({ label: a[i], value: a[i + 1] }); return out; };

const CHAT = ed("チャットと記憶", "/settings/usage"), DEV = ed("開発", "/settings/dev"), TEAM = ed("AI チーム", "/settings/team"),
  RES = ed("調査", "/settings/research"), LIB = ed("資料", "/settings/library"), NEWS = ed("ニュースと Noesis", "/settings/news"),
  PLACE = ed("仕事の配り方", "/settings/placement"), HERE = ed("この機械", "/settings/models"), EXT = ed("機能と拡張", "/settings/extensions"),
  GPU = ed("外部の GPU", "/settings/runpod"), CLOUD = ed("クラウドの AI", "/settings/cloud");

const DATA = {
  places: [
    { id: "local", name: "この機械", mark: "こ", type: "machine", state: "ready", note: "" },
    { id: "pc", name: "推論 PC", mark: "推", type: "machine", state: "asleep", note: "" },
    { id: "game", name: "ゲーム PC", mark: "ゲ", type: "machine", state: "ready", note: "" },
    { id: "or", name: "OpenRouter", mark: "Or", type: "cloud", state: "ready", note: "" },
    { id: "claude", name: "Claude", mark: "Cl", type: "cli", state: "ready", note: "" },
    { id: "codex", name: "Codex", mark: "Cx", type: "cli", state: "ready", note: "" },
    { id: "runpod", name: "RunPod", mark: "Rp", type: "gpu_cloud", state: "no_key", note: "" },
  ],
  warnings: 3,
  groups: [
    { id: "talk", label: "会話と開発", rows: [
      row("chat", "AI アシスタントの会話", { enabled: true, mode: "auto", now: { ...m("Gemma 4 26B", "local"), reason: "載っていて、空いている" }, fallback: [m("Gemma 4 26B", "pc"), m("Gemini 3 Flash", "or")], details: d("考える", "中", "文脈", "32K"), outside: "allowed", limit: "月 $20", edit: CHAT }),
      row("chat_title", "題名・要約・圧縮", { mode: "inherit", inherit_from: "chat", now: { ...m("Gemma 4 26B", "local"), reason: "" }, details: d("考える", "切"), edit: CHAT }),
      row("asr", "音声の聞き取り", { chosen: m("Whisper large-v3 turbo", "local"), now: { ...m("Whisper large-v3 turbo", "local"), reason: "" }, edit: HERE }),
      row("tts", "読み上げ", { chosen: m("Kokoro", "local"), now: { ...m("Kokoro", "local"), reason: "" }, edit: HERE }),
      row("vision", "画像を読む", { mode: "auto", now: { ...m("Qwen3-VL 8B", "local"), reason: "" }, fallback: [m("Qwen3-VL 32B", "pc")], details: d("文脈", "16K"), edit: CHAT }),
      row("opencode", "OpenCode", { enabled: true, mode: "parent", edit: DEV, rows: [
        row("oc_build", "作る", { chosen: m("Qwen3 Coder 30B + LoRA", "pc"), now: { ...m("Gemma 4 26B", "local"), reason: "推論 PC が寝ている" }, fallback: [m("Gemma 4 26B", "local")], details: d("文脈", "64K", "並列", "2"), edit: DEV }),
        row("oc_plan", "考える", { chosen: m("Claude Opus 5.6", "claude"), now: { ...m("Claude Opus 5.6", "claude"), reason: "" }, fallback: [m("DeepSeek V4", "or")], details: d("考える", "高", "アカウント", "主"), outside: "always", limit: "週の枠", edit: DEV }),
        row("oc_sub", "子エージェント", { mode: "inherit", inherit_from: "oc_build", chosen: m("Qwen3 Coder 30B + LoRA", "pc"), now: { ...m("Gemma 4 26B", "local"), reason: "推論 PC が寝ている" }, fallback: [m("Gemma 4 26B", "local")], details: d("並列", "4"), edit: DEV }),
      ] }),
      row("claude_code", "Claude Code", { chosen: m("Claude Fable 5.2", "claude"), now: { ...m("Claude Fable 5.2", "claude"), reason: "" }, details: d("アカウント", "主"), outside: "always", limit: "週の枠", edit: DEV }),
      row("codex", "Codex", { chosen: m("GPT-5 Codex", "codex"), now: { ...m("GPT-5 Codex", "codex"), reason: "" }, details: d("考える", "高", "アカウント", "仕事用"), outside: "always", limit: "週の枠", edit: DEV }),
    ] },
    { id: "team", label: "AI チーム（Nexarch）", rows: [
      row("t_lead", "リーダー", { enabled: true, chosen: m("Claude Opus 5.6", "claude"), now: { ...m("Claude Opus 5.6", "claude"), reason: "" }, fallback: [m("GPT-5 Codex", "codex")], details: d("アカウント", "主"), outside: "always", limit: "1 日 200 万字", edit: TEAM }),
      row("t_plan", "計画", { mode: "inherit", inherit_from: "t_lead", now: { ...m("Claude Opus 5.6", "claude"), reason: "" }, outside: "always", edit: TEAM }),
      row("t_impl", "実装", { chosen: m("Claude Sonnet 5.6", "claude"), now: { ...m("Claude Sonnet 5.6", "claude"), reason: "" }, fallback: [m("GPT-5 Codex", "codex")], details: d("並列", "3", "アカウント", "副"), outside: "always", edit: TEAM }),
      row("t_local", "実装（家の中）", { chosen: m("Qwen3 Coder 30B + LoRA", "pc"), now: { ...m("Gemma 4 26B", "local"), reason: "推論 PC が寝ている" }, fallback: [m("Gemma 4 26B", "local")], details: d("並列", "2"), edit: TEAM }),
      row("t_eval", "評価", { chosen: m("GPT-5 Codex", "codex"), now: { ...m("GPT-5 Codex", "codex"), reason: "" }, fallback: [m("Claude Sonnet 5.6", "claude")], details: d("アカウント", "仕事用"), outside: "always", edit: TEAM }),
      row("t_research", "調査", { mode: "auto", now: { ...m("Gemma 4 26B", "local"), reason: "" }, fallback: [m("Gemini 3 Flash", "or")], outside: "allowed", limit: "月 $20", edit: TEAM }),
      row("t_ui", "画面の確認", { chosen: m("Qwen3-VL 8B", "local"), now: { ...m("Qwen3-VL 8B", "local"), reason: "" }, edit: TEAM }),
      row("t_cmd", "確認のコマンドを動かす機械", { chosen: m(null, "game"), now: { ...m(null, "game"), reason: "" }, fallback: [m(null, "local")], details: d("並列", "2"), edit: PLACE }),
    ] },
    { id: "research", label: "調査と資料", rows: [
      row("deep", "Deep Research", { enabled: true, mode: "auto", now: { ...m("Gemma 4 26B", "local"), reason: "" }, fallback: [m("Gemma 4 26B", "pc"), m("DeepSeek V4", "or")], details: d("考える", "高", "文脈", "64K"), outside: "allowed", limit: "1 回 $2", edit: RES }),
      row("web", "Web の読み取り", { mode: "inherit", inherit_from: "deep", now: { ...m("Gemma 4 26B", "local"), reason: "" }, edit: RES }),
      row("ocr", "資料の読み取り（文字）", { chosen: m("PaddleOCR-VL", "local"), now: { ...m("PaddleOCR-VL", "local"), reason: "" }, edit: LIB }),
      row("table", "資料の読み取り（表・図）", { mode: "auto", now: { ...m("Qwen3-VL 8B", "local"), reason: "" }, fallback: [m("Qwen3-VL 32B", "pc")], details: d("並列", "2"), edit: LIB }),
      row("embed", "埋め込み", { expert: true, chosen: m("BGE-M3", "local"), now: { ...m("BGE-M3", "local"), reason: "" }, edit: HERE }),
      row("rerank", "並べ替え", { expert: true, chosen: m("BGE Reranker v2", "local"), now: { ...m("BGE Reranker v2", "local"), reason: "" }, edit: HERE }),
      row("translate", "翻訳・抽出", { enabled: true, mode: "auto", now: { ...m("Gemma 4 26B", "local"), reason: "" }, fallback: [m("Gemma 4 26B", "pc")], details: d("考える", "切"), edit: LIB }),
      row("patent", "特許", { chosen: m("Gemini 3 Pro", "or"), now: { ...m("Gemini 3 Pro", "or"), reason: "" }, details: d("文脈", "200K"), outside: "always", limit: "月 $20", edit: RES }),
    ] },
    { id: "news", label: "ニュース", rows: [
      row("news_sum", "まとめ", { enabled: true, mode: "auto", now: { ...m("Gemma 4 26B", "local"), reason: "" }, fallback: [m("Gemma 4 26B", "pc")], edit: NEWS }),
      row("news_one", "一言", { mode: "inherit", inherit_from: "news_sum", now: { ...m("Gemma 4 26B", "local"), reason: "" }, edit: NEWS }),
      row("news_prep", "下ごしらえ", { chosen: m("Gemma 4 4B", "local"), now: { ...m("Gemma 4 4B", "local"), reason: "" }, details: d("並列", "1"), edit: NEWS }),
      row("noesis", "Noesis", { enabled: true, mode: "auto", now: { ...m("Gemma 4 26B", "local"), reason: "" }, fallback: [m("Gemma 4 26B", "pc")], details: d("文脈", "32K"), edit: NEWS }),
    ] },
    { id: "make", label: "作る", rows: [
      row("image", "画像", { enabled: true, chosen: m("Z-Image Turbo", "game"), now: { ...m("Z-Image Turbo", "game"), reason: "" }, fallback: [m("Z-Image Turbo", "pc")], edit: PLACE }),
      row("video", "動画", { enabled: true, chosen: m("Wan 2.2", "pc"), now: { ...m(null, null), reason: "推論 PC が寝ている" }, edit: PLACE, warn: "寝ている機械だけを指定しています" }),
      row("music", "音楽・効果音", { enabled: false, chosen: m("ACE-Step", "game"), edit: ed("入り切り", "/settings/aitasks"), warn: "切にしています" }),
      row("story", "物語", { enabled: true, mode: "auto", now: { ...m("Gemma 4 26B", "local"), reason: "" }, fallback: [m("Gemini 3 Flash", "or")], details: d("文脈", "64K"), outside: "allowed", limit: "月 $20", edit: CHAT }),
      row("addon", "Add-on ごとの AI", { enabled: true, mode: "parent", edit: EXT, rows: [
        row("addon_a", "写真の整理", { mode: "auto", now: { ...m("Qwen3-VL 8B", "local"), reason: "" }, fallback: [m("Qwen3-VL 32B", "pc")], edit: EXT }),
        row("addon_b", "表の集計", { mode: "auto", now: { ...m("Gemma 4 26B", "local"), reason: "" }, edit: EXT }),
      ] }),
    ] },
    { id: "other", label: "そのほか", rows: [
      row("workflow", "ワークフロー", { enabled: true, mode: "auto", now: { ...m("Gemma 4 26B", "local"), reason: "" }, fallback: [m("Gemma 4 26B", "pc")], edit: PLACE }),
      row("gateway", "外のアプリからのゲートウェイ", { enabled: true, mode: "auto", now: { ...m("Gemma 4 26B", "local"), reason: "" }, fallback: [m("Gemma 4 26B", "pc"), m("Gemini 3 Flash", "or")], details: d("並列", "4"), outside: "allowed", limit: "月 $20", edit: CLOUD }),
      row("runpod", "借りる GPU", { enabled: true, chosen: m("Qwen3 Coder 30B + LoRA", "runpod"), now: { ...m(null, null), reason: "RunPod の鍵が無い" }, details: d("自動で止める", "30 分"), outside: "always", limit: "1 日 $5", edit: GPU, warn: "鍵が無い" }),
    ] },
  ],
};

/* ---------------------------------------------------------------- 読む */
const q = new URLSearchParams(location.search);
const P = DATA.places, PI = Object.fromEntries(P.map((p, i) => [p.id, i])), PB = Object.fromEntries(P.map((p) => [p.id, p]));
const STATE = { ready: "使える", asleep: "寝ている", unreachable: "つながらない", no_key: "鍵が無い", login: "ログインが要る", off: "切" };
const flat = (rows) => rows.flatMap((r) => (r.rows ? [r, ...flat(r.rows)] : [r]));
const ALL = DATA.groups.flatMap((g) => flat(g.rows));
const BY = Object.fromEntries(ALL.map((r) => [r.id, r]));
const leaf = (r) => r.mode !== "parent";
const off = (r) => r.enabled === false;

/** その行の、場所ごとの役: now（いま）・held（指定だが今は使えない）・1,2…（次の候補） */
function cells(r) {
  const out = {};
  if (!leaf(r)) return out;
  r.fallback.forEach((f, i) => { if (f.place) out[f.place] = String(i + 1); });
  if (r.chosen?.place && r.chosen.place !== r.now?.place) out[r.chosen.place] = "held";
  if (r.now?.place && !off(r)) out[r.now.place] = "now";
  return out;
}
const uses = (r, p) => p in cells(r);
const only = (r, p) => { const k = Object.keys(cells(r)); return k.length === 1 && k[0] === p; };

let sel = PB[q.get("place")] ? q.get("place") : null;
let view = q.get("view") === "check" ? "check" : "all";
const open = new Set((q.get("open") || "").split(",").filter(Boolean));
if (q.get("theme")) document.documentElement.dataset.theme = q.get("theme");

/* ---------------------------------------------------------------- 描く */
const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const ICON = {
  warn: '<svg class="ic warn" viewBox="0 0 24 24" aria-hidden="true"><path d="M12 4 2.8 19.5h18.4z"/><path d="M12 10v4.5M12 17.2v.1"/></svg>',
  go: '<svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><path d="m9 6 6 6-6 6"/></svg>',
  out: '<svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M8 16 17 7M10 7h7v7"/></svg>',
  x: '<svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><path d="m6 6 12 12M18 6 6 18"/></svg>',
};
/** 場所の印。k: now（塗り）・held（破線）・数字（次の候補）・chip（札。場所の様子で見え方が替わる） */
function glyph(pid, k = "now", text) {
  const p = PB[pid];
  return `<i class="g" data-p="${p.id}" data-t="${p.type}" data-k="${/^\d+$/.test(k) ? "next" : k}"${k === "chip" ? ` data-s="${p.state}"` : ""} aria-hidden="true">${esc(text ?? (/^\d+$/.test(k) ? k : p.mark))}</i>`;
}
const modeText = (r) => (r.mode === "auto" ? "自動で選ぶ" : r.mode === "inherit" ? `${BY[r.inherit_from]?.label.replace(/^AI アシスタントの/, "") ?? ""}に従う` : r.mode === "parent" ? `${r.rows.length} つの役` : "指定");
const OUT = { never: "家の中だけ", allowed: "外も使う", always: "外へ出る" };

function rowHtml(r, child) {
  const c = cells(r), isOff = off(r), parent = !leaf(r);
  const dead = leaf(r) && !isOff && !r.now?.place;
  const moved = r.chosen?.place && r.now?.place && r.chosen.place !== r.now.place;
  const idx = Object.keys(c).map((p) => PI[p]);
  const a = Math.min(...idx), b = Math.max(...idx);
  const wire = idx.length > 1 ? `<span class="wire" style="--a:${a};--b:${b}"></span>` : "";
  const mx = P.map((p) => `<span class="cell">${c[p.id] ? glyph(p.id, c[p.id]) : ""}</span>`).join("");
  const nexts = (moved ? glyph(r.chosen.place, "held") : "") + r.fallback.map((f, i) => (f.place === r.now?.place ? "" : glyph(f.place, String(i + 1)))).join("");
  let now;
  if (parent) now = `<span class="md quiet">${r.rows.length} つの役</span>`;
  else if (isOff) now = `<span class="md quiet">切</span>`;
  else if (dead) now = `<span class="md bad">動かせない</span><span class="pl"><span class="why bad">${esc(r.warn ?? r.now?.reason ?? "")}</span></span>`;
  else now = `<span class="md">${esc(r.now.model ?? PB[r.now.place].name)}</span><span class="pl">${glyph(r.now.place)}<span class="pn">${r.now.model ? esc(PB[r.now.place].name) : "モデルは使わない"}</span>${moved ? `<span class="why">指定は${esc(PB[r.chosen.place].name)}</span>` : ""}</span>`;
  const det = r.details.map((x) => `<span><span class="k">${esc(x.label)}</span>${esc(x.value)}</span>`).join("");
  const outside = parent || isOff ? "" : `<span class="o" data-o="${r.outside}">${r.outside === "never" ? "" : ICON.out}${OUT[r.outside]}</span>${r.limit ? `<span class="lim num">${esc(r.limit)} まで</span>` : ""}`;
  const tag = sel && only(r, sel) ? `<span class="solo">ここだけ</span>` : "";
  const isOpen = open.has(r.id) || (view === "check" && r.warn);
  return `<li class="row${child ? " child" : ""}${parent ? " parent" : ""}" data-id="${r.id}"${isOff ? " data-off" : ""}${r.warn ? " data-warn" : ""}${isOpen ? " data-open" : ""}>
    <div class="row-main">
      <button class="c-task" type="button" aria-expanded="${isOpen ? "true" : "false"}"><span class="lb">${r.warn ? ICON.warn : ""}<span class="t">${esc(r.label)}</span>${isOff ? '<span class="offtag">切</span>' : ""}${tag}</span><span class="mo">${esc(modeText(r))}</span></button>
      <span class="c-mode">${esc(modeText(r))}</span>
      <div class="c-now">${now}</div>
      <div class="c-next">${isOff || parent ? "" : nexts}</div>
      <div class="c-mx" aria-hidden="true">${parent ? "" : wire + mx}</div>
      <div class="c-det num">${det}</div>
      <div class="c-out">${outside}</div>
      <a class="c-go" href="#${esc(r.edit.to)}" title="${esc(r.edit.where)}で変える" aria-label="${esc(r.label)}を${esc(r.edit.where)}で変える">${ICON.go}</a>
    </div>
    ${isOpen ? panelHtml(r) : ""}
  </li>${(r.rows ?? []).filter(shown).map((x) => rowHtml(x, true)).join("")}`;
}

function panelHtml(r) {
  const hop = (k, x, note) => `<li><span class="hk">${k}</span>${x.place ? glyph(x.place, k === "いま" ? "now" : k === "指定" ? "held" : "next", k.startsWith("次") ? k.slice(2) : undefined) : ""}<span class="hv"><b>${esc(x.model ?? (x.place ? PB[x.place].name : "—"))}</b>${x.model && x.place ? `<span>${esc(PB[x.place].name)}</span>` : ""}${note ? `<span class="hn">${esc(note)}</span>` : ""}</span></li>`;
  const hops = [];
  const moved = r.chosen?.place && r.chosen.place !== r.now?.place;
  if (moved || off(r)) r.chosen && hops.push(hop("指定", r.chosen, off(r) ? "" : `${STATE[PB[r.chosen.place].state]}`));
  if (r.now?.place && !off(r)) hops.push(hop("いま", r.now, r.now.reason));
  r.fallback.forEach((f, i) => { if (!(moved && f.place === r.now?.place)) hops.push(hop(`次 ${i + 1}`, f)); });
  const facts = [...r.details.map((x) => [x.label, x.value]), ...(leaf(r) && !off(r) ? [["外", OUT[r.outside] + (r.limit ? `・${r.limit} まで` : "")]] : [])];
  return `<div class="panel">
    ${r.warn ? `<p class="pw">${ICON.warn}${esc(r.warn)}</p>` : ""}
    ${hops.length ? `<ol class="hops">${hops.join("")}</ol>` : ""}
    ${facts.length ? `<dl class="facts num">${facts.map(([k, v]) => `<div><dt>${esc(k)}</dt><dd>${esc(v)}</dd></div>`).join("")}</dl>` : ""}
    <a class="edit" href="#${esc(r.edit.to)}">${esc(r.edit.where)}で変える${ICON.go}</a>
  </div>`;
}

function shown(r) {
  if (view === "check") return !!r.warn || (r.rows ?? []).some(shown);
  if (sel) return uses(r, sel) || (r.rows ?? []).some(shown);
  return true;
}

function render() {
  const warns = ALL.filter((r) => r.warn);
  document.getElementById("check").innerHTML = warns.length === 0 ? "" : `<div class="chk" data-on="${view === "check"}">
    <button type="button" class="chk-h" aria-pressed="${view === "check"}" data-act="check">${ICON.warn}<span>確かめる</span><b class="num">${warns.length} 件</b></button>
    <ul>${warns.map((r) => `<li><button type="button" data-act="check"><b>${esc(r.label)}</b><span>${esc(r.warn)}</span></button></li>`).join("")}</ul>
    ${view === "check" ? `<button type="button" class="clear" data-act="all" aria-label="全部の作業へ戻る">${ICON.x}<span>全部を見る</span></button>` : ""}
  </div>`;

  const count = (p) => ALL.filter((r) => leaf(r) && uses(r, p)).length;
  document.getElementById("places").innerHTML = P.map((p, i) => `${i === 3 ? '<span class="sep" aria-hidden="true"></span>' : ""}<button type="button" class="place" data-p="${p.id}" data-s="${p.state}" data-home="${p.type === "machine"}" aria-pressed="${sel === p.id}" data-act="place">
    ${glyph(p.id, "chip")}<span class="pn">${esc(p.name)}</span><span class="ps"><span class="st-w">${STATE[p.state]}</span><span class="num">${count(p.id)}</span></span></button>`).join("");

  const fb = document.getElementById("filterbar");
  if (sel && view !== "check") {
    const hit = ALL.filter((r) => leaf(r) && uses(r, sel));
    const n = (k) => hit.filter((r) => (k === "next" ? /^\d/.test(cells(r)[sel]) : cells(r)[sel] === k)).length;
    const parts = [["いま", n("now")], ["指定", n("held")], ["控え", n("next")], ["ここだけ", hit.filter((r) => only(r, sel)).length]].filter(([, v]) => v > 0);
    fb.innerHTML = `<div class="fbar" data-p="${sel}">${glyph(sel, "chip")}<p><b>${esc(PB[sel].name)} に頼る作業</b><span class="num">${hit.length}</span></p><ul class="num">${parts.map(([k, v]) => `<li data-k="${k}"><span>${k}</span>${v}</li>`).join("")}</ul><button type="button" class="clear" data-act="all">${ICON.x}<span>全部を見る</span></button></div>`;
  } else fb.innerHTML = "";

  const head = `<div class="thead" aria-hidden="false"><span>作業</span><span>いま使う物</span><span class="h-mx">${P.map((p) => `<button type="button" class="hp" data-p="${p.id}" aria-pressed="${sel === p.id}" aria-label="${esc(p.name)}で絞る" title="${esc(p.name)}（${STATE[p.state]}）" data-act="place">${glyph(p.id, "chip")}</button>`).join("")}</span><span class="h-det">細かい値</span><span>外・上限</span><span></span></div>`;
  const groups = DATA.groups.map((g) => {
    const rows = g.rows.filter(shown);
    if (rows.length === 0) return "";
    const n = flat(rows).filter((r) => leaf(r) && shown(r)).length;
    return `<section class="grp"><h3><span>${esc(g.label)}</span><span class="num">${n}</span></h3><ul>${rows.map((r) => rowHtml(r, false)).join("")}</ul></section>`;
  }).join("");
  const t = document.getElementById("table");
  t.innerHTML = head + groups;
  t.dataset.sel = sel && view !== "check" ? sel : "";
  t.style.setProperty("--sel", sel ? PI[sel] : 0);
  document.querySelector(".face").dataset.filtered = sel || view === "check" ? "true" : "false";
}

document.addEventListener("click", (e) => {
  const b = e.target.closest("[data-act]");
  if (b) {
    const act = b.dataset.act;
    if (act === "place") { view = "all"; sel = sel === b.dataset.p ? null : b.dataset.p; }
    else if (act === "check") { view = view === "check" ? "all" : "check"; sel = null; }
    else { view = "all"; sel = null; }
    return render();
  }
  const task = e.target.closest(".c-task");
  if (task) { const id = task.closest(".row").dataset.id; open.has(id) ? open.delete(id) : open.add(id); render(); }
});
render();
if (q.get("rail") === "0") document.querySelector(".rail").dataset.collapsed = "true";
