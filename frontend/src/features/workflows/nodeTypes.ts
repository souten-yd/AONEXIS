/** ワークフローノードのメタデータ（ラベル・アイコン・設定フォーム定義）。 */
import { RESEARCH_LEVELS, RESEARCH_SHAPES } from "../../api/researchStyles.generated";

export interface FieldDef {
  key: string;
  label: string;
  type: "text" | "number" | "select" | "textarea" | "app" | "code" | "inputs" | "extractors" | "workflow" | "checkbox" | "skills" | "machine";
  options?: { value: string; label: string }[];
  placeholder?: string;
  hint?: string;
  showIf?: { key: string; value: string } | Array<{ key: string; value: string }>;
}

export interface OutputDef {
  key: string;
  label: string;
}

export interface NodeTypeDef {
  label: string;
  category: string;
  color: string;
  icon: string; // 絵文字アイコン
  fields: FieldDef[];
  outputs?: OutputDef[]; // 出力変数（変数ピッカーに表示）
  branches?: boolean; // true/false の 2 出力
  tryBranches?: boolean; // success/error の 2 出力
  circuitBranches?: boolean; // allowed/blocked の 2 出力
  loop?: boolean; // body/done の 2 出力
  desc?: string;
}

/** Web スクレイピングの抽出項目（各項目が出力変数になる） */
export interface ExtractorDef {
  name: string;
  selector: string;
  attribute: string; // text | html | href | src | ...
  multiple: boolean;
}

/** トリガーの入力フィールド定義（Dify の User Input 相当） */
export interface TriggerInputDef {
  key: string;
  label?: string;
  type: "text" | "paragraph" | "number" | "boolean" | "select" | "multi_select" | "date" | "datetime" | "file" | "file_list" | "json" | "json_array" | "key_value" | "secret_reference";
  required?: boolean;
  options?: string; // select 用（改行区切り）
  description?: string;
  default?: unknown;
  placeholder?: string;
  maxLength?: number;
  sample?: unknown;
}

const TEMPLATE_HINT = "{{ノードID.フィールド}} で前段の出力を参照できます";

export const NODE_TYPES: Record<string, NodeTypeDef> = {
  trigger: {
    label: "トリガー",
    category: "トリガー",
    color: "#8b5cf6",
    icon: "▶",
    fields: [
      {
        key: "mode",
        label: "起動方法",
        type: "select",
        options: [
          { value: "manual", label: "手動のみ" },
          { value: "interval", label: "一定間隔" },
          { value: "daily", label: "毎日指定時刻" },
          { value: "cron", label: "Cron 式" },
          { value: "webhook", label: "Webhook（外部から POST）" },
          { value: "event", label: "イベント（アラート／Workflow間）" },
          { value: "system", label: "システム状態の変化" },
        ],
      },
      { key: "interval_minutes", label: "間隔（分）", type: "number", placeholder: "60", showIf: { key: "mode", value: "interval" } },
      { key: "time", label: "時刻 (HH:MM)", type: "text", placeholder: "08:00", showIf: { key: "mode", value: "daily" } },
      { key: "cron", label: "Cron 式", type: "text", placeholder: "0 8 * * *", showIf: { key: "mode", value: "cron" } },
      { key: "webhook_token", label: "Webhook トークン", type: "text", showIf: { key: "mode", value: "webhook" }, hint: "POST /api/v1/hooks/{トークン} で起動（16 文字以上・スケジュール有効化が必要）。ボディの JSON が {{トリガーID.キー}} になります" },
      { key: "event_source", label: "イベント種別", type: "select", showIf: { key: "mode", value: "event" }, options: [
        { value: "alert", label: "アラート発火" }, { value: "workflow", label: "Workflow custom event" },
      ], hint: "既存フローは未設定時もアラートとして動作します" },
      { key: "rule_filter", label: "アラート名フィルタ", type: "text", showIf: [{ key: "mode", value: "event" }, { key: "event_source", value: "alert" }], hint: "空なら全アラートで起動。{{トリガーID.rule}} / {{トリガーID.value}} を参照可" },
      { key: "event_name", label: "Custom event名", type: "text", showIf: [{ key: "mode", value: "event" }, { key: "event_source", value: "workflow" }], placeholder: "report.completed", hint: "完全一致するevent.emitだけを受信。英字始まり、最大128文字" },
      {
        key: "system_event", label: "監視対象", type: "select", showIf: { key: "mode", value: "system" },
        options: [
          { value: "gpu", label: "GPU使用率・温度" },
          { value: "vram", label: "VRAM使用率" },
          { value: "disk", label: "ディスク使用率" },
          { value: "systemd", label: "管理アプリ停止（systemd）" },
          { value: "llama_server", label: "llama-server状態" },
          { value: "file", label: "ファイル変更" },
        ],
        hint: "公開して有効化したフローだけが、AONEXISの監視イベントで自動起動します",
      },
      { key: "resource_filter", label: "対象名フィルタ（任意・部分一致）", type: "text", showIf: { key: "mode", value: "system" }, hint: "アラート名・メトリクス名・アプリ名などで絞り込みます" },
      { key: "file_path", label: "監視するファイル／ディレクトリ", type: "text", showIf: { key: "system_event", value: "file" }, hint: "設定の files.allowed_roots 配下にある絶対パスだけを監視します" },
      { key: "inputs", label: "入力フィールド", type: "inputs", hint: "実行時に入力を求め、{{トリガーID.変数名}} で全後段ノードから参照できます" },
    ],
    outputs: [{ key: "message", label: "入力メッセージ" }, { key: "event_source", label: "イベント種別" }, { key: "event_name", label: "Custom event名" }, { key: "event_id", label: "Event ID" }, { key: "data", label: "Payload" }, { key: "source_workflow_id", label: "発行元Workflow" }, { key: "resource", label: "対象" }, { key: "value", label: "現在値" }],
  },

  // ---- アプリ ----
  "app.start": { label: "アプリ起動", category: "アプリ", color: "#10b981", icon: "⏵", fields: [{ key: "app_id", label: "アプリ", type: "app" }], outputs: [{ key: "app", label: "アプリ名" }, { key: "status", label: "状態" }] },
  "app.stop": { label: "アプリ停止", category: "アプリ", color: "#10b981", icon: "⏹", fields: [{ key: "app_id", label: "アプリ", type: "app" }], outputs: [{ key: "app", label: "アプリ名" }, { key: "status", label: "状態" }] },
  "app.restart": { label: "アプリ再起動", category: "アプリ", color: "#10b981", icon: "↻", fields: [{ key: "app_id", label: "アプリ", type: "app" }], outputs: [{ key: "app", label: "アプリ名" }, { key: "status", label: "状態" }] },
  "app.status": { label: "アプリ状態取得", category: "アプリ", color: "#10b981", icon: "◍", fields: [{ key: "app_id", label: "アプリ", type: "app" }], outputs: [{ key: "app", label: "アプリ名" }, { key: "status", label: "状態" }, { key: "pid", label: "PID" }, { key: "uptime_seconds", label: "稼働秒数" }] },

  // ---- 制御 ----
  "condition.if": {
    label: "条件分岐",
    category: "制御",
    color: "#f59e0b",
    icon: "◆",
    branches: true,
    fields: [
      { key: "left", label: "左辺", type: "text", placeholder: "{{n1.status_code}}", hint: TEMPLATE_HINT },
      {
        key: "op", label: "演算子", type: "select",
        options: [
          { value: "eq", label: "= 等しい" }, { value: "ne", label: "≠ 等しくない" },
          { value: "gt", label: "> より大きい" }, { value: "gte", label: "≥ 以上" },
          { value: "lt", label: "< より小さい" }, { value: "lte", label: "≤ 以下" },
          { value: "contains", label: "を含む" },
        ],
      },
      { key: "right", label: "右辺", type: "text", placeholder: "200" },
    ],
    outputs: [{ key: "result", label: "判定結果" }, { key: "left", label: "左辺値" }, { key: "right", label: "右辺値" }],
  },
  "control.loop": {
    label: "ループ",
    category: "制御",
    color: "#f59e0b",
    icon: "⟳",
    loop: true,
    desc: "body から繰り返し、完了後 done へ。{{このID.item}} / {{このID.index}} を参照可",
    fields: [
      {
        key: "mode", label: "種類", type: "select",
        options: [
          { value: "count", label: "回数指定" },
          { value: "foreach", label: "リスト each（JSON 配列 or 改行区切り）" },
        ],
      },
      { key: "count", label: "回数", type: "number", placeholder: "5", showIf: { key: "mode", value: "count" } },
      { key: "items", label: "リスト", type: "textarea", placeholder: '["a","b"] または改行区切り', showIf: { key: "mode", value: "foreach" }, hint: TEMPLATE_HINT },
      { key: "parallel", label: "並列数（1〜5）", type: "number", placeholder: "1", hint: "各反復は分離contextで実行し、入力順の results を返します" },
    ],
    outputs: [{ key: "item", label: "現在の要素" }, { key: "index", label: "インデックス" }, { key: "total", label: "総数" }, { key: "results", label: "全反復結果" }],
  },
  "human.approval": {
    label: "人の承認",
    category: "制御",
    color: "#d97706",
    icon: "✋",
    desc: "承認または却下されるまで実行を一時停止する明示的なhuman gate",
    fields: [
      { key: "message", label: "承認メッセージ", type: "textarea", placeholder: "この変更を適用しますか？", hint: TEMPLATE_HINT },
      { key: "approver", label: "承認者（ユーザー名・任意）", type: "text", hint: "空欄ならworkflows.run権限を持つユーザー。指定時はそのユーザーだけが操作できます" },
      { key: "approval_timeout_seconds", label: "承認期限（秒）", type: "number", placeholder: "86400", hint: "期限切れはtimeout経路へ送られます" },
    ],
    outputs: [{ key: "approved", label: "承認済み" }, { key: "message", label: "承認メッセージ" }, { key: "approver", label: "承認者" }],
  },
  "human.form": {
    label: "入力フォーム",
    category: "制御",
    color: "#d97706",
    icon: "▤",
    desc: "型付き入力が送信されるまで実行を永続停止し、responseとして後続へ渡す",
    fields: [
      { key: "message", label: "入力案内", type: "textarea", placeholder: "必要な情報を入力してください", hint: TEMPLATE_HINT },
      { key: "approver", label: "担当者（ユーザー名・任意）", type: "text", hint: "空欄ならworkflows.run権限を持つユーザー。指定時はそのユーザーだけが送信できます" },
      { key: "form_timeout_seconds", label: "入力期限（秒）", type: "number", placeholder: "86400", hint: "期限切れはtimeout経路へ送られます" },
      { key: "inputs", label: "入力フィールド", type: "inputs", hint: "最大20件。後続から {{このノードID.response.変数名}} で参照できます" },
    ],
    outputs: [{ key: "submitted", label: "送信済み" }, { key: "response", label: "入力値" }, { key: "message", label: "入力案内" }, { key: "assignee", label: "担当者" }],
  },
  "control.merge": {
    label: "分岐を合流",
    category: "制御",
    color: "#f59e0b",
    icon: "⇉",
    desc: "複数の直接上流を待機条件に従って1本へ合流し、到着順を保った配列を返す",
    fields: [
      { key: "mode", label: "合流方式", type: "select", options: [
        { value: "wait_all", label: "すべて完了を待つ" },
        { value: "first_success", label: "最初の成功" },
        { value: "first_complete", label: "最初の完了" },
        { value: "quorum", label: "成功数 quorum" },
        { value: "collect", label: "全結果を収集" },
      ] },
      { key: "quorum", label: "必要な成功数", type: "number", placeholder: "2", showIf: { key: "mode", value: "quorum" } },
    ],
    outputs: [{ key: "items", label: "node・状態・出力" }, { key: "values", label: "出力配列" }, { key: "value", label: "単一／出力配列" }, { key: "count", label: "合流数" }, { key: "succeeded", label: "成功数" }],
  },
  "util.wait": { label: "待機", category: "制御", color: "#f59e0b", icon: "⏱", fields: [{ key: "seconds", label: "秒数", type: "number", placeholder: "10" }], outputs: [{ key: "waited_seconds", label: "待機秒数" }] },
  "control.delay": {
    label: "Delay（永続待機）", category: "制御", color: "#0f766e", icon: "◷",
    desc: "待機点をDBへ保存し、再起動後も同じ実行から再開する",
    fields: [
      { key: "seconds", label: "待機秒数", type: "text", placeholder: "60", hint: "0.1秒〜7日。上流変数も使用できます" },
      { key: "message", label: "待機中の説明", type: "text", placeholder: "外部サービスの準備を待機中", hint: TEMPLATE_HINT },
    ],
    outputs: [
      { key: "waited_seconds", label: "設定秒数" }, { key: "scheduled_for", label: "再開予定" },
      { key: "resumed_at", label: "再開日時" }, { key: "durable", label: "永続待機" },
    ],
  },
  "control.try": {
    label: "Try（サブフロー）", category: "制御", color: "#0891b2", icon: "◇",
    desc: "公開済みサブフローを失敗境界として実行し、成功／エラーへ分岐する",
    tryBranches: true,
    fields: [
      { key: "workflow_id", label: "試行する公開ワークフロー", type: "workflow" },
      { key: "message", label: "メッセージ入力", type: "textarea", hint: TEMPLATE_HINT },
      { key: "input_json", label: "追加入力（JSON・任意）", type: "code", placeholder: '{"topic":"{{trigger.topic}}"}', hint: TEMPLATE_HINT },
      { key: "timeout", label: "待ち時間上限（秒）", type: "number", placeholder: "600" },
    ],
    outputs: [
      { key: "ok", label: "成功" }, { key: "status", label: "子フロー状態" },
      { key: "outputs", label: "型付き出力" }, { key: "result", label: "結果テキスト" },
      { key: "error", label: "型付きエラー" }, { key: "execution_id", label: "子実行ID" },
    ],
  },
  "control.rate_limit": {
    label: "レート制限",
    category: "制御",
    color: "#0f766e",
    icon: "⌁",
    desc: "同じWorkflow・scopeの複数実行で回数制限を永続共有",
    fields: [
      { key: "scope", label: "共有scope", type: "text", placeholder: "external-api", hint: "同じ依存先では同じscopeを使用。Secretは使用不可" },
      { key: "max_calls", label: "最大実行数", type: "number", placeholder: "10" },
      { key: "window_seconds", label: "時間窓（秒）", type: "number", placeholder: "60" },
      { key: "mode", label: "到達時", type: "select", options: [
        { value: "wait", label: "空きまで待つ" }, { value: "reject", label: "即時エラー" },
      ] },
      { key: "max_wait_seconds", label: "最大待機（秒）", type: "number", placeholder: "60", showIf: { key: "mode", value: "wait" } },
    ],
    outputs: [
      { key: "acquired", label: "取得済み" }, { key: "used", label: "窓内使用数" },
      { key: "remaining", label: "残り回数" }, { key: "reset_at", label: "リセット日時" },
      { key: "waited_seconds", label: "待機秒数" },
    ],
  },
  "control.circuit_breaker": {
    label: "回路遮断",
    category: "制御",
    color: "#0f766e",
    icon: "⊘",
    desc: "連続失敗を記録して依存先を遮断し、回復後は1実行だけ試行",
    circuitBranches: true,
    fields: [
      { key: "operation", label: "操作", type: "select", options: [
        { value: "check", label: "実行可否を確認" },
        { value: "record_success", label: "成功を記録" },
        { value: "record_failure", label: "失敗を記録" },
        { value: "status", label: "状態を取得" },
        { value: "reset", label: "手動リセット" },
      ] },
      { key: "scope", label: "共有scope", type: "text", placeholder: "external-api", hint: "check・成功記録・失敗記録で同じscopeを使用" },
      { key: "failure_threshold", label: "連続失敗しきい値", type: "number", placeholder: "3" },
      { key: "recovery_seconds", label: "回復待機（秒）", type: "number", placeholder: "60" },
    ],
    outputs: [
      { key: "allowed", label: "実行許可" }, { key: "state", label: "CLOSED/OPEN/HALF_OPEN" },
      { key: "probe", label: "回復試行" }, { key: "consecutive_failures", label: "連続失敗数" },
      { key: "retry_at", label: "再試行可能日時" },
    ],
  },

  // ---- 変数・文字列・テキスト ----
  "var.set": {
    label: "変数セット",
    category: "データ",
    color: "#6366f1",
    icon: "𝑥",
    fields: [
      { key: "name", label: "変数名", type: "text", placeholder: "result" },
      { key: "value", label: "値", type: "textarea", hint: TEMPLATE_HINT },
    ],
    outputs: [{ key: "value", label: "値" }],
  },
  "string.op": {
    label: "文字列操作",
    category: "データ",
    color: "#6366f1",
    icon: "✎",
    fields: [
      {
        key: "op", label: "操作", type: "select",
        options: [
          { value: "template", label: "テンプレート展開" }, { value: "upper", label: "大文字" },
          { value: "lower", label: "小文字" }, { value: "trim", label: "空白除去" },
          { value: "replace", label: "置換" }, { value: "regex_extract", label: "正規表現抽出" },
          { value: "split", label: "分割" }, { value: "length", label: "文字数" },
          { value: "json_extract", label: "JSON 抽出" },
        ],
      },
      { key: "text", label: "対象テキスト", type: "textarea", hint: TEMPLATE_HINT },
      { key: "find", label: "検索文字列", type: "text", showIf: { key: "op", value: "replace" } },
      { key: "replace", label: "置換後", type: "text", showIf: { key: "op", value: "replace" } },
      { key: "pattern", label: "正規表現", type: "text", showIf: { key: "op", value: "regex_extract" } },
      { key: "sep", label: "区切り文字", type: "text", placeholder: ",", showIf: { key: "op", value: "split" } },
      { key: "path", label: "JSON パス（a.b.0）", type: "text", showIf: { key: "op", value: "json_extract" } },
    ],
    outputs: [{ key: "result", label: "結果" }, { key: "text", label: "元テキスト" }],
  },
  "data.transform": {
    label: "JSON・CSV変換",
    category: "データ",
    color: "#6366f1",
    icon: "⇄",
    desc: "JSON変換・抽出・更新・Schema検証とCSV相互変換",
    fields: [
      { key: "operation", label: "操作", type: "select", options: [
        { value: "json_parse", label: "JSONを解析" },
        { value: "json_get", label: "JSON pathを抽出" },
        { value: "json_set", label: "JSON pathを更新" },
        { value: "schema_validate", label: "JSON Schema検証" },
        { value: "csv_to_json", label: "CSV → JSON" },
        { value: "json_to_csv", label: "JSON → CSV" },
      ] },
      { key: "input", label: "入力", type: "code", hint: TEMPLATE_HINT },
      { key: "path", label: "path（a.b.0）", type: "text", showIf: { key: "operation", value: "json_get" } },
      { key: "path", label: "path（a.b.0）", type: "text", showIf: { key: "operation", value: "json_set" } },
      { key: "value", label: "設定値（JSONまたは文字列）", type: "code", showIf: { key: "operation", value: "json_set" }, hint: TEMPLATE_HINT },
      { key: "schema", label: "JSON Schema (Draft 2020-12)", type: "code", showIf: { key: "operation", value: "schema_validate" } },
      { key: "delimiter", label: "CSV区切り文字", type: "text", placeholder: ",", showIf: { key: "operation", value: "csv_to_json" } },
      { key: "delimiter", label: "CSV区切り文字", type: "text", placeholder: ",", showIf: { key: "operation", value: "json_to_csv" } },
    ],
    outputs: [{ key: "value", label: "変換値" }, { key: "valid", label: "検証結果" }, { key: "errors", label: "検証エラー" }, { key: "rows", label: "行" }, { key: "csv", label: "CSV" }, { key: "count", label: "件数" }],
  },
  "data.template": {
    label: "テンプレート整形",
    category: "データ",
    color: "#6366f1",
    icon: "{}",
    desc: "LLMやコード実行なしで確定的にtext/JSONを整形",
    fields: [
      { key: "template", label: "テンプレート", type: "code", hint: "{{上流ID.field}}または{{data.field}}を使用。式・関数・コードは実行しません" },
      { key: "data", label: "data（任意JSON）", type: "code", placeholder: '{"name":"{{trigger.name}}"}', hint: "ここで定義した値を{{data.name}}として参照" },
      { key: "output_format", label: "出力形式", type: "select", options: [
        { value: "text", label: "Text" }, { value: "json", label: "JSON（構文も検証）" },
      ] },
    ],
    outputs: [{ key: "text", label: "整形済みtext" }, { key: "value", label: "型付き値" }, { key: "format", label: "出力形式" }],
  },
  "data.filter": {
    label: "配列フィルター",
    category: "データ",
    color: "#6366f1",
    icon: "▽",
    desc: "arrayをfilter・unique・sort・limit",
    fields: [
      { key: "input", label: "入力array", type: "code", hint: TEMPLATE_HINT },
      { key: "field", label: "判定field path", type: "text", placeholder: "score", hint: "空欄ならitem全体" },
      { key: "operator", label: "条件", type: "select", options: [
        { value: "truthy", label: "Truthy" }, { value: "exists", label: "存在する" },
        { value: "equals", label: "等しい" }, { value: "not_equals", label: "等しくない" },
        { value: "contains", label: "含む" }, { value: "gt", label: ">" }, { value: "gte", label: ">=" },
        { value: "lt", label: "<" }, { value: "lte", label: "<=" },
      ] },
      { key: "value", label: "比較値（JSONまたはtext）", type: "code", hint: TEMPLATE_HINT },
      { key: "unique_by", label: "重複除去field", type: "text", placeholder: "id" },
      { key: "sort_by", label: "並び替えfield", type: "text", placeholder: "score" },
      { key: "sort_order", label: "並び順", type: "select", options: [
        { value: "asc", label: "昇順" }, { value: "desc", label: "降順" },
      ] },
      { key: "limit", label: "最大件数（0=全件）", type: "number", placeholder: "0" },
    ],
    outputs: [{ key: "items", label: "結果array" }, { key: "count", label: "結果件数" }, { key: "original_count", label: "入力件数" }],
  },
  "data.aggregate": {
    label: "配列集計",
    category: "データ",
    color: "#6366f1",
    icon: "Σ",
    desc: "arrayをgroup化してcount/sum/avg/min/max",
    fields: [
      { key: "input", label: "入力array", type: "code", hint: TEMPLATE_HINT },
      { key: "operation", label: "集計", type: "select", options: [
        { value: "count", label: "件数" }, { value: "sum", label: "合計" },
        { value: "avg", label: "平均" }, { value: "min", label: "最小" }, { value: "max", label: "最大" },
      ] },
      { key: "field", label: "数値field path", type: "text", placeholder: "amount", hint: "count以外で必須" },
      { key: "group_by", label: "group field path（任意）", type: "text", placeholder: "category" },
    ],
    outputs: [{ key: "result", label: "集計結果" }, { key: "groups", label: "group別結果" }, { key: "count", label: "入力件数" }, { key: "operation", label: "集計種別" }],
  },
  "data.batch": {
    label: "配列バッチ化",
    category: "データ",
    color: "#6366f1",
    icon: "▦",
    desc: "arrayを順序を保った一定件数のbatchへ分割",
    fields: [
      { key: "input", label: "入力array", type: "code", hint: TEMPLATE_HINT },
      { key: "batch_size", label: "1 batchの件数", type: "number", placeholder: "100", hint: "1〜1000。入力全体は最大10000件" },
    ],
    outputs: [
      { key: "batches", label: "batch配列" }, { key: "batch_count", label: "batch数" },
      { key: "item_count", label: "項目数" }, { key: "batch_size", label: "設定件数" },
    ],
  },
  "data.queue": {
    label: "永続キュー",
    category: "データ",
    color: "#6366f1",
    icon: "≡",
    desc: "Workflow単位の再起動対応bounded FIFOへJSON値を追加・取得",
    fields: [
      { key: "operation", label: "操作", type: "select", options: [
        { value: "enqueue", label: "追加（enqueue）" },
        { value: "dequeue", label: "最古を取得して削除（dequeue）" },
        { value: "peek", label: "最古を参照（peek）" },
        { value: "size", label: "件数を取得（size）" },
      ] },
      { key: "queue", label: "キュー名", type: "text", placeholder: "jobs", hint: "Workflow内だけで共有されます。英字始まりの英数字・._-、最大64文字" },
      { key: "value", label: "追加するJSON値", type: "code", showIf: { key: "operation", value: "enqueue" }, hint: TEMPLATE_HINT },
    ],
    outputs: [
      { key: "value", label: "取得値" }, { key: "found", label: "取得できた" },
      { key: "size", label: "残り件数" }, { key: "item_id", label: "項目ID" },
      { key: "enqueued", label: "追加済み" },
    ],
  },
  "data.cache": {
    label: "期限付きキャッシュ",
    category: "データ",
    color: "#6366f1",
    icon: "◫",
    desc: "Workflow単位で再起動を越えて共有する期限付きJSONキャッシュ",
    fields: [
      { key: "operation", label: "操作", type: "select", options: [
        { value: "set", label: "保存・更新（set）" },
        { value: "get", label: "取得（get）" },
        { value: "delete", label: "削除（delete）" },
        { value: "size", label: "有効件数（size）" },
      ] },
      { key: "namespace", label: "名前空間", type: "text", placeholder: "api", hint: "Workflow内でkeyを分類します。英字始まり、最大64文字" },
      { key: "key", label: "キー", type: "text", placeholder: "latest", hint: "size以外で必須。英数字・._:/-、最大128文字。Secretは使用不可" },
      { key: "value", label: "保存するJSON値", type: "code", showIf: { key: "operation", value: "set" }, hint: TEMPLATE_HINT },
      { key: "ttl_seconds", label: "有効期間（秒）", type: "number", placeholder: "3600", showIf: { key: "operation", value: "set" }, hint: "1秒〜30日。期限のない値にはstateを使用します" },
    ],
    outputs: [
      { key: "value", label: "取得値" }, { key: "found", label: "有効な値あり" },
      { key: "expires_at", label: "期限" }, { key: "size", label: "有効件数" },
      { key: "stored", label: "保存済み" }, { key: "deleted", label: "削除済み" },
    ],
  },
  "data.state": {
    label: "永続ステート",
    category: "データ",
    color: "#6366f1",
    icon: "◆",
    desc: "Workflow単位の期限なし・型固定・version付きJSON状態",
    fields: [
      { key: "operation", label: "操作", type: "select", options: [
        { value: "get", label: "取得（get）" },
        { value: "set", label: "保存・更新（set）" },
        { value: "increment", label: "原子的加算（increment）" },
        { value: "delete", label: "削除（delete）" },
      ] },
      { key: "namespace", label: "名前空間", type: "text", placeholder: "metrics", hint: "Workflow内でkeyを分類します。英字始まり、最大64文字" },
      { key: "key", label: "キー", type: "text", placeholder: "success_count", hint: "英数字・._:/-、最大128文字。Secretは使用不可" },
      { key: "value_type", label: "値の型", type: "select", showIf: { key: "operation", value: "set" }, options: [
        { value: "auto", label: "初回値から推論" }, { value: "string", label: "String" },
        { value: "number", label: "Number" }, { value: "integer", label: "Integer" },
        { value: "boolean", label: "Boolean" }, { value: "object", label: "Object" },
        { value: "array", label: "Array" },
      ] },
      { key: "value", label: "保存するJSON値", type: "code", showIf: { key: "operation", value: "set" }, hint: TEMPLATE_HINT },
      { key: "delta", label: "加算値", type: "code", showIf: { key: "operation", value: "increment" }, hint: "integer stateには整数、number stateには数値を指定" },
      { key: "expected_version", label: "期待version（任意）", type: "text", placeholder: "{{read.version}}", hint: "一致時だけ変更します。0は新規作成時だけset。空欄は内部CASで自動再試行" },
    ],
    outputs: [
      { key: "value", label: "現在値" }, { key: "found", label: "存在する" },
      { key: "value_type", label: "固定型" }, { key: "version", label: "version" },
      { key: "stored", label: "保存済み" }, { key: "deleted", label: "削除済み" },
      { key: "updated_at", label: "更新日時" },
    ],
  },
  "event.emit": {
    label: "イベント発行",
    category: "制御",
    color: "#f59e0b",
    icon: "↗",
    desc: "DB outboxから公開済みWorkflowのcustom event triggerへ配送",
    fields: [
      { key: "event_name", label: "イベント名", type: "text", placeholder: "report.completed", hint: "英字始まりの英数字・._-、最大128文字。Secretは使用不可" },
      { key: "payload", label: "Payload（JSON object）", type: "code", hint: TEMPLATE_HINT },
    ],
    outputs: [
      { key: "event_id", label: "Event ID" }, { key: "event_name", label: "イベント名" }, { key: "status", label: "配送状態" },
      { key: "target_count", label: "購読数" }, { key: "delivered_count", label: "配送数" },
      { key: "failed_count", label: "失敗数" }, { key: "execution_ids", label: "受信実行ID" },
      { key: "failed_workflow_ids", label: "配送失敗Workflow ID" },
      { key: "durable", label: "Outbox保存済み" },
    ],
  },
  "text.markdown": {
    label: "Markdown→HTML",
    category: "データ",
    color: "#6366f1",
    icon: "M↓",
    fields: [{ key: "text", label: "Markdown", type: "textarea", hint: TEMPLATE_HINT }],
    outputs: [{ key: "html", label: "HTML" }, { key: "markdown", label: "Markdown" }],
  },
  "db.query": {
    label: "DB クエリ",
    category: "データ",
    color: "#6366f1",
    icon: "🗄",
    desc: "SQLite / PostgreSQL などへ SQL 実行",
    fields: [
      { key: "engine", label: "接続方法", type: "select", options: [{ value: "sqlite", label: "SQLite ファイル" }, { value: "url", label: "接続 URL" }] },
      { key: "path", label: "SQLite パス", type: "text", hint: "許可ルート配下", showIf: { key: "engine", value: "sqlite" } },
      { key: "url", label: "接続 URL", type: "text", placeholder: "postgresql+psycopg://user:pass@host/db", showIf: { key: "engine", value: "url" } },
      { key: "query", label: "SQL", type: "code", placeholder: "SELECT * FROM t WHERE id = :id", hint: TEMPLATE_HINT },
      { key: "params", label: "パラメータ（JSON）", type: "textarea", placeholder: '{"id": 1}' },
    ],
    outputs: [{ key: "rows", label: "行データ" }, { key: "row_count", label: "行数" }, { key: "columns", label: "カラム名" }],
  },

  // ---- ファイル ----
  "file.read": { label: "ファイル読込", category: "ファイル", color: "#64748b", icon: "📄", fields: [{ key: "path", label: "パス", type: "text", hint: TEMPLATE_HINT }], outputs: [{ key: "content", label: "内容" }, { key: "path", label: "パス" }] },
  "file.write": {
    label: "ファイル出力",
    category: "ファイル",
    color: "#64748b",
    icon: "💾",
    fields: [
      { key: "path", label: "パス", type: "text", hint: TEMPLATE_HINT },
      { key: "content", label: "内容", type: "textarea", hint: TEMPLATE_HINT },
      { key: "append", label: "追記モード", type: "select", options: [{ value: "", label: "上書き" }, { value: "1", label: "追記" }] },
    ],
    outputs: [{ key: "path", label: "パス" }, { key: "bytes", label: "バイト数" }],
  },
  "file.op": {
    label: "ファイル操作",
    category: "ファイル",
    color: "#64748b",
    icon: "🗂",
    fields: [
      { key: "op", label: "操作", type: "select", options: [{ value: "copy", label: "コピー" }, { value: "move", label: "移動" }, { value: "delete", label: "削除" }, { value: "mkdir", label: "フォルダ作成" }] },
      { key: "source", label: "対象パス", type: "text", hint: TEMPLATE_HINT },
      { key: "dest_dir", label: "移動/コピー先", type: "text", showIf: { key: "op", value: "copy" } },
      { key: "dest_dir", label: "移動/コピー先", type: "text", showIf: { key: "op", value: "move" } },
    ],
    outputs: [{ key: "path", label: "結果パス" }, { key: "deleted", label: "削除したパス" }, { key: "created", label: "作成したパス" }],
  },
  "file.exists": { label: "ファイル存在確認", category: "ファイル", color: "#64748b", icon: "🔍", fields: [{ key: "path", label: "パス", type: "text", hint: TEMPLATE_HINT }], outputs: [{ key: "exists", label: "存在するか" }, { key: "size", label: "サイズ" }] },
  "file.glob": {
    label: "ファイル検索",
    category: "ファイル",
    color: "#64748b",
    icon: "✣",
    desc: "許可ルート内を相対glob patternで検索",
    fields: [
      { key: "base_path", label: "基準フォルダ", type: "text", hint: TEMPLATE_HINT },
      { key: "pattern", label: "パターン", type: "text", placeholder: "*.json", hint: "絶対pathと .. は使用不可" },
      { key: "recursive", label: "サブフォルダも検索", type: "select", options: [{ value: "", label: "しない" }, { value: "1", label: "する" }] },
      { key: "kind", label: "対象", type: "select", options: [{ value: "all", label: "すべて" }, { value: "files", label: "ファイルのみ" }, { value: "directories", label: "フォルダのみ" }] },
      { key: "limit", label: "最大件数（1〜1000）", type: "number", placeholder: "100" },
    ],
    outputs: [{ key: "matches", label: "詳細一覧" }, { key: "paths", label: "パス一覧" }, { key: "count", label: "件数" }],
  },

  // ---- AI ----
  "ai.route": {
    label: "AI Runtime Route",
    category: "AI",
    color: "#7c3aed",
    icon: "⌘",
    desc: "稼働状況・loaded model・context・空きVRAMから後続LLMの経路を選択",
    fields: [
      { key: "strategy", label: "選択戦略", type: "select", options: [
        { value: "balanced", label: "Balanced（推奨）" },
        { value: "availability", label: "稼働中を優先" },
        { value: "loaded", label: "ロード済みを優先" },
        { value: "context", label: "Context容量を優先" },
        { value: "vram", label: "空きVRAMを優先" },
      ] },
      { key: "candidates", label: "候補（任意JSON）", type: "code", placeholder: '[{"base_url":"http://127.0.0.1:8765/api/v1/llm/v1","model":"model-name","priority":10}]', hint: "空欄なら検出済みruntimeとmodelを使用。最大20件" },
      { key: "min_context", label: "必要Context", type: "number", placeholder: "0" },
      { key: "min_free_vram_mb", label: "必要空きVRAM（MiB）", type: "number", placeholder: "0" },
      { key: "allow_unavailable", label: "停止中runtimeも候補にする", type: "checkbox" },
    ],
    outputs: [
      { key: "base_url", label: "選択endpoint" }, { key: "model", label: "選択model" },
      { key: "available", label: "稼働中" }, { key: "loaded", label: "ロード済み" },
      { key: "context_window", label: "Context" }, { key: "vram_free_bytes", label: "空きVRAM" },
      { key: "reason", label: "選択理由" }, { key: "candidates", label: "候補評価" },
    ],
  },
  "llm.chat": {
    label: "LLM 生成",
    category: "AI",
    color: "#a855f7",
    icon: "✦",
    desc: "OpenAI 互換 API（vLLM / llama.cpp / OpenAI）。稼働中サーバーの検出可",
    fields: [
      { key: "base_url", label: "エンドポイント", type: "text", placeholder: "http://127.0.0.1:8765/api/v1/llm/v1" },
      { key: "model", label: "モデル", type: "text", placeholder: "llama3" },
      { key: "api_key", label: "API キー（任意）", type: "text", placeholder: "sk-..." },
      { key: "system", label: "システムプロンプト", type: "textarea", hint: TEMPLATE_HINT },
      { key: "skills", label: "スキル", type: "skills", hint: "選んだスキルの本文だけを system に足します（台本・資料は渡しません）。許可の範囲に Workflow があるものだけ。手元のフォルダのスキルはローカルのモデルだけ" },
      { key: "prompt", label: "プロンプト", type: "textarea", hint: TEMPLATE_HINT },
      {
        key: "response_format", label: "出力形式", type: "select",
        options: [
          { value: "", label: "テキスト" },
          { value: "json_object", label: "JSON（形式自由）" },
          { value: "json_schema", label: "JSON スキーマ指定（構造化出力）" },
        ],
      },
      { key: "json_schema", label: "JSON スキーマ", type: "code", showIf: { key: "response_format", value: "json_schema" }, hint: "下のプリセットから雛形を挿入できます。結果は {{ID.json.フィールド}} で参照" },
      { key: "temperature", label: "温度", type: "number", placeholder: "0.7" },
      { key: "max_tokens", label: "最大トークン（任意）", type: "number" },
      {
        key: "agent_tools", label: "エージェントモード", type: "select",
        options: [
          { value: "", label: "無効（通常の 1 回生成）" },
          { value: "1", label: "有効 — ツールを自律的に使う" },
        ],
        hint: "LLM が Web検索/学術検索/RAG検索/HTTP GET/ファイル読込 を必要に応じて反復実行します（tool calling 対応モデルが必要）",
      },
      { key: "agent_max_steps", label: "最大ツールラウンド数", type: "number", placeholder: "6", showIf: { key: "agent_tools", value: "1" } },
    ],
    outputs: [
      { key: "content", label: "応答テキスト" },
      { key: "json", label: "構造化出力(JSON)" },
      { key: "thinking", label: "思考トレース(推論モデル)" },
      { key: "model", label: "モデル名" },
      { key: "tokens", label: "使用トークン" },
      { key: "tool_log", label: "ツール実行ログ(エージェント)" },
    ],
  },
  "code.agent": {
    label: "OpenCode Agent",
    category: "AI",
    color: "#2563eb",
    icon: "</>",
    desc: "オプトインOpenCodeでリポジトリを分析・実装・修正・テスト・レビュー",
    fields: [
      { key: "operation", label: "操作", type: "select", options: [
        { value: "analyze", label: "分析（変更なし）" },
        { value: "implement", label: "実装" },
        { value: "fix", label: "不具合修正" },
        { value: "test", label: "テスト" },
        { value: "review", label: "レビュー（変更なし）" },
      ] },
      { key: "project_path", label: "プロジェクトパス", type: "text", hint: "許可ルート内の既存ディレクトリ" },
      { key: "instruction", label: "指示", type: "textarea", hint: TEMPLATE_HINT },
      { key: "base_url", label: "LLM endpoint（空ならOpenCode共通設定）", type: "text" },
      { key: "model", label: "モデル（空ならOpenCode共通設定）", type: "text" },
    ],
    outputs: [{ key: "output", label: "結果" }, { key: "events", label: "イベント数" }, { key: "operation", label: "操作" }],
  },
  "ai.utility": {
    label: "AI補助処理",
    category: "AI",
    color: "#a855f7",
    icon: "◇",
    desc: "Embedding・Rerank・LLM評価を1ノードで切替",
    fields: [
      { key: "operation", label: "操作", type: "select", options: [
        { value: "embedding", label: "Embedding" },
        { value: "rerank", label: "Rerank" },
        { value: "judge", label: "LLM Judge" },
      ] },
      { key: "base_url", label: "エンドポイント", type: "text", placeholder: "http://127.0.0.1:8765/api/v1/llm/v1" },
      { key: "model", label: "モデル", type: "text" },
      { key: "api_key", label: "APIキー（任意）", type: "text" },
      { key: "input", label: "入力", type: "textarea", showIf: { key: "operation", value: "embedding" }, hint: "1行1件またはJSON文字列配列" },
      { key: "input", label: "評価対象", type: "textarea", showIf: { key: "operation", value: "judge" }, hint: TEMPLATE_HINT },
      { key: "query", label: "検索query", type: "textarea", showIf: { key: "operation", value: "rerank" }, hint: TEMPLATE_HINT },
      { key: "documents", label: "候補文書", type: "code", showIf: { key: "operation", value: "rerank" }, hint: "JSON文字列配列または1行1件" },
      { key: "top_n", label: "返す件数", type: "number", showIf: { key: "operation", value: "rerank" } },
      { key: "rubric", label: "評価基準", type: "textarea", showIf: { key: "operation", value: "judge" }, hint: TEMPLATE_HINT },
      { key: "timeout", label: "timeout（秒）", type: "number", placeholder: "120" },
    ],
    outputs: [{ key: "vectors", label: "ベクトル" }, { key: "dim", label: "次元" }, { key: "results", label: "Rerank結果" }, { key: "score", label: "評価スコア" }, { key: "reason", label: "評価理由" }],
  },
  "media.ocr": {
    label: "OCR",
    category: "AI",
    color: "#a855f7",
    icon: "👁",
    desc: "画像から文字認識（tesseract）",
    fields: [
      { key: "path", label: "画像パス", type: "text", hint: TEMPLATE_HINT },
      { key: "lang", label: "言語", type: "text", placeholder: "jpn+eng" },
    ],
    outputs: [{ key: "text", label: "認識テキスト" }, { key: "chars", label: "文字数" }],
  },
  "rag.build": {
    label: "RAG 構築",
    category: "AI",
    color: "#a855f7",
    icon: "📚",
    desc: "テキストを埋め込んでナレッジへ登録（チャンク戦略を選択可）",
    fields: [
      { key: "collection", label: "コレクション名", type: "text", placeholder: "docs" },
      { key: "text", label: "テキスト", type: "textarea", hint: `${TEMPLATE_HINT}（空ならパスから読込）` },
      { key: "path", label: "またはファイルパス", type: "text", hint: TEMPLATE_HINT },
      { key: "source", label: "出典名（任意）", type: "text", hint: TEMPLATE_HINT },
      {
        key: "strategy", label: "チャンク戦略", type: "select",
        options: [
          { value: "", label: "コレクション設定に従う" },
          { value: "recursive", label: "再帰分割（汎用）" },
          { value: "fixed", label: "固定長" },
          { value: "sentence", label: "文単位" },
          { value: "paragraph", label: "段落単位" },
          { value: "markdown", label: "Markdown 見出し" },
          { value: "parent_child", label: "親子（子で検索し親を文脈に）" },
        ],
      },
      { key: "size", label: "チャンク文字数", type: "number", placeholder: "800" },
      { key: "overlap", label: "オーバーラップ", type: "number", placeholder: "100" },
      { key: "parent_mode", label: "親モード", type: "select", showIf: { key: "strategy", value: "parent_child" }, options: [{ value: "paragraph", label: "段落" }, { value: "full_doc", label: "文書全体" }] },
      { key: "base_url", label: "埋め込みエンドポイント", type: "text", placeholder: "http://127.0.0.1:8765/api/v1/llm/v1" },
      { key: "embed_model", label: "埋め込みモデル", type: "text", placeholder: "nomic-embed-text" },
      { key: "api_key", label: "LLM APIキー参照（任意）", type: "text", placeholder: "{{secrets.LLM_API_KEY}}", hint: "秘密値を直接保存せずWorkflow Secretを参照してください" },
      { key: "reset", label: "既存を消去", type: "select", options: [{ value: "", label: "追記" }, { value: "1", label: "作り直す" }] },
    ],
    outputs: [{ key: "collection", label: "コレクション" }, { key: "doc_id", label: "文書ID" }, { key: "added_chunks", label: "追加チャンク数" }, { key: "total_chunks", label: "総チャンク数" }],
  },
  "rag.query": {
    label: "RAG 検索",
    category: "AI",
    color: "#a855f7",
    icon: "🔎",
    desc: "ナレッジから関連文脈を取得（{{ID.context}} を LLM へ）。検索方式を選択可",
    fields: [
      { key: "collection", label: "コレクション名", type: "text", placeholder: "docs" },
      { key: "question", label: "質問", type: "textarea", hint: TEMPLATE_HINT },
      { key: "top_k", label: "取得件数", type: "number", placeholder: "4" },
      {
        key: "search_mode", label: "検索方式", type: "select",
        options: [
          { value: "", label: "コレクション設定に従う" },
          { value: "hybrid", label: "ハイブリッド（推奨）" },
          { value: "vector", label: "ベクトルのみ" },
          { value: "fulltext", label: "全文（キーワード）のみ" },
          { value: "graph", label: "グラフ拡張（GraphRAG）" },
        ],
      },
      { key: "hyde", label: "HyDE（仮想文書で精度向上）", type: "select", options: [{ value: "", label: "無効" }, { value: "1", label: "有効（LLM使用）" }] },
      { key: "multi_query", label: "マルチクエリ数（RAG-Fusion）", type: "number", placeholder: "0" },
      { key: "llm_base_url", label: "LLM エンドポイント（HyDE/MQ用）", type: "text", placeholder: "http://127.0.0.1:8765/api/v1/llm/v1", showIf: { key: "hyde", value: "1" } },
      { key: "llm_model", label: "LLM モデル（HyDE/MQ用）", type: "text", placeholder: "llama3.2", showIf: { key: "hyde", value: "1" } },
      { key: "api_key", label: "API キー（任意）", type: "text" },
    ],
    outputs: [{ key: "context", label: "関連文脈" }, { key: "matches", label: "マッチ一覧" }, { key: "facts", label: "グラフ事実" }, { key: "count", label: "件数" }, { key: "mode", label: "使用した方式" }],
  },
  "academic.search": {
    label: "外部検索",
    category: "AI",
    color: "#a855f7",
    icon: "🎓",
    desc: "論文/文献/特許/市場を検索。「串刺し」で複数学術ソースを並列検索。RAG取り込みや要約へ",
    fields: [
      {
        key: "source", label: "ソース", type: "select",
        options: [
          { value: "all", label: "串刺し（全学術ソース並列）" },
          { value: "openalex", label: "OpenAlex（全分野・大規模）" },
          { value: "arxiv", label: "arXiv（論文プレプリント）" },
          { value: "crossref", label: "Crossref（文献/DOI）" },
          { value: "semanticscholar", label: "Semantic Scholar" },
          { value: "europepmc", label: "Europe PMC（生医学）" },
          { value: "doaj", label: "DOAJ（オープンアクセス誌）" },
          { value: "patent", label: "特許（PatentsView・要APIキー）" },
          { value: "market", label: "市場調査（SEC EDGAR 企業開示）" },
        ],
      },
      { key: "query", label: "検索クエリ", type: "text", hint: TEMPLATE_HINT },
      { key: "max_results", label: "件数", type: "number", placeholder: "10" },
      { key: "api_key", label: "API キー（特許のみ・無料）", type: "text", showIf: { key: "source", value: "patent" }, hint: "data.uspto.gov で取得" },
    ],
    outputs: [{ key: "results", label: "結果一覧" }, { key: "text", label: "まとめテキスト" }, { key: "count", label: "件数" }],
  },
  "web.search": {
    label: "Web 検索",
    category: "ネットワーク",
    color: "#0ea5e9",
    icon: "🔍",
    desc: "Web 検索の結果(タイトル/URL/スニペット)。URL を Web スクレイピングへ繋いで本文取得",
    fields: [
      { key: "query", label: "検索クエリ", type: "text", hint: TEMPLATE_HINT },
      { key: "engine", label: "エンジン", type: "select", options: [{ value: "duckduckgo", label: "DuckDuckGo（キー不要）" }, { value: "searxng", label: "SearXNG（自前/公開）" }] },
      { key: "searxng_url", label: "SearXNG URL", type: "text", placeholder: "http://127.0.0.1:8888", showIf: { key: "engine", value: "searxng" }, hint: "空ならローカル既定（./deck.sh searxng で導入・停止中は自動起動。設定で検索の窓口に RustXNG を選んでいれば RustXNG）" },
      { key: "categories", label: "カテゴリ（任意）", type: "text", placeholder: "general, science, news", showIf: { key: "engine", value: "searxng" } },
      { key: "max_results", label: "件数", type: "number", placeholder: "8" },
    ],
    outputs: [{ key: "results", label: "結果一覧" }, { key: "urls", label: "URL 配列" }, { key: "first_url", label: "先頭URL" }, { key: "text", label: "まとめ" }, { key: "count", label: "件数" }],
  },
  "research.deep": {
    label: "Deep Research",
    category: "AI",
    color: "#a855f7",
    icon: "🧠",
    desc: "AIアシスタントと同じ反復エンジンでWeb・PDF・論文・GitHub・RAG・ローカルコードを横断調査",
    fields: [
      { key: "topic", label: "調査テーマ", type: "textarea", hint: TEMPLATE_HINT },
      { key: "level", label: "調べる深さ", type: "select", hint: "空のときは、前の版で選んだ検索深度（徹底だけ「とことん」、ほかは「しっかり」）",
        options: [{ value: "", label: "指定しない（しっかり）" }, ...RESEARCH_LEVELS.filter((level) => level.id !== "quick").map((level) => ({ value: level.id, label: `${level.label}（${level.note}）` }))] },
      { key: "shape", label: "結果の形", type: "select", options: [{ value: "", label: "自動" }, ...RESEARCH_SHAPES.filter((shape) => shape.id !== "auto").map((shape) => ({ value: shape.id, label: `${shape.label}（${shape.note}）` }))] },
      { key: "sources", label: "調査ソース", type: "text", placeholder: "web,academic,github,direct", hint: "web / academic / github / direct / rag / knowledge / local_code / patent / market。arxiv・crossref・local は旧設定として自動移行" },
      { key: "web_engine", label: "Web エンジン", type: "select", options: [{ value: "searxng", label: "SearXNG（推奨・ローカル）" }, { value: "duckduckgo", label: "DuckDuckGo（予備）" }] },
      { key: "searxng_url", label: "SearXNG URL", type: "text", showIf: { key: "web_engine", value: "searxng" }, hint: "空ならローカル既定（設定で検索の窓口に RustXNG を選んでいれば RustXNG）" },
      { key: "categories", label: "SearXNGカテゴリ", type: "text", placeholder: "general,science,news", showIf: { key: "web_engine", value: "searxng" }, hint: "general / science / news / it などをカンマ区切り" },
      { key: "collection", label: "RAGコレクション", type: "text", placeholder: "docs", hint: "sources に rag を含む場合に使用" },
      { key: "project_path", label: "ローカルコードプロジェクト", type: "text", placeholder: "/home/user/project", hint: "sources に local_code を含む場合に使用。files.allowed_roots配下のみ・コードは実行しません" },
      { key: "llm_base_url", label: "LLM エンドポイント", type: "text", placeholder: "http://127.0.0.1:8765/api/v1/llm/v1" },
      { key: "llm_model", label: "LLM モデル", type: "text", placeholder: "llama3.2" },
      { key: "api_key", label: "API キー（任意）", type: "text" },
      { key: "max_rounds", label: "最大探索ラウンド（任意）", type: "number", placeholder: "深さで決まる値" },
      { key: "max_search_calls", label: "最大検索回数（上限72回）", type: "number", placeholder: "深さで決まる値" },
      { key: "max_evidence_chars", label: "根拠コンテキスト文字数（任意）", type: "number", placeholder: "ランタイム設定値" },
    ],
    outputs: [{ key: "report", label: "レポート" }, { key: "sources", label: "引用資料" }, { key: "research", label: "調査メタデータ" }, { key: "sub_questions", label: "サブ質問" }, { key: "count", label: "資料数" }],
  },

  // ---- ユーティリティ ----
  "util.now": {
    label: "現在日時",
    category: "データ",
    color: "#6366f1",
    icon: "🕐",
    desc: "現在日時を取得（strftime 書式）",
    fields: [{ key: "format", label: "書式", type: "text", placeholder: "%Y-%m-%d %H:%M:%S" }],
    outputs: [
      { key: "text", label: "整形日時" }, { key: "iso", label: "ISO8601" },
      { key: "date", label: "日付" }, { key: "time", label: "時刻" },
      { key: "timestamp", label: "UNIX秒" }, { key: "weekday", label: "曜日" },
    ],
  },

  // ---- ネットワーク ----
  "http.request": {
    label: "HTTP リクエスト",
    category: "ネットワーク",
    color: "#0ea5e9",
    icon: "🌐",
    fields: [
      { key: "method", label: "メソッド", type: "select", options: ["GET", "POST", "PUT", "DELETE", "HEAD"].map((m) => ({ value: m, label: m })) },
      { key: "url", label: "URL", type: "text", placeholder: "http://127.0.0.1:8000/health", hint: TEMPLATE_HINT },
      { key: "expect_status", label: "期待ステータス（任意）", type: "number", placeholder: "200" },
      { key: "body", label: "ボディ（任意）", type: "textarea", hint: TEMPLATE_HINT },
    ],
    outputs: [{ key: "status_code", label: "ステータスコード" }, { key: "ok", label: "成功か" }, { key: "body", label: "レスポンス本文" }],
  },
  "web.scrape": {
    label: "Web スクレイピング",
    category: "ネットワーク",
    color: "#0ea5e9",
    icon: "🕸",
    desc: "抽出ビューワでページから要素をクリック選択してセレクタを自動生成。複数出力対応",
    fields: [
      { key: "url", label: "URL", type: "text", hint: TEMPLATE_HINT },
      { key: "extractors", label: "抽出項目", type: "extractors", hint: "「抽出ビューワを開く」でページから選択、または手動で追加。各項目が出力変数になります" },
    ],
    outputs: [{ key: "status_code", label: "ステータスコード" }],
  },
  "web.browser": {
    label: "ブラウザ操作",
    category: "ネットワーク",
    color: "#0ea5e9",
    icon: "🖥",
    desc: "Playwright（ヘッドレス Chromium）",
    fields: [
      { key: "url", label: "URL", type: "text", hint: TEMPLATE_HINT },
      { key: "action", label: "動作", type: "select", options: [{ value: "content", label: "HTML 取得" }, { value: "text", label: "要素テキスト" }, { value: "screenshot", label: "スクリーンショット" }] },
      { key: "selector", label: "セレクター", type: "text", showIf: { key: "action", value: "text" } },
      { key: "output_path", label: "保存先", type: "text", showIf: { key: "action", value: "screenshot" } },
    ],
    outputs: [{ key: "title", label: "ページタイトル" }, { key: "text", label: "要素テキスト" }, { key: "content", label: "HTML" }, { key: "screenshot", label: "スクショパス" }],
  },
  "net.wol": {
    label: "Wake-on-LAN",
    category: "ネットワーク",
    color: "#0ea5e9",
    icon: "⏻",
    fields: [
      { key: "mac", label: "MAC アドレス", type: "text", placeholder: "AA:BB:CC:DD:EE:FF" },
      { key: "broadcast", label: "ブロードキャスト", type: "text", placeholder: "255.255.255.255" },
    ],
    outputs: [{ key: "sent", label: "送信したか" }],
  },
  "http.download": {
    label: "ファイルダウンロード",
    category: "ネットワーク",
    color: "#0ea5e9",
    icon: "⬇",
    desc: "URL の内容をファイルへ保存（上限 500MB）",
    fields: [
      { key: "url", label: "URL", type: "text", hint: TEMPLATE_HINT },
      { key: "path", label: "保存先パス", type: "text", hint: "許可ルート配下" },
    ],
    outputs: [{ key: "path", label: "保存パス" }, { key: "bytes", label: "サイズ" }],
  },

  // ---- コマンド ----
  "cmd.ssh": {
    label: "SSH 実行",
    category: "コマンド",
    color: "#0891b2",
    icon: "⌘",
    desc: "鍵認証・非対話（BatchMode）",
    fields: [
      { key: "host", label: "ホスト", type: "text", placeholder: "server.local", hint: TEMPLATE_HINT },
      { key: "user", label: "ユーザー", type: "text", placeholder: "ubuntu" },
      { key: "port", label: "ポート", type: "number", placeholder: "22" },
      { key: "command", label: "コマンド", type: "textarea", hint: TEMPLATE_HINT },
    ],
    outputs: [{ key: "stdout", label: "標準出力" }, { key: "stderr", label: "標準エラー" }, { key: "exit_code", label: "終了コード" }, { key: "ok", label: "成功か" }],
  },
  "cmd.git": {
    label: "Git 操作",
    category: "コマンド",
    color: "#0891b2",
    icon: "⎇",
    fields: [
      {
        key: "subcommand", label: "サブコマンド", type: "select",
        options: ["status", "pull", "push", "fetch", "add", "commit", "checkout", "switch", "clone", "log", "show", "diff", "branch", "merge", "rebase", "reset", "stash", "tag", "remote", "rev-parse"].map((s) => ({ value: s, label: s })),
      },
      { key: "args", label: "引数", type: "text", placeholder: "-m \"message\"", hint: TEMPLATE_HINT },
      { key: "cwd", label: "作業ディレクトリ", type: "text", hint: "許可ルート配下のみ" },
    ],
    outputs: [{ key: "stdout", label: "標準出力" }, { key: "stderr", label: "標準エラー" }, { key: "exit_code", label: "終了コード" }, { key: "ok", label: "成功か" }, { key: "note", label: "お知らせ" }],
  },
  "cmd.cpp_build": {
    label: "C++ ビルド",
    category: "コマンド",
    color: "#0891b2",
    icon: "⚙",
    fields: [
      { key: "system", label: "ビルドシステム", type: "select", options: [{ value: "cmake", label: "CMake" }, { value: "make", label: "Make" }] },
      { key: "cwd", label: "プロジェクトディレクトリ", type: "text", hint: "許可ルート配下のみ" },
      { key: "build_dir", label: "ビルドディレクトリ", type: "text", placeholder: "build", showIf: { key: "system", value: "cmake" } },
      { key: "cmake_args", label: "CMake 引数", type: "text", showIf: { key: "system", value: "cmake" } },
      { key: "make_args", label: "Make 引数", type: "text", showIf: { key: "system", value: "make" } },
    ],
    outputs: [{ key: "stdout", label: "標準出力" }, { key: "stderr", label: "標準エラー" }, { key: "exit_code", label: "終了コード" }, { key: "ok", label: "成功か" }],
  },
  "cmd.python": {
    label: "Python 実行",
    category: "コマンド",
    color: "#0891b2",
    icon: "🐍",
    desc: "初期無効（security.allow_arbitrary_commands で許可）",
    fields: [
      { key: "code", label: "コード", type: "code", placeholder: "print('hello')" },
      { key: "stdin", label: "標準入力（任意）", type: "textarea", hint: TEMPLATE_HINT },
      { key: "cwd", label: "作業ディレクトリ", type: "text", hint: "許可ルート配下のみ" },
    ],
    outputs: [{ key: "stdout", label: "標準出力" }, { key: "stderr", label: "標準エラー" }, { key: "exit_code", label: "終了コード" }, { key: "ok", label: "成功か" }],
  },
  "work.run": {
    label: "コマンドを機械で動かす",
    category: "コマンド",
    color: "#0891b2",
    icon: "🖧",
    desc: "この機械や、推論 PC などのほかの機械で動かす",
    fields: [
      { key: "cwd", label: "作業ディレクトリ", type: "text", placeholder: "/home/user/app", hint: "git のフォルダ（許可ルート配下のみ）。中身の写しで動くので、元のファイルは変わりません" },
      { key: "commands", label: "コマンド（1 行に 1 つ）", type: "textarea", placeholder: "python -m pytest -q tests/unit\npython -m pytest -q tests/api", hint: "複数の行は並べて動きます。前の行が作ったファイルは見えません。パイプ・&& は使えません" },
      { key: "machine", label: "動かす機械", type: "machine", hint: "「設定に従う」は、設定 › まかせ方 › くわしく › 仕事の配り方 の「頼まれたコマンド」の選び方です" },
      { key: "spread", label: "何台で動かすか", type: "select", options: [{ value: "", label: "設定に従う" }, { value: "one", label: "1 台で" }, { value: "many", label: "使える機械へ並べて" }] },
      { key: "timeout", label: "1 つの最長の時間（秒）", type: "number", placeholder: "900" },
      { key: "stop_on_failure", label: "落ちたら、ここで失敗にする", type: "checkbox", hint: "無効なら先へ進みます。{{ID.ok}} で分けられます" },
    ],
    outputs: [{ key: "ok", label: "全部通ったか" }, { key: "output", label: "出力の終わり（落ちた物を先に）" }, { key: "exit_code", label: "終了コード" }, { key: "machines", label: "動いた機械" },
      { key: "done", label: "終わった数" }, { key: "total", label: "全部の数" }, { key: "failed", label: "落ちた数" }, { key: "seconds", label: "かかった秒" }, { key: "units", label: "コマンドごとの結果" }],
  },

  // ---- チャット ----
  "output.render": {
    label: "型付き出力",
    category: "チャット",
    color: "#0d9488",
    icon: "▣",
    desc: "API・スケジュール・チャットで共通の型付き最終出力を返す",
    fields: [
      { key: "name", label: "出力名", type: "text", placeholder: "answer" },
      { key: "title", label: "タイトル", type: "text", hint: TEMPLATE_HINT },
      { key: "description", label: "説明", type: "textarea", hint: TEMPLATE_HINT },
      { key: "value", label: "出力値", type: "textarea", hint: TEMPLATE_HINT },
      { key: "renderer", label: "表示形式", type: "select", options: [
        { value: "auto", label: "Auto" }, { value: "text", label: "Plain text" },
        { value: "markdown", label: "Markdown" }, { value: "json_tree", label: "JSON tree" },
        { value: "json_raw", label: "JSON raw" }, { value: "table", label: "Table" },
        { value: "key_value", label: "Key-value" }, { value: "code", label: "Code" },
        { value: "image", label: "Image" }, { value: "image_gallery", label: "Image gallery" },
        { value: "audio", label: "Audio" }, { value: "video", label: "Video" },
        { value: "file", label: "File download" }, { value: "link", label: "Link" },
        { value: "status", label: "Status card" }, { value: "metric", label: "Metric" },
        { value: "progress", label: "Progress" }, { value: "citation_list", label: "Citation list" },
      ] },
      { key: "schema", label: "出力schema JSON", type: "code", placeholder: '{"type":"string"}' },
      { key: "filename", label: "ファイル名", type: "text", hint: TEMPLATE_HINT },
      { key: "mime_type", label: "MIME type", type: "text", placeholder: "text/markdown" },
      { key: "downloadable", label: "ダウンロード可", type: "checkbox" },
      { key: "copyable", label: "コピー可", type: "checkbox" },
      { key: "collapsible", label: "折り畳み可", type: "checkbox" },
      { key: "sensitive", label: "機密値（保存時に非表示）", type: "checkbox" },
    ],
    outputs: [{ key: "value", label: "出力値" }, { key: "renderer", label: "表示形式" }, { key: "name", label: "出力名" }],
  },
  "signal.display": {
    label: "信号表示",
    category: "チャット",
    color: "#14b8a6",
    icon: "📡",
    desc: "入力データを右側のチャットウィンドウに表示する",
    fields: [
      {
        key: "signal", label: "記録する信号", type: "select",
        options: [
          { value: "reply", label: "返答 (reply)" },
          { value: "output", label: "出力 (output)" },
          { value: "status", label: "状態 (status)" },
          { value: "log", label: "ログ (log)" },
          { value: "chart", label: "チャート (chart)" },
        ],
      },
      { key: "value", label: "表示する値", type: "textarea", hint: `${TEMPLATE_HINT}（例: {{llm.content}}）` },
    ],
    outputs: [{ key: "value", label: "表示値" }],
  },

  // ---- 制御（サブフロー） ----
  "flow.return": {
    label: "Return",
    category: "制御",
    color: "#0d9488",
    icon: "↩",
    desc: "終端から型付きの最終結果を明示的に返す。後続ノードは接続不可",
    fields: [
      { key: "name", label: "出力名", type: "text", placeholder: "result" },
      { key: "title", label: "タイトル", type: "text", hint: TEMPLATE_HINT },
      { key: "description", label: "説明", type: "textarea", hint: TEMPLATE_HINT },
      { key: "value", label: "返す値", type: "textarea", hint: TEMPLATE_HINT },
      { key: "renderer", label: "表示形式", type: "select", options: [
        { value: "auto", label: "Auto" }, { value: "text", label: "Plain text" },
        { value: "markdown", label: "Markdown" }, { value: "json_tree", label: "JSON tree" },
        { value: "json_raw", label: "JSON raw" }, { value: "table", label: "Table" },
        { value: "key_value", label: "Key-value" }, { value: "code", label: "Code" },
        { value: "file", label: "File download" }, { value: "link", label: "Link" },
        { value: "status", label: "Status card" }, { value: "metric", label: "Metric" },
      ] },
      { key: "schema", label: "出力schema JSON", type: "code", placeholder: '{"type":"string"}' },
      { key: "copyable", label: "コピー可", type: "checkbox" },
    ],
    outputs: [{ key: "value", label: "返却値" }, { key: "renderer", label: "表示形式" }, { key: "name", label: "出力名" }],
  },
  "flow.error": {
    label: "明示エラー",
    category: "制御",
    color: "#dc2626",
    icon: "!",
    desc: "機械判定可能なcode付きで処理を失敗させる。自動retryは行わない",
    fields: [
      { key: "code", label: "エラーコード", type: "text", placeholder: "FLOW_ERROR" },
      { key: "message", label: "停止理由", type: "textarea", hint: TEMPLATE_HINT },
      { key: "details", label: "詳細JSON（任意）", type: "code", placeholder: '{"source":"{{node.value}}"}', hint: TEMPLATE_HINT },
    ],
  },
  "flow.note": {
    label: "注釈",
    category: "制御",
    color: "#64748b",
    icon: "✎",
    desc: "副作用なしの説明を実行履歴へ残す",
    fields: [
      { key: "level", label: "重要度", type: "select", options: [{ value: "info", label: "情報" }, { value: "warning", label: "注意" }] },
      { key: "text", label: "注釈", type: "textarea", hint: TEMPLATE_HINT },
    ],
    outputs: [{ key: "note", label: "注釈" }, { key: "level", label: "重要度" }],
  },
  "test.assert": {
    label: "Assert",
    category: "制御",
    color: "#7c3aed",
    icon: "✓",
    desc: "期待条件を決定的に検証。不一致はASSERTION_FAILEDとして停止またはerror分岐",
    fields: [
      { key: "actual", label: "実際の値", type: "textarea", hint: TEMPLATE_HINT },
      { key: "operator", label: "演算子", type: "select", options: [
        { value: "eq", label: "= 等しい" }, { value: "ne", label: "≠ 等しくない" },
        { value: "gt", label: "> より大きい" }, { value: "gte", label: "≥ 以上" },
        { value: "lt", label: "< より小さい" }, { value: "lte", label: "≤ 以下" },
        { value: "contains", label: "を含む" },
      ] },
      { key: "expected", label: "期待値", type: "textarea", hint: TEMPLATE_HINT },
      { key: "message", label: "失敗メッセージ", type: "textarea", placeholder: "期待値と一致しません", hint: TEMPLATE_HINT },
    ],
    outputs: [{ key: "passed", label: "成功" }, { key: "actual", label: "実際の値" }, { key: "expected", label: "期待値" }],
  },
  "flow.call": {
    label: "サブフロー呼び出し",
    category: "制御",
    color: "#f59e0b",
    icon: "🧩",
    desc: "別のワークフローを実行して結果を受け取る。共通処理の部品化に",
    fields: [
      { key: "workflow_id", label: "呼び出すワークフロー", type: "workflow" },
      { key: "message", label: "メッセージ入力（{{trigger.message}} へ）", type: "textarea", hint: TEMPLATE_HINT },
      { key: "input_json", label: "追加入力（JSON・任意）", type: "code", placeholder: '{"topic": "{{n1.content}}"}', hint: "トリガー入力フィールドへ渡す値" },
      { key: "timeout", label: "待ち時間上限（秒）", type: "number", placeholder: "600" },
    ],
    outputs: [
      { key: "result", label: "結果（信号表示の連結）" },
      { key: "execution_id", label: "実行 ID" },
      { key: "status", label: "実行ステータス" },
    ],
  },
  "flow.map": {
    label: "Subflow Map",
    category: "制御",
    color: "#0e7490",
    icon: "⋙",
    desc: "JSON配列の各項目を同じ公開版サブフローへ並列入力し、入力順で結果を集約",
    fields: [
      { key: "workflow_id", label: "呼び出す公開ワークフロー", type: "workflow" },
      { key: "items", label: "Items（JSON array）", type: "code", placeholder: '[{"id":1},{"id":2}]', hint: `${TEMPLATE_HINT}。最大100件` },
      { key: "parallel", label: "並列数（1〜5）", type: "number", placeholder: "3", hint: "同時に起動する子フロー数" },
      { key: "failure_policy", label: "子フロー失敗時", type: "select", options: [
        { value: "stop", label: "失敗で停止（実行中のbatchは完了）" },
        { value: "collect", label: "失敗も結果へ収集して継続" },
      ] },
      { key: "message", label: "子のmessage（任意）", type: "textarea", placeholder: "{{map.item}}", hint: "各項目ではこのノードIDのitem／index／totalを参照できます" },
      { key: "input_json", label: "子への追加入力（JSON object・任意）", type: "code", placeholder: '{"source":"batch"}', hint: "item／index／totalは自動で型付き入力されます" },
      { key: "timeout", label: "各子の待ち時間上限（秒）", type: "number", placeholder: "600" },
    ],
    outputs: [
      { key: "results", label: "入力順の子結果" }, { key: "count", label: "実行数" },
      { key: "succeeded", label: "成功数" }, { key: "failed", label: "失敗数" },
      { key: "all_succeeded", label: "全件成功" }, { key: "execution_ids", label: "子実行ID" },
      { key: "target_workflow_id", label: "対象Workflow ID" }, { key: "target_version_id", label: "固定公開Version ID" },
    ],
  },

  // ---- 通知 ----
  "notify.webhook": {
    label: "Webhook 通知",
    category: "通知",
    color: "#ec4899",
    icon: "🔔",
    fields: [
      { key: "url", label: "Webhook URL", type: "text", placeholder: "https://discord.com/api/webhooks/..." },
      { key: "format", label: "形式", type: "select", options: [{ value: "generic", label: "汎用 JSON" }, { value: "discord", label: "Discord" }, { value: "slack", label: "Slack" }] },
      { key: "message", label: "メッセージ", type: "textarea", hint: TEMPLATE_HINT },
    ],
    outputs: [{ key: "status_code", label: "ステータスコード" }, { key: "ok", label: "成功か" }],
  },
};

/** LLM 構造化出力のスキーマプリセット */
export const JSON_SCHEMA_PRESETS: { label: string; schema: object }[] = [
  {
    label: "情報抽出",
    schema: { type: "object", properties: { title: { type: "string", description: "タイトル" }, summary: { type: "string", description: "要約" }, tags: { type: "array", items: { type: "string" }, description: "タグ" } }, required: ["title", "summary"] },
  },
  {
    label: "分類",
    schema: { type: "object", properties: { category: { type: "string", enum: ["A", "B", "C"], description: "分類カテゴリ" }, confidence: { type: "number", description: "確信度 0-1" }, reason: { type: "string", description: "理由" } }, required: ["category"] },
  },
  {
    label: "リスト生成",
    schema: { type: "object", properties: { items: { type: "array", items: { type: "object", properties: { name: { type: "string" }, description: { type: "string" } }, required: ["name"] } } }, required: ["items"] },
  },
  {
    label: "評価/スコア",
    schema: { type: "object", properties: { score: { type: "integer", minimum: 0, maximum: 100 }, strengths: { type: "array", items: { type: "string" } }, weaknesses: { type: "array", items: { type: "string" } } }, required: ["score"] },
  },
];

interface RemoteNodeMetadata {
  type: string;
  description: string;
  config_schema: Record<string, { type: string; required?: boolean; reason?: string }>;
  output_schema: Record<string, string>;
  addon?: { id: string; contribution_id: string; label: string };
}

/** Backend discoveryを正としてremote Add-on nodeだけをpaletteへ登録する。 */
export function registerAddonWorkflowNodeTypes(catalog: RemoteNodeMetadata[]): void {
  for (const type of Object.keys(NODE_TYPES)) {
    if (type.startsWith("addon.workflow:")) delete NODE_TYPES[type];
  }
  for (const item of catalog) {
    if (!item.type.startsWith("addon.workflow:") || !item.addon) continue;
    const fields: FieldDef[] = Object.entries(item.config_schema).map(([key, schema]) => ({
      key,
      label: key,
      type: schema.type === "boolean" ? "checkbox"
        : schema.type === "number" || schema.type === "integer" ? "number"
          : schema.type === "object" || schema.type === "array" ? "textarea" : "text",
      hint: schema.reason,
      placeholder: schema.type === "object" ? "{}" : schema.type === "array" ? "[]" : undefined,
    }));
    NODE_TYPES[item.type] = {
      label: item.addon.label,
      category: "拡張機能",
      color: "#7c3aed",
      icon: "◇",
      fields,
      outputs: Object.keys(item.output_schema).map((key) => ({ key, label: key })),
      desc: `${item.addon.id} · ${item.description}`,
    };
  }
}

export const CATEGORY_ORDER = ["チャット", "アプリ", "制御", "データ", "ファイル", "AI", "拡張機能", "ネットワーク", "コマンド", "通知"];

/**
 * ノードリファレンス用の詳細ドキュメント（Markdown ライクなプレーンテキスト）。
 * サンプルブックの「ノードリファレンス」タブで NODE_TYPES とマージして表示する。
 */
export const NODE_DOCS: Record<string, string> = {
  trigger:
    "すべてのワークフローの起点。1 フローに必ず 1 つ置きます。\n\n■ 起動方法\n- 手動のみ: 実行ボタン/チャットから起動\n- 一定間隔・毎日・Cron: 一覧で「スケジュール有効化」すると自動実行\n\n■ 入力フィールド\n実行時にユーザーへ入力を求めるフォームを定義できます（Dify の User Input 相当）。入力値は {{トリガーID.キー}} で全ノードから参照できます。チャットから実行した場合、本文は {{トリガーID.message}} に入ります。",
  "signal.display":
    "旧形式との互換用出力ノードです。既存フローはそのまま動作します。新規フローでは、Markdown・JSON・表・画像・ファイル等の型と正式なoutput contractを持つ「型付き出力（output.render）」を推奨します。",
  "output.render":
    "ワークフロー全体の正式な型付き最終出力を定義します。API、手動実行、スケジュール、チャット、サブフローで同じname/type/value契約を返します。\n\n■ 表示形式\nAuto、text、Markdown、JSON tree/raw、Table、Key-value、Code、画像/ギャラリー、音声、動画、ファイル、リンク、Status、Metric、Progress、引用一覧に対応します。\n\n■ 安全性\nsensitiveを有効にすると実行中の値は後段で利用できますが、実行履歴・DB・API結果では値を***へ置換します。出力名はフロー内で一意にしてください。",
  "app.start": "Apps ページに登録した管理対象アプリを起動します。\n\n■ 組み合わせ\nWake-on-LAN → 待機 → アプリ起動、条件分岐（停止中なら）→ 起動 など。",
  "app.stop": "管理対象アプリを停止します。メンテナンス時間帯の自動停止などに。",
  "app.restart": "管理対象アプリを再起動します。\n\n■ 組み合わせ\nアプリ状態取得 → 条件分岐（running でない）→ 再起動 → Webhook 通知 で自己修復フローになります（サンプル「アプリ死活監視・自動復旧」参照）。",
  "app.status":
    "アプリの状態（running/stopped 等）・PID・稼働秒数を取得します。\n\n■ 出力\n{{ID.status}} を条件分岐に渡すのが定番。{{ID.uptime_seconds}} で「起動直後は無視」などの制御も可能。",
  "condition.if":
    "左辺と右辺を比較し、true / false の 2 方向へ分岐します。\n\n■ 使い方\n左辺にテンプレート（例 {{n1.status_code}}）、演算子と右辺を設定。エッジは右側の緑ハンドル（true）と赤ハンドル（false)から引きます。\n\n■ ヒント\n数値比較は自動で数値化されます。「を含む」は部分文字列判定でキーワード監視に便利。",
  "control.loop":
    "body 側のノード列を繰り返し実行し、完了後に done 側へ進みます。\n\n■ モード\n- 回数指定: {{ID.index}} が 0..n-1\n- リスト each: JSON 配列 or 改行区切りを 1 件ずつ {{ID.item}} に\n- 並列数: 1〜5。反復ごとにcontextを分離し、{{ID.results}}へ入力順で集約\n\n■ 組み合わせ\nWeb 検索の {{search.urls}} を items に渡して URL ごとにスクレイピング、など。上限 100 回。",
  "human.approval":
    "後続処理を人が確認するまで実行を一時停止します。情報パネルに承認文、指定承認者、承認／却下操作を表示し、操作は監査ログへ記録します。\n\n■ 経路\n承認時は通常出力、却下時はerror、期限切れはtimeoutへ進みます。on_errorをbranchにして各handleを接続してください。\n\n■ 安全性\n承認者をユーザー名で限定できます。message内のresolved secretは表示前に伏せ字化され、待機状態はDBへ保存されるため再起動後も同じ実行から再開します。",
  "human.form":
    "実行途中で人から型付き入力を受け取ります。入力待ちはDBへ保存され、AONEXIS再起動後も同じexecutionから継続します。\n\n■ 出力\n後続ノードから {{このノードID.response.変数名}} で入力値を参照できます。送信は通常経路、キャンセルはerror、期限切れはtimeoutへ進みます。\n\n■ 安全性\n担当者をユーザー名で限定でき、入力はJSON Schemaで検証して64KB以内だけを保存します。Secret入力とfile uploadはこのフォームでは扱いません。",
  "control.merge":
    "複数の直接上流を1本へまとめます。wait_allは全入力の解決待ち、first_successは最初の成功、first_completeは最初の生きた完了、quorumは指定成功数、collectは成功・失敗を含む全結果を扱います。\n\n■ 出力\nitemsはnode_id/status/output、valuesはoutputだけの配列です。first系ではvalueから単一結果を参照できます。\n\n■ 注意\nquorum未達とfirst_successで成功0件は明示的に失敗し、error routeへ送れます。",
  "util.wait": "指定秒数待機します。Wake-on-LAN 後の起動待ち、API のレート制限対策などに。最大 1 時間。",
  "control.delay": "待機点をDBへ保存するため、長時間待機中にAONEXISを再起動しても同じexecutionから継続します。0.1秒〜7日で、待機中のキャンセルにも対応します。短い一時停止だけなら従来の待機ノードも利用できます。",
  "control.try": "公開済みサブフローをtry境界として実行します。子フローの失敗は親全体を即停止せず、success／errorハンドルへ型付き状態を渡します。共通の後処理は両方の枝を合流ノードへ接続してください。",
  "var.set":
    "値に名前を付けて保存します。output_var と違い、フロー途中で明示的に変数を作る用途。\n\n■ 参照\n{{vars.変数名}} でどのノードからでも参照できます。設定パネルの変数ピッカーにも表示されます。",
  "string.op":
    "テキスト加工の万能ノード。\n\n■ 主な操作\n- テンプレート展開: 複数出力の合成に\n- 置換 / 正規表現抽出 / 分割\n- JSON 抽出: LLM の JSON 応答から a.b.0 パスで値を取り出す\n\n■ 組み合わせ\nLLM 生成（JSON モード）→ 文字列操作(json_extract) → 条件分岐 が構造化パイプラインの定石。",
  "data.transform": "JSONの解析・path抽出/更新、Draft 2020-12 Schema検証、CSV相互変換を1ノードで扱います。入力/出力は2MiB、行は10000件が上限です。",
  "data.template":
    "LLMを使わず、同じ入力から常に同じtextまたはJSONを作る安全なテンプレートノードです。{{上流ID.field}}と{{data.field}}だけを展開し、式・関数・任意コードは実行しません。\n\n■ 適した用途\n通知本文、Markdown、API payload、file名などの確定的整形。創造的な文章生成や曖昧な分類にはLLMノードを使います。\n\n■ 上限とerror\ntemplate/data/outputは2MiBまで。JSON形式では整形後の構文を検証し、不正ならerror branchへ送れます。",
  "data.filter":
    "JSON arrayをfield条件で絞り込み、重複除去、安定sort、件数制限を1回で適用します。式やPythonは実行しません。\n\n■ 条件\nTruthy／存在／等値／非等値／含む／数値比較に対応。nested fieldはscore.totalのようなdot pathで指定します。\n\n■ Recipe\nHTTP結果→score >= 0.8→idでunique→score降順→上位10件。入力は最大10000件で、元件数と結果件数を返します。",
  "data.aggregate":
    "JSON arrayへcount、sum、avg、min、maxを適用します。group fieldを指定するとcategory別などの集計表を返します。\n\n■ 型\ncount以外はnumber field専用で、文字列の暗黙数値変換はしません。型が混在した場合は明示errorにしてdata.transform等での修正を促します。\n\n■ Recipe\nfile.glob→parallel loop結果→statusでgroup count、DB rows→department別amount合計→Table出力。最大10000件。",
  "data.queue":
    "Workflow内で実行とAONEXIS再起動を越えてJSON値をFIFO保持します。enqueueは末尾へ追加、dequeueは最古の1件を原子的に取得・削除、peekは削除せず参照、sizeは件数だけを返します。\n\n■ 境界\n1項目256KiB、1キュー10,000件。別Workflowとは名前が同じでも分離されます。Secret値は保存前に伏せ字化し、enqueue／dequeueは監査ログへ本文なしで記録します。",
  "data.cache":
    "Workflow内で実行とAONEXIS再起動を越えてJSON値を期限付きで再利用します。setは保存・上書き、getは有効な値だけを取得、deleteは1 keyを削除、sizeはnamespace内の有効件数を返します。\n\n■ TTLと境界\nTTLは1秒〜30日で、期限切れは返さず自動清掃します。1値256KiB、1 Workflow 10,000 key。Secret値は保存前に伏せ字化し、Secretをkeyへ含めることは禁止します。期限のない設定・状態にはstateを使用してください。",
  "data.state":
    "Workflow内で実行とAONEXIS再起動を越えて、期限なしのJSON状態を共有します。初回setでstring／number／integer／boolean／object／arrayの型が固定され、型変更はdelete後だけ可能です。\n\n■ 競合制御\n各更新でversionが増えます。getしたversionをexpected versionへ渡すと、その後に別実行が更新していない場合だけset／increment／deleteできます。0は新規作成専用です。空欄時も内部CASで同時更新を再試行します。\n\n■ 境界\n1値256KiB、1 Workflow 10,000 key。incrementはinteger／number専用です。Secret値は保存前に伏せ字化し、Secretをkeyへ含めることは禁止します。短期再利用にはcache、実行内だけの値にはvar.setを使用してください。",
  "event.emit":
    "業務イベントをDB outboxへ先に保存し、公開・有効化済みで同じevent名を購読するWorkflowを起動します。受信側Triggerではevent_id、event_name、data、source_workflow_id等を参照できます。\n\n■ 配送\nsubscriber別の配送状態を保持し、AONEXIS再起動後も未配送を最大3回再試行します。クラッシュ境界では同じevent_idが再配送される場合があるため、厳密な一度だけ処理が必要ならstate等でevent_idを記録してください。直接・間接循環はlineageで除外し、最大8 hop、100 subscriberです。\n\n■ 安全性\nPayloadはJSON object・64KiB以内で、Secretを保存前に伏せ字化します。Secretをevent名へ含めることは禁止し、監査には本文を記録しません。",
  "text.markdown": "Markdown を HTML に変換します。レポートをメール/Web 表示用に整形する時に。",
  "db.query":
    "SQLite ファイルまたは接続 URL（PostgreSQL 等）へ SQL を実行します。\n\n■ 使い方\nSELECT は {{ID.rows}} に行データ（JSON）が入ります。パラメータは :name 形式 + JSON で安全にバインド。\n\n■ 組み合わせ\nDB クエリ → LLM 生成（要約/分析）→ 通知 で日次レポートが作れます。",
  "file.read": "テキストファイルを読み込み {{ID.content}} に格納。許可ルート配下のみアクセス可能です。",
  "file.write": "テキストをファイルへ書き込み（上書き/追記）。レポート保存やログ蓄積に。許可ルート配下のみ。",
  "file.op": "コピー/移動/削除/フォルダ作成。ダウンロード後の整理などに。",
  "file.exists": "ファイルの存在とサイズを確認。条件分岐と組み合わせて「初回だけ実行」を作れます。",
  "file.glob": "許可ルート内の基準フォルダから相対globで検索します。絶対pathと ..、symlinkによる基準外脱出を拒否します。",
  "llm.chat":
    "OpenAI 互換 API（vLLM / llama.cpp / OpenAI）でテキスト生成する中核ノード。\n\n■ 使い方\nエンドポイント/モデルは設定パネルで稼働中サーバーを自動検出できます。プロンプトに {{前段.出力}} を埋め込んで使います。\n\n■ 構造化出力\n出力形式を JSON スキーマ指定にすると {{ID.json.フィールド}} で値を直接参照でき、条件分岐や DB 保存と繋げやすくなります。\n\n■ 組み合わせ\nRAG 検索 → LLM（根拠付き回答）、Web 検索 → LLM（ダイジェスト）、DB → LLM（分析）。",
  "ai.route": "稼働中runtime、ロード済みmodel、context容量、空きVRAMを実行時に評価します。出力のbase_urlとmodelを後続LLMノードへ設定すると、固定endpointに依存しない経路になります。候補を空欄にすると検出済みruntimeから選びます。",
  "ai.utility": "OpenAI互換Embedding、/rerank API、LLM Judgeを切り替える補助ノードです。大量入力は件数・文字数上限を設け、秘密のAPI keyを結果へ含めません。",
  "media.ocr": "画像から文字を認識（tesseract）。スクリーンショット → OCR → LLM 整形 のような紙情報のデジタル化に。",
  "rag.build":
    "テキスト/ファイルをチャンク分割・埋め込みしてナレッジ（コレクション）へ登録します。\n\n■ チャンク戦略\n- recursive: 汎用（迷ったらこれ）\n- markdown: 見出し構造を保持\n- parent_child: 子チャンクで検索し親を文脈に（長文に強い）\n\n■ 組み合わせ\nWeb スクレイピング → RAG 構築 で記事の取り込み（サンプル「Web 記事をナレッジへ取り込み」）。Knowledge ページでも管理できます。",
  "rag.query":
    "ナレッジから関連文脈を検索します。RAG の検索段。\n\n■ 検索方式\n- hybrid: ベクトル+全文の融合（推奨）\n- vector / fulltext: 単独方式\n- graph: GraphRAG。知識グラフからエンティティ関係（{{ID.facts}}）も取得し、関係を問う質問に強い\n\n■ 精度向上\nHyDE（仮想文書）とマルチクエリ（RAG-Fusion）を有効にすると曖昧な質問への再現率が上がります（LLM 使用）。\n\n■ 組み合わせ\n{{ID.context}}（+ graph 時は {{ID.facts}}）を LLM 生成のプロンプトに渡して根拠付き回答を作ります。",
  "academic.search":
    "論文・文献・特許・市場情報の外部検索。\n\n■ ソース\n「串刺し」は OpenAlex / arXiv / Europe PMC / DOAJ を並列検索し、タイトルで重複統合・被引用数順に並べます。個別ソース指定も可能。特許（PatentsView）のみ無料 API キーが必要。\n\n■ 出力\n{{ID.text}} は LLM に渡しやすい整形済みテキスト、{{ID.results}} は構造化データ。\n\n■ 組み合わせ\n串刺し検索 → LLM 要約 → Webhook 通知 で論文ウォッチ（サンプルあり）。RAG 構築へ繋げば文献ナレッジも作れます。",
  "web.search":
    "Web 検索の結果（タイトル/URL/スニペット）を取得します。\n\n■ エンジン\n- DuckDuckGo: キー不要ですぐ使える\n- SearXNG: ./deck.sh searxng で直接導入済みなら URL 空欄でローカルインスタンス（127.0.0.1:8888）を使用。AONEXIS と同時に起動/停止し、停止中でも検索時に自動起動。カテゴリ絞り込み可\n\n■ 組み合わせ\n{{ID.urls}} をループ → Web スクレイピングで本文収集、{{ID.text}} を LLM でダイジェスト化。",
  "research.deep":
    "AIアシスタントと同じ反復型Deep Researchエンジンを実行する上位ノードです。計画 → 並列検索 → 公開ページ/PDF の本文 → 足りない観点と新しい言葉を見つけて追加検索 → レポート → 引用の照合まで一体で行います。\n\n■ 調べる深さと結果の形\nしっかり（約 3〜5 分）か、とことん（最長 10 分。論文や公式の本文まで読む）。形は、自動（観点ごとの一覧）・表・つながりの図から選べます。最大ラウンド・最大検索回数を指定した場合はそちらを優先します。RAG・ナレッジ・ローカルコードだけの調査も同じ流れで、観点ごとに答えます。\n\n■ 調査ソース\nwebはSearXNG推奨、academicは複数学術API、githubは公開repositoryのtree・主要実装・テスト・CIを静的解析します。directはテーマ中のURL/PDFを直接取得します。ragは指定コレクション、knowledgeは手元のナレッジ（守る資料は入りません）、local_codeはfiles.allowed_roots配下のローカルprojectを読み取り専用で解析します。patentとmarketも併用できます。\n\n■ 安全性と出力\nローカルコードは実行せず、秘密ファイル・symlink・許可root外を拒否します。reportに加え、sources、research.coverage、coverage_limits、citation_metricsを返すため、後段で品質条件を判定できます。長時間処理なので進捗表示とtimeoutを確認してください。",
  "util.now": "現在日時を strftime 書式で取得。ファイル名（report_{{now.date}}.md）や通知メッセージに。",
  "http.request":
    "任意の HTTP API を呼び出します。\n\n■ 使い方\nGET でヘルスチェック、POST + JSON ボディで API 連携。期待ステータスを設定すると不一致で失敗扱いになり、条件分岐なしで異常検知できます。",
  "web.scrape":
    "ページから要素を抽出します。\n\n■ 抽出ビューワ\n「抽出ビューワを開く」でページを表示し、要素をクリックするだけでセレクタを自動生成。各抽出項目がそのまま出力変数になります。\n\n■ ヒント\nJavaScript 描画が必要なページはブラウザ操作ノード（Playwright）を使ってください。",
  "web.browser": "ヘッドレス Chromium（Playwright）でページを開き、HTML 取得・要素テキスト・スクリーンショットを実行。JS レンダリングが必要なサイトはこちら。",
  "net.wol": "Wake-on-LAN のマジックパケットを送信。待機 → SSH 実行 / アプリ起動と繋げてリモート PC の自動起動フローに。",
  "http.download": "URL の内容をファイルへ保存（上限 500MB）。モデル/データセットの定期取得などに。",
  "cmd.ssh": "リモートホストでコマンドを実行（鍵認証・非対話）。~/.ssh の鍵設定が前提。{{ID.stdout}} を LLM や通知へ渡せます。",
  "cmd.git": "clone/pull/commit など Git 操作。許可ルート配下のリポジトリのみ。引数は省略せずに書いた決まった物だけ、リポジトリの中のフックと、別のプログラムを起こす設定は動かしません（動かさなかったフックの名前は「お知らせ」に出ます）。定期 pull → ビルド → 通知の CI 風フローに。",
  "cmd.cpp_build": "CMake / Make でビルドを実行。Git 操作と組み合わせて更新→ビルド→結果通知を自動化。",
  "cmd.python": "Python コードを実行します（セキュリティ設定 security.allow_arbitrary_commands の許可が必要）。標準ノードで足りない加工処理の最終手段。",
  "work.run":
    "試験・ビルドなどのコマンドを、この機械や、設定でつないだほかの機械（推論 PC など）で動かします。\n\n■ 使い方\n作業ディレクトリに git のプロジェクトを、コマンドに 1 行 1 つで書きます。何行もあれば、空いている機械へ並べて配ります。行き先は 設定 › まかせ方 › くわしく › 仕事の配り方 で決め、このノードだけ変えることもできます。\n\n■ ヒント\nどのコマンドも、作業場所の写しで、外への通信なしに動きます。venv・node_modules が要る試験は、プロジェクトの .controldeck/work.json に支度を書いてください。",
  "notify.webhook":
    "Discord / Slack / 汎用 JSON の Webhook へ通知します。\n\n■ 使い方\n形式を選んで URL を設定、メッセージにテンプレートで結果を埋め込みます。フローの「完了報告」や条件分岐の true 側の警報として最後に置くのが定番。",
  "flow.return": "ワークフローの終端から型付き結果を明示的に返します。後続ノードは接続できません。Runner、API、履歴で同じ出力形式になります。",
  "flow.error": "想定した異常を機械判定可能なcode付きで停止します。再試行は行いません。回復処理は実行制御を「失敗時分岐」にして赤いハンドルへ接続します。",
  "flow.note": "副作用を起こさず、実行履歴へ補足を残します。処理意図や判断材料を後から追跡したい場所に置きます。",
  "test.assert": "実際の値と期待値を決定的に比較します。不一致はASSERTION_FAILEDとなり再試行しません。回帰確認や公開前の安全条件に使います。",
  "flow.call":
    "別のワークフローをサブフローとして実行し、完了を待って結果を受け取ります。\n\n■ 使い方\n呼び出し先を選び、メッセージ（相手の {{trigger.message}} になる）や追加入力を渡します。相手側の「信号表示」ノードの値が {{ID.result}} として返ります。\n\n■ 組み合わせ\n「要約」「通知」などの共通処理を 1 つのワークフローにして部品化し、複数のフローから呼び出せます。ネストは 3 段まで。",
  "flow.map":
    "JSON arrayの各項目を公開済みサブフローへ渡し、型付き結果を入力順でまとめます。\n\n■ 子の入力\n{{trigger.item}}、{{trigger.index}}、{{trigger.total}}が自動で渡ります。messageや追加入力にはMapノードの{{ID.item}}等を使えます。\n\n■ 再現性と安全性\n全項目は開始時に選ばれた同じ公開Versionで実行します。最大100件、並列1〜5、再帰cycleは子を起動する前に拒否します。失敗は親を停止するか、resultsへ型付きerrorとして収集できます。",
};

export const DEFAULT_DEFINITION = {
  nodes: [
    { id: "trigger", type: "trigger", name: "トリガー", config: { mode: "manual" }, position: { x: 80, y: 160 } },
  ],
  edges: [],
};

let counter = 0;
export function newNodeId(): string {
  counter += 1;
  return `n${Date.now().toString(36)}${counter}`;
}

// ---- カスタムノード / スニペット（localStorage 保存） ----

export interface Snippet {
  id: string;
  name: string;
  // 部分グラフ（複数ノード + 内部エッジ）
  nodes: Array<{ id: string; type: string; name?: string; config?: Record<string, unknown>; position?: { x: number; y: number } }>;
  edges: Array<{ source: string; target: string; branch?: string | null }>;
  createdAt: number;
}

const SNIPPET_KEY = "cd-workflow-snippets";

export function loadSnippets(): Snippet[] {
  try {
    return JSON.parse(localStorage.getItem(SNIPPET_KEY) || "[]");
  } catch {
    return [];
  }
}

export function saveSnippet(snippet: Snippet): void {
  const list = loadSnippets().filter((s) => s.id !== snippet.id);
  list.push(snippet);
  localStorage.setItem(SNIPPET_KEY, JSON.stringify(list));
}

export function deleteSnippet(id: string): void {
  localStorage.setItem(SNIPPET_KEY, JSON.stringify(loadSnippets().filter((s) => s.id !== id)));
}
