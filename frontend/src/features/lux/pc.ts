// PC の姿（一覧＋詳細・机）へ切り替える幅だけを持つ小さな部品。最初に読む JS・CSS を増やさないよう、
// ページはここから読み、部品と CSS の本体（kit.tsx・kit.css）は lazy の PC 用の部品だけが読む。
import { useMediaQuery } from "../../hooks/useMediaQuery";

/** 一覧＋詳細・机の PC の姿に切り替える幅（docs/design-lux-desktop.md 6 章）。 */
export const usePc = () => useMediaQuery("(min-width: 1360px)");
