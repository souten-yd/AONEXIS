/** コンパニオン機器（M5Stack StopWatch など）の組み付けと取り消し（設定 › コンパニオン機器。2026-12-07 にアカウントから分けた）。
 *
 * 6 桁の番号を出す → 機器の設定ページに入れる → 機器専用の鍵が機器へ渡る（鍵は画面には出ない）。機器の鍵は
 * アシスタントとの会話・音声だけに使える。判断と強制はサーバー（backend/app/companion/）。設計は docs/design-companion-stopwatch.md。 */
import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../../api/client";
import { synthesizeSpeech } from "../../api/speech";
import { useAuth, useToasts } from "../../stores";
import { useExpert } from "../../components/ExpertSwitch";

const fieldCls = "min-h-11 max-w-full rounded-xl border border-zinc-300 bg-white px-2 text-sm text-zinc-900 dark:border-zinc-700 dark:bg-zinc-900 dark:text-zinc-100";

interface Device {
  id: string; name: string; state: "active" | "expired" | "revoked"; created_at: string; expires_at: string;
  last_seen_at: string; last_ip: string; firmware: string; model: string; voice: string; speech_rate: number; update_requested: boolean;
}
interface ModelChoice { id: string; name: string; where: "local" | "cloud"; hint: string }
interface VoiceChoice { id: string; name: string; gender: string }
interface VoiceList { voices: VoiceChoice[]; speed: { min: number; max: number; default: number; steps: number[] } }
interface DiagSummary {
  fw?: string; uptime_s?: number; reset?: string; battery_pct?: number; battery_mv?: number; charging?: boolean;
  rssi?: number; wifi_fail?: number; heap_free?: number; psram_free?: number; ota?: string; received_at?: string;
  last_error?: { t: number; m: string } | null;
}
interface DiagResponse { summary: DiagSummary | null; count: number; screenshot: { size: number; at: string } | null; shot_requested: boolean }
interface Firmware { version: string; size: number; sha256: string; published_at: string }
interface Code { code: string; expires_in: number }

const stateLabel = { active: "使えます", expired: "期限切れ", revoked: "取り消し済み" } as const;
const when = (iso: string) => (iso ? new Date(iso).toLocaleString("ja-JP", { dateStyle: "short", timeStyle: "short" }) : "まだ");

function DeviceDetail({ id }: { id: string }) {
  const qc = useQueryClient();
  const show = useToasts((s) => s.show);
  const diag = useQuery({
    queryKey: ["companion-diag", id], queryFn: () => api<DiagResponse>(`/companion/devices/${id}/diag?limit=1`),
    refetchInterval: (q) => (q.state.data?.shot_requested ? 4000 : 20000),
  });
  const shot = useMutation({
    mutationFn: () => api(`/companion/devices/${id}/screenshot`, { method: "POST" }),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ["companion-diag", id] }); show("画面を撮る頼みを出しました。機器が次に起きたときに届きます"); },
    onError: (e) => show(e instanceof Error ? e.message : "頼めませんでした", "error"),
  });
  const d = diag.data;
  const x = d?.summary;
  if (diag.isError) return <p className="mt-2 text-xs text-zinc-500">診断を読めません（管理者のみ）</p>;
  if (!d || !x) return <p className="mt-2 text-xs text-zinc-500">診断はまだ届いていません（機器が次に状態を更新したとき届きます）</p>;
  const age = x.received_at ? Math.round((Date.now() - Date.parse(x.received_at)) / 60000) : null;
  return (
    <div className="mt-2 space-y-2 rounded-xl bg-zinc-50 p-3 text-xs dark:bg-zinc-950/40" data-companion-detail={id}>
      <dl className="grid grid-cols-2 gap-x-4 gap-y-1 tabular-nums sm:grid-cols-3">
        <div><dt className="text-zinc-500">電池</dt><dd>{x.battery_pct ?? "?"}%（{x.battery_mv ?? "?"}mV）{x.charging ? "・充電中" : ""}</dd></div>
        <div><dt className="text-zinc-500">Wi-Fi</dt><dd>{x.rssi ? `${x.rssi}dBm` : "切断中"}・失敗 {x.wifi_fail ?? 0}</dd></div>
        <div><dt className="text-zinc-500">空きメモリ</dt><dd>{Math.round((x.heap_free ?? 0) / 1024)}KB・PSRAM {Math.round((x.psram_free ?? 0) / 1048576)}MB</dd></div>
        <div><dt className="text-zinc-500">稼働</dt><dd>{Math.round((x.uptime_s ?? 0) / 60)} 分・前回の再起動 {x.reset ?? "?"}</dd></div>
        <div><dt className="text-zinc-500">ファーム・OTA</dt><dd>{x.fw}・{x.ota}</dd></div>
        <div><dt className="text-zinc-500">診断の受信</dt><dd>{age === null ? "?" : `${age} 分前`}（{d.count} 件）</dd></div>
      </dl>
      {x.last_error && <p className="text-amber-700 dark:text-amber-300">最後のエラー: {x.last_error.m}</p>}
      <div className="flex flex-wrap items-center gap-3">
        <button type="button" onClick={() => shot.mutate()} disabled={shot.isPending || d.shot_requested}
          className="min-h-11 rounded-xl border border-zinc-300 px-3 dark:border-zinc-700">{d.shot_requested ? "撮影待ち…" : "画面を撮る"}</button>
        {d.screenshot && <span className="text-zinc-500">写し: {new Date(d.screenshot.at).toLocaleString("ja-JP", { dateStyle: "short", timeStyle: "short" })}</span>}
      </div>
      {d.screenshot && (
        <img alt="機器の画面の写し" className="h-[233px] w-[233px] rounded-full border border-zinc-300 bg-black dark:border-zinc-700"
          src={`/api/v1/companion/devices/${id}/screenshot?t=${encodeURIComponent(d.screenshot.at)}`} />
      )}
    </div>
  );
}

interface UsbPort { port: string; serial: string; busy: boolean; device?: Device }
type FleetRole = "display" | "watch";
interface FleetDevice { id: string; name: string; board: "cores3" | "stopwatch" | null; registered: boolean }
interface FleetPreviewResult { dry_run: true; can_write: false; eligible: boolean; usb_role: FleetRole }
interface UsbStatus { ports: UsbPort[]; fleet_preview?: { devices: FleetDevice[] }; wifi: { ssid: string; url: string; has_pass: boolean; ssid2: string; has_pass2: boolean }; url_hint: string }
interface UsbResult { message: string; secondary_supported?: boolean; launcher: string; test: { ok?: number }; device: Device }

/** Experimental and read-only: selectors never start USB enrollment or a pairing. */
function FleetUsbPreview({ ports, devices }: { ports: UsbPort[]; devices: FleetDevice[] }) {
  const [display, setDisplay] = useState("");
  const [watch, setWatch] = useState("");
  const [role, setRole] = useState<FleetRole>("display");
  const [port, setPort] = useState("");
  const [seen, setSeen] = useState<Partial<Record<FleetRole, boolean>>>({});
  const check = useMutation({
    mutationFn: (target: { display_id: string; watch_id: string; usb_role: FleetRole; port: string }) =>
      api<FleetPreviewResult>("/companion/usb/fleet-preview", { method: "POST", json: target }),
    onSuccess: (result, target) => {
      // Keep only results from this page/selection, not a reusable pairing or a credential.
      if (result.dry_run === true && result.can_write === false && result.usb_role === target.usb_role) {
        setSeen((old) => ({ ...old, [target.usb_role]: result.eligible === true }));
      }
    },
  });
  const expect = role === "display" ? display : watch;
  const connected = ports.filter((p) => p.device?.id === expect && !p.busy);
  const changed = (update: () => void) => { check.reset(); update(); };
  const deviceSelect = (title: string, value: string, other: string, match: "cores3" | "stopwatch", set: (id: string) => void) => (
    <label className="flex min-w-0 flex-col text-xs text-zinc-500">
      {title}
      <select className={fieldCls} value={value} disabled={check.isPending} onChange={(e) => changed(() => { set(e.target.value); setPort(""); setSeen({}); })}>
        <option value="">機器を選択</option>
        {devices.filter((d) => d.id !== other && (d.board === match || d.board === null)).map((d) =>
          <option value={d.id} key={d.id}>{d.name}{d.board === null ? "（機種未確認）" : ""}</option>)}
      </select>
    </label>
  );
  return (
    <details className="mt-3 border-t border-zinc-200 pt-3 dark:border-zinc-800" data-fleet-usb-preview>
      <summary className="min-h-11 cursor-pointer text-sm font-medium">艦隊ペアの事前確認（試験）</summary>
      <p className="text-xs text-zinc-500">USB登録済みの2台を選び、つないだ機器を確認します。機器や設定への書き込みは行いません。</p>
      <div className="mt-2 grid gap-2 sm:grid-cols-2">
        {deviceSelect("表示役（CoreS3）", display, watch, "cores3", setDisplay)}
        {deviceSelect("操作役（StopWatch）", watch, display, "stopwatch", setWatch)}
        <label className="flex min-w-0 flex-col text-xs text-zinc-500">USBでつないだ役割
          <select className={fieldCls} value={role} disabled={check.isPending} onChange={(e) => changed(() => { setRole(e.target.value as FleetRole); setPort(""); })}>
            <option value="display">表示役</option><option value="watch">操作役</option>
          </select>
        </label>
        <label className="flex min-w-0 flex-col text-xs text-zinc-500">確認するUSBの口
          <select className={fieldCls} value={port} disabled={!connected.length || check.isPending} onChange={(e) => changed(() => setPort(e.target.value))}>
            <option value="">USBの口を選択</option>
            {connected.map((p) => <option key={p.port} value={p.port}>{p.port}</option>)}
          </select>
        </label>
      </div>
      <button type="button" disabled={!display || !watch || !connected.some((p) => p.port === port) || check.isPending}
        onClick={() => {
          setSeen((old) => ({ ...old, [role]: undefined }));
          check.mutate({ display_id: display, watch_id: watch, usb_role: role, port });
        }} className={fieldCls + " mt-2 disabled:opacity-40"}>{check.isPending ? "確認中…" : "書き込まずに確認"}</button>
      {check.isSuccess && (
        <p role="status" className="mt-2 text-sm">{check.data.eligible
          ? "2台の役割と、つないだUSB機器が一致しました。まだペアは保存されていません。"
          : "USB機器は一致しましたが、登録時の機種情報がない機器があります。まだペアは保存されていません。"}</p>
      )}
      {check.isError && <p role="alert" className="mt-2 text-sm">{check.error instanceof Error ? check.error.message : "確認できませんでした"}</p>}
      <ul aria-label="今回のUSB確認" className="mt-2 text-xs text-zinc-500">
        <li>表示役（CoreS3）：{seen.display === true ? "確認済み" : seen.display === false ? "機種未確認" : "未確認"}</li>
        <li>操作役（StopWatch）：{seen.watch === true ? "確認済み" : seen.watch === false ? "機種未確認" : "未確認"}</li>
      </ul>
      {seen.display && seen.watch && <p className="mt-2 text-sm">両方のUSB機器を確認しました。ゲーム内での接続はまだ行っていません。</p>}
      <details className="mt-3 text-sm">
        <summary className="min-h-11 cursor-pointer">STARWAKEを機器だけで接続する手順（試験版）</summary>
        <p>両機器にBluetooth対応のM5OSとSTARWAKEが入っている場合の手順です。実機での接続は未検証です。</p>
        <ol className="my-2 list-decimal space-y-1 pl-5">
          <li>CoreS3でSTARWAKEを開き、ENABLE DECKを押します。</li>
          <li>StopWatchでSTARWAKEを開き、CoreS3に出た6桁のPINを入力してGを押します。</li>
          <li>StopWatchにREADY FOR ORDERSが出てから操作します。</li>
          <li>遊び終わったら、CoreS3でDECK LINKED: OFF（未接続ならDECK OPEN: OFF）を押し、StopWatchでDISCONNECTを押します。</li>
        </ol>
        <p>遊ぶときにControlDeckやWi-Fiは不要です。この画面はPINを発行・受信・保存しません。接続できない場合は、CoreS3でいったんデッキを閉じて開き直し、今表示されているPINを使います。</p>
      </details>
    </details>
  );
}

/** USB でつないだ M5 の機器（ランチャー入り）へ、預けた Wi-Fi・住所・鍵をまとめて書き込む（管理者だけ。番号も機器の設定ページも要らない）。 */
function UsbSetup() {
  const qc = useQueryClient();
  const show = useToasts((s) => s.show);
  const status = useQuery({ queryKey: ["companion-usb"], queryFn: () => api<UsbStatus>("/companion/usb"), refetchInterval: 5000, retry: false });
  const [ssid, setSsid] = useState<string | null>(null);
  const [pass, setPass] = useState("");
  const [url, setUrl] = useState<string | null>(null);
  const [ssid2, setSsid2] = useState<string | null>(null);
  const [pass2, setPass2] = useState("");
  const [name, setName] = useState("");
  const [result, setResult] = useState<UsbResult | null>(null);
  const wifi = status.data?.wifi;
  const curSsid = ssid ?? wifi?.ssid ?? "";
  const curUrl = url ?? (wifi?.url || status.data?.url_hint || "");
  const curSsid2 = ssid2 ?? wifi?.ssid2 ?? "";
  const save = useMutation({
    mutationFn: () => api("/companion/usb/wifi", { method: "PUT", json: {
      ssid: curSsid, url: curUrl, ...(pass ? { password: pass } : {}),
      // 予備は触ったときだけ送る。名前を空にして保存すると予備を消す
      ...(ssid2 !== null ? { ssid2 } : {}), ...(pass2 ? { password2: pass2 } : {}),
    } }),
    onSuccess: () => { setPass(""); setSsid(null); setUrl(null); setSsid2(null); setPass2(""); qc.invalidateQueries({ queryKey: ["companion-usb"] }); show("Wi-Fi を預かりました"); },
    onError: (e) => show(e instanceof Error ? e.message : "保存できませんでした", "error"),
  });
  const prov = useMutation({
    mutationFn: (port: string) => api<UsbResult>("/companion/usb/provision", { method: "POST", json: { port, ...(name.trim() ? { name: name.trim() } : {}) } }),
    onSuccess: (r) => { setResult(r); qc.invalidateQueries({ queryKey: ["companion-devices"] }); qc.invalidateQueries({ queryKey: ["companion-usb"] }); },
    onError: (e) => show(e instanceof Error ? e.message : "書き込めませんでした", "error"),
  });
  if (status.isError || !status.data) return null;   // 管理者だけ
  const ready = !!wifi?.ssid && wifi.has_pass && !!wifi.url;
  const ports = status.data.ports;
  return (
    <div className="mt-3 rounded-xl border border-zinc-200 p-3 dark:border-zinc-800" data-companion-usb>
      <h3 className="text-sm font-medium">USB でつないで登録</h3>
      <p className="mt-1 text-xs leading-relaxed text-zinc-500">
        ランチャーの入った M5 の機器をこの PC に USB でつなぎ、「登録する」を押すと、Wi-Fi・ControlDeck の住所・機器の鍵をまとめて書き込みます。
        以後、機器は Wi-Fi でアプリを取れます。
      </p>
      <details className="mt-2" open={!ready}>
        <summary className="min-h-11 cursor-pointer py-2 text-xs text-zinc-600 dark:text-zinc-400">
          家の Wi-Fi {ready ? `: ${wifi!.ssid}（預かり済み）` : "（先に 1 回だけ入れてください）"}
        </summary>
        <div className="flex flex-wrap items-end gap-2">
          <label className="flex flex-col text-xs text-zinc-500">Wi-Fi の名前（2.4GHz）
            <input className={fieldCls} value={curSsid} onChange={(e) => setSsid(e.target.value)} autoComplete="off" data-usb-ssid /></label>
          <label className="flex flex-col text-xs text-zinc-500">パスワード
            <input className={fieldCls} type="password" value={pass} onChange={(e) => setPass(e.target.value)} autoComplete="new-password"
              placeholder={wifi?.has_pass ? "（変えないなら空のまま）" : ""} data-usb-pass /></label>
          <label className="flex flex-col text-xs text-zinc-500">機器から見た ControlDeck の住所
            <input className={fieldCls} value={curUrl} onChange={(e) => setUrl(e.target.value)} data-usb-url /></label>
        </div>
        <details className="mt-1" open={!!wifi?.ssid2} data-usb-secondary>
          <summary className="min-h-11 cursor-pointer py-2 text-xs text-zinc-600 dark:text-zinc-400">
            予備の接続先（任意）{wifi?.ssid2 ? `: ${wifi.ssid2}` : ""}
          </summary>
          <p className="text-xs text-zinc-500">上の Wi-Fi が見つからないときだけ、機器はこちらへつなぎます。名前を空にして保存すると予備を消します。</p>
          <div className="mt-1 flex flex-wrap items-end gap-2">
            <label className="flex flex-col text-xs text-zinc-500">予備の Wi-Fi の名前
              <input className={fieldCls} value={curSsid2} onChange={(e) => setSsid2(e.target.value)} autoComplete="off" maxLength={32} data-usb-ssid2 /></label>
            <label className="flex flex-col text-xs text-zinc-500">予備のパスワード
              <input className={fieldCls} type="password" value={pass2} onChange={(e) => setPass2(e.target.value)} autoComplete="new-password"
                placeholder={wifi?.has_pass2 ? "（変えないなら空のまま）" : ""} data-usb-pass2 /></label>
          </div>
        </details>
        <div className="mt-2">
          <button type="button" onClick={() => save.mutate()} disabled={save.isPending || !curSsid || !curUrl || (!pass && !wifi?.has_pass) || (!!curSsid2 && !pass2 && (!wifi?.has_pass2 || curSsid2 !== wifi?.ssid2))}
            className="min-h-11 rounded-xl border border-zinc-300 px-3 text-sm disabled:opacity-40 dark:border-zinc-700">保存</button>
        </div>
      </details>
      <details className="mt-2" open={!!name} data-usb-name-box>
        <summary className="min-h-11 cursor-pointer py-2 text-xs text-zinc-600 dark:text-zinc-400">
          機器の名前{name.trim() ? `: ${name.trim()}` : "（自動）"}
        </summary>
        <label className="flex flex-col text-xs text-zinc-500">名前（任意。入れなければ機種から自動で付けます）
          <input className={fieldCls} value={name} maxLength={32} placeholder="自動（StopWatch・CoreS3 など）"
            onChange={(e) => setName(e.target.value)} data-usb-name /></label>
      </details>
      {ports.length === 0 ? (
        <p className="mt-2 text-xs text-zinc-500">USB の M5 の機器は見つかりません（つなぐと数秒で出ます）</p>
      ) : (
        <ul className="mt-2 space-y-1">
          {ports.map((p) => (
            <li key={p.port} className="flex flex-wrap items-center gap-2 text-xs" data-usb-port={p.port}>
              <span className="font-medium">{p.device ? p.device.name : `M5 の機器 ${p.serial ? `…${p.serial.slice(-5)}` : ""}`}</span>
              {p.device
                ? <span className="text-emerald-700 dark:text-emerald-300" data-usb-registered>登録済み・最後の通信 {when(p.device.last_seen_at)}</span>
                : <span className="text-zinc-500">未登録</span>}
              <span className="font-mono text-[11px] text-zinc-500">{p.port.replace("/dev/", "")}</span>
              {p.busy && <span className="text-amber-700 dark:text-amber-300">別のプログラムが使用中</span>}
              <button type="button" onClick={() => { setResult(null); prov.mutate(p.port); }} disabled={!ready || p.busy || prov.isPending}
                className="min-h-11 rounded-xl bg-accent-600 px-4 text-sm font-medium text-white disabled:opacity-40">
                {prov.isPending && prov.variables === p.port ? "書き込み中…（最長 1 分）" : p.device ? "登録し直す" : "登録する"}</button>
            </li>
          ))}
        </ul>
      )}
      {status.data.fleet_preview && <FleetUsbPreview ports={ports} devices={status.data.fleet_preview.devices} />}
      {result && (
        <p role="status" data-usb-result className={`mt-2 text-sm ${result.test.ok ? "text-emerald-700 dark:text-emerald-300" : "text-amber-700 dark:text-amber-300"}`}>
          {result.device.name}: {result.message}
          {result.secondary_supported === false && " （この機器のランチャーは予備の接続先に未対応です。ランチャーを更新すると使えます）"}
        </p>
      )}
    </div>
  );
}

interface WatchApp {
  id: string; name: string; repo: string; importable: boolean; device: boolean; latest: Firmware | null; boards?: Record<string, Firmware | null>;
  builtin?: boolean; removable?: boolean; sd_root?: string; sd_last?: string[]; checked_at?: string; latest_release?: string; error?: string;
}
interface Inspect {
  repo: string; id: string; name: string; version: string; boards: Record<string, string>; sd_root: string; sd_last: string[];
  data: { root: string; files: number; bytes: number } | null; problems: string[]; ok: boolean;
}

const BOARD_LABEL: Record<string, string> = { stopwatch: "StopWatch", cores3: "CoreS3" };

// 機種ごとの版（ランチャーは自分の機種の版だけを目録で受け取る）。古い応答（boards なし）は StopWatch の版だけ
function boardVersions(a: WatchApp) {
  const boards = a.boards ?? { stopwatch: a.latest };
  const parts = Object.entries(boards).map(([b, f]) => `${BOARD_LABEL[b] ?? b} ${f ? `版 ${f.version}・${(f.size / 1024).toFixed(0)} KiB` : "未登録"}`);
  if (!parts.length) return "未登録";
  // 機種ごとに 1 かたまり（狭い幅では機種の切れ目で折り返す）
  return parts.map((p, i) => <span key={p} className="mr-2 inline-block whitespace-nowrap" data-watch-board>{p}{i < parts.length - 1 ? " /" : ""}</span>);
}

/** 登録の管理（管理者だけ）。URL を貼る → 確かめる（最新 Release の manifest を読んで id・名前を見せる）→ 登録（最初の取り込みも）。
 *  登録できるのは souten-yd の repo だけ（判断はサーバー）。細部（置き場・sd_last・直近の失敗の詳細）はエキスパートの時だけ。 */
function AppRegistry({ apps }: { apps: WatchApp[] }) {
  const qc = useQueryClient();
  const show = useToasts((s) => s.show);
  const expert = useExpert();
  const [url, setUrl] = useState("");
  const [seen, setSeen] = useState<Inspect | null>(null);
  const [purge, setPurge] = useState(false);
  const refresh = () => qc.invalidateQueries({ queryKey: ["companion-apps"] });
  const fail = (e: unknown) => show(e instanceof Error ? e.message : "失敗しました", "error");
  const inspect = useMutation({
    mutationFn: () => api<Inspect>("/companion/apps/inspect", { method: "POST", json: { url } }),
    onSuccess: (r) => setSeen(r), onError: (e) => { setSeen(null); fail(e); },
  });
  const register = useMutation({
    mutationFn: () => api<{ app: Inspect; imported: boolean; import_error: string }>("/companion/apps/register", { method: "POST", json: { url } }),
    onSuccess: (r) => {
      setSeen(null); setUrl(""); refresh();
      show(r.imported ? `「${r.app.name}」を登録して取り込みました` : `「${r.app.name}」を登録しました（取り込みは失敗: ${r.import_error}）`, r.imported ? "success" : "error");
    },
    onError: fail,
  });
  const check = useMutation({
    mutationFn: () => api<{ results: { id: string; imported: boolean; error: string }[] }>("/companion/apps/check", { method: "POST" }),
    onSuccess: (r) => {
      refresh();
      const n = r.results.filter((x) => x.imported).length; const bad = r.results.filter((x) => x.error).length;
      show(`確かめました（取り込み ${n} 件${bad ? `・失敗 ${bad} 件` : ""}）`, bad ? "error" : "success");
    },
    onError: fail,
  });
  const remove = useMutation({
    mutationFn: (id: string) => api(`/companion/apps/${id}?purge=${purge}`, { method: "DELETE" }),
    onSuccess: () => { refresh(); show("目録から外しました"); }, onError: fail,
  });
  return (
    <div className="mt-3 rounded-xl border border-zinc-200 p-3 dark:border-zinc-800" data-app-registry>
      <div className="flex flex-wrap items-center gap-2">
        <h4 className="flex-1 text-sm font-semibold">アプリを登録する</h4>
        <button type="button" onClick={() => check.mutate()} disabled={check.isPending}
          className="min-h-11 rounded-xl border border-zinc-300 px-3 text-sm dark:border-zinc-700">{check.isPending ? "確かめ中…" : "今すぐ確かめる"}</button>
      </div>
      <p className="mt-1 text-xs leading-relaxed text-zinc-500">GitHub の URL を貼ると、最新の Release を読んで目録に載せます。以後は新しい Release が出ると自動で取り込みます。登録できるのは souten-yd の repo だけです。</p>
      <div className="mt-2 flex flex-wrap gap-2">
        <input value={url} onChange={(e) => { setUrl(e.target.value); setSeen(null); }} placeholder="https://github.com/souten-yd/…" aria-label="アプリの GitHub の URL"
          className={`${fieldCls} min-w-0 flex-1 basis-60`} />
        <button type="button" onClick={() => inspect.mutate()} disabled={!url.trim() || inspect.isPending}
          className="min-h-11 rounded-xl border border-zinc-300 px-3 text-sm disabled:opacity-50 dark:border-zinc-700">{inspect.isPending ? "確認中…" : "確かめる"}</button>
      </div>
      {seen && (
        <div className="mt-2 rounded-lg bg-zinc-50 p-2 text-xs leading-relaxed dark:bg-zinc-800/50" data-app-inspect>
          <div className="text-sm font-medium">{seen.name} <span className="font-normal text-zinc-500">({seen.id}・版 {seen.version})</span></div>
          <div className="text-zinc-500">{seen.repo}・{Object.keys(seen.boards).map((b) => BOARD_LABEL[b] ?? b).join(" / ")}{seen.data ? `・素材 ${seen.data.files} 件` : ""}</div>
          {expert && <div className="break-all text-zinc-500">置き場 {seen.sd_root}{seen.sd_last.length ? `・最後 ${seen.sd_last.join(", ")}` : ""}</div>}
          {seen.problems.map((p) => <div key={p} className="text-red-600">{p}</div>)}
          <button type="button" onClick={() => register.mutate()} disabled={!seen.ok || register.isPending}
            className="mt-2 min-h-11 rounded-xl bg-zinc-900 px-4 text-sm text-white disabled:opacity-50 dark:bg-zinc-100 dark:text-zinc-900">{register.isPending ? "登録中…" : "登録して取り込む"}</button>
        </div>
      )}
      {expert && (
        <label className="mt-2 flex items-center gap-2 text-xs text-zinc-500">
          <input type="checkbox" checked={purge} onChange={(e) => setPurge(e.target.checked)} />外すとき置き場の bin・素材も消す（既定は残す）
        </label>
      )}
      <ul className="mt-2 space-y-1">
        {apps.filter((a) => a.removable).map((a) => (
          <li key={a.id} className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs" data-registered-app={a.id}>
            <span className="min-w-0 flex-1 basis-40 break-all text-zinc-500">{a.repo}{a.checked_at ? `・確かめた ${new Date(a.checked_at).toLocaleString("ja-JP", { dateStyle: "short", timeStyle: "short" })}` : ""}</span>
            {a.error && <span className="basis-full text-red-600" data-app-error>{a.error}</span>}
            {expert && <span className="basis-full text-zinc-500 break-all">置き場 {a.sd_root}{a.sd_last?.length ? `・最後 ${a.sd_last.join(", ")}` : ""}{a.latest_release ? `・最新 Release ${a.latest_release}` : ""}</span>}
            <button type="button" onClick={() => { if (window.confirm(`「${a.name}」を目録から外しますか${purge ? "（置き場も消します）" : ""}？`)) remove.mutate(a.id); }}
              disabled={remove.isPending} className="min-h-11 rounded-xl border border-zinc-300 px-3 dark:border-zinc-700">解除</button>
          </li>
        ))}
      </ul>
    </div>
  );
}

function WatchApps() {
  const qc = useQueryClient();
  const show = useToasts((s) => s.show);
  const canManage = useAuth((st) => st.can)("settings.manage");
  const apps = useQuery({ queryKey: ["companion-apps"], queryFn: () => api<{ apps: WatchApp[] }>("/companion/apps") });
  const run = useMutation({
    mutationFn: (id: string) => api(`/companion/apps/${id}/import`, { method: "POST" }),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ["companion-apps"] }); show("GitHub の最新 Release を取り込みました（sha256 を照合済み）"); },
    onError: (e) => show(e instanceof Error ? e.message : "取り込めませんでした", "error"),
  });
  return (
    <div className="mt-4 border-t border-zinc-200 pt-3 dark:border-zinc-800" data-watch-apps>
      <h3 className="text-sm font-semibold">時計のアプリ</h3>
      <p className="mt-1 text-xs leading-relaxed text-zinc-500">ランチャーが入れるアプリの目録です。時計には、その機種の版があるアプリだけが出ます。新しい Release は自動で取り込みます（時計が目録を見に来たとき）。押すと今すぐ取り込みます。</p>
      <ul className="mt-2 space-y-2">
        {(apps.data?.apps ?? []).map((a) => (
          <li key={a.id} className="flex flex-wrap items-center gap-x-3 gap-y-1 rounded-xl border border-zinc-200 p-3 text-sm dark:border-zinc-800" data-watch-app={a.id}>
            <div className="min-w-0 flex-1 basis-40">
              <div className="truncate font-medium">{a.name} <span className="font-normal text-zinc-500">({a.id})</span></div>
              <div className="text-xs text-zinc-500 tabular-nums">
                {a.device ? boardVersions(a) : `${a.latest ? `版 ${a.latest.version}` : "未登録"}・記録のみ（配らない）`}
              </div>
            </div>
            {a.importable && (
              <button type="button" onClick={() => run.mutate(a.id)} disabled={run.isPending}
                className="min-h-11 rounded-xl border border-zinc-300 px-3 dark:border-zinc-700">{run.isPending && run.variables === a.id ? "取り込み中…" : "最新を取り込む"}</button>
            )}
          </li>
        ))}
      </ul>
      {canManage && <AppRegistry apps={apps.data?.apps ?? []} />}
    </div>
  );
}

export function CompanionSettings() {
  const qc = useQueryClient();
  const show = useToasts((s) => s.show);
  const devices = useQuery({ queryKey: ["companion-devices"], queryFn: () => api<{ devices: Device[] }>("/companion/devices"), refetchInterval: 15000 });
  const firmware = useQuery({ queryKey: ["companion-firmware"], queryFn: () => api<{ latest: Firmware | null }>("/companion/firmware") });
  const latest = firmware.data?.latest ?? null;
  const [code, setCode] = useState<{ value: string; until: number } | null>(null);
  const [left, setLeft] = useState(0);
  const [open, setOpen] = useState<string | null>(null);
  useEffect(() => {
    if (!code) return;
    const tick = () => {
      const remain = Math.max(0, Math.round((code.until - Date.now()) / 1000));
      setLeft(remain);
      if (remain === 0) setCode(null);
    };
    tick();
    const timer = window.setInterval(tick, 1000);
    return () => window.clearInterval(timer);
  }, [code]);
  const issue = useMutation({
    mutationFn: () => api<Code>("/companion/pairing-codes", { method: "POST" }),
    onSuccess: (r) => setCode({ value: r.code, until: Date.now() + r.expires_in * 1000 }),
    onError: (e) => show(e instanceof Error ? e.message : "番号を出せませんでした", "error"),
  });
  const revoke = useMutation({
    mutationFn: (id: string) => api(`/companion/devices/${id}`, { method: "DELETE" }),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ["companion-devices"] }); show("機器を取り消しました"); },
    onError: (e) => show(e instanceof Error ? e.message : "取り消せませんでした", "error"),
  });
  const update = useMutation({
    mutationFn: (id: string) => api(`/companion/devices/${id}/update`, { method: "POST" }),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ["companion-devices"] }); show("更新を頼みました。機器が次に起きたときに入ります"); },
    onError: (e) => show(e instanceof Error ? e.message : "更新を頼めませんでした", "error"),
  });
  const models = useQuery({ queryKey: ["companion-models"], queryFn: () => api<{ models: ModelChoice[] }>("/companion/models"), staleTime: 60000 });
  const setModel = useMutation({
    mutationFn: (v: { id: string; model: string }) => api(`/companion/devices/${v.id}/model`, { method: "PUT", json: { model: v.model } }),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ["companion-devices"] }); show("この機器で使う LLM を変えました（ControlDeck の設定は変わりません）"); },
    onError: (e) => show(e instanceof Error ? e.message : "LLM を変えられませんでした", "error"),
  });
  const choices = models.data?.models ?? [];
  const voices = useQuery({ queryKey: ["companion-voices"], queryFn: () => api<VoiceList>("/companion/voices"), staleTime: 60000 });
  const setVoice = useMutation({
    mutationFn: (v: { id: string; voice?: string; speed?: number }) =>
      api(`/companion/devices/${v.id}/voice`, { method: "PUT", json: { voice: v.voice, speed: v.speed } }),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ["companion-devices"] }); show("この機器の読み上げの声を変えました（ControlDeck の設定は変わりません）"); },
    onError: (e) => show(e instanceof Error ? e.message : "声を変えられませんでした", "error"),
  });
  const sample = useMutation({
    // 試聴は既存の TTS（POST /speech/tts・Models の TTS と同じ合成）。選んだ声・速さ（空は既定）で鳴らす
    mutationFn: async (d: Device) => {
      const voice = voices.data?.voices.find((option) => option.id === d.voice)?.id || undefined;
      const blob = await synthesizeSpeech({ text: "この声で話します。", lang: "ja", voice, speed: d.speech_rate || undefined });
      const url = URL.createObjectURL(blob);
      const audio = new Audio(url);
      audio.onended = () => URL.revokeObjectURL(url);
      await audio.play();
    },
    onError: (e) => show(e instanceof Error ? e.message : "試聴できませんでした", "error"),
  });
  const newer = (a: string, b: string) => {
    const x = a.split(".").map(Number), y = b.split(".").map(Number);
    for (let i = 0; i < 3; i++) if ((x[i] ?? 0) !== (y[i] ?? 0)) return (x[i] ?? 0) > (y[i] ?? 0);
    return false;
  };
  const list = devices.data?.devices ?? [];
  return (
    <section className="mb-4 rounded-2xl border border-zinc-200 bg-white p-4 dark:border-zinc-800 dark:bg-zinc-900 md:p-5" data-companion-settings>
      <h2 className="text-sm font-semibold">機器の登録</h2>
      <p className="mt-1 text-xs leading-relaxed text-zinc-500">
        M5Stack StopWatch などの小さな機器から、AI アシスタントへ声で話しかけられます。機器の設定ページ（機器の画面に出ます）に、
        下の 6 桁の番号を入れてください。機器の鍵はアシスタントの会話と音声にだけ使え、いつでも取り消せます。
      </p>
      <div className="mt-3 flex flex-wrap items-center gap-3">
        <button type="button" onClick={() => issue.mutate()} disabled={issue.isPending}
          className="min-h-11 rounded-xl bg-accent-600 px-4 text-sm font-medium text-white disabled:opacity-40">組み付けの番号を出す</button>
        {code && (
          <div role="status" data-companion-code className="flex items-baseline gap-2">
            <span className="font-mono text-3xl font-semibold tracking-[0.3em] tabular-nums">{code.value}</span>
            <span className="text-xs text-zinc-500 tabular-nums">あと {Math.floor(left / 60)}:{String(left % 60).padStart(2, "0")}（1 回だけ使えます）</span>
          </div>
        )}
      </div>
      <UsbSetup />
      {list.length > 0 && (
        <ul className="mt-4 divide-y divide-zinc-200 dark:divide-zinc-800">
          {list.map((d) => (
            <li key={d.id} className="flex flex-wrap items-center justify-between gap-3 py-2" data-companion-device={d.id}>
              <div className="min-w-0 text-sm">
                <div className="truncate font-medium">{d.name} <span className="text-xs font-normal text-zinc-500">{stateLabel[d.state]}</span></div>
                <div className="text-xs text-zinc-500 tabular-nums">最後の通信 {when(d.last_seen_at)}・鍵の期限 {when(d.expires_at)}</div>
                <div className="text-xs text-zinc-500 tabular-nums" data-companion-firmware>
                  ファーム {d.firmware || "不明"}{latest ? `・新しい版 ${latest.version}` : "・配る版は未登録"}
                  {d.update_requested ? "（更新待ち）" : ""}
                </div>
                {d.state === "active" && (
                  <label className="mt-1 flex flex-wrap items-center gap-2 text-xs text-zinc-500">
                    使う LLM（この機器だけ）
                    <select value={choices.some((c) => c.id === d.model) ? d.model : ""} data-companion-model={d.id}
                      onChange={(e) => setModel.mutate({ id: d.id, model: e.target.value })} disabled={setModel.isPending}
                      className="min-h-11 max-w-full rounded-xl border border-zinc-300 bg-white px-2 text-sm text-zinc-900 dark:border-zinc-700 dark:bg-zinc-900 dark:text-zinc-100">
                      {choices.map((c) => <option key={c.id} value={c.id}>{c.name}（{c.where === "cloud" ? "クラウド・外へ出ます" : "手元"}）</option>)}
                    </select>
                  </label>
                )}
                {d.state === "active" && voices.data && (
                  <div className="mt-1 flex flex-wrap items-center gap-2 text-xs text-zinc-500" data-companion-voice-row={d.id}>
                    <span>読み上げの声（この機器だけ）</span>
                    <select value={voices.data.voices.some((v) => v.id === d.voice) ? d.voice : ""} data-companion-voice={d.id} aria-label="読み上げの声"
                      onChange={(e) => setVoice.mutate({ id: d.id, voice: e.target.value })} disabled={setVoice.isPending}
                      className={fieldCls}>
                      {voices.data.voices.map((v) => <option key={v.id} value={v.id}>{v.name}</option>)}
                    </select>
                    <select value={String(d.speech_rate || 0)} data-companion-speed={d.id} aria-label="読み上げの速さ"
                      onChange={(e) => setVoice.mutate({ id: d.id, speed: Number(e.target.value) })} disabled={setVoice.isPending}
                      className={fieldCls}>
                      <option value="0">速さ: 既定（{voices.data.speed.default}）</option>
                      {[...new Set([...voices.data.speed.steps, ...(d.speech_rate ? [d.speech_rate] : [])])].sort((a, b) => a - b)
                        .map((n) => <option key={n} value={String(n)}>速さ {n}</option>)}
                    </select>
                    <button type="button" data-companion-voice-sample={d.id} onClick={() => sample.mutate(d)} disabled={sample.isPending}
                      className="min-h-11 rounded-xl border border-zinc-300 px-3 text-xs dark:border-zinc-700">試聴</button>
                  </div>
                )}
              </div>
              {d.state === "active" && (
                <button type="button" onClick={() => setOpen(open === d.id ? null : d.id)}
                  className="min-h-11 shrink-0 rounded-xl border border-zinc-300 px-3 text-xs dark:border-zinc-700">{open === d.id ? "閉じる" : "詳細"}</button>
              )}
              {d.state === "active" && latest && newer(latest.version, d.firmware || "0.0.0") && !d.update_requested && (
                <button type="button" onClick={() => update.mutate(d.id)} disabled={update.isPending}
                  className="min-h-11 shrink-0 rounded-xl border border-accent-600 px-3 text-xs text-accent-700 dark:text-accent-300">更新する</button>
              )}
              {d.state === "active" && (
                <button type="button" onClick={() => { if (window.confirm(`「${d.name}」を取り消しますか？機器はもう話せなくなります。`)) revoke.mutate(d.id); }}
                  className="min-h-11 shrink-0 rounded-xl border border-red-300 px-3 text-xs text-red-700 dark:border-red-900 dark:text-red-300">取り消す</button>
              )}
              {open === d.id && <div className="basis-full"><DeviceDetail id={d.id} /></div>}
            </li>
          ))}
        </ul>
      )}
      <WatchApps />
    </section>
  );
}
