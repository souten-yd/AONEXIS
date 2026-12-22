/** 開発ワークフローの拡張（Superpowers・画面の機械検査など。Adversarial Review・Auto Advisor・開発担当は 2026-12-20 に廃止）。
 * ここでは「使う／使わない」だけを選ぶ。モデルを選ぶ場所は「役割とモデル」（RolesPanel）の 1 か所
 * （レビュー＝最終検証、相談＝相談、開発担当＝開発）。プラグイン自体の導入・更新・削除は 設定 → オプション機能 で行う。
 * AONEXIS から起動する OpenCode セッションにだけ効く。 */
import { Link } from "react-router-dom";
import { SettingsGroup, Toggle } from "../models/formControls";

export type ExtensionKey = "superpowers" | "context7";
const EXTENSIONS: ExtensionKey[] = ["superpowers", "context7"];

export interface Workflow {
  superpowers: boolean;
  /** 自動レビュー: コードを変えたら完了の前に reviewer で確かめ、行き詰まったら advisor() で相談する。 */
  auto_review?: boolean;
  /** 取り込み（PR）・マージの後に、作業場の画面の記録（撮影・動画）を自動で消す。既定は切 */
  workspace_media_auto_delete?: boolean;
  /** 旧設定（最終検証として読む）。画面は roles.final_check を使う。 */
  review_model?: string;
  /** 役割ごとのモデル（空＝既定）。plan / build / final_check / evaluate。 */
  roles?: Partial<Record<"plan" | "build" | "final_check" | "evaluate", string>>;
  /** 役割に選べる外部のモデル（OpenCode からの外部送信を許可したときだけ並ぶ）。 */
  cloud_models?: { id: string; name: string; provider: string }[];
  /** 有効な外部モデルはあるが、OpenCode からの送信が許可されていない。 */
  cloud_blocked?: boolean;
  /** 画面の機械検査の道具 control_deck.ui_check（LLM を使わない台本。手元の画面だけ）を AI に渡すか。 */
  ui_check?: boolean;
  /** 精密調査（AONEXIS の Deep Research を OpenCode の道具として渡す）。 */
  research_tool?: boolean;
  /** 精密調査で Web・GitHub・論文の検索を使うか。既定はローカル（コード・RAG）だけ。 */
  research_external?: boolean;
  /** Context7（ライブラリの版に合った公式文書）。問い合わせは外部へ出る。 */
  context7?: boolean;
  /** この PC で設定済みの gh を session から使わせるか。 */
  github_cli?: boolean;
  github_box?: boolean;
  /** この PC の gh が導入・ログイン済みか。 */
  github?: { installed: boolean; configured: boolean; podman?: boolean; git?: boolean };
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
  return { superpowers: value.superpowers, auto_review: value.auto_review ?? true,
    roles: value.roles ?? {},
    child_mode: value.child_mode ?? "parent", child_model: value.child_model ?? "",
    child_candidates: value.child_candidates ?? [], child_unavailable: value.child_unavailable ?? "parent",
    ui_check: value.ui_check ?? true,
    research_tool: value.research_tool ?? true, research_external: value.research_external ?? false,
    context7: value.context7 ?? false, github_cli: value.github_cli ?? false, github_box: value.github_box ?? false, isolation: value.isolation ?? "box" };
}

export function WorkflowExtensions({ value, onChange, editable }: {
  value: Workflow; onChange: (next: Workflow) => void; editable: boolean;
}) {
  const has = (key: ExtensionKey) => value.installed?.[key] ?? false;
  const boxed = (value.isolation ?? "box") === "box" && Boolean(value.github?.podman);
  const githubKey = boxed ? "github_box" : "github_cli";
  const missing = EXTENSIONS.filter((key) => !has(key));
  const installLink = (key: ExtensionKey) => (
    <Link to={`/settings/features#feature-${value.features?.[key] ?? ""}`} className="text-accent-600 underline dark:text-accent-400">
      設定 → オプション機能で導入
    </Link>
  );
  return (
    <SettingsGroup title="開発ワークフロー" description="AI の進め方と道具の設定です。AONEXIS から次に開くセッションから反映されます。モデルは「役割とモデル」で選びます">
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
      <Toggle label="自動レビュー（大きい・重要な変更だけ別の目で確かめる）"
        hint="差分が大きい（200 行超）か、認証・権限・データの移行・削除・秘密に触れる変更のときだけ、子エージェント reviewer が差分を読みます。それ以外は AI が git diff を自分で読みます。親のモデルが同時 1 のときは子を起こさず、親が自分で読みます"
        value={value.auto_review ?? true} disabled={!editable}
        onChange={(v) => onChange({ ...value, auto_review: v })} />
      {(value.auto_review ?? true) && (
        <p className="-mt-1 text-[11px] text-zinc-500">レビューのモデルは、上の「役割とモデル」の「最終検証」で選びます。</p>
      )}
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
      <Toggle label="精密調査（AONEXIS の Deep Research）"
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
      <Toggle label={boxed ? "GitHub 連携（箱の中継）" : "GitHub 連携（ホスト）"}
        hint={!value.github?.installed || value.github.git === false ? "この PC に Git と GitHub CLI（gh）を導入してください"
          : !value.github?.configured ? "ターミナルで gh auth login を実行してください"
          : boxed ? "管理者の OpenCode と Nexarch（OpenCode・Claude・Codex）で、clone・push・PR 作成ができます。新しく起動する箱に反映されます"
          : "この PC の gh のログイン情報を OpenCode に直接渡します"}
        value={Boolean(value[githubKey])}
        disabled={!editable || (!value[githubKey] && (!value.github?.configured || !value.github.installed || value.github.git === false))}
        onChange={(v) => onChange({ ...value, [githubKey]: v })} />
      {value[githubKey] && (
        <p className="-mt-1 rounded-lg bg-amber-50 px-2 py-1.5 text-[11px] text-amber-800 dark:bg-amber-950/40 dark:text-amber-200">
          このアカウントが扱える非公開リポジトリの読み書きやマージも可能です。信頼できるプロジェクトだけで使ってください。
          {boxed && "箱に認証情報は渡しません。外向き通信を制限した箱では使えません。Nexarch は資料の区分を公開にしたチームの書き込み担当が対象です。"}
        </p>
      )}
      <p className="text-[11px] text-zinc-500">
        レビューは子エージェント reviewer が行います（ファイルは変更しません）。
        {value.review_tool ? "ast-grep で呼び出し側まで構文で追います。" : "ast-grep を導入すると、呼び出し側を構文で正確に追えます。"}
      </p>
    </SettingsGroup>
  );
}
