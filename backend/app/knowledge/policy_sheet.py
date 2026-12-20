"""資料の扱いの判定シート（知識の資料の判定はこの 1 部品だけ）。

利用者の決定（2026-12-02）「基本全部の資料は適切に管理する。判定は、1 部品の判定シートとし、全ての資料がその判定を通ることとする」。
（2026-11-29「登録の入口は 1 つ・経路ごとに判定しない」の続き。入口は knowledge/intake.py、判定はここ。）

- 入力＝資料の事実（``Facts``）: 種類・分野・資料集の区分・利用者の指定・ライセンスの記録・公開の宣言など。
- 出力＝決定（``Decision``）: 守る資料か・区分・本文の保存・埋め込み・手元の LLM／VLM・クラウドの LLM・Noesis の同期と問い合わせ・
  書き出し・理由（どの行が決めたか）・シートの版。入口は決定を文書の meta.policy に書き、後の段は **それを読むだけ**。
- 中身は **決まりの表**（``CLASSIFY`` → ``PROTECT`` → ``USE`` の 3 枚。上から順に当てはめる行のリスト）。if を散らさない。
  各行は when（事実の条件）・set（決める項目）・why（理由）・basis（根拠）。**同じ項目を決める行は、最初に当たった行が勝つ**。
  どの行にも当たらない項目は **不可（守る側）** になる（既定は全部不可）。
- 新しい種類・入口・道具を足すときは、この表に行を足す（AGENTS.md「知識の DB への書き込みは intake だけ」の節）。

この部品は法的助言ではない。規格のライセンスの個別の判定表は ``standards_license``（発行元の規約のスナップショット）に残し、
その結果（保存の範囲・AI 利用）を **事実として** 受け取って、守り方の決定へ畳み込む。
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping

from app.knowledge import standards_license as sl

SHEET_VERSION = 2

SHARDS = ("general", "patents", "standards", "news")
SENSITIVITY = ("confidential", "public")
AI_USE = ("prohibited", "local_only", "allowed")
LOCAL_ONLY_AI_USE = ("local_only", "prohibited")

# 種類（kind）。経路は種類を名乗るだけで、扱いは表が決める。
#  既存: document bulk workflow patent_literature rebuild standard news public_source conversation web_research generated
#  新（2026-12-02）: patent standard paper book general attachment web news idea case
KINDS = ("document", "bulk", "workflow", "patent_literature", "rebuild", "standard", "news", "public_source", "conversation",
         "web_research", "generated", "patent", "paper", "book", "general", "attachment", "web", "idea", "case", "research", "web_source",
         "public_domain")


@dataclass(frozen=True)
class Facts:
    """資料の事実（判定の入力）。判定する側は事実を集めるだけで、扱いを決めない。"""
    kind: str = "document"
    shard: str = "general"
    collection_sensitivity: str = "confidential"     # 入れる資料集の区分
    collection_kind: str = ""                        # 資料集の種類（conversation＝会話の添付）
    requested_sensitivity: str | None = None         # 利用者・呼び出し元の区分の指定
    requested_ai_use: str | None = None              # 利用者・呼び出し元の AI 利用の指定
    allow_public: bool = False                       # 機密の資料集へ公開の文書を入れてよい（利用者の明示）
    declared_public: bool = False                    # 利用者が「公開済みの資料」と明示した（公開の宣言）
    license: sl.LicenseRecord | None = None          # 規格のライセンスの記録（入手の手段・発行元・配布区分など）
    open_license: bool = False                       # 論文などで CC 等の再利用のライセンスが分かる
    source: str = ""                                 # 取得先（公式 API・フィード・Web など）
    bound_to: str = ""                               # 案件・アイデアへの結び付け（case / idea）
    noncommercial_open: bool = False                 # 非営利に限って再利用できる公開資料（CC BY-NC-* など。大学の公開講座）。public_source で使う
    bibliography_only: bool = False                  # 書誌だけを持つ（本文の再利用の条件が資料ごとに違う・許諾・裁定の資料。public_domain で使う）


@dataclass(frozen=True)
class Decision:
    """判定シートの決定。meta.policy へ書く形（``to_policy``）は今の meta.policy と互換で、足りない項目を足したもの。"""
    sheet: int
    kind: str
    shard: str
    sensitivity: str
    ai_use: str
    protected: bool
    store_fulltext: bool
    embed: bool
    local_llm: bool
    local_vlm: bool
    cloud_llm: str            # "yes"（公開の枠）/ "bound"（会話に結び付けたときだけ）/ "no"
    noesis_sync: str          # "public"（公開の分野）/ "vault"（金庫の分野）/ "no"
    noesis_query: bool
    export: bool
    sensitivity_kept: bool
    us_gov_open: bool
    reasons: tuple[str, ...]
    license: dict | None = field(default=None, compare=False)

    def public_for_noesis(self) -> bool:
        """公開・AI 利用可・本文を持てる・Noesis の公開の分野へ同期できる・守る資料でない、がそろうか。
        公開の資料を Noesis へ送る道（simbench の送り込みなど）が、決定の読み方を自前で書かずにここを読む。"""
        return self.sensitivity == "public" and self.ai_use == "allowed" and self.store_fulltext and self.noesis_sync == "public" and not self.protected

    def public_local_only_for_noesis(self) -> bool:
        """非営利の公開資料（noncommercial_open）の扱い: 公開の分野へ送ってよいが、AI 利用は手元の LLM だけ。
        区分 public・ai_use local_only・本文を持てる・Noesis の公開の分野へ同期できる・クラウドの LLM へは出さない、がそろうか。
        public_for_noesis（AI 利用可の公開資料）は変えない。守る資料（protected）の印は local_only のまま残る＝クラウドへ出さない守りが働く。"""
        return (self.sensitivity == "public" and self.ai_use == "local_only" and self.store_fulltext and self.noesis_sync == "public"
                and self.cloud_llm == "no" and not self.export)

    def to_policy(self) -> dict:
        """文書の meta.policy へ書く辞書。v1 の項目（v・kind・shard・sensitivity・ai_use・protected・store_fulltext・
        sensitivity_kept・decided_by）は今のまま、v2 の項目（sheet・embed…・reasons）を足す。"""
        return {"v": 2, "sheet": self.sheet, "kind": self.kind, "shard": self.shard, "sensitivity": self.sensitivity,
                "ai_use": self.ai_use, "protected": self.protected, "store_fulltext": self.store_fulltext,
                "sensitivity_kept": self.sensitivity_kept, "decided_by": "policy_sheet", "us_gov_open": self.us_gov_open,
                "embed": self.embed, "local_llm": self.local_llm, "local_vlm": self.local_vlm, "cloud_llm": self.cloud_llm,
                "noesis_sync": self.noesis_sync, "noesis_query": self.noesis_query, "export": self.export,
                "reasons": list(self.reasons)}


# ---------------------------------------------------------------------------------------------
# 決まりの表。行 = (id, when, set, why, basis)。when は {事実の名: 値 | 値の組 | {"not": 値 | 値の組}}（全部当たると当たり）。
# set の値が "$..." の項目は、``_TOKENS`` の関数で事実から計算する（表に書けない計算はここだけ）。
# ---------------------------------------------------------------------------------------------
B_1129 = "2026-11-29 利用者「新しいアイデアは絶対に外に出してはいけない。ネットや API から取ったデータは外に出ても大丈夫。規格データも外に出してはいけない」"
B_INTAKE = "2026-11-29 利用者「登録の入口は 1 つ・経路ごとに判定しない」"
B_1202 = "2026-12-02 利用者「基本全部の資料は適切に管理する。判定は 1 部品の判定シート」"
B_US_GOV = "2026-12-02 米国政府の公開文書（17 U.S.C. 105・FAA / DoD 配布区分 A）。standards_license の判定表"
B_1204 = "2026-12-04 利用者「ai_use=local_only の文書の図表を、手元の VLM（この PC の中のゲートウェイの vision）なら読ませてよい。購入した規格（prohibited）は今までどおり渡さない。クラウド・外部ノードへは渡さない」"
B_NOESIS = "2026-12-02 利用者「Noesis への同期と検索、横断検索もお願いします」"
B_NEW_KINDS = "2026-12-02 利用者（本・論文・案件・アイデアの扱い）"
B_ATLAS = "2026-12-11 技術の体系（docs/PLAN-knowledge-atlas.md §4.3）。保護期間満了（パブリックドメイン）の資料は公開・AI 利用可。許諾・裁定は書誌だけ"
B_NC_OPEN = ("2026-12-12 利用者: MIT・TU Delft OCW（CC BY-NC-SA）は家の中だけで使い、クラウドの LLM へ出さない／"
             "2026-12-13 利用者「講座は推奨から順に全部入れて」")
B_RESEARCH = "2026-12-02 利用者「AI アシスタントなどでも調査した結果は、その根拠となる資料含めてデータベースに格納し、根拠資料として参照できるようにすること」"

Row = tuple[str, dict, dict, str, str]

# 1. 区分・AI 利用・本文の保存を決める（入口 admit の判定）
CLASSIFY: tuple[Row, ...] = (
    ("c-std-license", {"shard": "standards"},
     {"ai_use": "$license_ai", "store_fulltext": "$license_store"},
     "規格の分野: 本文の保存と AI 利用はライセンスの判定表（standards_license）の結果。呼び出し元の指定は効かない", B_INTAKE),
    ("c-research-bound", {"kind": ("research", "web_source"), "bound_to": {"not": ""}},
     {"sensitivity": "confidential", "ai_use": "local_only"},
     "守る資料・守る会話に結び付いた調査と、その根拠の Web ページは機密で手元の LLM だけ（クラウド・Noesis・書き出しへ出さない）", B_RESEARCH),
    ("c-conversation", {"kind": ("conversation", "attachment", "research")}, {"sensitivity": "$confidential_kept"},
     "会話の添付・資料と、調査（会話の答えの記録）は常に機密（公開の宣言があっても下げない）。根拠の Web ページ（web_source）は下の c-declared-public／c-inherit で、"
     "守る側に結び付かない公開のページだけ呼び出し元の公開の宣言で公開になる", B_1202),
    ("c-noncommercial-open", {"kind": "public_source", "noncommercial_open": True},
     {"sensitivity": "public", "ai_use": "local_only", "store_fulltext": True},
     "非営利に限って再利用できる公開資料（CC BY-NC-* の公開講座など）は公開の分野の資料だが、AI 利用は手元の LLM だけ（クラウドへ出さない）。本文は持つ", B_NC_OPEN),
    ("c-news", {"kind": ("news", "public_source")}, {"sensitivity": "public"},
     "ニュース・公式 API やフィードから取った公開データは公開", B_1129),
    ("c-public-domain-biblio", {"kind": "public_domain", "bibliography_only": True},
     {"sensitivity": "public", "ai_use": "$requested_ai_use_or_allowed", "store_fulltext": False},
     "保護期間満了でない公開資料（許諾・裁定）は書誌だけ公開。本文の再利用の条件が資料ごとに違うので本文は持たない（読むときは出どころの画面へのリンク）", B_ATLAS),
    ("c-public-domain", {"kind": "public_domain"},
     {"sensitivity": "public", "ai_use": "$requested_ai_use_or_allowed", "store_fulltext": True},
     "保護期間満了（パブリックドメイン）の資料は公開・AI 利用可・本文を持つ。出典と「加工した旨」を表示する", B_ATLAS),
    ("c-idea-case", {"kind": ("idea", "case")}, {"sensitivity": "confidential", "ai_use": "local_only"},
     "案件・アイデアは機密で手元の LLM だけ（クラウド・Noesis・書き出しへ出さない）", B_1129),
    ("c-book", {"kind": "book"}, {"sensitivity": "confidential", "ai_use": "local_only"},
     "本は機密で手元の LLM だけ（著作物。クラウド・Noesis へ出さない）", B_NEW_KINDS),
    ("c-paper-open", {"kind": "paper", "open_license": True}, {"sensitivity": "public", "ai_use": "$requested_ai_use_or_allowed"},
     "論文で CC 等の再利用のライセンスが分かるものは公開", B_NEW_KINDS),
    ("c-paper-closed", {"kind": "paper"}, {"sensitivity": "confidential", "ai_use": "local_only"},
     "論文でライセンスが分からないものは守る", B_NEW_KINDS),
    ("c-us-gov-open", {"us_gov_open": True}, {"sensitivity": "public"},
     "米国政府の公開文書（FAA・DoD 配布区分 A）は著作権の対象でなく AI 利用も可。公開", B_US_GOV),
    ("c-declared-public", {"declared_public": True}, {"sensitivity": "public"},
     "利用者が公開済みの資料と明示した（公開化の唯一の道）", B_INTAKE),
    ("c-inherit", {}, {"sensitivity": "$inherit", "ai_use": "$requested_ai_use_or_allowed", "store_fulltext": True},
     "ほかは利用者の指定→資料集の区分の順（機密の資料集は公開の明示なしに下げない）", B_INTAKE),
)

# 2. 守る資料か（手元の LLM だけ・外へ出さない）。
PROTECT: tuple[Row, ...] = (
    ("p-us-gov-open", {"us_gov_open": True}, {"protected": False},
     "米国政府の公開文書は守る資料にしない（規格の分野でも）", B_US_GOV),
    ("p-ai-use", {"ai_use": LOCAL_ONLY_AI_USE}, {"protected": True},
     "外へ出すなと判定・指定された資料（local_only / prohibited）は守る", B_1129),
    ("p-standards", {"shard": "standards"}, {"protected": True}, "規格の分野は守る（購入した規格）", B_1129),
    ("p-patents-private", {"shard": "patents", "sensitivity": {"not": "public"}}, {"protected": True},
     "特許の分野の公開でない文書（自分のアイデア・案件）は守る", B_1129),
    ("p-known-open", {"shard": ("general", "patents", "news")}, {"protected": False},
     "一般・公開の特許・ニュースの分野は守らない", B_1129),
)

# 3. 使い道（後の段が読む）。同じ項目は最初に当たった行が勝つ。
USE: tuple[Row, ...] = (
    ("u-no-fulltext", {"store_fulltext": False},
     {"embed": False, "local_vlm": False}, "本文を保存しない資料は埋め込み・画像の読みへ進めない", B_INTAKE),
    ("u-prohibited", {"ai_use": "prohibited"},
     {"embed": False, "local_llm": False, "local_vlm": False, "cloud_llm": "no"}, "AI 利用が禁止の資料は埋め込みも LLM も使わない", B_1129),
    ("u-noncommercial-open", {"noncommercial_open": True, "ai_use": "local_only", "sensitivity": "public"},
     {"embed": True, "local_llm": True, "local_vlm": True, "cloud_llm": "no", "noesis_sync": "public", "noesis_query": True, "export": False},
     "非営利の公開資料は手元の LLM／VLM・Noesis の公開の分野（家の中）まで。クラウドの LLM・外への書き出しはしない（家の中だけ）", B_NC_OPEN),
    ("u-local-only", {"ai_use": "local_only"},
     {"embed": True, "local_llm": True, "local_vlm": True, "cloud_llm": "no"}, "local_only は手元の LLM と手元の VLM だけ（画像の行き先は pdf_ingest.vlm_ask が手元のモデルに限る）", B_1204),
    ("u-standards-never-cloud", {"shard": "standards"},
     {"cloud_llm": "no", "export": False}, "規格の分野は（米国政府の公開規格も）クラウドの LLM へ渡さず、書き出さない", B_1129),
    ("u-us-gov-open", {"us_gov_open": True},
     {"embed": True, "local_llm": True, "local_vlm": True, "noesis_sync": "public", "noesis_query": True},
     "米国政府の公開規格は手元の LLM／VLM・Noesis の公開の分野へ可", B_US_GOV),
    ("u-research-never-out", {"kind": ("research", "web_source"), "bound_to": {"not": ""}},
     {"noesis_sync": "no", "noesis_query": False, "export": False, "cloud_llm": "no"},
     "守る側に結び付いた調査・根拠は Noesis・書き出し・クラウドへ出さない", B_RESEARCH),
    ("u-research-no-noesis", {"kind": "research"},
     {"noesis_sync": "no"}, "調査（会話の答えの記録）は Noesis の分野へ送らない（根拠の公開のページは別に扱える）", B_RESEARCH),
    ("u-protected", {"protected": True},
     {"local_vlm": False, "cloud_llm": "no", "noesis_sync": "no", "noesis_query": False}, "守る資料は手元の LLM だけ。クラウド・Noesis へ出さない", B_1129),
    ("u-protected-allowed", {"ai_use": "allowed", "protected": True},
     {"embed": True, "local_llm": True}, "AI 利用が可の守る資料（購入した規格・未公開の特許）は埋め込みと手元の LLM まで", B_1129),
    ("u-patents-private-export", {"shard": "patents", "sensitivity": {"not": "public"}},
     {"export": False}, "特許の分野の公開でない文書を含む資料集は外へ出す書き出しをしない", B_1129),
    ("u-noesis-collection", {"shard": "patents", "collection_sensitivity": {"not": "public"}},
     {"noesis_sync": "no"}, "特許の分野は資料集も公開のものだけ Noesis へ送る（案件・アイデアの入れ物を読まない）", B_NOESIS),
    ("u-noesis-conversation", {"collection_kind": "conversation", "sensitivity": "public"},
     {"noesis_sync": "no"}, "会話の資料は公開の分野へ送らない", B_NOESIS),
    ("u-public", {"ai_use": "allowed", "sensitivity": "public", "protected": False},
     {"embed": True, "local_llm": True, "local_vlm": True, "cloud_llm": "yes", "noesis_sync": "public", "noesis_query": True, "export": True},
     "公開で AI 利用可の資料は手元・クラウド（公開の枠）・Noesis の公開の分野へ可", B_1202),
    ("u-confidential-allowed", {"ai_use": "allowed", "sensitivity": "confidential", "protected": False},
     {"embed": True, "local_llm": True, "local_vlm": True, "cloud_llm": "bound", "noesis_sync": "vault", "noesis_query": True, "export": True},
     "機密で AI 利用可（守る資料でない）は手元の LLM・会話に結び付けたときだけクラウド・Noesis の金庫の分野へ", B_1202),
)

# 4. 資料の区分（class）。守る資料の関所（knowledge/access_gate）が読む。上から順・最初に当たった行が勝つ。
#    事実: patent_idea（自分の案件・アイデアの印＝種類 idea / case、または入口が付けた own_case）・protected（上の PROTECT の結果）。
ACCESS_CLASS: tuple[Row, ...] = (
    ("k-license-prohibited", {"prohibited": True}, {"class": "license_prohibited"},
     "ライセンスで AI の入力・利用全般が禁じられた資料（購入した規格など。standards_license.evaluate の結果＝ai_use=prohibited）は、手元の LLM にも出さず埋め込みも作らない。"
     "人が画面で読むだけ（利用者 2026-12-20「ゲートウェイにて止めて良い」。後から契約などで許されたら、規則の表で変える）", "2026-12-20 利用者の決定の変更（規格の規約は AI への入力・利用全般を禁じる）"),
    ("k-patent-idea", {"patent_idea": True}, {"class": "patent_idea"},
     "自分の特許の案件・アイデアは、鍵のある会話のローカルだけが検索できる（鍵が無いと引けない）", "2026-12-20 利用者の決まり 4"),
    ("k-protected", {"protected": True}, {"class": "protected"},
     "守る資料（規格・local_only の本・ai_use が local_only / prohibited・他人の未公開の特許・守る資料集）はローカルが引ける。外部は引けない", "2026-12-20 利用者の決まり 1・2"),
    ("k-public", {}, {"class": "public"}, "守らない資料（一般・公開の特許・ニュースなど）", B_1129),
)
ACCESS_CLASSES = ("public", "protected", "patent_idea", "license_prohibited")
IDEA_KINDS = ("idea", "case")


def access_class(*, protected: bool, patent_idea: bool, prohibited: bool = False) -> str:
    """資料の区分（public / protected / patent_idea）。表 ACCESS_CLASS を上から当てる（判定は表だけが決める）。"""
    out: dict[str, Any] = {}
    _run(ACCESS_CLASS, {"protected": bool(protected), "patent_idea": bool(patent_idea), "prohibited": bool(prohibited)}, {}, out, [])
    return str(out.get("class", "protected"))


# 既定は守る側: どの行にも当たらない項目はこの値（全部不可）。
DENY: dict[str, Any] = {"protected": True, "embed": False, "local_llm": False, "local_vlm": False, "cloud_llm": "no",
                        "noesis_sync": "no", "noesis_query": False, "export": False}


def _inherit(f: Facts) -> tuple[str, bool]:
    """利用者の指定→資料集の区分。機密の資料集は公開の明示（allow_public・公開の宣言・米国政府の公開文書）なしに下げない。戻りは (区分, 公開の指定を機密のまま保ったか)。"""
    if f.requested_sensitivity is not None and f.requested_sensitivity not in SENSITIVITY:
        raise ValueError(f"不正な機密区分: {f.requested_sensitivity}")
    level = f.requested_sensitivity or f.collection_sensitivity
    if level == "public" and f.collection_sensitivity == "confidential" and not f.allow_public:
        return "confidential", True
    return level, False


def _license_decision(f: Facts) -> sl.Decision | None:
    if f.license is None:
        return None
    from app.knowledge import access_gate      # 規格のライセンスの判定は資料の関所の中の部品（判定の窓口は 1 か所）

    return access_gate.license_decision(f.license)


def _derive(f: Facts) -> dict[str, Any]:
    """事実から、表の when が使う派生の項目（ライセンスの結果など）を作る。"""
    d: dict[str, Any] = {k: getattr(f, k) for k in Facts.__dataclass_fields__}
    lic = _license_decision(f)
    d["license_decision"] = lic
    d["us_gov_open"] = bool(lic and f.shard == "standards" and lic.instrument == "us_gov_public"
                            and lic.ai_use == "allowed" and lic.storage == "shared_server")
    return d


def _tokens(f: Facts, d: Mapping[str, Any]) -> dict[str, Any]:
    lic: sl.Decision | None = d["license_decision"]
    declared = bool(f.declared_public or d["us_gov_open"])
    # 公開の宣言は allow_public を兼ねる（入口の public=True と同じ）
    probe = Facts(**{**{k: getattr(f, k) for k in Facts.__dataclass_fields__},
                     "requested_sensitivity": "public" if declared else f.requested_sensitivity,
                     "allow_public": True if declared else f.allow_public})
    level, kept = _inherit(probe)
    return {"$license_ai": lic.ai_use if lic else "prohibited",
            "$license_store": bool(lic and lic.storage == "shared_server"),
            "$inherit": level, "$inherit_kept": kept,
            "$confidential_kept": "confidential",
            "$requested_ai_use_or_allowed": f.requested_ai_use or "allowed"}


def _match(when: Mapping[str, Any], state: Mapping[str, Any]) -> bool:
    for key, want in when.items():
        have = state.get(key)
        negate = isinstance(want, dict) and "not" in want
        want = want["not"] if negate else want
        hit = have in want if isinstance(want, tuple) else have == want
        if hit == negate:
            return False
    return True


def _run(table: Iterable[Row], state: dict[str, Any], tokens: Mapping[str, Any], out: dict[str, Any], why: list[str]) -> None:
    """表を上から当てはめる。同じ項目は最初に当たった行が勝つ。state（派生の事実）は決まった項目で更新する。"""
    for row_id, when, assign, _reason, _basis in table:
        if not _match(when, state):
            continue
        used = False
        for key, value in assign.items():
            if key in out:
                continue
            value = tokens[value] if isinstance(value, str) and value.startswith("$") else value
            out[key] = value
            state[key] = value
            used = True
        if used:
            why.append(row_id)


def validate_facts(f: Facts) -> None:
    if f.kind not in KINDS:
        raise ValueError(f"不明な種類: {f.kind}")
    if f.requested_ai_use is not None and f.requested_ai_use not in AI_USE:
        raise ValueError(f"不正な ai_use: {f.requested_ai_use}")


def decide(facts: Facts) -> Decision:
    """事実 → 決定（判定シートの本体。入口 intake が呼び、結果を meta.policy へ書く）。"""
    validate_facts(facts)
    state = _derive(facts)
    tokens = _tokens(facts, state)
    out: dict[str, Any] = {}
    why: list[str] = []
    _run(CLASSIFY, state, tokens, out, why)
    # 区分を「機密のまま保った」印（公開の指定を機密に直した）。会話の資料は公開の指定があったときに立つ
    kept = tokens["$inherit_kept"] if out.get("sensitivity") == tokens["$inherit"] else False
    if "c-conversation" in why:
        kept = bool(facts.requested_sensitivity == "public" or facts.declared_public)
    if state["us_gov_open"]:
        state["declared_public"] = True
    out.setdefault("store_fulltext", True)
    out.setdefault("ai_use", "allowed")
    out.setdefault("sensitivity", "confidential")
    state.update(sensitivity=out["sensitivity"], ai_use=out["ai_use"], store_fulltext=out["store_fulltext"])
    protect: dict[str, Any] = {}
    _run(PROTECT, state, tokens, protect, why)
    state["protected"] = protect.get("protected", DENY["protected"])
    use: dict[str, Any] = {}
    _run(USE, state, tokens, use, why)
    final = {**DENY, **protect, **use}
    return Decision(sheet=SHEET_VERSION, kind=facts.kind, shard=facts.shard, sensitivity=out["sensitivity"],
                    ai_use=out["ai_use"], protected=bool(final["protected"]), store_fulltext=bool(out["store_fulltext"]),
                    embed=bool(final["embed"]), local_llm=bool(final["local_llm"]), local_vlm=bool(final["local_vlm"]),
                    cloud_llm=str(final["cloud_llm"]), noesis_sync=str(final["noesis_sync"]),
                    noesis_query=bool(final["noesis_query"]), export=bool(final["export"]), sensitivity_kept=bool(kept),
                    us_gov_open=bool(state["us_gov_open"]), reasons=tuple(why),
                    license=_license_decision(facts).to_dict() if facts.license is not None else None)


def rows() -> list[dict]:
    """表の全行（画面・診断・試験が読む）。"""
    return [{"table": name, "id": r[0], "when": r[1], "set": r[2], "why": r[3], "basis": r[4]}
            for name, table in (("classify", CLASSIFY), ("protect", PROTECT), ("use", USE), ("access_class", ACCESS_CLASS)) for r in table]


# ---------------------------------------------------------------------------------------------
# 読み取り（後の段が使う）。保存済みの文書の meta.policy を Decision の辞書として読む。
# 古い文書（policy が v2 でない）は、文書の列（shard・sensitivity・ai_use）から今までと同じ結果になる決定に読み替える（安全側）。
# ---------------------------------------------------------------------------------------------
def stored(doc: Mapping[str, Any]) -> dict | None:
    """文書（検索の行・文書の辞書）に付いた v2 の決定。列（sensitivity・ai_use）と食い違うものは古いとして None。"""
    raw = doc.get("policy")
    if raw is None:
        meta = doc.get("meta")
        if isinstance(meta, str):
            try:
                meta = json.loads(meta or "{}")
            except json.JSONDecodeError:
                meta = None
        if isinstance(meta, dict):
            raw = meta.get("policy")
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError:
            return None
    if not isinstance(raw, dict) or raw.get("sheet") != SHEET_VERSION or "protected" not in raw:
        return None
    if "sensitivity" in doc and doc["sensitivity"] != raw.get("sensitivity"):
        return None
    if "ai_use" in doc and doc["ai_use"] != raw.get("ai_use"):
        return None
    return raw


def legacy(doc: Mapping[str, Any]) -> Decision:
    """方針の無い古い文書を、列だけから決定に読み替える（種類・ライセンスは分からないので、規格は守る側のまま）。"""
    shard = str(doc.get("shard") or "")
    level = str(doc.get("sensitivity") or "")
    ai_use = str(doc.get("ai_use") or "allowed")
    unknown_ai_use = ai_use not in AI_USE
    if unknown_ai_use:
        ai_use = "prohibited"      # 知らない値は守る側へ倒す安全策（理由は reasons に出す）
    if level not in SENSITIVITY:
        level = "confidential"
    shard_known = shard if shard in SHARDS else ("general" if not shard else "unknown")   # 分野が分からない（空）文書は今までどおり ai_use だけで判定
    state = {"kind": "document", "shard": shard_known, "sensitivity": level, "ai_use": ai_use, "store_fulltext": True,
             "us_gov_open": False, "collection_sensitivity": "confidential", "collection_kind": ""}
    protect: dict[str, Any] = {}
    use: dict[str, Any] = {}
    why = ["legacy"] + (["legacy-unknown-ai-use（ai_use の値が不明なため、守る側として扱います）"] if unknown_ai_use else [])
    _run(PROTECT, state, {}, protect, why)
    state["protected"] = protect.get("protected", True)
    _run(USE, state, {}, use, why)
    final = {**DENY, **protect, **use}
    return Decision(sheet=SHEET_VERSION, kind="document", shard=shard, sensitivity=level, ai_use=ai_use,
                    protected=bool(final["protected"]), store_fulltext=True, embed=bool(final["embed"]),
                    local_llm=bool(final["local_llm"]), local_vlm=False, cloud_llm=str(final["cloud_llm"]),
                    noesis_sync="no", noesis_query=bool(final["noesis_query"]), export=bool(final["export"]),
                    sensitivity_kept=False, us_gov_open=False, reasons=tuple(why))


def read(doc: Mapping[str, Any]) -> dict:
    """文書の決定を辞書で返す（後の段が読む唯一の口）。保存済みがあればそれ、無ければ列から読み替える（legacy）。"""
    policy = stored(doc)
    if policy is not None:
        return policy
    d = legacy(doc)
    return {**d.to_policy(), "legacy": True, "v": 0}


def collection_protected(shard: str, collection_sensitivity: str) -> bool:
    """資料集の単位で守るか（LLM へ渡すときローカルだけに限るか）。分野と区分だけで決まる。"""
    state = {"shard": shard if shard in SHARDS else "unknown", "sensitivity": collection_sensitivity, "ai_use": "allowed",
             "us_gov_open": False}
    protect: dict[str, Any] = {}
    _run(PROTECT, state, {}, protect, [])
    return bool(protect.get("protected", True))
