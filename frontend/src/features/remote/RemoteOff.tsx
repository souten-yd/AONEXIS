// PC（1360px〜）で、リモートデスクトップが設定で切ってあるときの姿（空にしない: 次の一手とできること）。pages/Remote.tsx から lazy で読む。
import { Link } from "react-router-dom";
import { PageHeader } from "../../components/PageHeader";
import "../lux/kit.css";

export default function RemoteOff() {
  return (
    <div className="lb-void" data-testid="remote-disabled">
      <PageHeader title="Remote Desktop" />
      <div className="lx-empty lx-enter">
        <p className="lx-empty-t">リモートデスクトップは切ってあります</p>
        <p role="status" data-remote-disabled className="lx-empty-d">リモートデスクトップは無効です（設定で有効にできます）</p>
        <div className="lx-empty-acts"><Link className="lx-btn" data-primary="" to="/settings/machine">設定を開く</Link></div>
        <ul className="lx-empty-can"><li>この PC の画面を、ブラウザからそのまま操作</li><li>ほかの機械へ RDP・VNC・SSH でつなぐ</li><li>切っている間は、この PC のリモートデスクトップのサーバーも止まります</li></ul>
      </div>
    </div>
  );
}
