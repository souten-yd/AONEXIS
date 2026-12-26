import { useEffect, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { useNavigate } from "react-router-dom";
import { api } from "../api/client";
import { useMeta } from "../api/hooks";
import { useAuth } from "../stores";
import { Logo } from "../components/Logo";
import { loginWithPasskey, passkeyError, passkeysAvailable, rememberedUsername, rememberUsername } from "../api/passkeys";
import type { UserInfo } from "../types";
import "../features/auth/login.css";

const hello = (h: number) => (h < 5 ? "おつかれさまです" : h < 11 ? "おはようございます" : h < 18 ? "こんにちは" : "こんばんは");
const WEEK = ["日", "月", "火", "水", "木", "金", "土"];

/** PC（1360px〜）だけに出る広間。題・あいさつ・時計と、入力した字数だけ回る文字盤（操作への返事。待機中は止まっている）。 */
function Hall({ name, turn, busy }: { name: string; turn: number; busy: boolean }) {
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

export default function LoginPage() {
  const [username, setUsername] = useState(rememberedUsername);
  const [chooseUser, setChooseUser] = useState(() => !rememberedUsername());
  const [password, setPassword] = useState("");
  const [totpCode, setTotpCode] = useState("");
  const [needTotp, setNeedTotp] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const navigate = useNavigate();
  const qc = useQueryClient();
  // 未ログインの /meta は最小限（機能の構成は返さない）。ログインできたら取り直してから画面へ進む
  const refreshMeta = () => qc.invalidateQueries({ queryKey: ["meta"] });
  const setUser = useAuth((s) => s.setUser);
  const { data: meta } = useMeta();

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const user = await api<UserInfo>("/auth/login", {
        method: "POST",
        json: { username, password, totp_code: totpCode || undefined },
      });
      rememberUsername(user.username);
      setUser(user);
      await refreshMeta();
      navigate("/", { replace: true });
    } catch (err) {
      const msg = err instanceof Error ? err.message : "ログインに失敗しました";
      if (msg === "two_factor_required") {
        setNeedTotp(true);
        setError(null);
      } else {
        setError(msg);
      }
    } finally {
      setBusy(false);
    }
  };

  const passkeyLogin = async () => {
    setBusy(true); setError(null);
    try {
      const user = await loginWithPasskey();
      rememberUsername(user.username); setUser(user); await refreshMeta(); navigate("/", { replace: true });
    } catch (error) { setError(passkeyError(error)); }
    finally { setBusy(false); }
  };

  return (
    <div className="lg-root safe-top safe-bottom flex min-h-dvh items-center justify-center px-6">
      <Hall name={meta?.app_name ?? "AONEXIS"} turn={(chooseUser ? username.length : 0) + password.length + totpCode.length} busy={busy} />
      <div className="lg-stage contents min-[1360px]:grid">
      <form onSubmit={submit} className="lg-form w-full max-w-sm">
        <div className="lg-head mb-8 flex flex-col items-center gap-3">
          <Logo size={56} />
          <h1 className="text-lg font-semibold">
            {meta?.app_name ?? "AONEXIS"}
            <span className="lg-kicker">サインインして、続きから始めます。</span>
          </h1>
        </div>
        <div className="space-y-3">
          {!chooseUser && <div className="flex items-center justify-between gap-2 text-sm">
            <span className="min-w-0 break-all">{username}</span>
            <button type="button" disabled={busy} onClick={() => { setChooseUser(true); setPassword(""); setNeedTotp(false); setTotpCode(""); }} className="shrink-0 text-xs text-accent-600">別のユーザーでログイン</button>
          </div>}
          <label className={chooseUser ? "block" : "hidden"}>
            <span className="mb-1 block text-xs font-medium text-zinc-500">
              ユーザー名
            </span>
            <input
              value={username}
              onChange={(e) => setUsername(e.target.value)}
              autoComplete="username"
              autoCapitalize="none"
              required
              className="w-full rounded-xl border border-zinc-300 bg-white px-3.5 py-2.5 text-sm outline-none focus:border-accent-500 focus:ring-2 focus:ring-accent-500/30 dark:border-zinc-700 dark:bg-zinc-900"
            />
          </label>
          <label className="block">
            <span className="mb-1 block text-xs font-medium text-zinc-500">
              パスワード
            </span>
            <input
              type="password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              autoComplete="current-password"
              required
              disabled={needTotp}
              className="w-full rounded-xl border border-zinc-300 bg-white px-3.5 py-2.5 text-sm outline-none focus:border-accent-500 focus:ring-2 focus:ring-accent-500/30 disabled:opacity-60 dark:border-zinc-700 dark:bg-zinc-900"
            />
          </label>
          {needTotp && (
            <label className="block">
              <span className="mb-1 block text-xs font-medium text-zinc-500">
                認証コード（6 桁 / リカバリーコード）
              </span>
              <input
                value={totpCode}
                onChange={(e) => setTotpCode(e.target.value)}
                autoFocus
                inputMode="numeric"
                autoComplete="one-time-code"
                placeholder="000000"
                className="num w-full rounded-xl border border-zinc-300 bg-white px-3.5 py-2.5 text-center text-lg tracking-widest outline-none focus:border-accent-500 focus:ring-2 focus:ring-accent-500/30 dark:border-zinc-700 dark:bg-zinc-900"
              />
              <span className="mt-1 block text-xs text-zinc-400">
                認証アプリのコードを入力してください
              </span>
            </label>
          )}
          {error && (
            <p role="alert" className="text-sm text-red-600 dark:text-red-400">
              {error}
            </p>
          )}
          <button
            type="submit"
            disabled={busy}
            className="w-full rounded-xl bg-accent-600 py-2.5 text-sm font-semibold text-white hover:bg-accent-700 disabled:opacity-50"
          >
            {busy ? "確認中..." : needTotp ? "認証してログイン" : "ログイン"}
          </button>
          <button type="button" disabled={busy || !passkeysAvailable()} onClick={() => void passkeyLogin()}
            className="lg-passkey w-full rounded-xl border border-zinc-300 py-2.5 text-sm disabled:opacity-50 dark:border-zinc-700">
            顔認証・パスキーでログイン
          </button>
          <p className="text-xs text-zinc-500">{passkeysAvailable()
            ? "初回はパスワードでログインし、設定からパスキーを登録してください。端末によって指紋・PINで確認します。"
            : "顔認証・パスキーにはHTTPS接続と対応ブラウザが必要です。"}</p>
          {needTotp && (
            <button
              type="button"
              onClick={() => { setNeedTotp(false); setTotpCode(""); setError(null); }}
              className="w-full text-xs text-zinc-400 hover:text-zinc-600 dark:hover:text-zinc-300"
            >
              戻る
            </button>
          )}
        </div>
      </form>
      </div>
    </div>
  );
}
