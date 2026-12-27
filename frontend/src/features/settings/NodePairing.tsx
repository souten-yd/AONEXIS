/** 設定 → 別の機械 →「機械を追加」: 押したらすぐ探す → 機械を選ぶ → 6 桁 → 指紋を見比べる → 完了（2026-12-19 利用者「機械を選んで 6 桁だけ。必要な情報は全部自動で」）。
 *  相手が AONEXIS なら、6 桁から先は LinkJoin（指紋は無い）。
 *  宛先・鍵・証明書のピン・種類・名前・電源（Wake-on-LAN の MAC など）は backend が代理の応答から自動で入れ、完了の画面に短く出す。手入力は上のエキスパートの中。
 *  お手本は Noesis の「AONEXIS とつなぐ」。新しい鍵は backend のメモリに保留で持ち、この画面には来ない。 */
import { useEffect, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useToasts } from "../../stores";
import { type InferenceNode, type PairFound, type PairStarted, confirmPair, discoverPair, fetchNodes, infoPair, nodesKey, patchNode, startPair } from "../../api/inferenceNodes";
import type { LinkedNode } from "../../api/link";
import { LinkDone, LinkJoin } from "./LinkJoin";
import { powerDevices } from "./NodeWake";
import { SettingRows, SwitchRow, settingsHintClass, settingsInputClass, settingsSelectClass } from "./primitives";

const btn = "min-h-11 whitespace-nowrap rounded-xl px-4 text-sm font-medium disabled:opacity-40";
const primary = `${btn} bg-accent-600 text-white`;
const ghost = `${btn} bg-zinc-100 dark:bg-zinc-800`;

type Step = "find" | "code" | "compare" | "done";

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
  const [done, setDone] = useState<LinkedNode | null>(null);
  const [lent, setLent] = useState("");                     // 逆向きに使わせた物（AONEXIS どうしのとき）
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
    onSuccess: (r, match) => {
      qc.invalidateQueries({ queryKey: nodesKey });
      if (!match || !("id" in r)) { show("つなぎをやめました"); onDone(); return; }
      show(`${r.name} をつなぎました`);
      setDone(r); setStep("done");
    },
    onError: (e) => { setError(message(e)); setStep("find"); setStarted(null); setCode(""); },
  });
  const own = useMutation({
    mutationFn: (v: boolean) => patchNode(done!.id, v ? { trust: "home_lan", trust_ack: true } : { trust: "external" }),
    onSuccess: (n) => { setDone(n); qc.invalidateQueries({ queryKey: nodesKey }); },
    onError: (e) => show(message(e), "error"),
  });
  // 窓が閉じている機械を選んだら、数秒おきに読み直して、開いたら表示を変える
  useQuery({
    queryKey: ["pair-info", target?.host, target?.via], enabled: step === "code" && !!target && !target.pairing_open && !start.isPending,
    refetchInterval: 3000, retry: false,
    queryFn: async () => {
      const r = await infoPair(target!);
      if (r.found?.pairing_open) setTarget((t) => (t ? { ...t, ...r.found!, pairing_open: true } : t));
      return r;
    },
  });
  useEffect(() => { discover.mutate([]); /* 「機械を追加」を押したらすぐ探す */ }, []); // eslint-disable-line react-hooks/exhaustive-deps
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
  const direct = target?.via === "aonexis";
  const steps: [Step, string][] = [["find", "機械を選ぶ"], ["code", "6 桁"], ...(target && !direct ? [["compare", "指紋を見比べる"] as [Step, string]] : []), ["done", "完了"]];

  return (
    <div className="space-y-3" data-testid="node-pairing">
      <ol className="flex flex-wrap gap-x-3 gap-y-1 text-[11px] text-zinc-500" aria-label="つなぐ手順">
        {steps.map(([id, label], i) => (
          <li key={id} className={step === id ? "font-semibold text-accent-700 dark:text-accent-400" : ""} aria-current={step === id ? "step" : undefined}>{i + 1} {label}</li>
        ))}
      </ol>
      {error && <p role="alert" className="rounded-xl bg-red-500/10 p-2.5 text-xs text-red-700 dark:text-red-300" data-testid="pair-error">{error}</p>}

      {step === "find" && (
        <div className="space-y-3">
          <p className={settingsHintClass}>つなぎたい機械を選んでください。宛先・鍵・名前・電源の情報は、自動で入ります。</p>
          <div className="flex flex-wrap items-center gap-2">
            <button type="button" className={ghost} disabled={discover.isPending} onClick={() => discover.mutate(extras)}>{discover.isPending ? "探しています…" : "もう一度探す"}</button>
          </div>
          {data && data.found.length === 0 && !discover.isPending && (
            <p className={settingsHintClass} role="status" data-testid="pair-none">
              見つかりませんでした。相手の機械の電源と、AONEXIS か代理が動いているかを確かめて、下に宛先を足してください。
              {data.tailscale === "missing" && " この機械には tailscale がありません。"}
            </p>
          )}
          {data && data.found.length > 0 && (
            <ul className="space-y-2" data-testid="pair-found">
              {data.found.map((f) => (
                <li key={`${f.via}-${f.host}`}>
                  <button type="button" disabled={f.registered} onClick={() => pick(f)}
                    className="block min-h-11 w-full rounded-xl border border-zinc-200 p-3 text-left text-sm hover:border-accent-600 disabled:opacity-50 dark:border-zinc-700">
                    <span className="block font-semibold">{f.name} <span className="font-normal text-zinc-500">{f.kind === "mac" ? "Mac" : "Linux"}・{f.via === "aonexis" ? "AONEXIS" : "代理"}{f.version && ` v${f.version}`}</span></span>
                    <span className="block break-all font-mono text-xs text-zinc-500">{f.host}</span>
                    <span className={`block text-xs ${f.registered ? "text-zinc-500" : f.pairing_open ? "text-emerald-700 dark:text-emerald-400" : "text-amber-700 dark:text-amber-300"}`}>
                      {f.registered ? (f.registered_as ? `登録済み（代理でつながっています: ${f.registered_as}）` : "登録済み（入れ直しはエキスパートで）") : f.relink && !f.pairing_open ? "手で登録済み。相手で「つなぐ」を押すと、入れ直せます" : f.pairing_open ? "「つなぐ」を押して待っています" : "相手で「つなぐ」を押してください"}
                    </span>
                  </button>
                </li>
              ))}
            </ul>
          )}
          {!discover.isPending && [...new Set(data?.skipped.map((s) => s.reason))].map((reason) => (
            <p key={reason} className="break-words rounded-xl bg-amber-500/10 p-2.5 text-xs text-amber-800 dark:text-amber-300" data-testid="pair-skipped">
              {data!.skipped.filter((s) => s.reason === reason).map((s) => s.host).join("、")}: {reason}</p>
          ))}
          <div className="flex flex-wrap items-end gap-2">
            <label className="min-w-0 flex-1 basis-48 text-xs text-zinc-500">見つからないとき: 宛先を足す
              <input aria-label="宛先を足す" className={`${settingsInputClass} mt-1`} value={extra} placeholder="100.64.0.5 または pc.local" autoComplete="off"
                onChange={(e) => setExtra(e.target.value)} onKeyDown={(e) => { if (e.key === "Enter") { e.preventDefault(); addHost(); } }} />
            </label>
            <button type="button" className={ghost} disabled={!extra.trim() || discover.isPending} onClick={addHost}>足して探す</button>
          </div>
        </div>
      )}

      {step === "code" && target && direct && (
        <LinkJoin target={target} onBack={() => setStep("find")} onLinked={(n, things) => { setDone(n); setLent(things); setStep("done"); }} />
      )}
      {step === "code" && target && !direct && (
        <div className="space-y-3" data-testid="pair-code-step">
          <p className="text-sm"><b>{target.name}</b> <span className="break-all font-mono text-xs text-zinc-500">{target.host}</span></p>
          {target.pairing_open
            ? <p className={`${settingsHintClass} text-emerald-700 dark:text-emerald-400`} role="status" data-testid="pair-window-open">「つなぐ」の窓が開いています。</p>
            : <p className="rounded-xl bg-amber-500/10 p-2.5 text-xs text-amber-800 dark:text-amber-300" role="status" data-testid="pair-window-closed">
                相手の機械で「つなぐ」を押して、出た 6 桁を入れてください。窓が開くと、この表示が変わります。</p>}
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

      {step === "done" && done && direct && <LinkDone node={done} lent={lent} onNode={(n) => { setDone({ ...n, back: done.back }); void qc.invalidateQueries({ queryKey: nodesKey }); }} onClose={onDone} />}
      {step === "done" && done && !direct && <PairDone node={done} ownBusy={own.isPending} onOwn={(v) => own.mutate(v)} onClose={onDone} onNode={(n) => { setDone({ ...n, homehub_suggest: done.homehub_suggest }); qc.invalidateQueries({ queryKey: nodesKey }); }} />}
    </div>
  );
}

const KIND_LABEL: Record<string, string> = { linux: "Linux", mac: "Mac" };

/** ハブがつながっていれば「SwitchBot で起こす」の選択（機械の名前に似た機器が初期値）。つながっていなければ案内だけ。 */
export function PairHubWake({ node, onNode }: { node: InferenceNode; onNode: (n: InferenceNode) => void }) {
  const show = useToasts((s) => s.show);
  const { data } = useQuery({ queryKey: nodesKey, queryFn: fetchNodes });
  const hub = data?.homehub;
  const devices = powerDevices(hub);
  const [device, setDevice] = useState(node.homehub_suggest ?? "");
  const save = useMutation({
    mutationFn: () => patchNode(node.id, { power: { wake: "homehub", homehub_device: device } }),
    onSuccess: (n) => { onNode(n); show("SwitchBot で起こす設定にしました"); },
    onError: (e) => show(e instanceof Error ? e.message : "保存できませんでした", "error"),
  });
  if (node.power.wake === "homehub") return <p className={settingsHintClass} data-testid="pair-hub-set">SwitchBot（ハブの機器 {node.power.homehub_device}）で電源ボタンを押して起こします。</p>;
  if (!hub?.connected) return <p className={settingsHintClass} data-testid="pair-hub-hint">家のハブをつなぐと、電源を切った状態からも起こせます（エキスパートの「家のハブ（QnapHomeHub）」）。</p>;
  if (devices.length === 0) return null;
  return (
    <div className="space-y-2" data-testid="pair-hub-wake">
      <label className="block text-xs text-zinc-500" htmlFor="pair-hub-device">SwitchBot で起こす（電源を切った状態からも起こせます）</label>
      <div className="space-y-2">
        <select id="pair-hub-device" className={`${settingsSelectClass} w-full`} value={device} onChange={(e) => setDevice(e.target.value)}>
          <option value="">使わない</option>
          {devices.map((d) => <option key={d.id} value={d.id}>{d.name}</option>)}
        </select>
        <button type="button" className={ghost} disabled={!device || save.isPending} onClick={() => save.mutate()}>SwitchBot で起こす</button>
      </div>
    </div>
  );
}

/** 完了の画面: 自動で入った内容を短く出す（詳細はエキスパートの中の行から直せる）。 */
function PairDone({ node, ownBusy, onOwn, onClose, onNode }: { node: InferenceNode; ownBusy: boolean; onOwn: (v: boolean) => void; onClose: () => void; onNode: (n: InferenceNode) => void }) {
  const auto = node.pair_auto;
  const power = node.power;
  const rows: [string, string][] = [
    ["名前", node.name], ["宛先", node.base_url], ["種類", KIND_LABEL[node.kind] ?? node.kind],
    ["使えるときだけ使う", node.on_demand ? "入" : "切"],
    ["電源", power.wake === "homehub"
      ? `家のハブの SwitchBot で電源ボタンを押して起こせます（機器 ${power.homehub_device}）`
      : power.wake === "wol"
      ? `Wake-on-LAN で起こせます（MAC ${power.mac_address}${auto?.wake_interface ? `・${auto.wake_interface}` : ""}）`
      : (auto?.wake_reason_text || "起こす設定はありません")],
  ];
  return (
    <div className="space-y-3" data-testid="pair-done">
      <p className="text-sm font-semibold text-emerald-700 dark:text-emerald-400">{node.name} をつなぎました。次の内容を自動で入れました。</p>
      <dl className="space-y-1.5 text-sm" data-testid="pair-auto-summary">
        {rows.map(([k, v]) => (
          <div key={k} className="grid grid-cols-[7.5rem_minmax(0,1fr)] gap-2">
            <dt className="text-xs text-zinc-500">{k}</dt>
            <dd className="break-all">{v}</dd>
          </div>
        ))}
      </dl>
      {auto && !auto.network_reported && <p className={settingsHintClass} data-testid="pair-no-network">この代理は電源の情報を送らない（代理を更新すると自動で入ります）。</p>}
      <PairHubWake node={node} onNode={onNode} />
      <SettingRows>
        <SwitchRow label="自分の機械として使う（守る資料も扱う）" checked={node.trust === "home_lan"} disabled={ownBusy} onChange={onOwn} ariaLabel="自分の機械"
          hint="家の LAN にある自分の機械だけ。既定は切です。鍵と暗号化した通信が無いときは、入れても外部扱いのままです" />
      </SettingRows>
      <p className={settingsHintClass}>入れた内容は、エキスパートの詳細から直せます。</p>
      <button type="button" className={primary} onClick={onClose}>完了</button>
    </div>
  );
}
