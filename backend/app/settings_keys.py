"""Settings →「API キー」: 外部のサービスのキーを 1 か所で見る・入れる・消す（2026-11-21 利用者「キーを設定の中にまとめて。
OpenRouter のキーも。今あるキーを全部移動して、消さないように」）。

キーの置き場（暗号化して保存）は変えない。ここは各置き場の読み書きをまとめる窓口で、今あるキーはそのまま見える:
- クラウドの AI（OpenRouter・OpenAI・Anthropic・Gemini・OpenAI 互換）: app/models_mgmt/cloud.py
- 特許・論文の公開データ（EPO・USPTO・特許庁）: app/knowledge/sources.py
- 調査（Reddit・Stack Exchange のキーと Discourse のフォーラムの一覧）: app/workflows/research_keys.py（2026-11-23 利用者「Reddit の API を登録するところを API の登録にまとめて」）
- 外部の GPU（RunPod）: app/models_mgmt/runpod.py（2026-12-04。1 日の上限・自動停止などの設定は Settings →「外部の GPU（RunPod）」）
Hugging Face のトークンと Workflow のシークレットはここに出さない（2026-11-21 利用者「モデルのダウンロードと Workflow のシークレットは設定不要」）。
Workflow のシークレットは Workflow の画面で管理する。

キーの値は返さない（設定済みか・末尾 4 文字だけ）。監査にも値は残さない。
"""
from __future__ import annotations

import asyncio
import re

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from app.audit import service as audit
from app.database import get_db
from app.models import User
from app.security.deps import require_permission

router = APIRouter(prefix="/settings/keys", tags=["settings"])
MANAGE = Depends(require_permission("settings.manage"))

SOURCE_NOTES = {
    "epo": "世界（日本を含む）の公報の書誌・要約を、言葉や分類で探して取る。登録は無料",
    "uspto": "米国の出願の書誌を取る。登録は無料",
    "jpo": "日本の出願の経過情報を出願番号で引く（言葉では探せない）。特許庁へ利用登録の申込みが要る",
}
SOURCE_FIELDS = {
    "epo_key": "Consumer Key", "epo_secret": "Consumer Secret", "uspto_key": "API キー",
    "jpo_token_url": "トークン取得の URL（利用登録の後に特許庁から通知）", "jpo_id": "ID", "jpo_password": "パスワード",
}


def _cloud() -> list[dict]:
    from app.models_mgmt import cloud

    out = []
    for p in cloud.status()["providers"]:
        out.append({"id": f"cloud:{p['id']}", "group": "ai", "name": p["name"], "note": p["note"],
                    "signup": p["keys_url"], "configured": p["configured"],
                    "hint": f"••••{p['key_hint']}" if p.get("key_hint") else "",
                    "fields": [{"name": "api_key", "label": "API キー", "configured": p["configured"]}],
                    "used_by": "AI アシスタント・OpenCode などでクラウドのモデルを使うとき（有効化・使うモデル・月の上限は Models）",
                    "manage": "/models?tab=frontier", "enabled": p["enabled"]})
    return out


def _sources() -> list[dict]:
    from app.knowledge import sources

    out = []
    for s in sources.listing():
        if not s["keys"]:
            continue
        fields = [{"name": k, "label": SOURCE_FIELDS.get(k, k), "configured": bool(sources._secret(k))}  # noqa: SLF001
                  for k in s["keys"]]
        out.append({"id": f"source:{s['id']}", "group": "patent", "name": s["label"], "note": SOURCE_NOTES.get(s["id"], s["hint"]),
                    "signup": s["signup"], "configured": s["ready"], "hint": "", "fields": fields,
                    "used_by": "Patent の公報の取得・ウォッチ", "manage": "/patents?tab=docs"})
    return out


ZEN_NOTE = ("開発用の箱の OpenCode だけが使う。ControlDeck のゲートウェイは通らず、箱から opencode.ai へ直接送る。"
            "無料の範囲だけで課金のないアカウントのキーを入れてください。特許など未公開の情報を扱う箱では使わない")


def _dev() -> list[dict]:
    from app.integrations.opencode import zen

    ok = zen.configured()
    return [{"id": "dev:opencode-zen", "group": "dev", "name": "OpenCode Zen（無料のモデル）", "note": ZEN_NOTE,
             "signup": "https://opencode.ai/zen", "configured": ok, "hint": f"••••{zen.hint()}" if ok and zen.hint() else "",
             "fields": [{"name": "api_key", "label": "API キー", "configured": ok}],
             "used_by": "開発用サンドボックスの箱の OpenCode（箱ごとに `zen <名前> on|off`）", "manage": ""}]


REDDIT_NOTE = ("AI アシスタントの調査で Reddit を検索・読むときに使う（r/LocalLLaMA など）。https://www.reddit.com/prefs/apps で「script」か「web app」を作り、"
               "Client ID（アプリ名の下の文字列）と secret を入れる。Reddit の承認（API の利用の申請）が要る場合があるので、保存したら「つながりを確かめる」で確認する。"
               "キーが無い・使えないときは、キーなしの経路（検索エンジン）で探す")
GITHUB_NOTE = ("GitHub の API は認証なしだと 1 時間 60 回までで、更新の確認が使い切ると失敗する（2026-12-19）。個人用のトークン（Fine-grained で権限なしでよい）を入れると 1 時間 5000 回になる。"
               "トークンは api.github.com にだけ送り、更新の確認以外には使わない。無くても動く")
SE_NOTE = ("Stack Overflow などの検索・読み取りに使う。無くても 1 日 300 件まで使える。stackapps.com でアプリを登録すると 1 日 10,000 件になる")


def _research() -> list[dict]:
    from app.workflows import research_keys as rk

    red = rk.reddit() is not None
    extra = rk.extra_forums()
    return [
        {"id": "research:reddit", "group": "research", "name": "Reddit", "note": REDDIT_NOTE, "signup": "https://www.reddit.com/prefs/apps",
         "configured": red, "hint": rk.hint("reddit_client_id"), "testable": True,
         "fields": [{"name": "reddit_client_id", "label": "Client ID", "configured": bool(rk.secret("reddit_client_id"))},
                    {"name": "reddit_client_secret", "label": "Client Secret", "configured": bool(rk.secret("reddit_client_secret"))},
                    {"name": "reddit_username", "label": "Reddit のユーザー名（User-Agent に使う）", "configured": bool(rk.secret("reddit_username")), "plain": True}],
         "used_by": "AI アシスタントの調査（web_search・read_page の Reddit）", "manage": ""},
        {"id": "research:stackexchange", "group": "research", "name": "Stack Exchange（任意）", "note": SE_NOTE, "signup": "https://stackapps.com/apps/oauth/register",
         "configured": bool(rk.secret("stackexchange_key")), "hint": rk.hint("stackexchange_key"), "testable": True,
         "fields": [{"name": "stackexchange_key", "label": "API キー", "configured": bool(rk.secret("stackexchange_key"))}],
         "used_by": "AI アシスタントの調査（Stack Overflow・Super User・Server Fault・Ask Ubuntu・*.stackexchange.com）", "manage": ""},
        {"id": "research:github", "group": "research", "name": "GitHub のトークン（任意）", "note": GITHUB_NOTE, "signup": "https://github.com/settings/tokens",
         "configured": bool(rk.secret("github_token")), "hint": rk.hint("github_token"), "testable": True,
         "fields": [{"name": "github_token", "label": "トークン（権限なしの個人用でよい）", "configured": bool(rk.secret("github_token"))}],
         "used_by": "更新の確認（本体・Add-on・Strata・Maya-S・Sly-Radiance・音声）と Release の取得。無くても動く（1 時間 60 回まで）", "manage": ""},
        {"id": "research:forums", "group": "research", "name": "Discourse のフォーラム（追加）",
         "note": "キー不要。次のフォーラムは最初から調べられる: " + "、".join(rk.DEFAULT_FORUMS) + "。足したいフォーラムのドメインをカンマで区切って入れる"
                 + (f"（今足してあるもの: {'、'.join(extra)}）" if extra else "") + "。XDA など API の無いサイトは検索エンジン経由で探す",
         "signup": "", "configured": bool(extra), "hint": f"{len(extra)} 件" if extra else "",
         "fields": [{"name": "domains", "label": "足すドメイン（例: forum.example.com, discuss.example.org）", "configured": bool(extra), "plain": True}],
         "used_by": "AI アシスタントの調査（web_search の sites・read_page）", "manage": ""},
        {"id": "research:limits", "group": "research", "name": "調べる量（読むページ数・出典の上限）",
         "note": "「LLM を同時に使う本数」は 0 で自動（並列のスロットが 2 以上のローカルモデルなら、会話に 1 つ残して残りを使う。並列 1 は 1 本ずつ）。"
                 "「観点ごとに読むページ数」はふつうの深さの値。速い調査は 2 少なく、深い調査は 3 多く読む（ニュースなど時事の依頼は最低 5 件）。"
                 "増やすほど確かだが時間がかかる。キーは不要。空の欄は今のまま",
         "signup": "", "configured": rk.limits() != {n: v[2] for n, v in rk.LIMITS.items()},
         "hint": f"{rk.limits()['read_per_aspect']} 件・上限 {rk.limits()['max_sources']} 件",
         "fields": [{"name": "read_per_aspect", "label": f"観点ごとに読むページ数（{rk.LIMITS['read_per_aspect'][0]}〜{rk.LIMITS['read_per_aspect'][1]}。今 {rk.limits()['read_per_aspect']}）",
                     "configured": True, "plain": True},
                    {"name": "max_sources", "label": f"出典の上限（{rk.LIMITS['max_sources'][0]}〜{rk.LIMITS['max_sources'][1]}。今 {rk.limits()['max_sources']}）",
                     "configured": True, "plain": True},
                    {"name": "llm_parallel", "label": f"LLM を同時に使う本数（{rk.LIMITS['llm_parallel'][0]}〜{rk.LIMITS['llm_parallel'][1]}。0 は自動＝モデルの並列数から。今 {rk.limits()['llm_parallel']}）",
                     "configured": True, "plain": True},
                    {"name": "llm_reserve", "label": f"Deep Research が他の利用者のために空けておく枠（{rk.LIMITS['llm_reserve'][0]}〜{rk.LIMITS['llm_reserve'][1]}。0 は空きを全部使う。今 {rk.limits()['llm_reserve']}）",
                     "configured": True, "plain": True},
                    {"name": "verify_minutes", "label": f"検証の段が主張を照合する時間の予算・分（{rk.LIMITS['verify_minutes'][0]}〜{rk.LIMITS['verify_minutes'][1]}。超えた分は未検証として記録。今 {rk.limits()['verify_minutes']}）",
                     "configured": True, "plain": True},
                    {"name": "dr_context", "label": f"Deep Research: 資料の渡し方を関連する塊＋学びのメモにする（0 か 1。0 は従来の先頭 6,000 字。ラウンドごとに LLM 呼び出しが 1 回増える。今 {rk.limits()['dr_context']}）",
                     "configured": True, "plain": True},
                    {"name": "dr_search", "label": f"Deep Research: 下見の検索・目的つきの検索語・資料の質の印・単独の出典の印・リンクの生死・論文の本文・Semantic Scholar（0 か 1。検索が最大 +1 回・論文本文の取得が 1 ラウンド 3 件まで・HEAD が最大 40 件。今 {rk.limits()['dr_search']}）",
                     "configured": True, "plain": True},
                    {"name": "dr_writing", "label": f"Deep Research: 問いの種類でレポートの型を変える（冒頭の結論・確信度・表・限界と反対の見方・洞察の節。0 か 1。章が 6→7 に増え、LLM 呼び出しが章の編集を含め約 +2 回。今 {rk.limits()['dr_writing']}）",
                     "configured": True, "plain": True},
                    {"name": "dr_citation", "label": f"Deep Research: 引用の専任の段（支持されない主張の引用を別の資料で付け直す・外して弱める・一部だけ支持の文言を根拠に合わせる・主張ごとの根拠の抜粋。0 か 1。LLM 呼び出しが最大 約 +36 回・時間は progress の verify_citation で測る。今 {rk.limits()['dr_citation']}）",
                     "configured": True, "plain": True},
                    {"name": "dr_scale", "label": f"Deep Research: 問いの種類で規模（周・検索の回数・読む資料・出典の数）を変える（0 か 1。簡単な問いは小さく・数値の多い技術は大きく。LLM 呼び出しは増えず、簡単な問いでは減る。深さを数で指定したときは使わない。今 {rk.limits()['dr_scale']}）",
                     "configured": True, "plain": True},
                    {"name": "dr_roles", "label": f"Deep Research: 段ごとにモデルを使い分ける（0 か 1。下の「段ごとのモデル」を使う。今 {rk.limits()['dr_roles']}）",
                     "configured": True, "plain": True},
                    {"name": "dr_chunks_only", "label": f"Deep Research: 資料の渡し方を「関連する塊のみ」にする（0 か 1。dr_context が 1 のときだけ効く。1 は学びのメモを作らず LLM 呼び出しが減る。「塊＋メモ」との測り分け用。今 {rk.limits()['dr_chunks_only']}）",
                     "configured": True, "plain": True},
                    {"name": "dr_snowball", "label": f"Deep Research: 引用のたどり（段 2b。学術の問いか DOI つきの資料があるとき、上位 5 件の参考文献・被引用を OpenAlex で各 10 件たどり、関連判定を通った上位 6 件だけ資料に加える。0 か 1。LLM は増えず OpenAlex への問い合わせが最大 約 15 回/周。守る資料・秘密の会話では常に切。今 {rk.limits()['dr_snowball']}）",
                     "configured": True, "plain": True},
                    {"name": "dr_style", "label": f"Deep Research: 既定の調べ方（0 は指定なし＝標準・1 は標準・2 は比べる＝対象を並べて同じ項目で表にする・3 は根っこまで掘る＝鍵の概念を拾って下の層へ降りつなぎを図にする・4 は広く浅く・5 は一次資料を掘る。チャットで選んだ調べ方が優先。2〜5 は段の分だけふつうの周回を減らして配り直す＝全体の時間は標準の 1.5 倍以内。今 {rk.limits()['dr_style']}）",
                     "configured": True, "plain": True},
                    {"name": "dr_compare_auto", "label": f"Deep Research: 計画が「比べる問い」と判定したとき、自動で表の段（対象の洗い出し・項目・値の抜き出し）を動かす（0 か 1。0 は勧めるだけ。今 {rk.limits()['dr_compare_auto']}）",
                     "configured": True, "plain": True},
                    {"name": "dr_compare_n", "label": f"Deep Research: 比べる表に並べる対象の上限（{rk.LIMITS['dr_compare_n'][0]}〜{rk.LIMITS['dr_compare_n'][1]}。今 {rk.limits()['dr_compare_n']}）",
                     "configured": True, "plain": True},
                    {"name": "dr_dig_auto", "label": f"Deep Research: 計画が「仕組み・原理を掘る問い」と判定したとき、自動で「根っこまで掘る」を動かす（0 か 1。0 は勧めるだけ。今 {rk.limits()['dr_dig_auto']}）",
                     "configured": True, "plain": True},
                    {"name": "dr_dig_depth", "label": f"Deep Research: 根っこまで掘る深さ（{rk.LIMITS['dr_dig_depth'][0]}〜{rk.LIMITS['dr_dig_depth'][1]} 段。今 {rk.limits()['dr_dig_depth']}）",
                     "configured": True, "plain": True},
                    {"name": "dr_dig_concepts", "label": f"Deep Research: 根っこまで掘る鍵の概念の数の上限（{rk.LIMITS['dr_dig_concepts'][0]}〜{rk.LIMITS['dr_dig_concepts'][1]}。1 概念につき検索 3 本・本文 3 件・LLM 1 回。今 {rk.limits()['dr_dig_concepts']}）",
                     "configured": True, "plain": True},
                    {"name": "dr_intent", "label": f"Deep Research: 計画の前に「求めていること」をブレストする（0 か 1。判断の基準・前提・答えの形・掘る概念を広げて計画へ入れる。LLM 2 回以内・検索 2 本以内が増える。守る資料・秘密の会話では検索しない。今 {rk.limits()['dr_intent']}）",
                     "configured": True, "plain": True},
                    {"name": "dr_plan_confirm", "label": f"Deep Research: 調査の前に計画をチャットで見せ、続ける・直す・やめるを選べる（0 か 1。0 は確認なしで続ける。今 {rk.limits()['dr_plan_confirm']}）",
                     "configured": True, "plain": True}],
         "used_by": "AI アシスタントの Web 調査・調査モード", "manage": ""},
        {"id": "research:roles", "group": "research", "name": "Deep Research の段ごとのモデル（エキスパート）",
         "note": "「段ごとにモデルを使い分ける」（dr_roles）が 1 のときだけ使う。空の欄は今のモデル。並列が伸びるモデル（Sly-Radiance など）を検索の語・抜き出し・照合へ、質の要るモデルを執筆へ。"
                 "モデル名はチャットで選ぶ名前と同じ。守る資料・秘密の会話ではローカルでないモデルは使わない。指定したモデルが失敗したら今のモデルでやり直す",
         "signup": "", "configured": any(rk.roles().values()), "hint": "・".join(f"{r}={v}" for r, v in rk.roles().items() if v),
         "fields": [{"name": f"role_{r}", "label": f"{label}（今 {rk.roles()[r] or '今のモデル'}）", "configured": bool(rk.roles()[r]), "plain": True}
                    for r, label in (("search", "検索の語の生成（計画・不足の評価）のモデル"), ("extract", "資料の抜き出し（学びのメモ）のモデル"),
                                     ("verify", "照合（主張の検証・引用の段）のモデル"), ("write", "執筆（章・編集）のモデル"))],
         "used_by": "Deep Research", "manage": ""},
        {"id": "research:expert", "group": "research", "name": "Deep Research の論文本文の取得（エキスパート）",
         "note": "論文の本文（open access）を 1 周に何件取りに行くか（既定 3）。連絡先は空が既定で、空のあいだは Unpaywall を呼ばず、OpenAlex にも連絡先を付けません"
                 "（本文の場所は連絡先なしで OpenAlex の情報から取ります）。入れるとその連絡先が Unpaywall・OpenAlex の問い合わせに付き、Unpaywall も使えます。あなた自身のアドレスを入れたときだけ送られます",
         "signup": "", "configured": bool(rk.contact_email()) or rk.limits()["dr_oa_fetch"] != rk.LIMITS["dr_oa_fetch"][2],
         "hint": f"本文 {rk.limits()['dr_oa_fetch']} 件/周" + ("・連絡先あり" if rk.contact_email() else ""),
         "fields": [{"name": "dr_oa_fetch", "label": f"1 周に論文の本文を取りに行く件数（{rk.LIMITS['dr_oa_fetch'][0]}〜{rk.LIMITS['dr_oa_fetch'][1]}。今 {rk.limits()['dr_oa_fetch']}）",
                     "configured": True, "plain": True},
                    {"name": "contact_email", "label": f"学術 API へ付ける連絡先メール（空なら付けない。今 {rk.contact_email() or '空'}）",
                     "configured": bool(rk.contact_email()), "plain": True}],
         "used_by": "Deep Research（学術の本文の取得）", "manage": ""},
    ]


RUNPOD_NOTE = ("公開の重みのモデルを RunPod の GPU で動かすときに使う。RunPod の Settings → API Keys で作る（pods・serverless・billing の権限）。"
               "守る資料・秘密の仕事は RunPod へ送られない。1 日の上限を決めるまでは使えない")


def _gpu() -> list[dict]:
    from app.models_mgmt import runpod

    cfg = runpod.settings()
    limit = cfg["daily_limit_usd"]
    return [{"id": "gpu:runpod", "group": "gpu", "name": "RunPod", "note": RUNPOD_NOTE, "signup": "https://www.runpod.io/console/user/settings",
             "configured": cfg["key_set"], "hint": f"1 日の上限 {limit:g} ドル" if limit else "1 日の上限が未設定", "testable": True,
             "fields": [{"name": "api_key", "label": "API キー", "configured": cfg["key_set"]}],
             "used_by": "推論の機械（外部）・Nexarch の RunPod・AI チーム（閉じたチームを除く）", "manage": "/settings/runpod"}]


@router.get("")
def list_keys(user: User = MANAGE, db=Depends(get_db)):
    groups = [
        {"id": "ai", "label": "クラウドの AI", "description": "OpenRouter など。キーを入れた後、使うかどうかとモデルは Models で選ぶ"},
        {"id": "patent", "label": "特許・論文の公開データ", "description": "EPO・USPTO・特許庁。OpenAlex・RSS・GDELT はキーなしで使える"},
        {"id": "research", "label": "調査（フォーラム・検索）", "description": "AI アシスタントが Reddit・フォーラム・Q&A サイトを調べるときのキー。無くても検索エンジン経由で探せる"},
        {"id": "gpu", "label": "外部の GPU", "description": "RunPod。1 日の上限・使わない Pod の自動停止は「外部の GPU（RunPod）」の設定で"},
        {"id": "dev", "label": "開発", "description": "開発用サンドボックスの箱の OpenCode が使うキー"},
    ]
    return {"groups": groups, "keys": [*_cloud(), *_sources(), *_research(), *_gpu(), *_dev()]}


class KeyBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    values: dict[str, str] = Field(default_factory=dict)


def _apply(key_id: str, values: dict[str, str], db) -> None:
    """空でない値だけを保存する（空は「変えない」）。消すのは DELETE。"""
    values = {k: v.strip() for k, v in values.items() if isinstance(v, str) and v.strip()}
    if not values:
        raise HTTPException(status_code=422, detail="保存する値を入れてください")
    kind, _, name = key_id.partition(":")
    if kind == "cloud":
        from app.models_mgmt import cloud

        if set(values) != {"api_key"}:
            raise HTTPException(status_code=422, detail="API キーだけを保存できます")
        try:
            cloud.save_provider(name, {"api_key": values["api_key"]})
        except cloud.CloudError as exc:
            raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
    elif kind == "source":
        from app.knowledge import sources

        allowed = next((s["keys"] for s in sources.listing() if s["id"] == name), None)
        if allowed is None or set(values) - set(allowed):
            raise HTTPException(status_code=422, detail="この取得先に無い項目です")
        try:
            sources.set_keys(values)
        except sources.SourceError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
    elif kind == "research":
        from app.workflows import research_keys as rk

        allowed = {"reddit": {"reddit_client_id", "reddit_client_secret", "reddit_username"},
                   "stackexchange": {"stackexchange_key"}, "github": {"github_token"}, "forums": {"domains"},
                   "limits": set(rk.LIMITS), "roles": {f"role_{r}" for r in rk.ROLES},
                   "expert": {"dr_oa_fetch", "contact_email"}}.get(name)
        if allowed is None or set(values) - allowed:
            raise HTTPException(status_code=422 if allowed else 404, detail="この項目は保存できません" if allowed else "知らないキーです")
        try:
            if name == "forums":
                rk.set_extra_forums([*rk.extra_forums(), *[d for d in re.split(r"[,\s、]+", values["domains"]) if d]])
            elif name == "limits":
                rk.set_limits(values)
            elif name == "roles":
                rk.set_roles({k.removeprefix("role_"): v for k, v in values.items()})
            elif name == "expert":
                if "contact_email" in values:
                    rk.set_contact_email(values["contact_email"])
                if "dr_oa_fetch" in values:
                    rk.set_limits({"dr_oa_fetch": values["dr_oa_fetch"]})
            else:
                rk.set_keys(values)
        except rk.ResearchKeyError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
    elif key_id == "gpu:runpod":
        from app.models_mgmt import runpod

        if set(values) != {"api_key"}:
            raise HTTPException(status_code=422, detail="API キーだけを保存できます（上限などは「外部の GPU（RunPod）」の設定で）")
        try:
            runpod.update_settings(api_key_value=values["api_key"])
        except runpod.RunpodError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
    elif key_id == "dev:opencode-zen":
        from app.integrations.opencode import zen

        if set(values) != {"api_key"}:
            raise HTTPException(status_code=422, detail="API キーだけを保存できます")
        try:
            zen.set(values["api_key"])
        except zen.ZenKeyError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
    else:
        raise HTTPException(status_code=404, detail="知らないキーです")


@router.put("/{key_id}")
def save_key(key_id: str, body: KeyBody, request: Request, user: User = MANAGE, db=Depends(get_db)):
    _apply(key_id, body.values, db)
    audit.record(db, "settings.key_save", user=user, resource_type="key", resource_id=key_id, request=request,
                 metadata={"fields": sorted(k for k, v in body.values.items() if v.strip())})
    return list_keys(user, db)


@router.delete("/{key_id}")
def delete_key(key_id: str, request: Request, user: User = MANAGE, db=Depends(get_db)):
    """キーを消す（画面で確認してから呼ぶ）。"""
    kind, _, name = key_id.partition(":")
    if kind == "cloud":
        from app.models_mgmt import cloud

        try:
            cloud.save_provider(name, {"api_key": ""})
        except cloud.CloudError as exc:
            raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
    elif kind == "source":
        from app.knowledge import sources

        keys = next((s["keys"] for s in sources.listing() if s["id"] == name), None)
        if keys is None:
            raise HTTPException(status_code=404, detail="知らない取得先です")
        sources.set_keys({k: "" for k in keys})
    elif kind == "research":
        from app.workflows import research_keys as rk

        fields = {"reddit": ("reddit_client_id", "reddit_client_secret", "reddit_username"), "stackexchange": ("stackexchange_key",),
                  "forums": (), "limits": (), "roles": (), "expert": ()}.get(name)
        if fields is None:
            raise HTTPException(status_code=404, detail="知らないキーです")
        rk.set_keys({f: "" for f in fields})
        if name == "forums":
            rk.set_extra_forums([])
        elif name == "limits":
            rk.reset_limits()
        elif name == "roles":
            rk.reset_roles()
        elif name == "expert":
            rk.set_contact_email("")
            rk.set_limits({"dr_oa_fetch": str(rk.LIMITS["dr_oa_fetch"][2])})
    elif key_id == "gpu:runpod":
        from app.models_mgmt import runpod

        runpod.update_settings(clear_key=True)
    elif key_id == "dev:opencode-zen":
        from app.integrations.opencode import zen

        zen.clear()
    else:
        raise HTTPException(status_code=404, detail="知らないキーです")
    audit.record(db, "settings.key_delete", user=user, resource_type="key", resource_id=key_id, request=request)
    return list_keys(user, db)


@router.post("/{key_id}/test")
async def test_key(key_id: str, user: User = MANAGE):
    """「つながりを確かめる」: 保存したキーで 1 回だけ問い合わせて、結果を平易な 1 行で返す（キーの値は返さない）。"""
    from app.web_collector import github_api
    from app.workflows import research_tools

    if key_id == "research:reddit":
        ok, message = await research_tools.check_reddit()
    elif key_id == "research:stackexchange":
        ok, message = await research_tools.check_stackexchange()
    elif key_id == "research:github":
        ok, message = await asyncio.to_thread(github_api.check_token)
    elif key_id == "gpu:runpod":
        from app.models_mgmt import runpod

        try:
            r = await runpod.verify()
            ok, message = True, f"つながりました（残高 {r.get('balance_usd', '-')} ドル）"
        except runpod.RunpodError as exc:
            ok, message = False, str(exc)
    else:
        raise HTTPException(status_code=404, detail="確かめられないキーです")
    return {"ok": ok, "message": message}
