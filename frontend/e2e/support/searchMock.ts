import type { Page, Route } from "@playwright/test";

/** Knowledge の「探す」が呼ぶ串刺し検索（GET /api/v1/search）の模擬。2026-12-04 に画面の検索を POST /knowledge/find から替えたので、
 *  検索を差し替える spec はここを使う。hits は 1 件ずつの短い形で渡し、API の約束の形（type・local_ref・origin・detail…）へ広げる。 */
export interface MockHit {
  ref: string; title: string; title_ja?: string; type?: string; excerpt?: string; exact?: boolean; protected?: boolean; date?: string; collection?: string;
  /** Noesis だけの結果は local を false にして noesis_ref を渡す */
  origin?: { local: boolean; noesis: boolean }; noesis_ref?: string; matched_fields?: string[]; kind?: string; detail?: Record<string, unknown>;
}
const TYPE_OF: Record<string, string> = { patents: "patent", standards: "standard", news: "news", general: "general" };

export function searchItem(h: MockHit) {
  const origin = h.origin ?? { local: true, noesis: false };
  return {
    type: h.type ?? TYPE_OF[h.ref.split(":")[0]] ?? "general", kind: h.kind ?? h.type ?? TYPE_OF[h.ref.split(":")[0]] ?? "general", ref: h.ref, local_ref: origin.local ? h.ref : "", noesis_ref: h.noesis_ref ?? "",
    title: h.title, title_ja: h.title_ja ?? "", excerpt: h.excerpt ?? "", excerpt_marks: [], collection: h.collection ?? "", sensitivity: h.protected ? "confidential" : "public",
    matched_fields: h.matched_fields ?? [], locator: {}, date: h.date ?? "", exact: Boolean(h.exact), protected: Boolean(h.protected),
    origin: { ...origin, acquired_from: "" }, detail: h.detail ?? {},
  };
}

export interface SearchCall { q: string; types: string; page: number }
/** hits: 固定の一覧か、問いごとに決める関数。types（種類の指定）は関数の側で絞る。per は 1 ページの件数（続きの読み込みを見るとき）。 */
export async function mockSearch(page: Page, hits: MockHit[] | ((call: SearchCall) => MockHit[]),
  opts: { noesis?: string; notes?: string[]; per?: number; before?: (route: Route, call: SearchCall) => Promise<boolean> | boolean } = {}) {
  const calls: SearchCall[] = [];
  await page.route(/\/api\/v1\/search\?/, async (route) => {
    const url = new URL(route.request().url());
    const call = { q: url.searchParams.get("q") ?? "", types: url.searchParams.get("types") ?? "", page: Number(url.searchParams.get("page") || 1) };
    calls.push(call);
    if (opts.before && await opts.before(route, call)) return;
    const want = call.types ? call.types.split(",") : [];
    const all = (typeof hits === "function" ? hits(call) : hits).map(searchItem).filter((i) => !want.length || want.includes(i.type));
    const per = opts.per ?? 20;
    const items = all.slice(url.searchParams.get("cumulative") === "true" ? 0 : (call.page - 1) * per, call.page * per);   // cumulative: 先頭からこのページの終わりまで
    const types: Record<string, number> = {};
    for (const i of all) types[i.type] = (types[i.type] ?? 0) + 1;
    await route.fulfill({ json: {
      items, related: [], total: all.length, page: call.page, per_page: per, pages: Math.max(1, Math.ceil(all.length / per)), more: call.page * per < all.length,
      facets: { types }, took_ms: 12, notes: opts.notes ?? [], query: { q: call.q, noesis: opts.noesis ?? "not_linked", noesis_used: opts.noesis === "used" },
    } });
  });
  return calls;
}
