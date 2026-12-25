// 生成物: backend/app/workflows/research_budget.py・research_levels.py の表から作る。手で直さない（python -m app.workflows.research_budget --write）。
export const RESEARCH_LEVELS = [
  { id: "quick", label: "さっと", note: "25〜45 秒で答え始める。事実の確認・最近の出来事に", noteEn: "Starts answering in 25–45 s. For facts and recent events" },
  { id: "standard", label: "しっかり", note: "約 3〜5 分の報告。見渡し・候補探し・たいていの問いに", noteEn: "A report in about 3–5 min. For overviews and most questions" },
  { id: "thorough", label: "とことん", note: "最長 10 分の報告。論文や公式の本文まで読む。数値の確かめ・原理に", noteEn: "A report in up to 10 min. Reads papers and official documents. For checking figures and principles" },
] as const;
export const RESEARCH_SHAPES = [
  { id: "auto", label: "自動", note: "観点ごとの一覧。表や図が向く問いなら、報告で勧めます", noteEn: "A list by topic. Suggests a table or graph when one would help" },
  { id: "table", label: "表", note: "製品・方式・制度を同じ項目で並べる（最長 10 分）", noteEn: "Compares products, methods or rules side by side (up to 10 min)" },
  { id: "graph", label: "つながりの図", note: "原理・仕組みを、鍵の概念のつながりでたどる（最長 7〜10 分）", noteEn: "Follows how the key concepts depend on each other (up to 7–10 min)" },
] as const;
/** 深さ/形ごとの量（エキスパートの表示）。 */
export const RESEARCH_AMOUNTS: Record<string, string> = {
  "standard/auto": "集める周 2・検索 28 回まで・資料 55 件まで・照合 90 秒まで・全体で最長 5 分",
  "standard/table": "集める周 2・検索 28 回まで・資料 55 件まで・照合 90 秒まで・対象 8 件まで・全体で最長 10 分",
  "standard/graph": "集める周 2・検索 28 回まで・資料 55 件まで・照合 90 秒まで・鍵の概念 4 つまで（1 段）・全体で最長 7 分",
  "thorough/auto": "集める周 3・検索 48 回まで・資料 55 件まで・照合 180 秒まで・鍵の概念 3 つまで（1 段）・全体で最長 10 分",
  "thorough/table": "集める周 2・検索 36 回まで・資料 55 件まで・照合 120 秒まで・対象 8 件まで・全体で最長 10 分",
  "thorough/graph": "集める周 3・検索 48 回まで・資料 55 件まで・照合 180 秒まで・鍵の概念 6 つまで（2 段）・全体で最長 10 分",
};
/** 前の版の選択の読み替え（ブラウザに残った選択・保存した会話）。 */
export const OLD_STYLE = {"broad": {"level": "standard", "shape": "auto"}, "survey": {"level": "standard", "shape": "auto"}, "compare": {"level": "standard", "shape": "table"}, "dig": {"level": "thorough", "shape": "graph"}, "primary": {"level": "thorough", "shape": "auto"}} as const;
export const OLD_DEPTH = {"quick": "standard", "standard": "standard", "deep": "standard", "custom": "standard", "exhaustive": "thorough"} as const;
export const MODE_LEVEL = {"web": "quick", "academic": "quick", "research": "standard", "deep": "standard"} as const;
