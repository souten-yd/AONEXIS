// 生成物: backend/app/workflows/research_budget.py の表から作る。手で直さない（python -m app.workflows.research_budget --write）。
export const RESEARCH_STYLES = [
  { id: "broad", label: "広く浅く", fits: "見渡し・候補探し", result: "", breadth: "飽和まで（上限大）", depth: "0 段", sure: "二次資料も可" },
  { id: "survey", label: "標準", fits: "たいていの問い", result: "", breadth: "中", depth: "0 段（鍵の概念の掘りは勧めるだけ）", sure: "原典を優先" },
  { id: "compare", label: "比べる", fits: "製品・方式・制度を同じ項目で並べる", result: "表", breadth: "飽和まで＋枠をそろえる", depth: "0 段", sure: "原典を優先（仕様・法令）" },
  { id: "dig", label: "根っこまで掘る", fits: "原理・仕組みを下の層までたどる", result: "つながりの図", breadth: "小", depth: "1〜2 段", sure: "原典・教科書" },
  { id: "primary", label: "一次資料を掘る", fits: "確かめ・数値の出典", result: "つながりの図", breadth: "小", depth: "1 段", sure: "原典の本文に届くまで" },
] as const;
