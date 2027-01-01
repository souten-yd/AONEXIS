/** 目的: 会話の削除確認で会話原本と別管理資料・開発コピーを区別する。
 * 評価: 日英・320/1280px・通常/鍵付き/開発の合成会話を表示し、取消で削除要求が出ないことを確認する。実際の削除は行わない。
 * 対象: feature:assistant
 * 根拠: 2027-01-01 v0.475 #1290 添付全文コピーの保持確認。会話削除時の説明が別管理の資料の実態と一致しなかった。
 */
import { expect, test } from "@playwright/test";
import { establishSession, hasSession } from "./support/session";
import { Desk } from "./support/desk";

const cases = [
  {id:"normal", title:"Synthetic normal", confidential:false, code:false},
  {id:"locked", title:"Synthetic locked", confidential:true, code:false},
  {id:"code", title:"Synthetic development", confidential:false, code:true},
];
for (const locale of ["ja-JP", "en-US"]) {
  test.describe(locale, () => {
    test.use({locale});
    for (const width of [320, 1280]) {
      test(`retention copy and cancellation ${locale} ${width}px`, async ({page, context}, info) => {
        test.skip(!hasSession(), "E2E credentials required");
        await page.setViewportSize({width, height: 700});
        await establishSession(page, context);
        const ja = locale === "ja-JP";
        let deletes = 0;
        page.on("request", req => { if (req.method() === "DELETE") deletes++; });
        await page.route(/\/api\/v1\/chat\/conversations(?:\?archived=true)?$/, route => route.fulfill({
          json: route.request().url().endsWith("archived=true") ? [] : cases.map(c => ({...c, updated_at:"2026-12-31T00:00:00Z"}))
        }));
        // No DELETE is forwarded, even if a UI regression attempts one; test fails on request count.
        await page.route(/\/api\/v1\/chat\/conversations\/(normal|locked|code)$/, route =>
          route.request().method() === "DELETE" ? route.fulfill({status:409, json:{detail:"Fixture retained"}}) : route.fallback());
        await page.route(/\/api\/v1\/chat\/conversations\/(normal|locked|code)\/messages$/, route => {
          const c = cases.find(c => route.request().url().includes(`/${c.id}/messages`))!;
          const msg = (id:string, role:string, meta:object) => ({id, role, content:role==="user"?"Synthetic question":"Synthetic response", status:"completed", thinking:"", job_id:null, model:"", error:"", meta, created_at:"2026-12-31T00:00:00Z"});
          return route.fulfill({json:{conversation:c, messages:[msg("u", "user", {mode_choice:c.code?"code":"chat"}), msg("a", "assistant", c.code ? {mode:"code",project_path:"/CodeDEV/synthetic"} : {mode:"chat"})]}});
        });
        await page.route(/\/api\/v1\/chat\/conversations\/(normal|locked|code)\/queue$/, route => route.fulfill({json:{items:[], generating_message_id:null,held:false}}));
        await page.route(/\/api\/v1\/opencode\/projects$/, route => route.fulfill({json:{root:"/CodeDEV",projects:[{name:"synthetic",path:"/CodeDEV/synthetic",git:false}]}}));
        await page.route(/\/api\/v1\/meta$/, async route => {
          const response=await route.fetch(); const meta=await response.json();
          meta.enabled_features=[...(meta.enabled_features??[]),"opencode-v2"];
          return route.fulfill({response,json:meta});
        });
        await page.route(/\/api\/v1\/chat\/conversations\/code\/attachments$/, route => route.fulfill({status:201,json:{kind:"document",id:"0123456789abcdef.text",name:"synthetic.txt"}}));
        for (const c of cases) {
          await page.goto(`/assistant?conversation=${c.id}`);
          await expect(page.getByText("Synthetic response",{exact:true})).toBeVisible();
          if (c.confidential) await expect(page.getByText(/鍵つき（ローカル LLM だけ）/)).toBeVisible();
          if (c.code) {
            await expect(page.getByLabel("作業フォルダ（OpenCode のプロジェクト）")).toBeVisible();
            await page.locator('input[type="file"]').setInputFiles({name:"synthetic.txt",mimeType:"text/plain",buffer:Buffer.from("Synthetic content")});
            await expect(page.getByText(ja ? /コピーされたファイルは会話を削除しても残ります/ : /Copies are not deleted when this conversation is deleted/)).toBeVisible();
          }
          if (width < 1024) await page.locator("[data-assistant-history-button]").click();
          const row = page.locator(`[data-history-row="${c.id}"]`).filter({visible:true});
          await row.getByRole("button",{name:`「${c.title}」の操作`}).click();
          await page.getByRole("menuitem",{name:"削除",exact:true}).click();
          const modal=page.getByRole("alertdialog",{name:ja?"会話を削除":"Delete conversation"});
          await expect(modal).toBeVisible();
          await expect(modal).toContainText(c.title);
          await expect(modal).toContainText(ja ? /Knowledge の検索用資料.*開発プロジェクト.*この操作では削除されません/ : /Knowledge search materials.*files copied into development projects.*not deleted by this action/);
          const checkbox=modal.getByRole("checkbox");
          await expect(checkbox).not.toBeChecked();
          await checkbox.check();
          const box=(await modal.boundingBox())!;
          expect(box.x).toBeGreaterThanOrEqual(0); expect(box.x+box.width).toBeLessThanOrEqual(width+1);
          await modal.screenshot({path:info.outputPath(`${c.id}.png`)});
          await modal.getByRole("button",{name:ja?"キャンセル":"Cancel",exact:true}).click();
          await expect(modal).toBeHidden();
          expect(deletes).toBe(0);
        }
      });
    }
  });
}

// v0.477: 2 台の正規会話一覧を既存 Desk で模擬。相手にも手元にも削除の頼みを出さず、双方の行を保つ。
test("retention cancellation leaves both mock machines unchanged", async ({page, context}) => {
  test.skip(!hasSession(), "E2E credentials required");
  await page.setViewportSize({width:1280,height:800});
  await establishSession(page, context);
  const desk = new Desk();
  await desk.install(page);
  await page.goto("/assistant");
  const list=page.locator("[data-assistant-history-sidebar]");
  await expect(list.locator("[data-history-row]")).toHaveCount(3);
  const ja = await page.evaluate(() => navigator.language.toLowerCase().startsWith("ja"));
  for (const row of [
    list.locator('[data-machine="pc"][data-history-row="aaaaaaaaaaaaaaaa"]'),
    list.locator('[data-history-row="aaaaaaaaaaaaaaaa"]:not([data-machine])'),
  ]) {
    await row.getByRole("button",{name:/の操作/}).click();
    await page.getByRole("menuitem",{name:"削除",exact:true}).click();
    const modal=page.getByRole("alertdialog",{name:ja?"会話を削除":"Delete conversation"});
    await expect(modal).toContainText(ja ? /この操作では削除されません/ : /not deleted by this action/);
    await modal.getByRole("button",{name:ja?"キャンセル":"Cancel",exact:true}).click();
    await expect(modal).toBeHidden();
    await expect(list.locator("[data-history-row]")).toHaveCount(3);
  }
  expect(desk.log.filter(c=>c.method==="DELETE")).toEqual([]);
  expect(desk.writes("pc")).toEqual([]);
  expect(desk.writes("")).toEqual([]);
});
