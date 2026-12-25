/** URL を 1 つ入れようとして、サイトが bot を断っていたとき（409 robots_denied）の知らせ。
 *  設定を変える場所は 1 つ（Knowledge › 入れる ›「Web から集める」。確認つきのスイッチ）なので、ここからはそこへ案内するだけ。 */
import { Link } from "react-router-dom";

const action = "inline-flex min-h-11 items-center rounded-lg px-1 text-sm font-medium text-accent-700 underline underline-offset-2 dark:text-accent-300";

export function RobotsDeniedNote({ message, url, onOpen, onNavigate }: {
  /** サーバーの言う理由（サイトが断っている・確かめられない・自分で「いつも取らない」にした） */
  message: string; url: string;
  /** 同じ画面に「Web から集める」があるとき: そこへ URL を渡して移る。無ければ Knowledge › 入れる へのリンクにする */
  onOpen?: () => void;
  /** リンクで移るとき（シートを閉じるなど） */
  onNavigate?: () => void;
}) {
  return (
    <div role="alert" data-testid="robots-denied" className="rounded-xl border border-amber-300 bg-amber-50 px-3 py-2 text-sm text-amber-900 dark:border-amber-500/40 dark:bg-amber-500/10 dark:text-amber-100">
      <p className="[overflow-wrap:anywhere]">{message || "このサイトは、機械での読み取りを断っています（robots.txt）。"}</p>
      {onOpen
        ? <button type="button" className={action} onClick={onOpen} data-testid="robots-denied-open">サイトの設定を変える</button>
        : <Link className={action} to={`/knowledge?tab=add&collect=${encodeURIComponent(url)}`} onClick={onNavigate} data-testid="robots-denied-open">サイトの設定を変える（Knowledge › 入れる）</Link>}
    </div>
  );
}
