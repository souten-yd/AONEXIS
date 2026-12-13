import type { Page } from "@playwright/test";

/** News の「Noesis の窓」の模擬（/api/v1/news/noesis/*）。形は本物の Noesis の応答（2026-12-02 の /station・/watch/changes・/watch/conflicts・/things/map/overview・/items/{id}・/things/context）を
 *  backend/app/news/noesis_view.py が画面向けにしたものに合わせる。外へ通信しない・本番の Noesis に触れない。地図は本物と同じ大きさ（点 10,000・線 9,717・孤立 500・まとまり 60）を式で作る。 */
export type NoesisMode = "ok" | "off" | "down" | "lagging";
const BASE = "http://noesis.test:8790";
const link = (o: Record<string, unknown>) => ({ id: "n-1", name: "QNAP", url: BASE, role: "正本", machine: "QNAP", is_primary: true, is_local: false, reachable: true, lag: null, slow: false, last_ms: 180, reads_first: false, ...o });
export const STATUS: Record<NoesisMode, unknown> = {
  ok: { state: "ok", linked: true, label: "Noesis", detail: "推論 PC（写し）から読んでいます", read_from: "推論 PC", read_role: "写し", open_url: "http://pc.test:8790", last_sync_at: new Date(Date.now() - 240_000).toISOString(), sync_error: "",
        links: [link({}), link({ id: "n-2", name: "推論 PC", url: "http://pc.test:8790", role: "写し", machine: "Linux", is_primary: false, is_local: true, lag: 12, last_ms: 22, reads_first: true })] },
  off: { state: "off", linked: false, label: "Noesis 未接続", detail: "設定 → ニュース → Noesis でつなぐと、変化・食い違い・地図が見られます", links: [], open_url: "" },
  down: { state: "down", linked: true, label: "Noesis に届きません", detail: "手元に同期した記事を出しています。変化・食い違い・地図は、つながると戻ります", read_from: "QNAP", read_role: "正本", open_url: BASE, last_sync_at: new Date(Date.now() - 7_200_000).toISOString(),
          sync_error: "ハブが時間内に答えませんでした", links: [link({ reachable: false, reads_first: true })] },
  lagging: { state: "lagging", linked: true, label: "写しが遅れています", detail: "推論 PC が正本より 21,480 件遅れているので、正本（QNAP）を読んでいます", read_from: "QNAP", read_role: "正本", open_url: BASE, last_sync_at: new Date(Date.now() - 600_000).toISOString(), sync_error: "",
             links: [link({ reads_first: true }), link({ id: "n-2", name: "推論 PC", url: "http://pc.test:8790", role: "写し", machine: "Linux", is_primary: false, is_local: true, lag: 21480, last_ms: 30 })] },
};
const T = (id: number, name: string, type: string) => ({ id, name, type });
const card = (key: string, headline: string, article_id: number, n_sources: number, source: string, things: unknown[]) =>
  ({ key, headline, summary: "", date: "2026-12-01", last_at: "2026-12-01T09:00:00Z", n_sources, n_articles: n_sources + 2, event_id: 40 + article_id, has_primary: n_sources > 2, watched: false, source, article_id, things });
export const TODAY = { ok: true, week: "2026-11-30", running: false, fields: [
  { id: "llm", name: "ローカル LLM", color: "#6ea8ff", generated_at: "2026-12-02T06:00:00Z", fallback: false,
    flow: "量子化の新しい方式が相次いで公開され、同じ VRAM で一段大きなモデルを動かす報告が増えた。llama.cpp と Strata の両方が週の前半に対応を済ませ、後半は実測の比較が話題の中心になった。",
    cards: [card("a", "llama.cpp が新しい量子化 UD-IQ4 に対応、32GB で 30B 級が動く", 101, 4, "GitHub", [T(72, "llama.cpp", "software"), T(310, "UD-IQ4_XS", "tech")]),
            card("b", "Qwen の新しいコード用モデル、GGUF 版が同日に公開", 102, 3, "Hugging Face", [T(88, "Qwen", "model")]),
            card("c", "Strata 0.2.19、256k の文脈で 74 tok/s を報告", 103, 2, "discuss.huggingface.co", [T(91, "Strata", "software")])] },
  { id: "gpu", name: "GPU・ハード", color: "#fbbf24", generated_at: "2026-12-02T06:00:00Z", fallback: false,
    flow: "Radeon AI PRO R9700 の実測が出そろい、ROCm 7.2 の改善と合わせて「1 枚で足りる範囲」の議論が進んだ。",
    cards: [card("d", "ROCm 7.2 公開、RDNA4 の Flash Attention が高速化", 104, 5, "Phoronix", [T(120, "ROCm", "software"), T(121, "R9700", "product")]),
            card("e", "R9700 を 2 枚で並べたときの PCIe の帯域の影響", 105, 1, "level1techs", [T(121, "R9700", "product")])] },
  { id: "ip", name: "特許・知財", color: "#f472b6", generated_at: "2026-12-02T06:00:00Z", fallback: false,
    flow: "生成 AI を使った先行技術調査の導入が進み、審査ハンドブックの改訂が公表された。",
    cards: [card("f", "特許庁、AI 関連発明の審査ハンドブックを改訂", 106, 3, "特許庁", [T(140, "特許庁", "org")])] },
  { id: "dev", name: "開発ツール", color: "#34d399", generated_at: "2026-12-02T06:00:00Z", fallback: false,
    flow: "エージェントを並べて動かす機能が各社の CLI に入り、ローカルの LLM へつなぐ設定が正式に用意された。",
    cards: [card("g", "OpenCode v2.14、子エージェントの MCP 呼び出しを安定化", 107, 2, "GitHub", [T(150, "OpenCode", "software")])] },
] };
const line = (kind: string, text: string, at: string, extra: Record<string, unknown> = {}) => ({ kind, text, at, ...extra });
export const WATCH = { ok: true, n_things: 5, n_changed: 3, n_conflicts: 2, conflicts_supported: true, generated_at: "2026-12-02T07:00:00Z", things: [
  { id: 72, name: "llama.cpp", type: "software", since: "2026-11-25T00:00:00Z", quiet: false, n_conflicts: 1,
    conflicts: [{ metric: "tok/s（R9700・Q4_K_M）", n: 2, last_at: "2026-12-01", entries: [
      { value: "74 tok/s", at: "2026-12-01", title: "ROCm 7.2 で 20% 速くなった、という実測", text: "", doc: 501 },
      { value: "61 tok/s", at: "2026-11-30", title: "R9700 review: 32 GB for local inference", text: "", doc: 498 }] }],
    lines: [line("point", "言及が前の週の 2.1 倍に増えた", "", { direction: "up" }), line("version", "llama.cpp b9042", "2026-12-01", { doc: 502 }),
            line("metric", "tok/s（R9700・Q4_K_M）: 74（前 61・+21.3%）", "2026-12-01"), line("claim", "ROCm の Flash Attention が既定で有効になった", "2026-11-30", { doc: 501, grounded: true }),
            line("relation", "llama.cpp → UD-IQ4_XS（supports）", "2026-11-29")] },
  { id: 121, name: "Radeon AI PRO R9700", type: "product", since: "2026-11-25T00:00:00Z", quiet: false, n_conflicts: 1,
    conflicts: [{ metric: "価格", n: 2, last_at: "2026-11-30", entries: [
      { value: "1,299 ドル", at: "2026-11-30", title: "AMD の発表", text: "", doc: 510 }, { value: "1,499 ドル", at: "2026-11-28", title: "販売店の掲載", text: "", doc: 508 }] }],
    lines: [line("event", "R9700 の実測が出そろう", "2026-12-01", { event_id: 44, n_articles: 6 })] },
  { id: 91, name: "Strata", type: "software", since: "2026-11-25T00:00:00Z", quiet: false, n_conflicts: 0, conflicts: [], lines: [line("version", "Strata v0.2.19", "2026-11-30"), line("claim", "Inkling 2 Mini に対応した", "2026-11-30")] },
  { id: 88, name: "Qwen", type: "model", since: "2026-11-25T00:00:00Z", quiet: true, n_conflicts: 0, conflicts: [], lines: [] },
  { id: 150, name: "OpenCode", type: "software", since: "2026-11-25T00:00:00Z", quiet: true, n_conflicts: 0, conflicts: [], lines: [] },
] };
/** 札の記事 id → その札の見出し。記事の板は、開いた記事 id の見出しを出す（札と開く記事が同じ話題かを確かめるため。2026-12-02 見出しと内容がずれた不具合）。 */
const HEADLINE_OF = new Map(TODAY.fields.flatMap((f) => f.cards.map((c) => [c.article_id, c.headline] as const)));
export const ARTICLE = (id: number) => ({ ok: true, item: { id, title: id === 101 ? "llama.cpp adds UD-IQ4 quantization, fitting 30B-class models in 32 GB" : `Article ${id}`, title_ja: HEADLINE_OF.get(id) ?? "llama.cpp が新しい量子化 UD-IQ4 に対応、32GB で 30B 級が動く",
  url: "https://example.com/llama-ud-iq4", source: "GitHub ggml-org/llama.cpp", kind: "release", published_at: "2026-12-01T09:00:00Z", lang: "en",
  summary: "The release adds UD-IQ4 quantization and enables ROCm Flash Attention by default.", summary_ja: "新しい量子化 UD-IQ4 に対応し、ROCm の Flash Attention が既定で有効になった。32GB の GPU 1 枚で 30B 級のモデルが収まる。",
  gist: "32GB の GPU 1 枚で 30B 級が動くようになった。ROCm では約 20% 速い。", body: "UD-IQ4 quantization support has landed. ROCm Flash Attention is now enabled by default on RDNA4.\n\nBenchmarks on a single R9700 show 74 tok/s at Q4_K_M.", truncated: true,
  topics: ["llama.cpp", "量子化"], entities: [T(72, "llama.cpp", "software"), T(310, "UD-IQ4_XS", "tech"), T(120, "ROCm", "software"), T(121, "R9700", "product")],
  events: [{ id: 41, title: "llama.cpp の UD-IQ4 対応" }], claims: [{ id: 1, text: "ROCm の Flash Attention が既定で有効になった" }, { id: 2, text: "R9700 1 枚・Q4_K_M で 74 tok/s" }] } });
export const THING = (id: number) => ({ ok: true, thing: { id, name: id === 72 ? "llama.cpp" : `物 ${id}`, type: "software", status: "official", updated: "2026-12-01T09:00:00Z", source_count: 38,
  definition: "GGUF 形式のモデルを CPU と GPU で動かす推論の実装。量子化の方式とバックエンド（CUDA・ROCm・Vulkan・Metal）を広く持つ。", aliases: ["llama-cpp", "ggml-org/llama.cpp"],
  relations: [{ group: "使う", id: 311, name: "GGUF", type: "tech" }, { group: "使う", id: 120, name: "ROCm", type: "software" }, { group: "使われる", id: 91, name: "Strata", type: "software" }, { group: "仲間", id: 400, name: "vLLM", type: "software" }],
  facts: ["ROCm の Flash Attention が既定で有効になった", "UD-IQ4 の量子化を読める"], metrics: ["tok/s（R9700・Q4_K_M）: 74"], change_points: ["言及が前の週の 2.1 倍に増えた"], open_questions: [],
  timeline: [{ id: 101, title: "llama.cpp が新しい量子化 UD-IQ4 に対応", source: "GitHub", published_at: "2026-12-01T09:00:00Z" }, { id: 104, title: "ROCm 7.2 公開、RDNA4 の Flash Attention が高速化", source: "Phoronix", published_at: "2026-11-30T03:00:00Z" },
             { id: 105, title: "R9700 を 2 枚で並べたときの PCIe の帯域の影響", source: "level1techs", published_at: "2026-11-28T03:00:00Z" }] } });
export const SEARCH = { ok: true, sources: ["推論 PC", "研究用 Noesis"], rows: [
  { kind: "article", id: 101, title: "llama.cpp が新しい量子化 UD-IQ4 に対応、32GB で 30B 級が動く", source: "GitHub", date: "2026-12-01", point: "ROCm の Flash Attention が既定で有効になった", origin: "推論 PC", link: "", score: 0.92 },
  { kind: "thing", id: 72, title: "llama.cpp", source: "software", date: "2026-12-01", point: "記事 412 件", origin: "推論 PC", link: "", score: 0.9 },
  { kind: "event", id: 41, title: "llama.cpp の UD-IQ4 対応", source: "", date: "2026-12-01", point: "記事 6・出どころ 4", origin: "推論 PC", link: "", score: 0.8 },
  { kind: "article", id: 9001, title: "A survey of post-training quantization for LLM inference", source: "arXiv", date: "2026-11-20", point: "量子化の方式の比較", origin: "研究用 Noesis", link: "n-9", score: 0.7 },
] };

const TYPES = ["model", "software", "org", "person", "tech", "product", "game", "policy", "place", "other"], RELS = ["uses", "supports", "replaces", "competes", "part_of", "implements", "cites", "made_by", "develops", "co_occurs"];
const NAMES = ["llama.cpp", "Qwen", "ROCm", "Strata", "R9700", "GGUF", "OpenCode", "Claude Code", "Hugging Face", "AMD", "Gemma", "vLLM", "MLX", "Vulkan", "特許庁", "Codex", "Radiance", "Maya", "Inkling", "DeepSeek", "Anthropic", "OpenAI", "NVIDIA", "PyTorch"];
/** 本物と同じ大きさの地図（点 10,000・線 9,717・孤立 500・まとまり 60）。座標は Noesis の夜の配置に似せる（まとまりごとの塊・重要な点が中心・丸は重ならない間隔）。同じ入力は同じ結果。 */
export function buildMap(nNodes = 10000, nEdges = 9717, nIso = 500, nComm = 60) {
  let seed = 12345;
  const rnd = () => { seed = (seed * 1664525 + 1013904223) >>> 0; return seed / 4294967296; };
  const G = 2.399963229728653, sizes: number[] = [];
  let left = nNodes;
  for (let c = 0; c < nComm; c += 1) { const rest = nComm - 1 - c, s = rest === 0 ? left : Math.min(left - 20 * rest, Math.max(20, Math.round(left * 0.085))); sizes.push(s); left -= s; }
  const centers: { x: number; y: number; r: number }[] = [];
  sizes.forEach((s) => {
    const r = 23 * Math.sqrt(s) + 20;
    let c = { x: 0, y: 0 };
    if (centers.length) for (let t = 1; t < 6000; t += 1) { const rad = 30 * Math.sqrt(t), ang = t * G; c = { x: rad * Math.cos(ang), y: rad * Math.sin(ang) }; if (centers.every((p) => Math.hypot(p.x - c.x, p.y - c.y) >= p.r + r + 24)) break; }
    centers.push({ ...c, r });
  });
  const nodes: Record<string, unknown>[] = [], members: number[][] = [];
  let id = 1;
  sizes.forEach((s, c) => {
    const ids: number[] = [];
    for (let i = 0; i < s; i += 1) {
      const rad = 23 * Math.sqrt(i + 0.5), ang = i * G, x = centers[c].x + rad * Math.cos(ang), y = centers[c].y + rad * Math.sin(ang);
      const imp = Math.min(1, (0.9 / (1 + i * 0.35)) * (c < 8 ? 1 : 0.5) + rnd() * 0.01);
      nodes.push({ id, name: id <= NAMES.length ? NAMES[id - 1] : i === 0 ? `${NAMES[c % NAMES.length]} 周辺 ${c + 1}` : `物 ${id}`, type: TYPES[(id * 7 + c) % TYPES.length], article_count: Math.max(1, Math.round(400 * imp)), degree: 1 + Math.round(30 * imp), recent: i % 5,
        community: c + 1, x: Math.round(x * 10) / 10, y: Math.round(y * 10) / 10, importance: Math.round(imp * 1e4) / 1e4, mx: Math.round(x * 12) / 10, my: Math.round(y * 8) / 10, mimportance: Math.round(imp * 1e4) / 1e4 });
      ids.push(id); id += 1;
    }
    members.push(ids);
  });
  const edges: Record<string, unknown>[] = [];
  let e = 1;
  while (edges.length < nEdges) {
    const c = Math.floor(rnd() * rnd() * nComm), m = members[c], a = m[Math.floor(rnd() * rnd() * m.length)];
    const far = rnd() < 0.06, m2 = far ? members[Math.floor(rnd() * 8)] : m, b = m2[Math.floor(rnd() * rnd() * rnd() * m2.length)];
    if (a === b) continue;
    edges.push({ id: e, source: a, target: b, type: RELS[e % RELS.length], directed: e % 3 !== 0, confidence: 0.4 + (e % 6) / 10, status: "extracted", evidence_count: 1 + (e % 5), last_at: "2026-12-01T00:00:00Z" });
    e += 1;
  }
  const isolated = Array.from({ length: nIso }, (_, i) => ({ id: id + i, name: `孤立 ${i + 1}`, type: "other", article_count: 1, degree: 0, recent: 0, community: 0 }));
  return { nodes, edges, isolated, communities: sizes.map((s, c) => ({ id: c + 1, name: `まとまり ${c + 1}`, size: s, rep_id: members[c][0], top: [], shown: s })), truncated: false, limit: nNodes,
    layout: { version: 3, at: "2026-12-02T03:00:00Z", placed: nNodes }, totals: { with_relations: nNodes + 235, edges: nEdges + 204, shown_nodes: nNodes, shown_edges: nEdges } };
}


/** 話題のランキングの模擬（GET /news/noesis/ranking・events/{id}）。並べ方・分野・期間・offset に応じて並べ直す（本物の Noesis の式の簡略）。45 件ある。 */
export const RANK_FIELDS = [{ id: "ai", name: "AI", color: "#6ea8ff" }, { id: "hardware", name: "半導体とハード", color: "#fbbf24" }, { id: "politics", name: "政治と規制", color: "#f472b6" }, { id: "games", name: "ゲーム", color: "#34d399" }];
export const RANK_ROWS = Array.from({ length: 45 }, (_, i) => {
  const f = RANK_FIELDS[i % RANK_FIELDS.length];
  return { id: 1000 + i, rep_id: 2000 + i, title: i === 0 ? "OpenAI と Anthropic が共同声明、AI の安全性に関する新しい枠組みを発表した（長い題の折り返しの確認用に長くしてあります）" : `話題 ${i + 1}: ${f.name} の動き`,
    title_original: i % 3 === 0 ? `Topic ${i + 1} in ${f.id}` : "", summary: i % 2 === 0 ? "複数の媒体が同じ出来事を報じている。発表の内容と各社の反応、今後の見通しをまとめた記事が並んでいる。" : "",
    n_articles: 60 - i, n_sources: 40 - Math.floor(i / 2) - (i % 5), has_primary: i % 4 === 0, first_at: "2026-12-12T01:00:00Z", last_at: new Date(Date.now() - i * 3_600_000).toISOString(),
    url: `https://example.com/t${i}`, source: "Example News", field: f, entities: ["OpenAI"], n_24h: 30 - i, n_prev_24h: 2 };
});
function rankReply(url: URL, youCount = 12, interest = true) {
  const sort = url.searchParams.get("sort") ?? "size", field = url.searchParams.get("field") ?? "", days = Number(url.searchParams.get("days") ?? 7), offset = Number(url.searchParams.get("offset") ?? 0);
  let rows = RANK_ROWS.filter((r) => !field || r.field.id === field).filter((r) => days >= 7 || (Date.now() - Date.parse(r.last_at)) / 3_600_000 <= 24 * days);
  const by: Record<string, (a: (typeof RANK_ROWS)[number], b: (typeof RANK_ROWS)[number]) => number> = {
    size: (a, b) => b.n_articles - a.n_articles, sources: (a, b) => b.n_sources - a.n_sources || b.n_articles - a.n_articles,
    surge: (a, b) => (b.n_24h - b.n_prev_24h) - (a.n_24h - a.n_prev_24h), recent: (a, b) => Date.parse(b.last_at) - Date.parse(a.last_at) };
  rows = [...rows].sort(by[sort] ?? by.size);
  if (sort === "recommend") {      // 本物は「あなたに」（関心に近いものだけ・可変）＋「世の中の大きな話題」（重要度の上位 5）。模擬は AI の分野を「あなたに」にして why を付ける
    const you = [...rows].filter((r) => r.field.id === "ai").sort((a, b) => b.n_sources - a.n_sources).slice(0, youCount)
      .map((r) => ({ ...r, section: "you", why: `${r.n_sources} 社が報道・24 時間で +${r.n_24h}・関心: ローカル LLM の使い方` }));
    const big = [...rows].filter((r) => r.field.id !== "ai").sort((a, b) => b.n_sources - a.n_sources).slice(0, 5)
      .map((r) => ({ ...r, section: "big", why: `${r.n_sources} 社が報道・24 時間で +${r.n_24h}` }));
    return { ok: true, items: [...you, ...big], fields: RANK_FIELDS, sort, days, field, has_more: false, offset: 0, counts: { you: you.length, big: big.length },
      interest: { text: interest, reads: 0, negatives: 0, embedding: true } };
  }
  const items = rows.slice(offset, offset + 20).map((r) => (sort === "surge" ? r : { ...r, n_24h: null, n_prev_24h: null }));
  return { ok: true, items, fields: RANK_FIELDS, sort, days, field, has_more: rows.length > offset + 20, offset };
}
const EVENT_OF = (id: number) => ({ ok: true, event: { id, title: RANK_ROWS.find((r) => r.id === id)?.title ?? "出来事", summary: "複数の媒体が報じた出来事のまとめ。", n_articles: 3, n_sources: 3, first_at: "2026-12-12T01:00:00Z", last_at: "2026-12-13T01:00:00Z",
  articles: [101, 102, 103].map((a, i) => ({ id: a, title: `記事 ${i + 1}: ${HEADLINE_OF.get(a) ?? "見出し"}`, source: `媒体 ${i + 1}`, published_at: `2026-12-12T0${i + 1}:00:00Z`, url: "https://example.com/a", is_rep: i === 0, origin_label: "報道" })) } });

export async function mockNoesis(page: Page, mode: NoesisMode = "ok", opts: { conflictsSupported?: boolean; map?: unknown; you?: number; noInterest?: boolean } = {}) {
  const calls: string[] = [];
  const seen: unknown[] = [];
  const fail = { ok: false, reason: mode === "off" ? "not_linked" : "unreachable", message: mode === "off" ? "Noesis とつながっていません" : "Noesis に届きません" };
  const up = mode === "ok" || mode === "lagging";
  let map: unknown = null;
  await page.route(/\/api\/v1\/news\/noesis\/.*/, (route) => {
    const url = new URL(route.request().url()), path = url.pathname.replace(/^.*\/news\/noesis\//, "");
    calls.push(path);
    if (path === "status") return route.fulfill({ json: STATUS[mode] });
    if (!up) return route.fulfill({ json: fail });
    if (path === "today") return route.fulfill({ json: TODAY });
    if (path === "watch") return route.fulfill({ json: opts.conflictsSupported === false ? { ...WATCH, conflicts_supported: false, n_conflicts: 0, things: WATCH.things.map((t) => ({ ...t, conflicts: [], n_conflicts: 0 })) } : WATCH });
    if (path === "search") return route.fulfill({ json: SEARCH });
    if (path === "seen") { seen.push(...((route.request().postDataJSON()?.items ?? []) as unknown[])); return route.fulfill({ json: { ok: true, recorded: 1, skipped: 0 } }); }
    if (path === "ranking") return route.fulfill({ json: rankReply(url, opts.you ?? 12, !opts.noInterest) });
    const ev = path.match(/^events\/(\d+)$/);
    if (ev) return route.fulfill({ json: EVENT_OF(Number(ev[1])) });
    if (path === "map") { map ??= opts.map ?? buildMap(); return route.fulfill({ json: map, headers: { ETag: '"mock-1"' } }); }
    const m = path.match(/^(items|things)\/(\d+)$/);
    if (m) return route.fulfill({ json: m[1] === "items" ? ARTICLE(Number(m[2])) : THING(Number(m[2])) });
    return route.fulfill({ status: 404, json: { detail: "見つかりません" } });
  });
  return { calls, seen };
}
