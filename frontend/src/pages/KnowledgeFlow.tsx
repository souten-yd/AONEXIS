/** 資料 → 知識 → アイデアの 3 段の画面（/knowledge/flow。K5）。Patent と Knowledge の一覧から入り、作った案件へ出る。
 *  中身は features/knowledge/FlowBoard.tsx。 */
import { Link } from "react-router-dom";
import { IconChevronLeft } from "../components/icons";
import { PageHeader } from "../components/PageHeader";
import { FlowBoard } from "../features/knowledge/FlowBoard";
import { useMediaQuery } from "../hooks/useMediaQuery";

export default function KnowledgeFlowPage() {
  const back = (
    <Link to="/knowledge" aria-label="Knowledge へ" title="Knowledge へ"
      className="cd-icon-button relative -ml-1 grid h-10 w-10 shrink-0 place-items-center rounded-full text-lg text-zinc-500 hover:bg-zinc-100 hover:text-zinc-800 dark:text-zinc-400 dark:hover:bg-zinc-800 dark:hover:text-zinc-100">
      <IconChevronLeft />
    </Link>
  );
  // PC（幅 1360px〜）は 3 段を横に並べた机（舞台いっぱい）。それより狭い幅は前のまま
  const wide = useMediaQuery("(min-width: 1360px)");
  return (
    <div className={wide ? "flex h-full min-h-0 flex-col" : "mx-auto max-w-6xl p-4 md:p-6"} data-testid="knowledge-flow" data-layout={wide ? "desk" : "column"}>
      <PageHeader title="資料 → 知識 → アイデア" leading={back} className={wide ? "kf-desc mb-0" : ""}
        description="調べた資料から、承認した知識を選び、それを根拠に発明のアイデアを書いて案件にします。知識の引用元は、その場で確かめて戻れます。" />
      <FlowBoard />
    </div>
  );
}
