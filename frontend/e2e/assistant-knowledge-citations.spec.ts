/** 目的: 完了したAI返信のKnowledge文献を実際の番号・一覧・復元から参照する。
 * 対象: file:frontend/src/features/workflows/ChatMessage.tsx
 */
import { expect, test } from "@playwright/test";
import { establishSession, hasSession } from "./support/session";

const cid = "ace0000000000123";
const live = "ace0000000000124";
const d1 = { reference_id:"D1", kind:"document", source:"Knowledge", title:"合成公開資料", excerpt:"試験用公開抜粋", url:"" };
const d2 = { reference_id:"D2", kind:"document", source:"Knowledge", title:"合成守る資料", excerpt:"試験用保護目次", url:"", protected_doc:true };
const d3 = { ...d1, reference_id:"D3", title:"同じ返信内の第三資料" };
const r = { reference_id:"R1", title:"合成 Web", source:"Web", url:"https://example.invalid/" };
const claim = "公開データです。[D1] 保護データです。[D2] Webです。[R1] 未知の資料は [D77]。 [2] は数字のまま。混在する印 [D1,R1,3] では 3 は未確定。";

test("completed Knowledge D citations are owner reply scoped; Web R and unknown text stay separate", async ({ page, context }) => {
  test.skip(!hasSession(), "E2E credentials required");
  await page.setViewportSize({width:390,height:820});
  await establishSession(page,context);
  await page.addInitScript(id=>localStorage.setItem("cd-chat-conversation",id),cid);
  const outside: string[] = [];
  const origin = new URL(page.url()).origin;
  await page.route("**/*", route=>{
    const url = new URL(route.request().url());
    if (url.origin === origin || url.protocol === "blob:") return route.fallback();
    outside.push(url.href);return route.abort();
  });
  const openedDocuments: string[] = [];
  await page.route("**/api/v1/knowledge/documents/**",route=>{
    openedDocuments.push(route.request().url());return route.abort();
  });
  let completed = false;
  await page.route(`**/api/v1/chat/conversations/${cid}/messages`,route=>{
    const base = {role:"assistant",status:"completed",thinking:"",job_id:null,error:"",created_at:"2026-12-15T00:00:00Z"};
    return route.fulfill({json:{conversation:{id:cid,title:"Knowledge citation fixture",confidential:true},messages:[
      {...base,id:live,status:completed?"completed":"generating",content:completed?claim:"",
        job_id:completed?null:"fixture-job",meta:completed?{sources:[r],knowledge_sources:[d1,d2,d3],auto_confidential:"守る資料のためローカル限定"}:{sources:[r]}},
      {...base,id:"ace0000000000125",content:"出典を本文に書かなかった返答。",meta:{knowledge_sources:[{...d1,title:"検索済み・本文に番号なし"}]}},
      {...base,id:"ace0000000000126",content:"古い曖昧な印 [D1] は保持。",meta:{tools:[{name:"search_knowledge",sources:[d1]}]}},
      {...base,id:"ace0000000000127",status:"canceled",content:"停止された印 [D2]。",meta:{knowledge_sources:[{...d2,title:"停止資料は表示しない"}]}},
    ]}});
  });
  await page.routeWebSocket(`**/chat/messages/${live}/stream`,ws=>{
    ws.send(JSON.stringify({type:"auto_confidential",notice:"守る資料のためローカル限定"}));
    ws.send(JSON.stringify({type:"snapshot",content:claim,thinking:""}));
    ws.send(JSON.stringify({type:"done",status:"succeeded",reply_completed:true,knowledge_sources:[d1,d2,d3],conversation_id:cid}));
    completed=true;
  });
  await page.goto("/assistant");
  const d2mark = page.getByRole("button",{name:"出典 D2",exact:true});
  await expect(d2mark).toHaveCount(1);
  await expect(page.getByRole("button",{name:"出典 D1",exact:true})).toHaveCount(1);
  await expect(page.getByRole("button",{name:"出典 D77",exact:true})).toHaveCount(0);
  await expect(page.getByRole("button",{name:"出典 2",exact:true})).toHaveCount(0);
  await expect(page.getByRole("button",{name:"出典 R1",exact:true})).toHaveCount(1);
  await expect(page.getByRole("button",{name:"出典 D1, R1",exact:true})).toHaveCount(1);
  await expect(page.getByRole("button",{name:/出典 .*D3/})).toHaveCount(0);
  await expect(page.locator("p").filter({has:page.getByRole("button",{name:"出典 D1, R1",exact:true})}))
    .toContainText("[3] では 3 は未確定。");
  await expect(page.getByText("停止資料は表示しない")).toHaveCount(0);
  await d2mark.click();
  const card = page.getByTestId("cite-card");
  await expect(card.getByText("合成守る資料")).toBeVisible();
  await expect(card.getByText("試験用保護目次")).toBeVisible();
  await expect(card.getByText("守る資料",{exact:true})).toBeVisible();
  await expect(page.getByTestId("cite-go")).toHaveCount(0);
  await page.getByTestId("cite-list").click();
  const currentList=page.locator(`[data-cite-list="${live}"]`);
  await expect(currentList.locator('[data-cite-id="D2"]')).toBeVisible();
  await currentList.getByRole("button",{name:"合成公開資料"}).click();
  await expect(card.getByText("試験用公開抜粋")).toBeVisible();
  // Explicit reload proves the same links are rebound only from the persisted completed reply.
  await page.reload();
  await d2mark.click();
  await expect(card.getByText("合成守る資料")).toBeVisible();
  await page.getByTestId("cite-list").click();
  const uncited = page.locator('[data-cite-list="ace0000000000125"]');
  await uncited.locator("summary").click();
  await expect(uncited.getByRole("button",{name:"検索済み・本文に番号なし"})).toBeVisible();
  expect(openedDocuments).toEqual([]);
  expect(outside).toEqual([]);
});
