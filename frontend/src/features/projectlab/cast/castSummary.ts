import { useQuery } from "@tanstack/react-query";
import { useCastApi } from "../../../api/projectCast";

/** 帯・一覧・人物の画面が共有する軽い要約（作業中は 5 秒・ふだんは 30 秒ごと）。 */
export function useCastSummary(project: string) {
  const castApi = useCastApi();
  return useQuery({
    queryKey: ["project-cast", project, "summary"],
    queryFn: () => castApi.summary(project),
    enabled: !!project,
    refetchInterval: (q) => (q.state.data && (q.state.data.lines.running || q.state.data.working > 0) ? 5000 : 30_000),
  });
}
