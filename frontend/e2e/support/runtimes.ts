import { test, type Page } from "@playwright/test";

/** この OS の目録に無い・使えないランタイムの画面は飛ばす（Linux だけの Radiance、Mac で使えない Maya など）。
 * ログインの後、page.route で目録を差し替える前に呼ぶ（page.request は差し替えを通らない）。 */
export async function requireRuntime(page: Page, id: string): Promise<void> {
  const response = await page.request.get("/api/v1/models/catalog");
  if (!response.ok()) throw new Error(`モデルの目録を読めません（HTTP ${response.status()}）`);
  const { runtimes } = await response.json() as { runtimes: { id: string; unavailable?: string }[] };
  const row = runtimes.find((item) => item.id === id);
  test.skip(!row || Boolean(row.unavailable), `${id} はこの OS では使えない: ${row?.unavailable ?? "目録に無い"}`);
}
