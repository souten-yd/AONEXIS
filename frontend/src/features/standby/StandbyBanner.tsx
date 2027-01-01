/** 画面の上の知らせ: この機械が控えのとき・表に戻す途中で書き込みを止めているとき・代わりに表になったまま写しがどこにも無いとき
 *  （docs/design-standby.md）。ふだんは何も出さない。 */
import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { useAuth } from "../../stores";
import { fetchStandbyBanner, standbyKey } from "../../api/standby";

const useBanner = () => useQuery({
  queryKey: [...standbyKey, "banner"], queryFn: fetchStandbyBanner, retry: false,
  refetchInterval: (query) => (query.state.data && (query.state.data.frozen || query.state.data.role === "standby") ? 15_000 : query.state.data?.unmirrored ? 60_000 : 300_000),
}).data;

/** Project Lab の上に出す 1 行: プロジェクトを写さずに引き継いだので、別の機械に置いたままのとき。 */
export function ProjectsElsewhere() {
  const at = useBanner()?.projects_at;
  if (!at) return null;
  return <p role="status" data-testid="projects-elsewhere" className="shrink-0 break-words px-3 py-2 text-xs text-zinc-600 dark:text-zinc-300">プロジェクトは {at} にあります。ここに並ぶのは、この機械のフォルダだけです。</p>;
}

export function StandbyBanner() {
  const data = useBanner();
  const manage = useAuth((s) => s.can)("settings.manage");
  // 入れ替えの後、写しがどこにも無い間。決められる人（管理者）にだけ、決まるまで 1 行で出す
  if (data && data.role === "active" && !data.frozen && data.unmirrored && manage) return (
    <div role="status" data-testid="standby-unmirrored" className="shrink-0 bg-amber-100 px-3 py-2 text-xs text-amber-900 dark:bg-amber-900/40 dark:text-amber-100">
      {data.unmirrored} の代わりに、この機械が表です。ここで書いた物の写しは、まだどこにもありません。
      <Link to="/settings/nodes" className="ml-1 inline-block font-medium underline">どうするか決める</Link>
    </div>
  );
  if (!data || (data.role === "active" && !data.frozen)) return null;
  return (
    <div role="status" data-testid="standby-banner" className="shrink-0 bg-amber-100 px-3 py-2 text-xs text-amber-900 dark:bg-amber-900/40 dark:text-amber-100">
      {data.frozen ? "表に戻している途中です。数分のあいだ、読むことだけできます。"
        : `これは控えです。${data.active_name || "相手の機械"} が表です。ここで書いた物は、相手には届きません。`}
    </div>
  );
}
