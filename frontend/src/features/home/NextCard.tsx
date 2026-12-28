/** ⑦ 次の一手（PC の盤だけ）: いまの様子から、次にしそうな事を 3〜4 個。要対応があるときは、その列を要対応へ譲って出さない。
 *  値は要約（useHomeSummary）にある物だけで決める（新しい取得は無い）。行き先は権限のある画面だけ。 */
import { useMemo, useRef } from "react";
import { Link } from "react-router-dom";
import { selectApps, selectNews, selectRuntimes, useHomeSummary } from "../../api/homeSummary";
import { useAuth } from "../../stores";
import { HomeIcon, type HomeIconName } from "./icons";
import { HomeCard } from "./parts";
import { useFitCount } from "./useHomeLive";

interface Step { key: string; to: string; icon: HomeIconName; title: string; sub: string; lead?: boolean }

export function NextCard() {
  const can = useAuth((s) => s.can);
  const rt = useHomeSummary(selectRuntimes).data;
  const news = useHomeSummary(selectNews).data;
  const apps = useHomeSummary(selectApps).data;
  const list = useRef<HTMLUListElement>(null);
  const steps = useMemo<Step[]>(() => {
    const out: Step[] = [];
    const run = can("workflows.run");
    // まだ無い物を埋める一手を先に
    if (run && rt && !rt.endpoints?.length && !rt.last_local) out.push({ key: "model", to: "/models?tab=llm", icon: "chip", title: "モデルを選ぶ", sub: "棚から載せると、会話と調査が手元で動きます", lead: true });
    if (news && !news.items.length) out.push({ key: "news", to: "/news", icon: "news", title: "ニュースを取得する", sub: "分野ごとの見出しと、今日のまとめが届きます", lead: true });
    if (can("apps.view") && apps && !apps.items.length) out.push({ key: "apps", to: "/apps", icon: "bolt", title: "アプリを登録する", sub: "起動・停止・ログをここから見られます", lead: true });
    // いつもの入口
    out.push({ key: "ask", to: "/assistant", icon: "chat", title: "AI に聞く", sub: "対話・検索・調査を自動で選びます" });
    if (run) out.push({ key: "find", to: "/knowledge", icon: "book", title: "資料を探す", sub: "手元の資料と Noesis をまとめて" });
    if (can("terminal.use")) out.push({ key: "term", to: "/terminal", icon: "term", title: "ターミナルを開く", sub: "この PC のシェルへ" });
    return out;
  }, [can, rt, news, apps]);
  const fit = useFitCount(list, 52, 4, 5, 26);
  return (
    <HomeCard title="次の一手" titleId="h-next" index={6} className="hm-next" testId="home-next">
      <ul className="hm-steps" ref={list}>
        {steps.slice(0, fit).map((s) => (
          <li key={s.key}>
            <Link to={s.to} className={`hm-step ${s.lead ? "lead" : ""}`}>
              <span className="hm-step-ico"><HomeIcon name={s.icon} /></span>
              <span className="hm-step-t"><b>{s.title}</b><span>{s.sub}</span></span>
              <HomeIcon name="chev" className="hm-step-go" />
            </Link>
          </li>
        ))}
      </ul>
      <p className="hm-next-foot"><kbd className="lx-kbd">Ctrl K</kbd>どの画面・操作へも、ここから</p>
    </HomeCard>
  );
}
