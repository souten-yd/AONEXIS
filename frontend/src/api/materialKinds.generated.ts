// 生成物: backend/app/knowledge/material_kinds.py の表から作る。手で直さない（python -m app.knowledge.material_kinds --write）。
export const MATERIAL_KINDS = [
  { id: "patent", label: "特許", source: "local" },
  { id: "standard", label: "規格", source: "local" },
  { id: "paper", label: "論文", source: "local" },
  { id: "book", label: "本", source: "local" },
  { id: "lecture", label: "講座", source: "noesis" },
  { id: "code_ref", label: "参照コード", source: "noesis" },
  { id: "benchmark", label: "ベンチマーク", source: "noesis" },
  { id: "general", label: "一般", source: "local" },
  { id: "research", label: "調査", source: "local" },
] as const;
export const NEWS_TYPES = ["news", "thing", "event"] as const;
export const NEWS_LABEL = "ニュース";
