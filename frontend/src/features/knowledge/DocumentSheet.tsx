/** 文書を 1 つ、シートで開く（探すの結果・出典の印・Patent・知識マップから）。
 *  中身は資料の詳細と同じ部品（library/LibraryDocument の mode="sheet"）。2026-12-04 に 1 つへまとめた（docs/design-knowledge-ux.md）。
 *  シートの中で関係する文書を押すと、同じシートの中で開き直す。「全画面で開く」で Knowledge › 資料 のページへ移る。 */
import { useState } from "react";
import { BottomSheet } from "../../components/ui";
import { LibraryDocument } from "./library/LibraryDocument";

export function DocumentSheet({ docRef, onClose, detailLink = true, focus }: {
  docRef: string; onClose: () => void;
  /** 出典の印から開いたとき: 本文のこの抜き書きの所へスクロールして印を付ける（at は保存された位置。本文と合わなければ本文から探す） */
  focus?: { quote: string; at?: number };
  /** 「全画面で開く」（Knowledge › 資料 のページ）へのリンクを出す */
  detailLink?: boolean;
}) {
  const [ref, setRef] = useState(docRef);
  return (
    <BottomSheet title="資料" onClose={onClose} reader>
      <LibraryDocument key={ref} docRef={ref} mode="sheet" focus={ref === docRef ? focus : undefined} detailLink={detailLink}
        onBack={onClose} onClose={onClose} onOpen={setRef} />
    </BottomSheet>
  );
}
