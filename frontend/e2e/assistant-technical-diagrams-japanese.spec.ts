// Purpose: completed locked replies with Japanese node labels render on mobile, unsafe lookalikes stay code.
// Basis: a 15-node diagram containing fullwidth slashes fell back to code on the user's iPhone.
import {expect, test} from "@playwright/test";
import {flowRenderSource} from "../src/features/workflows/technicalDiagrams/syntax";

const flow = [
  'flowchart TB',
  'CLK["入力クロック"] --> ATU["タイマ"]',
  'ATU --> A["Timer A"]', 'ATU --> B["Timer B"]',
  'ATU --> C["Timer C<br>コンペアマッチ／周期生成"]',
  'ATU --> D["Timer D"]', 'ATU --> E["Timer E"]',
  'ATU --> F["Timer F<br>エッジ間隔／回転数"]',
  'A --> CNT["カウンタ"]', 'B --> CNT',
  'C --> COMP["比較"]', 'D --> CAP["入力キャプチャ"]',
  'E --> OUT["外部 PWM 出力／モータ・インバータ・バルブ制御"]',
  'F --> CAP', 'CNT --> IRQ["割り込み"]', 'COMP --> DMA["転送"]',
  'CAP --> CPU["CPU"]', 'OUT --> CPU',
].join("\n");
const negative = [
  flow.replace("入力クロック", "ｈｔｔｐｓ：／／example.com"),
  flow.replace("入力クロック", "外部<script>"),
  flow.replace("入力クロック", "外部<br onclick=alert()>"),
  flow.replace("入力クロック", "外部&#60;"),
];

test("Japanese graph input retains glyphs and blocks unsafe labels", () => {
  expect(flowRenderSource(flow)).toContain("コンペアマッチ／周期生成");
  for (const bad of negative) expect(flowRenderSource(bad)).toBeNull();
});

test("completed confidential Japanese flow and unsupported fences on mobile", async ({page}) => {
  const id = "9abc1234abcd1234";
  const fence = (source: string, info = "mermaid") => ["```" + info, source, "```"].join("\n");
  await page.addInitScript(({id, content}) => {
    localStorage.setItem("cd-chat-conversation", id);
    localStorage.setItem("cd-theme", "dark");
    window.fetch = async (input) => {
      const p = new URL(input instanceof Request ? input.url : String(input), location.href).pathname;
      const response = (body: unknown, status = 200) => new Response(JSON.stringify(body), {status,headers:{"Content-Type":"application/json"}});
      if (p.endsWith("/auth/me")) return response({id:2,username:"synthetic",role:"viewer",permissions:["workflows.run"],totp_enabled:true});
      if (p.endsWith("/meta")) return response({app_name:"Fixture",features:{}});
      if (p.endsWith("/addons/effective")) return response({addons:[],contributions:{navigation:[],quick_actions:[]}});
      if (p.endsWith(`/chat/conversations/${id}/messages`)) return response({
        conversation:{id,title:"合成データ",confidential:true},
        messages:content.map((body,i)=>({id:(i+1).toString(16).padStart(16,"0"),role:"assistant",
          content:body,thinking:"",status:"completed",job_id:null,created_at:"2026-12-15T00:00:00Z",meta:{mode:"chat"}})),
      });
      return response({detail:"Fixture only"},404);
    };
  }, {id,content:[fence(flow),...negative.map(value=>fence(value)),fence(flow,"")]});
  await page.route("**/*", route => route.request().url().startsWith("http://127.0.0.1:48735/") || route.request().url().startsWith("blob:") ? route.continue() : route.abort());
  await page.goto("/assistant");
  await expect(page.locator("[data-secret-lock]")).toHaveAttribute("data-secret-lock","locked");
  const cards=page.locator("[data-technical-diagram]");
  await expect(cards).toHaveCount(1);
  await cards.scrollIntoViewIfNeeded();
  const image=cards.getByRole("img",{name:"構成図"});
  await expect(image).toBeVisible();
  const shape=await image.evaluate(async el => {
    const blob=await new Promise<Blob>((resolve,reject)=>{
      const xhr=new XMLHttpRequest(); xhr.open("GET",(el as HTMLImageElement).src); xhr.responseType="blob";
      xhr.onload=()=>resolve(xhr.response); xhr.onerror=reject; xhr.send();
    });
    const xml=new DOMParser().parseFromString(await blob.text(),"image/svg+xml");
    return {text:xml.documentElement.textContent,edges:xml.querySelectorAll(".flowchart-link[marker-end]").length};
  });
  expect(shape.text).toContain("コンペアマッチ／周期生成");
  expect(shape.text).toContain("エッジ間隔／回転数");
  expect(shape.edges).toBe(17);
});
