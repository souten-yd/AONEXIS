/** 開発ワークフローの拡張（Superpowers・Adversarial Review・Auto Advisor・画面の機械検査）。
 * ここでは「使う／使わない」だけを選ぶ。モデルを選ぶ場所は「役割とモデル」（RolesPanel）の 1 か所
 * （レビュー＝最終検証、相談＝相談、開発担当＝開発）。プラグイン自体の導入・更新・削除は 設定 → オプション機能 で行う。
 * ControlDeck から起動する OpenCode セッションにだけ効く。 */
import { Link } from "react-router-dom";
import { SettingsGroup, Toggle } from "../models/formControls";

export type ExtensionKey = "superpowers" | "adversarial_review" | "auto_advisor" | "context7";
const EXTENSIONS: ExtensionKey[] = ["superpowers", "adversarial_review", "auto_advisor", "context7"];

export interface Workflow {
  superpowers: boolean;
  adversarial_review: boolean;
  /** 自動レビュー: コードを変えたら完了の前に reviewer で確かめ、行き詰まったら advisor() で相談する。 */
  auto_review?: boolean;
  /** 取り込み（PR）・マージの後に、作業場の画面の記録（撮影・動画）を自動で消す。既定は切 */
  workspace_media_auto_delete?: boolean;
  auto_advisor: "off" | "observe" | "active";
  /** 旧設定（最終検証として読む）。画面は roles.final_check を使う。 */
  review_model?: string;
  /** 役割ごとのモデル（空＝既定）。plan / build / research / quick_check / final_check / evaluate / advise（相談先）。
   * 古い設定の developer_model・advisor_model は、サーバーが build・advise へ移す（画面は扱わない）。 */
  roles?: Partial<Record<"plan" | "build" | "research" | "quick_check" | "final_check" | "evaluate" | "advise", string>>;
  /** 開発担当（実装を任せる子エージェント developer）を session に足すか。モデルは役割「開発」と同じ。 */
  developer_agent?: boolean;
  /** 役割に選べる外部のモデル（OpenCode からの外部送信を許可したときだけ並ぶ）。 */
  cloud_models?: { id: string; name: string; provider: string }[];
  /** 有効な外部モデルはあるが、OpenCode からの送信が許可されていない。 */
  cloud_blocked?: boolean;
  /** 画面の機械検査の道具 control_deck.ui_check（LLM を使わない台本。手元の画面だけ）を AI に渡すか。 */
  ui_check?: boolean;
  /** 精密調査（ControlDeck の Deep Research を OpenCode の道具として渡す）。 */
  research_tool?: boolean;
  /** 精密調査で Web・GitHub・論文の検索を使うか。既定はローカル（コード・RAG）だけ。 */
  research_external?: boolean;
  /** Context7（ライブラリの版に合った公式文書）。問い合わせは外部へ出る。 */
  context7?: boolean;
  /** この PC で設定済みの gh を session から使わせるか。 */
  github_cli?: boolean;
  /** この PC の gh が導入・ログイン済みか。 */
  github?: { installed: boolean; configured: boolean; blocked_in_box?: boolean };
  /** OpenCode を動かす場所。box: プロジェクトの箱（推奨）、host: 利用者と同じ権限。 */
  isolation?: "box" | "host";
  /** いま実際に使われる場所（podman が無ければ host）。 */
  isolation_effective?: "box" | "host";
  /** レビューで構文検索（ast-grep）が使えるか。 */
  review_tool?: boolean;
  /** このPCに Chrome が見つかったか。 */
  browser?: boolean;
  models?: { alias: string; runtime: string }[];
  /** 子エージェントのモデル。parent＝親と同じ／model＝child_model／auto＝親の枠が足りないとき別のモデルへ */
  child_mode?: "parent" | "model" | "auto";
  child_model?: string;
  /** 自動の候補の順番（空なら登録ノードのモデルを順に） */
  child_candidates?: string[];
  /** 子のモデルが使えないとき: parent＝親のモデルへ戻す／wait＝空くのを待つ */
  child_unavailable?: "parent" | "wait";
  /** 子のモデルに選べる行き先の全部（この PC・登録ノード・RunPod・外部のクラウド・OpenCode Go）。tier が external のものは、
   * 秘密の会話・守る条件のある作業では使われず、親のモデルへ戻る。cost が paid のものは費用（または定額の枠）を使う。 */
  child_choices?: { alias: string; label: string; kind: "local" | "node" | "runpod" | "cloud" | "zen"; machine: string; tier: "local" | "external"; cost: "free" | "paid" }[];
  /** 拡張ごとのプラグインが導入済みか（オプション機能で入れる）。 */
  installed?: Partial<Record<ExtensionKey, boolean>>;
  /** 拡張に対応するオプション機能の id。 */
  features?: Partial<Record<ExtensionKey, string>>;
}

export function workflowBody(value: Workflow) {
  return { superpowers: value.superpowers, adversarial_review: value.adversarial_review, auto_review: value.auto_review ?? true,
    auto_advisor: value.auto_advisor, roles: value.roles ?? {},
    child_mode: value.child_mode ?? "parent", child_model: value.child_model ?? "",
    child_candidates: value.child_candidates ?? [], child_unavailable: value.child_unavailable ?? "parent",
    developer_agent: value.developer_agent ?? false,
    ui_check: value.ui_check ?? true,
    research_tool: value.research_tool ?? true, research_external: value.research_external ?? false,
    context7: value.context7 ?? false, github_cli: value.github_cli ?? false, isolation: value.isolation ?? "box" };
}

export function WorkflowExtensions({ value, onChange, editable }: {
  value: Workflow; onChange: (next: Workflow) => void; editable: boolean;
}) {
  const field = "mt-1 min-h-11 w-full rounded-xl border border-zinc-300 bg-white px-3 text-sm disabled:opacity-50 dark:border-zinc-700 dark:bg-zinc-900";
  const has = (key: ExtensionKey) => value.installed?.[key] ?? false;
  const missing = EXTENSIONS.filter((key) => !has(key));
  const installLink = (key: ExtensionKey) => (
    <Link to={`/settings/features#feature-${value.features?.[key] ?? ""}`} className="text-accent-600 underline dark:text-accent-400">
      設定 → オプション機能で導入
    </Link>
  );
  return (
    <SettingsGroup title="開発ワークフロー" description="AI の進め方と道具の設定です。ControlDeck から次に開くセッションから反映されます。モデルは「役割とモデル」で選びます">
      <Toggle label="プロジェクトの箱で動かす（推奨）"
        hint={value.isolation_effective === "host" && (value.isolation ?? "box") === "box"
          ? "podman が見つからないため、いまは利用者と同じ権限で動いています"
          : "AI が書けるのは開いたプロジェクトだけになります。本番のデータ・他のプロジェクト・秘密鍵は見えません。ホストの機能（systemd やファン）を直す作業だけはオフにします"}
        value={(value.isolation ?? "box") === "box"} disabled={!editable}
        onChange={(v) => onChange({ ...value, isolation: v ? "box" : "host" })} />
      {missing.length > 0 && (
        <p className="rounded-xl bg-zinc-50 px-3 py-2 text-[11px] text-zinc-600 dark:bg-zinc-800/60 dark:text-zinc-300">
          未導入の拡張は選べません。導入・更新・削除は <Link to="/settings/features?kind=opencode" className="text-accent-600 underline dark:text-accent-400">設定 → オプション機能</Link> で行います。
        </p>
      )}
      <Toggle label="計画とテスト駆動の進め方（Superpowers）"
        hint={has("superpowers") ? "計画→テスト駆動→実装→レビューの進め方をスキルとして使います" : "未導入です"}
        value={value.superpowers && has("superpowers")} disabled={!editable || !has("superpowers")}
        onChange={(v) => onChange({ ...value, superpowers: v })} />
      {!has("superpowers") && <p className="-mt-1 text-[11px]">{installLink("superpowers")}</p>}
      <Toggle label="自動レビュー（完了の前に別の目で確かめる）"
        hint="コードを変えたら、完了を報告する前に子エージェント reviewer が差分を読み、重大な指摘は直してから終えます。同じ失敗が続いたり指摘が消えないときは、下の「行き詰まったら相談する」にも自動で回します"
        value={value.auto_review ?? true} disabled={!editable}
        onChange={(v) => onChange({ ...value, auto_review: v })} />
      {((value.auto_review ?? true) || (value.adversarial_review && has("adversarial_review"))) && (
        <p className="-mt-1 text-[11px] text-zinc-500">レビューのモデルは、上の「役割とモデル」の「最終検証」で選びます。</p>
      )}
      <Toggle label="出荷できない理由を探すレビュー（Adversarial Review）"
        hint={has("adversarial_review") ? "大きな変更（公開の API・認証・データの移行や削除）では、自動レビューの後に、出荷してはいけない理由を探す係も読みます。/adversarial-review で手動でも呼べます。モデルは「最終検証」と同じです" : "未導入です"}
        value={value.adversarial_review && has("adversarial_review")} disabled={!editable || !has("adversarial_review")}
        onChange={(v) => onChange({ ...value, adversarial_review: v })} />
      {!has("adversarial_review") && <p className="-mt-1 text-[11px]">{installLink("adversarial_review")}</p>}
      <label className="block text-xs">行き詰まったら相談する（Auto Advisor）
        <select aria-label="Auto Advisor" value={has("auto_advisor") ? value.auto_advisor : "off"} disabled={!editable || !has("auto_advisor")}
          onChange={(e) => onChange({ ...value, auto_advisor: e.target.value as Workflow["auto_advisor"] })} className={field}>
          <option value="off">使わない</option>
          <option value="observe">記録だけ（相談はしない・しきい値の調整用）</option>
          <option value="active">必要な場面で相談する</option>
        </select>
        <span className="text-[11px] text-zinc-500">{has("auto_advisor")
          ? "方針を決める・行き詰まる・完了を宣言する場面で、別のモデルが作業を見て助言します。相談先は「役割とモデル」の「相談」で選びます"
          : installLink("auto_advisor")}</span>
      </label>
      <Toggle label="実装を子エージェントに任せる（開発担当）"
        hint="まとまった実装を子エージェント developer に任せます。主の会話は方針と確認に集中できます。モデルは「役割とモデル」の「開発」と同じです"
        value={Boolean(value.developer_agent)} disabled={!editable}
        onChange={(v) => onChange({ ...value, developer_agent: v })} />
      {value.cloud_blocked && (
        <p className="rounded-xl bg-zinc-50 px-3 py-2 text-[11px] leading-relaxed text-zinc-600 dark:bg-zinc-800/60 dark:text-zinc-300">
          「役割とモデル」で外部のモデル（OpenRouter など）を選ぶには、
          <Link to="/models?tab=frontier" className="text-accent-600 underline dark:text-accent-400">Models → Frontier</Link>
          で「OpenCode」からの外部への送信を許可します。
        </p>
      )}
      <Toggle label="画面の機械検査（ui_check）"
        hint={value.browser === false ? "このPCに Chrome が見つかりません。Google Chrome を入れると使えます"
          : "AI が開発中の画面（手元の URL）を幅 4 つ＋ダークで撮影し、はみ出し・小さいボタン・console のエラーなどを数秒で判定して、自分で直します"}
        value={value.ui_check ?? true} disabled={!editable}
        onChange={(v) => onChange({ ...value, ui_check: v })} />
      <Toggle label="精密調査（ControlDeck の Deep Research）"
        hint="AI が根拠を集める道具。計画→検索→反証→引用の確認まで行い、根拠つきで答えます"
        value={value.research_tool ?? true} disabled={!editable}
        onChange={(v) => onChange({ ...value, research_tool: v })} />
      {(value.research_tool ?? true) && <>
        <Toggle label="精密調査で外部の検索を使う"
          hint="既定ではこのプロジェクトのコードと RAG だけを調べます。オンにすると Web・GitHub・論文の検索サービスへ検索語が送られます"
          value={Boolean(value.research_external)} disabled={!editable}
          onChange={(v) => onChange({ ...value, research_external: v })} />
        {value.research_external && (
          <p className="-mt-1 rounded-lg bg-amber-50 px-2 py-1.5 text-[11px] text-amber-800 dark:bg-amber-950/40 dark:text-amber-200">
            未公開の発明・請求項・秘密の情報を扱うプロジェクトではオフにしてください。検索語は外部のサービスに残ります。
          </p>
        )}
      </>}
      <Toggle label="ライブラリの公式文書（Context7）"
        hint={!has("context7") ? "未導入です"
          : "使っているライブラリの版に合った文書を AI が引きます。ライブラリ名と調べたい内容が外部（context7.com）へ送られます"}
        value={Boolean(value.context7) && has("context7")} disabled={!editable || !has("context7")}
        onChange={(v) => onChange({ ...value, context7: v })} />
      {!has("context7") && <p className="-mt-1 text-[11px]">{installLink("context7")}</p>}
      <Toggle label="GitHub 連携（この PC の gh を使う）"
        hint={value.github?.blocked_in_box ? "箱で動かしているあいだは渡しません（箱は外へ出られるため token が漏れる恐れ）。PR の取り込みは ControlDeck が行います"
          : !value.github?.installed ? "gh（GitHub CLI）が見つかりません"
          : !value.github?.configured ? "gh がログインしていません。ターミナルで gh auth login を実行してください"
          : "AI が gh と git push で PR・Issue・Actions を扱えます。この PC の GitHub の権限をそのまま使います"}
        value={Boolean(value.github_cli)} disabled={!editable || !value.github?.configured || Boolean(value.github?.blocked_in_box)}
        onChange={(v) => onChange({ ...value, github_cli: v })} />
      {value.github_cli && (
        <p className="-mt-1 rounded-lg bg-amber-50 px-2 py-1.5 text-[11px] text-amber-800 dark:bg-amber-950/40 dark:text-amber-200">
          AI が push・PR の作成やマージまで行えるようになります。token の表示（gh auth）、リポジトリの削除・アーカイブ、secret の操作、gh api は禁止しています。
        </p>
      )}
      <p className="text-[11px] text-zinc-500">
        レビューは子エージェント reviewer が行います（ファイルは変更しません）。
        {value.review_tool ? "ast-grep で呼び出し側まで構文で追います。" : "ast-grep を導入すると、呼び出し側を構文で正確に追えます。"}
      </p>
    </SettingsGroup>
  );
}
