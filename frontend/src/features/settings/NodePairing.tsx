/** 設定 → 別の機械 →「機械を追加」: 探す → 選ぶ → 6 桁 → 指紋を見比べる → つなぐ（2026-12-19 利用者「登録を簡単に。6 桁の数字を入れるだけ」）。
 *  お手本は Noesis の「ControlDeck とつなぐ」。新しい鍵は backend のメモリに保留で持ち、この画面には来ない。 */
import { useEffect, useRef, useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useToasts } from "../../stores";
import { type PairFound, type PairStarted, confirmPair, discoverPair, nodesKey, startPair } from "../../api/inferenceNodes";
import { settingsHintClass, settingsInputClass } from "./primitives";

const btn = "min-h-11 whitespace-nowrap rounded-xl px-4 text-sm font-medium disabled:opacity-40";
const primary = `${btn} bg-accent-600 text-white`;
const ghost = `${btn} bg-zinc-100 dark:bg-zinc-800`;

type Step = "find" | "code" | "compare";

export function NodePairing({ onDone }: { onDone: () => void }) {
  const qc = useQueryClient();
  const show = useToasts((s) => s.show);
  const [step, setStep] = useState<Step>("find");
  const [extra, setExtra] = useState("");
  const [extras, setExtras] = useState<string[]>([]);
  const [target, setTarget] = useState<PairFound | null>(null);
  const [code, setCode] = useState("");
  const [error, setError] = useState("");
  const [started, setStarted] = useState<PairStarted | null>(null);
  const codeRef = useRef<HTMLInputElement>(null);
  const message = (e: unknown) => (e instanceof Error ? e.message : "操作できませんでした");

  const discover = useMutation({ mutationFn: (hosts: string[]) => discoverPair(hosts), onError: (e) => setError(message(e)) });
  const start = useMutation({
    mutationFn: (v: { host: string; code: string }) => startPair(v.host, v.code),
    onSuccess: (s) => { setStarted(s); setStep("compare"); setError(""); },
    onError: (e) => { setError(message(e)); setCode(""); codeRef.current?.focus(); },
  });
  const confirm = useMutation({
    mutationFn: (match: boolean) => confirmPair(started!.pending_id, match),
    onSuccess: (_r, match) => {
      qc.invalidateQueries({ queryKey: nodesKey });
      show(match ? `${started?.name ?? "機械"} をつなぎました` : "つなぎをやめました");
      onDone();
    },
    onError: (e) => { setError(message(e)); setStep("find"); setStarted(null); setCode(""); },
  });
  useEffect(() => { discover.mutate([]); /* 開いたら 1 回探す */ }, []); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { if (step === "code") codeRef.current?.focus(); }, [step]);

  const pick = (f: PairFound) => { setTarget(f); setCode(""); setError(""); setStep("code"); };
  const onCode = (raw: string) => {
    const v = raw.replace(/\D/g, "").slice(0, 6);
    setCode(v);
    if (v.length === 6 && target && !start.isPending) start.mutate({ host: target.host, code: v });   // 6 桁で自動で次へ
  };
  const addHost = () => {
    const h = extra.trim();
    if (!h) return;
    const next = extras.includes(h) ? extras : [...extras, h];
    setExtras(next); setExtra("");
    discover.mutate(next);
  };
  const data = discover.data;

  return (
    <div className="space-y-3" data-testid="node-pairing">
      <ol className="flex flex-wrap gap-x-3 gap-y-1 text-[11px] text-zinc-500" aria-label="つなぐ手順">
        {[["find", "1 探す・選ぶ"], ["code", "2 6 桁"], ["compare", "3 指紋を見比べる"]].map(([id, label]) => (
          <li key={id} className={step === id ? "font-semibold text-accent-700 dark:text-accent-400" : ""} aria-current={step === id ? "step" : undefined}>{label}</li>
        ))}
      </ol>
      {error && <p role="alert" className="rounded-xl bg-red-500/10 p-2.5 text-xs text-red-700 dark:text-red-300" data-testid="pair-error">{error}</p>}

      {step === "find" && (
        <div className="space-y-3">
          <p className={settingsHintClass}>相手の機械の画面（か <code>nodeagent.py pair</code>）で「つなぐ」を押すと、6 桁の番号が出ます。つなぎたい機械を選んでください。</p>
          <div className="flex flex-wrap items-center gap-2">
            <button type="button" className={ghost} disabled={discover.isPending} onClick={() => discover.mutate(extras)}>{discover.isPending ? "探しています…" : "もう一度探す"}</button>
          </div>
          {data && data.found.length === 0 && !discover.isPending && (
            <p className={settingsHintClass} role="status" data-testid="pair-none">
              見つかりませんでした。相手の機械の電源・「つなぐ」の窓・ポート 8791 を確かめてください。
              {data.tailscale === "missing" && " この機械には tailscale がありません（宛先を足してください）。"}
              {data.skipped.length > 0 && ` 許可されていない宛先: ${data.skipped.map((s) => s.host).join("、")}（設定 egress.lan_allowed_hosts に LAN・Tailscale の範囲を書きます）。`}
            </p>
          )}
          {data && data.found.length > 0 && (
            <ul className="space-y-2" data-testid="pair-found">
              {data.found.map((f) => (
                <li key={f.host}>
                  <button type="button" disabled={f.registered} onClick={() => pick(f)}
                    className="block min-h-11 w-full rounded-xl border border-zinc-200 p-3 text-left text-sm hover:border-accent-600 disabled:opacity-50 dark:border-zinc-700">
                    <span className="block font-semibold">{f.name} <span className="font-normal text-zinc-500">{f.kind === "mac" ? "Mac" : "Linux"}{f.version && `・v${f.version}`}</span></span>
                    <span className="block break-all font-mono text-xs text-zinc-500">{f.host}</span>
                    <span className={`block text-xs ${f.registered ? "text-zinc-500" : f.pairing_open ? "text-emerald-700 dark:text-emerald-400" : "text-amber-700 dark:text-amber-300"}`}>
                      {f.registered ? "登録済み" : f.pairing_open ? "つなぐ窓が開いています" : "つなぐ窓が閉じています（相手の画面で開いてください）"}
                    </span>
                  </button>
                </li>
              ))}
            </ul>
          )}
          <div className="flex flex-wrap items-end gap-2">
            <label className="min-w-0 flex-1 basis-48 text-xs text-zinc-500">見つからないとき: 宛先を足す
              <input aria-label="宛先を足す" className={`${settingsInputClass} mt-1`} value={extra} placeholder="100.64.0.5 または pc.local" autoComplete="off"
                onChange={(e) => setExtra(e.target.value)} onKeyDown={(e) => { if (e.key === "Enter") { e.preventDefault(); addHost(); } }} />
            </label>
            <button type="button" className={ghost} disabled={!extra.trim() || discover.isPending} onClick={addHost}>足して探す</button>
          </div>
        </div>
      )}

      {step === "code" && target && (
        <div className="space-y-3" data-testid="pair-code-step">
          <p className="text-sm"><b>{target.name}</b> <span className="break-all font-mono text-xs text-zinc-500">{target.host}</span></p>
          <label className="block text-xs text-zinc-500">相手の画面に出ている 6 桁の番号（10 分有効）
            <input ref={codeRef} aria-label="つなぐ番号" inputMode="numeric" pattern="[0-9]*" autoComplete="one-time-code" maxLength={6} placeholder="000000"
              value={code} disabled={start.isPending} onChange={(e) => onCode(e.target.value)}
              className={`${settingsInputClass} mt-1 w-full max-w-60 text-center font-mono text-2xl tracking-[0.35em] tabular-nums`} />
          </label>
          {start.isPending && <p className={settingsHintClass} role="status">つないでいます…</p>}
          <button type="button" className={ghost} onClick={() => { setStep("find"); setError(""); }}>戻る</button>
        </div>
      )}

      {step === "compare" && started && (
        <div role="group" aria-label="指紋の確認" className="space-y-3 rounded-xl border border-amber-600/40 bg-amber-500/10 p-3" data-testid="pair-compare">
          <p className="text-xs font-semibold text-amber-800 dark:text-amber-300">相手の機械の画面の指紋と見比べてください（途中のなりすましを防ぐのは、この確認だけです）</p>
          {/* 狭い画面でも 2 桁の組の途中では折り返さない（折り返すのはコロンの後だけ） */}
          <p className="text-center font-mono text-lg font-semibold tabular-nums tracking-wide sm:text-2xl" data-testid="pair-fingerprint"
            aria-label={started.fingerprint}>
            {started.fingerprint.split(":").map((part, i, all) => (
              <span key={i} className="inline-block whitespace-nowrap">{part}{i < all.length - 1 ? ":" : ""}</span>
            ))}
          </p>
          <p className={settingsHintClass}>{started.name} の画面に出ている指紋と同じなら「同じ」を押します。違うときは「違う」を押してください（何も登録しません）。</p>
          <div className="flex flex-wrap gap-2">
            <button type="button" className={primary} disabled={confirm.isPending} onClick={() => confirm.mutate(true)}>{confirm.isPending ? "つないでいます…" : "相手の画面と同じ"}</button>
            <button type="button" className={ghost} disabled={confirm.isPending} onClick={() => confirm.mutate(false)}>違う</button>
          </div>
        </div>
      )}
    </div>
  );
}
