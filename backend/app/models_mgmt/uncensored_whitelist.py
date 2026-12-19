"""無検閲モデルの作り手の白名単（目録に出してよい作り手だけ）。

2026-12-05 利用者「無検閲モデルは Atomic など有名どころを抽出して。あまり無名だと危険なので、有名どころを
ホワイトリストとして調査して目録に加えて」。調べた表と根拠は ~/ControlDeck-評価/uncensored-whitelist-20261205.md。

決まり:
- 目録・HF 検索に「無検閲」の印つきで出すのは、この表の作り手（HF の組織・利用者名）の repo だけ。
  表の外の作り手の無検閲版は出さない（Strata の公式の README に載る OrcaRouter も同じ）。
- 照合は repo id の先頭（HF の組織名）を大文字小文字を区別せず比べる。名前が似ているだけの別人（例: atomic）は通さない。
- 作り手の分類: "community"（コミュニティの実績で選んだ作り手）・"runtime"（そのランタイムの作者本人の自作）・
  "requantizer"（他者の無検閲版を量子化し直す再配布者。元の作り手の名前が付く物だけを選ぶ）。
- 表は版つきのコードの表。増やすときはこの表と評価の文書の両方を更新し、根拠の URL と確認日を付ける。
"""
from __future__ import annotations

WHITELIST_VERSION = "2026-12-19"

# 組織名（小文字）→ {表示名・分類・根拠の URL・確認した数値（2026-12-05・HF API の約 30 日の downloads）}
WHITELIST: dict[str, dict] = {
    "huihui-ai": {"name": "huihui-ai", "kind": "community", "url": "https://huggingface.co/huihui-ai",
                  "note": "abliterated の最大手。フォロワー 23,017・代表モデルの DL 約 470 万。2026-12-01 も更新"},
    "atomicchat": {"name": "Atomic Chat", "kind": "community", "url": "https://huggingface.co/AtomicChat",
                   "note": "HF 認証済み。フォロワー 2,052・代表モデルの DL 約 200 万。作成は 2026-04 ごろで新しい。"
                           "拒否率などの数値は本人の申告で未検証（使う前に 1 モデルずつ実測）"},
    # 2026-12-19 利用者「無検閲のモデルも目録に加えてほしい」で追加（HF API で確認）。
    "sc117": {"name": "SC117（Scorpio117）", "kind": "community", "url": "https://huggingface.co/SC117",
              "note": "フォロワー 1,585・Qwen4-35B-A3B-abliterated-UD-GGUF の DL 約 830 万・GSQ-RCO-GGUF の DL 約 78 万（いいね 198）。"
                      "Strata の公式 docs/QWEN4_35B.md「Abliterated (uncensored) versions by SC117」が案内し、Strata 本体の目録（0.1.84）にも載る。確認 2026-12-19"},
    "openuncensored": {"name": "OpenUncensored", "kind": "community", "url": "https://huggingface.co/OpenUncensored",
                       "note": "フォロワー 1,054・Qwen4-35B-A3B-Uncensored-GGUF の DL 約 780 万（いいね 689）。bartowski が量子化し直す元の作り手。"
                               "公開は 2026-12-04 と新しいが DL・再配布の実績が大きい。確認 2026-12-19"},
    "davidau": {"name": "DavidAU", "kind": "community", "url": "https://huggingface.co/DavidAU",
                "note": "heretic 系の多作。フォロワー 12,991。他者のモデルへ独自の調整を重ねる名前が多く品質に差。元が分かる物だけ"},
    "dphn": {"name": "Dolphin（dphn・旧 cognitivecomputations）", "kind": "community", "url": "https://huggingface.co/dphn",
             "note": "Dolphin 系列（Eric Hartford）。累計 DL は桁違いに大きいが 2026 の新世代は見つからず、旧世代の枠"},
    "mradermacher": {"name": "mradermacher", "kind": "requantizer", "url": "https://huggingface.co/mradermacher",
                     "note": "量子化の再配布者。フォロワー 11,446。元の作り手（huihui-ai など）の名前が付く物だけ選ぶ"},
    "bartowski": {"name": "bartowski", "kind": "requantizer", "url": "https://huggingface.co/bartowski",
                  "note": "量子化の再配布者。フォロワー 17,379。abliterated の GGUF は元の作り手の接頭辞付き"},
    # そのランタイムの作者本人が公式に載せている自作（作者が配るものを使うのが前提のランタイム）
    "stilldeadcode": {"name": "StillDeadcode（Radiance の作者）", "kind": "runtime",
                      "url": "https://huggingface.co/StillDeadcode", "note": "Radiance の .rad の公式の置き場。フォロワー 197"},
    "slybase": {"name": "SlyBase（Sly-Radiance の作者）", "kind": "runtime",
                "url": "https://huggingface.co/slybase", "note": "vllm-sly-radiance の公式の置き場"},
    "peasantsmith": {"name": "peasantsmith（Maya の作者）", "kind": "runtime",
                     "url": "https://huggingface.co/peasantsmith", "note": "Maya の公式の置き場。フォロワー 219"},
}

_UNCENSORED_WORDS = ("uncensor", "abliterat", "heretic", "derisk", "unfilter", "decensor")


def owner_of(repo: str) -> str:
    return str(repo or "").split("/", 1)[0].strip().casefold()


def is_whitelisted(repo_or_owner: str) -> bool:
    """repo id（作り手/名前）か作り手の名前が白名単にあるか。"""
    text = str(repo_or_owner or "")
    return owner_of(text) in WHITELIST if text else False


def looks_uncensored(text: str) -> bool:
    low = str(text or "").casefold()
    return any(word in low for word in _UNCENSORED_WORDS)


def allowed(*, uncensored: bool, repo: str) -> bool:
    """目録に出してよいか: 検閲ありはそのまま。無検閲は repo の作り手が白名単のときだけ。"""
    return (not uncensored) or is_whitelisted(repo)


def table() -> list[dict]:
    """画面・文書用の一覧（作り手の組織名つき）。"""
    return [{"org": org, **row} for org, row in WHITELIST.items()]
