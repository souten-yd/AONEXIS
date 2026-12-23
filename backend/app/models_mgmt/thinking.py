"""思考（reasoning）設定の共通語彙。

think は「共通設定で全モデルを一律に縛るもの」ではなく **モデル個別の設定**として扱う。
モデルによって思考の深さの適正値が違い、共通設定が個別設定を上書きすると
モデルごとの調整ができなくなるため。

レベルは内部でトークンバジェットへ写像する。UI ではレベルを選ぶとバジェット入力欄に
対応値が入り、そのまま微調整できる（レベル＝プリセット）。
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass

# auto: モデル/チャットテンプレートの既定に任せる（何も送らない）
# custom: budget_tokens を直接指定する
THINK_MODES = ("auto", "off", "low", "medium", "high", "xhigh", "custom")
THINK_LEVELS = ("off", "low", "medium", "high", "xhigh")
THINK_LEVEL_BUDGETS: dict[str, int] = {
    "off": 0, "low": 1024, "medium": 4096, "high": 16384, "xhigh": 32768,
}
MAX_THINK_BUDGET = 262_144

# 会話の型が受ける強さの言葉（弱い順）。none・off などは「考えない」。
EFFORT_ORDER = ("none", "minimal", "low", "medium", "high", "xhigh", "max")
NO_THINKING = ("none", "off", "disabled", "false", "0")

# 旧語彙の読み替え。"on" は「レベル指定なしで有効」だったので、
# 現行語彙で最も近い high へ寄せる。
_LEGACY = {"": "auto", "true": "high", "on": "high", "max": "xhigh", "false": "off", "0": "off", "1": "high"}


@dataclass(frozen=True)
class ThinkSpec:
    """解決済みの思考設定。"""

    mode: str = "auto"
    budget_tokens: int = 0

    @property
    def enabled(self) -> bool | None:
        """思考を有効にするか。auto は「指定しない」を意味する None。"""
        if self.mode == "auto":
            return None
        return self.mode != "off"

    @property
    def reasoning_effort(self) -> str | None:
        """OpenAI 互換 API の reasoning_effort。custom は最も近いレベルへ丸める。"""
        if self.mode in THINK_LEVELS and self.mode != "off":
            return self.mode
        if self.mode == "custom" and self.budget_tokens > 0:
            return nearest_level(self.budget_tokens)
        return None

    @property
    def chat_thinking(self) -> bool | str | None:
        """RuntimeChatRequest.thinking へ渡す値。auto は None（指定しない）、off は False、それ以外は強度の文字列。"""
        if self.mode == "auto":
            return None
        if self.mode == "off":
            return False
        level = self.mode if self.mode in THINK_LEVELS else nearest_level(self.budget_tokens)
        return "high" if level == "xhigh" else level


def normalize_mode(value: object) -> str:
    """保存値・API入力を現行語彙へ正規化する（旧語彙も受ける）。"""
    if value is None:
        return "auto"
    if isinstance(value, bool):
        return "high" if value else "off"
    text = str(value).strip().lower()
    text = _LEGACY.get(text, text)
    return text if text in THINK_MODES else "auto"


def normalize_budget(mode: str, value: object) -> int:
    """custom のときだけ意味を持つトークンバジェット。0 は未指定（無制限扱い）。"""
    if mode != "custom":
        return 0
    try:
        tokens = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0
    if tokens <= 0:
        return 0
    return min(MAX_THINK_BUDGET, tokens)


def nearest_level(budget_tokens: int) -> str:
    """バジェットから最も近いレベル名を返す（レベルしか受けない相手向け）。"""
    if budget_tokens <= 0:
        return "off"
    levels = [(name, tokens) for name, tokens in THINK_LEVEL_BUDGETS.items() if tokens > 0]
    return min(levels, key=lambda item: abs(item[1] - budget_tokens))[0]


def fit_effort(asked: str, accepted: tuple[str, ...]) -> str:
    """頼まれた強さを、モデルが受ける強さへ寄せる: 頼まれた強さ以上でいちばん近い物、無ければいちばん強い物。受ける強さが無い・
    知らない言葉なら空（渡さない）。頼まれたより短く考えて質を落とすことがないよう、上へ寄せる。"""
    levels = [level for level in EFFORT_ORDER if level in accepted and level not in NO_THINKING]
    if not levels or asked not in EFFORT_ORDER:
        return ""
    return next((level for level in levels if EFFORT_ORDER.index(level) >= EFFORT_ORDER.index(asked)), levels[-1])


def spec(mode: object, budget_tokens: object = 0) -> ThinkSpec:
    resolved = normalize_mode(mode)
    return ThinkSpec(mode=resolved, budget_tokens=normalize_budget(resolved, budget_tokens))


def effective_budget(spec_value: ThinkSpec) -> int:
    """llama.cpp の --reasoning-budget に渡す値。-1 は無制限。"""
    if spec_value.mode == "auto":
        return -1
    if spec_value.mode == "custom":
        return spec_value.budget_tokens or -1
    return THINK_LEVEL_BUDGETS.get(spec_value.mode, -1)


# 思考を切れない相手に本文を書かせるとき、答えの枠とは別に足す分。OpenRouter の DeepSeek は思考に 2,500〜4,000 トークンを使い、
# 4,000 の枠でも 8 件中 1 件が空になった（2026-12-18・19 の実測。research_verify.JUDGE_TOKENS と同じ根拠）。上限なので、使わなければ費用も時間も増えない
FORCED_THINK_TOKENS = 8_000
# 出力の上限が分からない相手へ、思考の分を足すときの天井（元の枠がこれより大きければ、元の枠のまま足さない）
UNKNOWN_OUTPUT_TOKENS = 8_192

_THINK_HEAD = re.compile(r"\A(?:\s*<think>.*?</think>)+", re.S)
_THINK_OPEN = re.compile(r"\A\s*<think>.*\Z", re.S)
_THINK_TAIL = re.compile(r"\A((?:(?!<think>).)*?)^[ \t]*</think>[ \t]*\n\s*(?=#{1,6}[ \t])", re.S | re.M)


def strip_thinking(text: str, *, json_reply: bool = False) -> str:
    """返事の先頭の思考（<think>…</think>・閉じないまま終わったもの）を除く。本文・コード・JSON の文字列に出てくる印は、説明として残す。
    始まりの印が欠けた思考は、</think> だけの行の直後に見出しが続くときだけ、その前を除く（本文が印に触れただけで前半を消さない）。
    json_reply=True は、まず読んでみて、読めなければ思考を除く。"""
    if "think>" not in text:
        return text
    if json_reply:
        for part in (text, text.rpartition("</think>")[2]):
            try:
                json.loads(part)
                return part
            except ValueError:
                continue
    out = _THINK_OPEN.sub("", _THINK_HEAD.sub("", text))
    tail = _THINK_TAIL.match(out)
    if tail and len(re.findall(r"(?m)^[ \t]*(?:```|~~~)", tail.group(1))) % 2 == 0:      # コードの囲みの中の印ではない
        out = out[tail.end():]
    return out


def _is_lan(host: str | None) -> bool:
    """LAN の私設アドレスか、LAN の中だけの名前（.local など・点の無い名前）。名前は引かない。"""
    import ipaddress

    try:
        return not ipaddress.ip_address(host or "").is_global
    except ValueError:
        return bool(host) and ("." not in host or host.endswith((".local", ".lan", ".home.arpa", ".internal")))


def template_arguments_ok(base_url: str, model: str) -> bool:
    """chat_template_kwargs（思考の入／切）を送ってよい相手か。この PC・自分のゲートウェイ・登録したノード・LAN の中のランタイム。
    クラウド（cloud:）と登録の無い外部の URL は、知らない引数を 400 で断ることがあるので送らない（2026-12-23 の評価の指摘）。
    LAN の相手が断ったときは、送る側（runtime_provider）が外して 1 回だけやり直す。"""
    from urllib.parse import urlsplit

    from app.models_mgmt import gateway, nodes

    if str(model or "").startswith("cloud:"):
        return False
    try:
        host = urlsplit(base_url if "://" in base_url else f"http://{base_url}").hostname
        return host in ("127.0.0.1", "localhost", "::1") or _is_lan(host) or gateway.is_own_gateway(base_url) or nodes.node_for_url(base_url) is not None
    except Exception:  # noqa: BLE001 - 調べられない宛先には送らない（送らなくても返事は来る）
        return False


def room_with_thinking(model: str, max_tokens: int, allowance: int) -> int:
    """思考の分を足した max_tokens。分かっている出力の上限は超えない。上限が分からない相手には UNKNOWN_OUTPUT_TOKENS までしか広げない。"""
    from app.models_mgmt import cloud

    name = str(model or "")
    if name.startswith(cloud.PREFIX):
        provider, _, provider_model = name.removeprefix(cloud.PREFIX).partition("/")
        limit = cloud.limits_for(provider, provider_model)[1]
        if limit:
            return min(max_tokens + allowance, limit)
    return max(max_tokens, min(max_tokens + allowance, UNKNOWN_OUTPUT_TOKENS))


def forced(base_url: str, model: str) -> str:
    """思考を切る指示（enable_thinking=false）が効かない相手か。"" = 切れる（または不明）、"effort" = 強さだけを受ける会話の型（最短は low）、
    "budget" = 切る指示を送れない（クラウド・登録の無い外部の URL）。GGUF の先頭を読むので event loop の外で呼ぶ。"""
    if not template_arguments_ok(base_url, model):
        return "budget"
    from app.models_mgmt import gguf_tensors

    try:
        instance = _instance(base_url, model)
        return "effort" if instance and gguf_tensors.effort_only_template(str(instance.get("model_path") or "")) else ""
    except Exception:  # noqa: BLE001 - 調べられなくても生成は止めない
        return ""


def _instance(base_url: str, model: str) -> dict | None:
    """この PC の llama.cpp の登録。同一ポートに複数モデルが載るため、モデル名（=alias）優先で引く。"""
    from urllib.parse import urlsplit

    from app.models_mgmt import llama

    parsed = urlsplit(base_url)
    if parsed.hostname not in ("127.0.0.1", "localhost", "::1") or not parsed.port:
        return None
    return next((i for i in llama.list_instances() if str(i.get("alias")) == model), None) or llama.instance_for_port(parsed.port)


def resolve(base_url: str, model: str) -> ThinkSpec:
    """base_url とモデル名から、そのモデルの思考設定を解決する。

    共通設定は参照しない。モデル個別設定だけが正。
    """
    try:
        instance = _instance(base_url, model)
        if instance is not None:
            return spec(instance.get("think"), instance.get("think_budget_tokens"))
    except Exception:  # noqa: BLE001 - 思考設定の解決失敗で生成を止めない
        pass
    return ThinkSpec()


def migrate_shared_reasoning() -> dict:
    """旧・共通設定 chat.reasoning を各モデルの個別設定へ落とし込む（一度きり）。

    共通設定を消しただけだと、これまで「共通でオフ」にしていた環境が突然
    思考するようになり、体感が変わってしまう。個別 think が未設定のモデルにだけ
    旧共通値を書き、その後キーを取り除く。
    """
    import json as _json

    from app.models_mgmt import llama, runtime_policy

    path = runtime_policy._path()
    try:
        raw = _json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"migrated": False, "reason": "設定ファイルなし"}
    legacy = str((raw.get("chat") or {}).get("reasoning") or "")
    if not legacy:
        return {"migrated": False, "reason": "旧設定なし"}
    mode = normalize_mode(legacy)
    touched: list[str] = []
    if mode != "auto":
        try:
            for instance in llama.list_instances():
                if str(instance.get("role", "llm")) != "llm":
                    continue
                if normalize_mode(instance.get("think")) != "auto":
                    continue  # 個別設定が既にあるものは触らない
                llama.save_instance(str(instance["alias"]), {"think": mode})
                touched.append(f"llama.cpp:{instance['alias']}")
        except Exception:  # noqa: BLE001 - 移行失敗で起動を止めない
            pass
    raw.get("chat", {}).pop("reasoning", None)
    try:
        path.write_text(_json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        return {"migrated": False, "reason": "設定ファイルを書けません"}
    return {"migrated": True, "mode": mode, "models": touched}
