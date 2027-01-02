/** 推論の機械の Wake-on-LAN（2026-12-04）。「起こす」ボタンと、MAC などの細かい項目（エキスパート）。
 *  設定画面の配置替えで動かしやすいよう、InferenceNodesSettings から切り離した部品にしてある。 */
import { useState } from "react";
import { useMutation } from "@tanstack/react-query";
import { useToasts } from "../../stores";
import { type HubDevice, type HubView, type InferenceNode, type NodePower, connectHub, disconnectHub, patchNode, refreshHub, wakeNode } from "../../api/inferenceNodes";
import { isRemoteReady, refusedPower } from "./NodeRemote";
import { SettingRow, SettingRows, SwitchRow, settingsHintClass, settingsInputClass, settingsSelectClass } from "./primitives";

import { MOOD, moodOf } from "../machines/mood";
import { usePrefs } from "../../api/placement";
const btn = "min-h-10 whitespace-nowrap rounded-xl px-3.5 text-xs font-medium disabled:opacity-40";

/** 応答が無く、起こせるときだけ出るボタン。名前は様子の表の 1 手（休んでいる = 起こす・応答が無い = 起こしてみる）。押すと裏で起こして待つ（状態は「起こしています」になる）。 */
export function WakeButton({ node, onChanged }: { node: InferenceNode; onChanged: () => void }) {
  const show = useToasts((s) => s.show);
  const wake = useMutation({
    mutationFn: () => wakeNode(node.id),
    onSuccess: () => { onChanged(); show(`${node.name} を起こしています`); },
    onError: (e) => show(e instanceof Error ? e.message : "起こせませんでした", "error"),
  });
  if (node.power.wake === "none" || !["asleep", "down", "cooldown"].includes(node.status)) return null;
  const mood = moodOf(node.status, node.rest);
  return <button type="button" className={`${btn} bg-sky-600 text-white`} disabled={wake.isPending} onClick={() => wake.mutate()}>{mood === "unreachable" ? "もう一度起こす" : MOOD[mood].act || MOOD.resting.act}</button>;
}

/** 直近の起こしが失敗したときの理由（状態の下に出す）。 */
export function WakeFailure({ node }: { node: InferenceNode }) {
  const last = node.wake_last;
  if (!last || last.ok !== false || !last.error || node.status === "up" || node.status === "waking") return null;
  return <p className="mt-1 text-xs text-red-600">起こせませんでした: {last.error}</p>;
}

/** 電源ボタンを押せる（power の操作を持つ）ハブの機器。 */
export const powerDevices = (hub?: HubView): HubDevice[] => (hub?.devices ?? []).filter((d) => d.actions.includes("power"));

/** 機械が知らせてきた MAC と送り先。欄が空なら入れ、人が打った別の値なら、知らせてきた値へ戻すボタンを出す。 */
function SeenAddress({ seen, value, set }: { seen: NonNullable<InferenceNode["wake_seen"]>; value: Partial<NodePower>; set: (v: Partial<NodePower>) => void }) {
  const auto = seen.auto && value.wake === "wol";
  const same = value.mac_address === seen.mac && (!seen.broadcast || value.broadcast === seen.broadcast);
  return (
    <div className={settingsHintClass} data-testid="wake-seen">
      {same ? `機械が知らせてきた値です（${seen.interface}）。${auto ? "変わったら自動で直します。" : ""}`
        : <>この機械が知らせてきた値: MAC {seen.mac}{seen.broadcast && `・送り先 ${seen.broadcast}`}（{seen.interface}）{" "}
          <button type="button" className={`${btn} ml-1`} onClick={() => set({ mac_address: seen.mac, broadcast: seen.broadcast })}>この値を使う</button></>}
      {seen.reason_text && <p className="mt-1">{seen.reason_text}</p>}
    </div>
  );
}

/** 起こし方（なし・Wake-on-LAN・家のハブ）と、MAC・送り先・ポート・待つ上限・自動の起こし（エキスパート）。value は部分でよい（空は既定）。 */
export function WakeFields({ value, onChange, idPrefix, hub, seen, wakeOn }: { wakeOn?: boolean; value: Partial<NodePower>; onChange: (v: Partial<NodePower>) => void; idPrefix: string; hub?: HubView; seen?: InferenceNode["wake_seen"] }) {
  const method = value.wake ?? "none";
  const set = (patch: Partial<NodePower>) => onChange({ ...value, ...patch });
  const devices = powerDevices(hub);
  const wolFields = method === "wol" || method === "homehub";
  const chosen = usePrefs().data?.chosen.wake;
  const [touched, setTouched] = useState(false);      // 押す前は、サーバーの値（wake_on）をそのまま見せる      // 「まかせ方」を選んだ後は、人の頼みを起こすかどうかはそちらが決める
  return (
    <SettingRows>
      <SettingRow label="起こし方" htmlFor={`${idPrefix}-method`} hint="Wake-on-LAN は BIOS と OS の設定が前提で、家の LAN の中だけへ送ります。家のハブは SwitchBot が電源ボタンを押すので、切った状態からも起こせます（Wi-Fi だけの機械向け）">
        <select id={`${idPrefix}-method`} className={settingsSelectClass} value={method} onChange={(e) => set({ wake: e.target.value as NodePower["wake"],
          ...(e.target.value === "wol" && !value.mac_address && seen ? { mac_address: seen.mac, broadcast: seen.broadcast } : {}) })}>
          <option value="none">起こさない</option>
          <option value="wol">Wake-on-LAN</option>
          <option value="homehub">家のハブ（SwitchBot で電源ボタンを押す）</option>
        </select>
      </SettingRow>
      {method === "homehub" && (
        <>
          {hub?.connected ? (
            <SettingRow label="ハブの機器" htmlFor={`${idPrefix}-device`} hint="電源ボタンを押す SwitchBot（電源の操作を許した機器だけ並びます）。押す前に機械が応答していないことを確かめ、押すのは 1 回だけです">
              <select id={`${idPrefix}-device`} className={settingsSelectClass} value={value.homehub_device ?? ""} onChange={(e) => set({ homehub_device: e.target.value })}>
                <option value="">選んでください</option>
                {devices.map((d) => <option key={d.id} value={d.id}>{d.name}</option>)}
                {value.homehub_device && !devices.some((d) => d.id === value.homehub_device) && <option value={value.homehub_device}>{value.homehub_device}（一覧に無い）</option>}
              </select>
            </SettingRow>
          ) : <p className={settingsHintClass} data-testid="hub-not-connected">家のハブがつながっていません。上の「家のハブ（QnapHomeHub）」でつなぐと、機器を選べます。</p>}
          <SettingRow label="Wake-on-LAN も使うとき、先に試す方" htmlFor={`${idPrefix}-order`} hint="MAC アドレスも入れたときだけ両方を試します。Wake-on-LAN が先なら、待つ上限まで待ってから家のハブへ進みます（機械が動いていると分かれば、ボタンは押しません）">
            <select id={`${idPrefix}-order`} className={settingsSelectClass} value={value.wake_order ?? "wol_first"} onChange={(e) => set({ wake_order: e.target.value as NodePower["wake_order"] })}>
              <option value="wol_first">Wake-on-LAN を先に</option>
              <option value="homehub_first">家のハブを先に</option>
            </select>
          </SettingRow>
        </>
      )}
      {wolFields && (
        <>
          {seen && <SeenAddress seen={seen} value={value} set={set} />}
          <SettingRow label={method === "homehub" ? "MAC アドレス（任意）" : "MAC アドレス"} htmlFor={`${idPrefix}-mac`} hint={`例 aa:bb:cc:dd:ee:ff（有線 LAN のもの）${seen && method === "wol" ? "。空にして保存すると、機械が知らせてきた値に戻ります" : ""}`}>
            <input id={`${idPrefix}-mac`} className={settingsInputClass} value={value.mac_address ?? ""} onChange={(e) => set({ mac_address: e.target.value })} placeholder="aa:bb:cc:dd:ee:ff" />
          </SettingRow>
          <SettingRow label="送り先（broadcast）" htmlFor={`${idPrefix}-bc`} hint="空なら、機械が知らせてきた値か、この AONEXIS がつながっている LAN の値を使います。家の LAN の範囲だけ">
            <input id={`${idPrefix}-bc`} className={settingsInputClass} value={value.broadcast ?? ""} onChange={(e) => set({ broadcast: e.target.value })} placeholder="192.168.1.255" />
          </SettingRow>
          <SettingRow label="ポート" htmlFor={`${idPrefix}-port`}>
            <input id={`${idPrefix}-port`} type="number" min={1} max={65535} className={settingsInputClass} value={value.wake_port ?? 9} onChange={(e) => set({ wake_port: Number(e.target.value) })} />
          </SettingRow>
        </>
      )}
      {method !== "none" && (
        <>
          <SettingRow label="起きるまで待つ上限（秒）" htmlFor={`${idPrefix}-timeout`}>
            <input id={`${idPrefix}-timeout`} type="number" min={10} max={900} className={settingsInputClass} value={value.wake_timeout_s ?? 120} onChange={(e) => set({ wake_timeout_s: Number(e.target.value) })} />
          </SettingRow>
          {/* 機械ごとに起こしてよいかは、この 1 つ（auto_wake と keep_asleep を一緒に変える。「まかせ方」を選んだ後は、入 = まかせ方のとおり） */}
          <SwitchRow label="休んでいたら自動で起こす" ariaLabel="休んでいたら自動で起こす" checked={touched || wakeOn === undefined ? !!value.auto_wake : wakeOn} onChange={(v) => { setTouched(true); set({ auto_wake: v, keep_asleep: !v }); }}
            hint={chosen ? "入の間は、「まかせ方」の「休んでいる機械」のとおりに起こします。切にすると、この機械だけ、人が頼んだ仕事でも起こす前に聞き、Add-on の頼みでは起こしません。予約した仕事と、控えへの写しは、切でも起こします。"
              : method === "homehub" ? "人がそばにいない時間にも電源が入ります。既定は切です。そのモデルが休んでいる機械にしか無いとき、起こして待ってから振ります" : "そのモデルが休んでいる機械にしか無いとき、起こして待ってから振ります（他の機械・この機械が使えるときは起こしません）"} />
        </>
      )}
    </SettingRows>
  );
}

/** 眠らせる・電源を切るが、どこにあるか。使えない機械なら、その理由（1 行）。 */
export function PowerLimit({ node }: { node: InferenceNode }) {
  const r = node.remote, refused = refusedPower(node);
  const why = r?.lent_power === false ? `眠らせる・電源を切るは、任されていません。${node.name} の画面の「ほかの機械へ貸す › 貸す物を変える」で、電源を選ぶと使えます。`
    : refused ? `${node.name} の OS が、AONEXIS に${refused}を許していません。${node.kind === "mac" ? "その Mac の「システム設定 › プライバシーとセキュリティ › オートメーション」で許す" : "その機械の polkit で、AONEXIS を動かしている利用者に許す"}と使えます（手順は docs/connect-machines.md）。`
    : !r?.paired ? "眠らせる・電源を切るは、使えません。6 桁の番号でつないだ機械だけの操作です（「機械を追加」からつなぎ直すと使えます）。起こすのは、下の「起こし方」を選ぶと使えます。"
    : r.can_manage === false ? `眠らせる・電源を切るは、使えません。${r.manage_reason || `この AONEXIS は ${node.name} の司令塔ではありません`}。`
    : !r.agent && !r.lent_power ? `眠らせる・電源を切るは、いまは使えません。${node.name} の代理（node-agent）が応答していません。`
    : `いま眠らせる・${r.lent_power ? "" : "再起動・"}電源を切るは、${node.name} の名前の横の「⋯」にあります。${(node.power.wake ?? "none") === "none" ? "使っていないときに自動で止めるには、先に「起こし方」を選んでください。" : ""}`;
  return <p className={settingsHintClass} data-testid={`power-limit-${node.id}`}>{why}</p>;
}

const idleAction = (power: Partial<NodePower>) => power.idle_action ?? (power.can_suspend ? "suspend" : "none");

/** 使っていないとき（そのまま・眠らせる・電源を切る）と、待つ時間。起こせて、代理で電源を操作できる機械だけ。 */
function IdleFields({ node, value, onChange, idPrefix }: { node: InferenceNode; value: Partial<NodePower>; onChange: (v: Partial<NodePower>) => void; idPrefix: string }) {
  const action = idleAction(value);
  const reports = !node.remote?.agent || !!node.remote.reports_use;
  const refused = refusedPower(node);            // 相手の OS が許していない操作（理由は PowerLimit が出す）
  return (
    <SettingRows>
      <SettingRow label="使っていないとき" htmlFor={`${idPrefix}-idle`} hint={action === "poweroff"
        ? "切った状態から Wake-on-LAN で起こすには、機械の BIOS の設定も要ります。起こせることを先に確かめてください"
        : `生成・端末の作業・常駐の Add-on など、使われている間は待ちます${reports ? "" : "。この機械は使用中かを知らせてこないので、電源を切る方は選べません"}`}>
        <select id={`${idPrefix}-idle`} className={settingsSelectClass} value={action} onChange={(e) => onChange({ ...value, idle_action: e.target.value as NodePower["idle_action"], can_suspend: e.target.value !== "none" })}>
          <option value="none">そのままにする</option>
          <option value="suspend" disabled={refused.includes("眠らせる") && action !== "suspend"}>眠らせる（サスペンド）</option>
          <option value="poweroff" disabled={(!reports || refused.includes("電源を切る")) && action !== "poweroff"}>電源を切る</option>
        </select>
      </SettingRow>
      {action !== "none" && (
        <SettingRow label="止めるまでの時間（分）" htmlFor={`${idPrefix}-idle-min`}>
          <input id={`${idPrefix}-idle-min`} type="number" min={1} max={1440} className={settingsInputClass} value={value.idle_suspend_min ?? ""}
            onChange={(e) => onChange({ ...value, idle_suspend_min: e.target.value ? Number(e.target.value) : undefined })}
            onBlur={() => { if (!value.idle_suspend_min) onChange({ ...value, idle_suspend_min: 30 }); }} />
        </SettingRow>
      )}
    </SettingRows>
  );
}

/** 登録済みのノードの起こし方の設定（エキスパート）。保存は power だけを PATCH する。 */
export function WakeSettings({ node, onChanged, hub }: { node: InferenceNode; onChanged: () => void | Promise<void>; hub?: HubView }) {
  const show = useToasts((s) => s.show);
  // 人が変えた欄だけを持つ。30 秒ごとの読み直しや自動の入力で打ちかけが消えず、触っていない欄を古い値で上書きしない
  const [draft, setDraft] = useState<Partial<NodePower>>({});
  const differs = (v: Partial<NodePower>) => Object.fromEntries(Object.entries(v).filter(([k, x]) => x !== node.power[k as keyof NodePower])) as Partial<NodePower>;
  const changed = differs(draft), value: Partial<NodePower> = { ...node.power, ...changed };
  const setValue = (v: Partial<NodePower>) => setDraft(differs(v));
  const save = useMutation({
    mutationFn: () => patchNode(node.id, { power: changed }),
    onSuccess: async () => { await onChanged(); setDraft({}); show("電源の設定を保存しました"); },
    onError: (e) => show(e instanceof Error ? e.message : "保存できませんでした", "error"),
  });
  const dirty = Object.keys(changed).length > 0;
  return (
    <div className="space-y-2" data-testid={`wake-settings-${node.id}`}>
      <WakeFields value={value} onChange={setValue} idPrefix={`wake-${node.id}`} hub={hub} seen={node.wake_seen} wakeOn={node.wake_on} />
      {(value.wake ?? "none") !== "none" && node.remote?.paired && node.remote.can_manage !== false && (isRemoteReady(node) || !!node.agent_power || idleAction(node.power) !== "none") && (
        <IdleFields node={node} value={value} onChange={setValue} idPrefix={`wake-${node.id}`} />)}
      {!!node.remote?.idle_wait?.length && <p className={settingsHintClass} data-testid={`idle-wait-${node.id}`}>まだ止めません: {node.remote.idle_wait.join("・")}</p>}
      {node.remote?.rest && <p className={settingsHintClass} data-testid={`rest-${node.id}`}>
        この 24 時間に自動で止めた回数: {node.remote.rest.count} / {node.remote.rest.limit} 回。
        {node.remote.rest.left_min > 0 && `使われなければ、あと約 ${node.remote.rest.left_min} 分で止めます。`}{node.remote.rest.reason}
      </p>}
      {dirty && <button type="button" className={`${btn} bg-accent-600 text-white`} disabled={save.isPending} onClick={() => save.mutate()}>電源の設定を保存</button>}
      {node.power.wake === "wol" && <p className={settingsHintClass}>休んでいる機械に届かないときは、機械側の設定（BIOS の Wake on LAN・OS のネットワークカード）を確かめてください。</p>}
      {node.power.wake === "homehub" && <p className={settingsHintClass}>起きないときは、SwitchBot が押せたか・機械の電源が入ったかを確かめてください。電源ボタンは自動では押し直しません（2 回押すと起きかけた機械を切るおそれがあるため）。</p>}
    </div>
  );
}

/** 家のハブ（QnapHomeHub）をつなぐ（エキスパート。設定に 1 回だけ）。鍵（hh_…）は暗号化して保存し、画面には出さない。 */
export function HomeHubSettings({ hub, onChanged }: { hub?: HubView; onChanged: () => void }) {
  const show = useToasts((s) => s.show);
  const [url, setUrl] = useState("");
  const [key, setKey] = useState("");
  const fail = (e: unknown) => show(e instanceof Error ? e.message : "操作できませんでした", "error");
  const connect = useMutation({
    mutationFn: () => connectHub(url.trim() || hub?.base_url || "", key.trim()),
    onSuccess: (h) => {
      const moved = !!url.trim() && !h.base_url.endsWith(url.trim().replace(/\/+$/, "").replace(/^https?:\/\//, ""));
      setKey(""); setUrl(""); onChanged();
      show(`ハブにつなぎました（機器 ${h.devices.length} 個）${moved ? `。その住所へは届かなかったので、同じ機械の Tailscale の住所（${h.base_url}）でつないでいます` : ""}`);
    },
    onError: fail,
  });
  const refresh = useMutation({ mutationFn: refreshHub, onSuccess: () => { onChanged(); show("機器の一覧を読み直しました"); }, onError: fail });
  const drop = useMutation({ mutationFn: disconnectHub, onSuccess: () => { onChanged(); show("ハブとのつなぎを外しました"); }, onError: fail });
  const devices = powerDevices(hub);
  return (
    <div className="space-y-2" data-testid="homehub-settings">
      <SettingRows>
        <SettingRow label="ハブの宛先" htmlFor="hub-url" hint="QnapHomeHub の LAN の住所（例 http://192.168.1.57:8787）。設定 egress.lan_allowed_hosts に書いた宛先だけ受けます。届かなければ、同じ機械の Tailscale の住所を自動で使います">
          <input id="hub-url" className={settingsInputClass} value={url || hub?.base_url || ""} onChange={(e) => setUrl(e.target.value)} placeholder="http://192.168.1.57:8787" />
        </SettingRow>
        <SettingRow label="ハブの鍵（hh_…）" htmlFor="hub-key" hint="QnapHomeHub の管理画面で、機器と操作（power）を絞って作った鍵です。暗号化して保存し、画面には出しません">
          <input id="hub-key" type="password" autoComplete="off" className={settingsInputClass} value={key} onChange={(e) => setKey(e.target.value)} placeholder={hub?.has_key ? "（保存済み）" : "hh_…"} />
        </SettingRow>
      </SettingRows>
      <div className="flex flex-wrap gap-2">
        <button type="button" className={`${btn} bg-accent-600 text-white`} disabled={!key.trim() || !(url.trim() || hub?.base_url) || connect.isPending} onClick={() => connect.mutate()}>つないで確かめる</button>
        {hub?.connected && <button type="button" className={`${btn} bg-zinc-100 dark:bg-zinc-800`} disabled={refresh.isPending} onClick={() => refresh.mutate()}>機器を読み直す</button>}
        {hub?.connected && <button type="button" className={`${btn} bg-zinc-100 text-red-600 dark:bg-zinc-800`} disabled={drop.isPending} onClick={() => drop.mutate()}>つなぎを外す</button>}
      </div>
      {hub?.connected
        ? <p className={settingsHintClass} data-testid="homehub-status">つながっています（電源を押せる機器 {devices.length} 個: {devices.map((d) => d.name).join("・") || "なし"}）</p>
        : <p className={settingsHintClass}>つなぐと、機械の起こし方に「家のハブ（SwitchBot）」を選べます。</p>}
    </div>
  );
}
