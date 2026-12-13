/** Patent と Knowledge の画面を「中身のある状態」で確かめるための模擬のデータ（架空の発明・架空の公報）。
 *
 *  目的: 検証用インスタンスにはローカルのモデルも公報も無く、期限は記録した日から数えるので、
 *  「期限が迫った案件」「超過した案件」「判定済みのクレームチャート」「承認済みの知識」を本物の API だけでは並べられない。
 *  画面の形（期限の見落としにくさ・対応表・3 段の流れ）を確かめる spec は、ここの応答へ差し替える。
 *  形の出どころ: backend/app/patents/router.py・domain.py、backend/app/knowledge/essence.py・cross.py。
 *  実在の発明・未公開のデータは入れない。 */
import type { Page, Route } from "@playwright/test";
import { searchItem } from "../support/searchMock";

export const KINDS = {
  problem: "課題", cause: "原因", principle: "原理", mechanism: "作用機構",
  implementation: "実装", effect: "効果", constraint: "制約", application: "応用",
};

// 期限の日付は「今日から days_left 日後」で作る（固定の日付だと、日が進むと今日の位置がずれて時系列の試験が落ちる。2026-12-13 に落ちた）
const dueIn = (days: number) => { const d = new Date(); d.setDate(d.getDate() + days); return d.toISOString().slice(0, 10); };
const deadline = (key: string, label: string, _due: string, basis: string, days_left: number) => ({ key, label, due: dueIn(days_left), basis, days_left });
const D_OA = deadline("oa_response", "拒絶理由通知への応答期限（発送日から60日）", "2026-12-08", "特許法50条・審査基準", 9);
const D_EXAM_OVER = deadline("exam_request", "審査請求期限（出願日から3年）", "2026-11-26", "特許法48条の3", -3);
const D_PCT = deadline("pct", "PCT/パリ優先での外国出願期限（優先日から12か月）", "2027-03-29", "パリ条約4条C", 120);
const D_PUB = deadline("publication", "出願公開の予定（優先日/出願日から18か月）", "2027-09-29", "特許法64条", 304);
const D_ANNUITY = deadline("annuity", "第4年分の特許料納付期限（目安）", "2028-04-02", "特許法108条2項（前年以前に納付。正確な期限は特許庁の通知で確認）", 490);

const summary = (id: number, title: string, stage: string, stage_label: string, next_deadline: ReturnType<typeof deadline> | null) =>
  ({ id, title, stage, stage_label, created: 1790000000 + id, updated: 1795000000 + id, next_deadline });

export const CASES = [
  summary(101, "低損失ゲート駆動インバータ", "office_action", "拒絶理由対応", D_OA),
  summary(102, "冷却ファンの段階制御", "exam_request", "審査請求（3年以内）", D_EXAM_OVER),
  summary(103, "振動抑制の質量再配分機構", "prior_art", "先行技術調査", null),
  summary(104, "コモンモード雑音の低減回路", "filing", "出願", D_PCT),
  summary(105, "温度の上がり方に応じて回転数の変え方を切り替える電源装置の冷却制御方法およびその制御プログラム", "disclosure", "発明発掘・記録", null),
];

const CLAIM_TEXT = "【請求項１】\nスイッチング素子と、前記スイッチング素子のゲートを駆動する制御部と、前記スイッチング素子の温度を検知する検知部と、を備えるインバータ。\n【請求項２】\n前記制御部は、検知した温度に応じてゲート抵抗を切り替える、請求項１に記載のインバータ。";

export const CASE_DETAIL = {
  ...CASES[0],
  data: {
    field: "電力変換装置（インバータ）のゲート駆動",
    problem: "高速に切り替えるとスイッチング損失とノイズが増える。",
    solution: "素子の温度に応じてゲート抵抗を切り替え、損失とノイズの釣り合いを取る。",
    effect: "損失を抑えつつ、放射ノイズの規格に収まる。",
    embodiment: "",
    hearing: "インバータの損失を減らしたい。ゲートの駆動を温度で変える工夫をした。",
    foreign_resident: false,
  },
  events: [
    { id: 1, kind: "filing", date: "2026-03-29", note: "" },
    { id: 2, kind: "exam_request", date: "2026-06-10", note: "早期審査" },
    { id: 3, kind: "oa_dispatch", date: "2026-10-09", note: "進歩性（29条2項）" },
  ],
  claims: [
    { id: 12, version: 2, text: CLAIM_TEXT, note: "", created: 1794000000 },
    { id: 11, version: 1, text: "【請求項１】\nスイッチング素子と、制御部と、を備えるインバータ。", note: "", created: 1791000000 },
  ],
  refs: [
    { id: 1, doc_ref: "patents:1", ref: "特開2024-012345 ゲート駆動回路", category: "X", relevance: "温度に応じてゲート抵抗を切り替える構成を開示。", note: "" },
    { id: 2, doc_ref: "patents:2", ref: "US 2023/0123456 A1 Gate driver", category: "Y", relevance: "温度検知部の配置。", note: "" },
    { id: 3, doc_ref: "", ref: "特開2019-555555", category: "A", relevance: "", note: "" },
  ],
  assists: [
    { id: 5, task: "oa_response", label: "拒絶理由への応答案", status: "succeeded", error: "", basis: "model_inference", review_status: "unreviewed", job_id: "j5", created: 1795000000,
      answer: "## 拒絶理由の要点\n\n- 引用文献 1 は温度に応じた切り替えを開示。\n- 相違点は **検知部の位置**。\n\n最終の判断は弁理士に確認してください。",
      evidence: [{ doc_ref: "patents:1", title: "特開2024-012345 ゲート駆動回路", collection: "patents" }] },
    { id: 4, task: "novelty", label: "新規性チェック", status: "failed", error: "ローカルのモデルが途中で止まりました。もう一度実行してください。", basis: "model_inference", review_status: "unreviewed", job_id: "j4", created: 1794900000, answer: "", evidence: [] },
  ],
  deadlines: [D_OA, D_PCT, D_PUB, D_ANNUITY],
  stage_info: { id: "office_action", label: "拒絶理由対応", goal: "意見書・手続補正書（応答期間内）", ai: ["oa_response"] },
  claim_elements: [
    { no: 1, text: "", elements: [
      { label: "A", text: "スイッチング素子と、" },
      { label: "B", text: "前記スイッチング素子のゲートを駆動する制御部と、" },
      { label: "C", text: "前記スイッチング素子の温度を検知する検知部と、" },
      { label: "結び", text: "を備えるインバータ。" },
    ] },
    { no: 2, text: "", elements: [
      { label: "A", text: "前記制御部は、検知した温度に応じてゲート抵抗を切り替える、" },
      { label: "結び", text: "請求項１に記載のインバータ。" },
    ] },
  ],
};

const row = (label: string, element: string, verdict: string, quote: string, where: string, reason: string, extra: Record<string, unknown> = {}) => ({
  label, element, model_verdict: verdict, verdict, quote, where, reason, quote_verified: Boolean(quote), flag: "", human_verdict: "", human_note: "", ...extra,
});
export const CHARTS = [
  { id: 1, claim_no: 1, claim_version: 2, doc_ref: "patents:1", doc_title: "特開2024-012345 ゲート駆動回路", status: "succeeded",
    context_mode: "full", error: "", review_status: "unreviewed", basis: "model_inference", created: 1795000100,
    rows: [
      row("A", "スイッチング素子と、", "○", "スイッチング素子は窒化ガリウムで構成され", "【0010】", "スイッチング素子の記載がある。"),
      row("B", "前記スイッチング素子のゲートを駆動する制御部と、", "○", "制御部はゲート抵抗を切り替えて駆動する", "【0014】", "制御部の記載がある。",
        { verdict: "?", quote_verified: false, flag: "引用が原文に見つからないため「?」にしました" }),
      row("C", "前記スイッチング素子の温度を検知する検知部と、", "△", "素子の近くに感温素子を置いてもよい", "【0021】", "示唆にとどまる。"),
    ] },
  { id: 2, claim_no: 1, claim_version: 2, doc_ref: "patents:2", doc_title: "US 2023/0123456 A1 Gate driver", status: "succeeded",
    context_mode: "outline", error: "", review_status: "checked", basis: "model_inference", created: 1795000200,
    rows: [
      row("A", "スイッチング素子と、", "○", "a switching element", "[0008]", "記載がある。"),
      row("B", "前記スイッチング素子のゲートを駆動する制御部と、", "×", "", "", "制御部の記載は無い。", { human_verdict: "△", human_note: "図 3 に駆動回路" }),
      row("C", "前記スイッチング素子の温度を検知する検知部と、", "×", "", "", "検知部の記載は無い。"),
    ] },
];

export const WATCHES = {
  watches: [{ id: 1, source: "openalex", source_label: "OpenAlex（論文）", query: "gate driver temperature switching loss", interval_hours: 168,
    enabled: true, approved_public: true, last_run: 1795000000, last_status: "ok" }],
  hits: [
    { id: 9001, watch_id: 1, doc_ref: "patents:901", title: "インバータのコモンモード雑音を抑える回路", score: 0.82, status: "new", created: 1795000000 },
    { id: 9002, watch_id: 1, doc_ref: "patents:902", title: "Temperature-adaptive gate resistance for wide-bandgap inverters with an extremely long title that must be cut", score: 0.77, status: "new", created: 1794990000 },
    { id: 9004, watch_id: 1, doc_ref: "patents:904", title: "モータ駆動装置", score: 0.6, status: "registered", created: 1794800000 },
  ],
};

export const SIMILAR = {
  query: "スイッチング素子 ゲート 温度 検知",
  results: [
    { ref: "patents:1", title: "特開2024-012345 ゲート駆動回路", score: 0.91, snippet: "素子の温度に応じてゲート抵抗を切り替える。", applicants: ["パワー電機株式会社"], ipc: ["H02M 1/08", "H03K 17/16"], date: "2024-01-25", registered: true },
    { ref: "patents:3", title: "特開2022-777777 電力変換装置", score: 0.74, snippet: "感温素子の出力で駆動の速さを変える。", applicants: ["東邦インバータ工業", "北辰電子"], ipc: ["H02M 7/48"], date: "2022-05-12", registered: false },
    { ref: "patents:4", title: "WO 2021/111111 Power converter", score: 0.62, snippet: "A temperature sensor near the switching device.", applicants: ["Northwind Power Systems Inc."], ipc: ["H02M 1/32"], date: "2021-06-03", registered: false },
  ],
};

// ---- Knowledge（資料 → 知識 → アイデア） ----
export const DOC_TEXT = "【発明の名称】ゲート駆動回路\n【課題】高速に切り替えるとスイッチング損失とノイズが増える。\n【解決手段】素子の温度が上がったらゲート抵抗を小さくして速く切り替え、低いときは大きくしてノイズを抑える。\n【効果】損失を抑えつつ放射ノイズの規格に収まる。";
const span = (quote: string) => ({ start: DOC_TEXT.indexOf(quote), end: DOC_TEXT.indexOf(quote) + quote.length });
const item = (kind: string, summaryText: string, quote: string, decision: string | null) => ({
  kind, summary: summaryText, quote, ...span(quote), basis: "model_inference",
  review_status: decision ?? "unreviewed",
  review: decision ? { decision, note: "", reviewer: "e2e-admin", at: 1795000000, stale: false } : null,
});
export const FOUND = {
  results: [
    { ref: "patents:1", title: "特開2024-012345 ゲート駆動回路", collection: "patents", relation: "match", via: "", sensitivity: "public",
      passages: [{ text: "素子の温度が上がったらゲート抵抗を小さくして速く切り替え、低いときは大きくしてノイズを抑える。", locator: {} }] },
    { ref: "patents:2", title: "US 2023/0123456 A1 Gate driver", collection: "patents", relation: "cites", via: "", sensitivity: "public",
      passages: [{ text: "A switching element and a temperature sensor placed near the element.", locator: {} }] },
    { ref: "general:7", title: "パワー半導体の熱設計の手引き", collection: "handbook", relation: "match", via: "", sensitivity: "confidential", passages: [] },
  ],
};
export const DOCUMENT = {
  ref: "patents:1", title: "特開2024-012345 ゲート駆動回路", collection: "patents", collection_kind: "patents", source: "", url: "",
  sensitivity: "public", basis: "", ai_use: "allowed", text: DOC_TEXT, text_truncated: false, chunk_count: 1,
  meta: { biblio: { applicants: ["パワー電機株式会社"], ipc: ["H02M 1/08"], filing_date: "2022-07-01", publication_date: "2024-01-25", claims_count: 6, country: "JP", kind: "A", source: "manual" } },
  identifiers: [], references: [], assets: [], annotations: [], analysis_kinds: {}, related: [],
};
export const ESSENCES = {
  kinds: KINDS,
  essences: [{
    id: 11, doc_id: 1, source_revision: "rev-1", dropped: 0, status: "succeeded", error: "", job_id: "", created: 1794000000, updated: 1795000000,
    basis: "model_inference", stale: false, shard: "patents",
    items: [
      item("problem", "速く切り替えると損失とノイズが増える", "高速に切り替えるとスイッチング損失とノイズが増える。", "approved"),
      item("principle", "温度でゲート抵抗を切り替える", "素子の温度が上がったらゲート抵抗を小さくして速く切り替え", "approved"),
      item("effect", "損失とノイズの両立", "損失を抑えつつ放射ノイズの規格に収まる。", null),
    ],
  }],
};
const cross = (essence_ref: string, item_index: number, doc_ref: string, doc_title: string, kind: string, summaryText: string, quote: string) =>
  ({ essence_ref, item_index, doc_ref, doc_title, kind, summary: summaryText, quote, reviewed_at: 1795000000 });
export const CROSS = {
  kinds: KINDS, next_cursor: null, limit: 50,
  items: [
    cross("patents:11", 0, "patents:1", "特開2024-012345 ゲート駆動回路", "problem", "速く切り替えると損失とノイズが増える", "高速に切り替えるとスイッチング損失とノイズが増える。"),
    cross("patents:11", 1, "patents:1", "特開2024-012345 ゲート駆動回路", "principle", "温度でゲート抵抗を切り替える", "素子の温度が上がったらゲート抵抗を小さくして速く切り替え"),
    cross("patents:12", 0, "patents:2", "US 2023/0123456 A1 Gate driver", "implementation", "感温素子を素子の近くに置く", "a temperature sensor placed near the element"),
    cross("general:21", 0, "general:7", "パワー半導体の熱設計の手引き", "constraint", "接合温度の上限を超えない範囲で使う", "接合温度の上限を超えないこと"),
  ],
};

const json = (body: unknown) => (route: Route) => route.fulfill({ json: body });
/** GET だけ差し替える（保存などの書き込みは本物へ通す）。 */
const onGet = (body: unknown) => (route: Route) => (route.request().method() === "GET" ? route.fulfill({ json: body }) : route.continue());

/** Patent の一覧・案件 101・判定・ウォッチ・近い公報を模擬へ差し替える。 */
export async function mockPatents(page: Page, cases: unknown[] = CASES) {
  await page.route(/\/api\/v1\/patents\/cases$/, onGet(cases));
  await page.route(/\/api\/v1\/patents\/cases\/101$/, onGet(CASE_DETAIL));
  await page.route(/\/api\/v1\/patents\/cases\/101\/charts$/, onGet({ charts: CHARTS }));
  await page.route(/\/api\/v1\/patents\/cases\/101\/watches$/, onGet(WATCHES));
  await page.route(/\/api\/v1\/patents\/cases\/101\/similar$/, onGet(SIMILAR));
}

/** Knowledge の検索・文献・知識エッセンス・横断検索を模擬へ差し替える。 */
export async function mockKnowledge(page: Page) {
  // 資料の検索は串刺し検索 GET /api/v1/search（手元だけ）。FOUND を約束の形へ広げて返す
  await page.route(/\/api\/v1\/search\?/, (route) => route.fulfill({ json: {
    items: FOUND.results.map((d) => ({ ...searchItem({ ref: d.ref, title: d.title, excerpt: d.passages[0]?.text, protected: d.sensitivity !== "public", collection: d.collection }), relation: d.relation })),
    related: [], total: FOUND.results.length, page: 1, pages: 1, more: false, facets: { types: {} }, took_ms: 1, notes: [], query: { noesis: "not_linked", noesis_used: false },
  } }));
  await page.route("**/api/v1/knowledge/essences/search", json(CROSS));
  await page.route("**/api/v1/knowledge/documents/**", (route) => {
    const path = new URL(route.request().url()).pathname;
    if (route.request().method() !== "GET") return route.continue();
    if (path.endsWith("/essences")) return route.fulfill({ json: ESSENCES });
    if (path.endsWith("/links")) return route.fulfill({ json: { links: [] } });
    if (path.includes("/map")) return route.fulfill({ json: { nodes: [], edges: [], hops: 1, truncated: false, limits: { nodes: 61, edges: 60 }, kinds: KINDS, relations: {} } });
    const ref = decodeURIComponent(path.split("/documents/")[1] ?? "");
    const found = FOUND.results.find((d) => d.ref === ref);
    return route.fulfill({ json: { ...DOCUMENT, ref: ref || DOCUMENT.ref, title: found?.title ?? DOCUMENT.title } });
  });
}
