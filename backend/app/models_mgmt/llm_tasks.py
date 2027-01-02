"""AI（LLM）を使う作業の入切 — 1 枚の表（2026-12-23 利用者「LLM を使う作業については入り切りをまとめて設定できるように」）。

- **用途の入切**: 呼び手の用途（usage_placement.USAGES。会話・OpenCode・Nexarch・ニュース・Noesis・調査・Add-on・ワークフロー・そのほか）ごと。切なら LLM の出口で理由つきで断る。
  止める場所は 2 つだけ: ゲートウェイの入口（外から来る要求。admit_request）と、内部の生成の共通入口（runtime_provider の complete・stream_chat・post_json。check_internal）。
  埋め込み・並べ直しは「作業」ではなく検索の部品なので、用途の切では止めない。
- **自動の作業の入切**: 予定・取得のあとに勝手に動くもの（日刊・週刊・一言要約・下ごしらえ・Noesis の仕事・翻訳の待ち行列）。ニュースの分の値の置き場は今までどおり news/settings.py（二重に持たない）。
- **まとめて止める（paused）**: 自動の作業と、外の Noesis からの要求を止める。個別の入切は変えない（戻せば元どおり）。人が押した操作（「今すぐ作る」・会話）は止めない。

置き場: data_dir/llm-tasks.json = {"paused": bool, "off": [用途の id か翻訳の id]}。作業を足すときは AUTO に 1 行足す。
"""
from __future__ import annotations

import json
import threading

from app.config import data_dir
from app.models_mgmt import usage_placement

TRANSLATE = "translate_queue"
# (id, 用途, 名前, 説明, 入切の道, モデルの道)。道は news/settings の中。空なら入切は llm-tasks.json の off に持つ
AUTO: tuple[tuple[str, str, str, str, tuple[str, ...], tuple[str, ...]], ...] = (
    ("news_digest_daily", "news", "日刊のまとめ", "決めた時刻に、その日のニュースをまとめる", ("digest_daily", "enabled"), ("llm", "digest_model")),
    ("news_digest_weekly", "news", "週刊のまとめ", "決めた曜日と時刻に、1 週間をまとめる（モデルは日刊と共通）", ("digest_weekly", "enabled"), ("llm", "digest_model")),
    ("news_prep", "news", "記事の下ごしらえ", "取った記事に、日本語の概要と話題の語を付ける", ("llm", "prep_enabled"), ("llm", "prep_model")),
    ("news_gist", "news", "一言要約", "取った記事に、短い要約を付ける", ("llm", "gist_enabled"), ("llm", "gist_model")),
    ("noesis_jobs", "news", "Noesis の仕事を引き受ける", "Noesis が頼む質の高い要約・取り出し・画像を、この PC で行う", ("hub", "jobs", "enabled"), ()),
    (TRANSLATE, "research", "翻訳の待ち行列", "知識の文書を、空いている時間に日本語へ訳す", (), ()),
)
_AUTO = {t[0]: t for t in AUTO}
_PAUSED_USAGES = frozenset({"noesis"})       # 丸ごと自動の用途（人が押す操作が無い）
_ORDER = ("assistant", "opencode", "subagent", "research", "nexarch", "news", "noesis", "addon")      # 画面の並び（近いものどうし。無いものは後ろ）
_lock = threading.Lock()


class TaskError(ValueError):
    """画面に見せてよい理由。"""


class TaskOff(RuntimeError):
    """用途が切。message は利用者に見せてよい理由。"""


def _path():
    return data_dir() / "llm-tasks.json"


def _known(key: object) -> bool:
    return isinstance(key, str) and (usage_placement.valid_usage(key) or key == TRANSLATE)


def state() -> dict:
    try:
        raw = json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raw = {}
    raw = raw if isinstance(raw, dict) else {}
    off = raw.get("off") if isinstance(raw.get("off"), list) else []
    return {"paused": raw.get("paused") is True, "off": [k for k in dict.fromkeys(k for k in off if isinstance(k, str)) if _known(k)]}


def label_of(usage: str) -> str:
    return next((u["label"] for u in usage_placement.USAGES if u["id"] == usage), usage)


def off_reason(usage: str) -> str:
    """その用途を断る理由（日本語）。使ってよければ空。addon:<id> は「Add-on（全部）」の、子エージェントは OpenCode の切にも従う。"""
    now = state()
    keys = (usage, "addon") if usage.startswith("addon:") else (usage, "opencode") if usage == "subagent" else (usage,)
    hit = next((k for k in keys if k in now["off"]), "")
    if hit:
        return f"「{label_of(hit)}」の AI は切になっています（設定 → AI を使う作業）"
    if now["paused"] and usage in _PAUSED_USAGES:
        return "自動で動く AI の作業をまとめて止めています（設定 → AI を使う作業）"
    return ""


def names_needed() -> bool:
    """内部の呼び出しが用途を名乗る必要があるか（何も切っていなければ、呼び出しの階層を調べない）。"""
    return bool(state()["off"])


def check_internal(client: str = "") -> None:
    """ControlDeck 内部の生成の共通入口の関所。切なら TaskOff。"""
    if not names_needed():
        return
    reason = off_reason(usage_placement.usage_of_client(client) or usage_placement.current_usage())
    if reason:
        raise TaskOff(reason)


def auto_allowed(task: str) -> bool:
    """自動の作業を始めてよいか（まとめて止めていない・用途が切でない・翻訳は自分の入切）。ニュースの個別の入切は、今までどおり各作業が自分の設定を読む。"""
    now = state()
    return not (now["paused"] or task in now["off"] or _AUTO[task][1] in now["off"])


# ---------------------------------------------------------------- 画面・API

def _get(cfg: dict, path: tuple[str, ...]):
    for key in path:
        cfg = cfg[key]
    return cfg


def view() -> dict:
    """画面の表: 用途（入切つき）と、その下の自動の作業。"""
    from app.news import settings as news_settings

    now, news = state(), news_settings.load()
    tasks: dict[str, list[dict]] = {}
    for key, usage, label, text, path, model_path in AUTO:
        on = bool(_get(news, path)) if path else key not in now["off"]
        tasks.setdefault(usage, []).append({"id": key, "label": label, "description": text, "enabled": on, "model": _get(news, model_path) if model_path else "",
                                            "model_key": ".".join(model_path)})
    usages = [{"id": u["id"], "label": u["label"], "description": u["description"].split("。")[0], "expert": u["expert"], "enabled": u["id"] not in now["off"], "tasks": tasks.get(u["id"], [])}
              for u in sorted(usage_placement.USAGES, key=lambda u: _ORDER.index(u["id"]) if u["id"] in _ORDER else len(_ORDER))]
    return {"paused": now["paused"], "usages": usages}


def apply(*, paused: bool | None = None, usages: dict[str, bool] | None = None, tasks: dict[str, bool] | None = None, models: dict[str, str] | None = None) -> dict:
    """変える項目だけを受け取って保存する。知らない id は断る（どれか 1 つでも違えば何も変えない）。"""
    from app.news import settings as news_settings

    usages, tasks, models = usages or {}, tasks or {}, models or {}
    model_paths = {".".join(t[5]): t[5] for t in AUTO if t[5]}
    for key in usages:
        if not usage_placement.valid_usage(key):
            raise TaskError(f"知らない用途です: {key[:60]}")
    for key in tasks:
        if key not in _AUTO:
            raise TaskError(f"知らない作業です: {key[:60]}")
    for key in models:
        if key not in model_paths:
            raise TaskError(f"知らないモデルの欄です: {key[:60]}")
    with _lock:
        news_paths = [(_AUTO[k][4], bool(v)) for k, v in tasks.items() if _AUTO[k][4]] + [(model_paths[k], v) for k, v in models.items()]
        if news_paths:
            cfg = news_settings.load()
            for path, value in news_paths:
                _get(cfg, path[:-1])[path[-1]] = value
            news_settings.save(cfg)      # 形の検査は news/settings（だめなら ConfigError で、下の入切も変えない）
        now = state()
        off = set(now["off"])
        for key, on in [*usages.items(), *((k, v) for k, v in tasks.items() if not _AUTO[k][4])]:
            (off.discard if on else off.add)(key)
        from app.security import keystore

        keystore.write_json(_path(), {"paused": now["paused"] if paused is None else bool(paused), "off": sorted(off)})
    return view()
