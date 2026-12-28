/** Login の広間（PC・幅 1360px〜 だけ。見た目は login.css）。題・あいさつ・時計と、入力した字数だけ回る文字盤。 */
import { useEffect, useState } from "react";
import { Logo } from "../../components/Logo";

const hello = (h: number) => (h < 5 ? "おつかれさまです" : h < 11 ? "おはようございます" : h < 18 ? "こんにちは" : "こんばんは");
const WEEK = ["日", "月", "火", "水", "木", "金", "土"];

/** PC（1360px〜）だけに出る広間。題・あいさつ・時計と、入力した字数だけ回る文字盤（操作への返事。待機中は止まっている）。 */
export default function LoginHall({ name, turn, busy }: { name: string; turn: number; busy: boolean }) {
  const [now, setNow] = useState(() => new Date());
  useEffect(() => { const t = window.setInterval(() => setNow(new Date()), 20_000); return () => window.clearInterval(t); }, []);
  const pad = (n: number) => String(n).padStart(2, "0");
  return (
    <aside className="lg-hall" data-testid="login-hall" aria-label={`${name} について`}>
      <div className="lg-brand"><Logo size={30} /><span>{name.toUpperCase()}</span></div>
      <div className="lg-copy">
        <span className="lg-hello">{hello(now.getHours())}</span>
        <h2>考える・調べる・作るを、<br /><em>この一台</em>で。</h2>
        <p>会話も、資料も、開発も、まずこの機械の中で。外へ出すものは、あなたが決めます。</p>
      </div>
      <div className="lg-foot">
        <ul className="lg-points">
          <li><b>手元の AI</b>会話・調査・開発を、この機械のモデルで動かします</li>
          <li><b>守る資料</b>鍵をかけた会話と資料は、外の AI へ出しません</li>
          <li><b>機械の今</b>GPU・温度・電力と仕事の進み具合が、ひと目で分かります</li>
        </ul>
        <div className="lg-clock" aria-hidden="true">
          <div className="t">{pad(now.getHours())}:{pad(now.getMinutes())}</div>
          <div className="d">{now.getMonth() + 1}月{now.getDate()}日（{WEEK[now.getDay()]}）</div>
        </div>
      </div>
      <div className="lg-dial" data-busy={busy} style={{ "--turn": `${turn * 7.5}deg` } as React.CSSProperties} aria-hidden="true">
        <svg viewBox="0 0 800 800">
          <circle className="ring" cx="400" cy="400" r="398" />
          <circle className="ring" cx="400" cy="400" r="318" />
          <circle className="ring" cx="400" cy="400" r="232" style={{ opacity: .16 }} />
          <g className="ticks">
            <circle className="fine" cx="400" cy="400" r="372" />
            <circle className="bold" cx="400" cy="400" r="368" />
          </g>
          <path className="arc" d="M 400 55 A 345 345 0 0 0 101.2 227.5" />
          <line className="hand" x1="2" y1="400" x2="34" y2="400" />
        </svg>
      </div>
    </aside>
  );
}

