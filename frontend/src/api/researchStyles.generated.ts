// 生成物: backend/app/workflows/research_budget.py の表から作る。手で直さない（python -m app.workflows.research_budget --write）。
export const RESEARCH_STYLES = [
  { id: "broad", label: "広く浅く", fits: "見渡し・候補探し", result: "観点の一覧", note: "目安 5〜8 分（最長 10 分）。広く見渡す代わりに 1 件ごとの読み込みは浅く、資料と照らして確かめるのは数値・比較・結論だけです", noteEn: "About 5–8 min (10 at most). Covers many sources but reads each one lightly; only numbers, comparisons and conclusions are checked against them.", breadth: "飽和まで（候補 240・資料 55）", depth: "0 段（1 件の読み込みは浅い）", sure: "二次資料も可・照合は数値と比較と結論だけ" },
  { id: "survey", label: "標準", fits: "たいていの問い", result: "", note: "", noteEn: "", breadth: "中", depth: "0 段（鍵の概念の掘りは勧めるだけ）", sure: "原典を優先" },
  { id: "compare", label: "比べる", fits: "製品・方式・制度を同じ項目で並べる", result: "表", note: "", noteEn: "", breadth: "飽和まで＋枠をそろえる", depth: "0 段", sure: "原典を優先（仕様・法令）" },
  { id: "dig", label: "根っこまで掘る", fits: "原理・仕組みを下の層までたどる", result: "つながりの図", note: "", noteEn: "", breadth: "小", depth: "1〜2 段", sure: "原典・教科書" },
  { id: "primary", label: "一次資料を掘る", fits: "確かめ・数値の出典", result: "つながりの図", note: "", noteEn: "", breadth: "小", depth: "1 段", sure: "原典の本文に届くまで" },
] as const;
