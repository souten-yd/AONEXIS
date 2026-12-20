"""導入できるスキルの一覧。

スキルは OpenCode が読む手順書である（`<dir>/SKILL.md`）。何を作るかではなく
「作る前に何を決めておくか」を書いたもので、たとえば画像なら主題・構図・配色・
安全領域を先に決めてから生成へ渡す、という順番を持たせる。指示が通ったのに
欲しい見た目にならない、という失敗はたいていここを飛ばしたときに起きる。

同梱するものと、外から取ってくるものがある。同梱するものは ControlDeck の
生成機能（media.* / sonic.* の MCP ツール）をそのまま実行先にしているので、
導入すれば動く。外から取ってくるものは、その手順が前提にしている実行環境が
別にあるかどうかで使えるかが決まるので、`requires` に書いて画面へ出す。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class ExecutionRequirement:
    addon_id: str
    tool_ids: tuple[str, ...]
    capability_path: str
    capability: str
    schema_version: str
    # capability_path が空なら、Add-on の健全性の問い合わせはせず、有効で使える contribution が揃っているかだけを見る
    executor_ids: tuple[str, ...] = ()      # workflow_executors の contribution（例: sonic.voice.cast）


@dataclass(frozen=True)
class SkillEntry:
    id: str
    name: str
    summary: str
    version: str
    source: str                      # "bundled" | "git" | "folder"（手元のフォルダ。段 3）
    # git のとき。ref は必ず固定する。動く先を指すと、同じ導入操作が別物を持ってくる。
    repository: str = ""
    ref: str = ""
    # git のとき、取り出す部分。丸ごと置くと、その repo の設定や plugin まで
    # 読み込ませることになる。
    subpaths: tuple[str, ...] = ()
    # 使うために別途要るもの。無くても導入はできるが、画面に注意として出す。
    requires: str = ""
    license: str = ""
    adapter: str = ""
    execution: ExecutionRequirement | None = None
    # 利用者が足したもの（段 3）。state.json の custom に持つ。目録（このファイル）には無い。
    custom: bool = False
    # 管理領域に置く部品（skills/assets.py の SPECS の名前）と、それを足した「箱へ渡す見え方」の種類（skills/views.py）
    assets: tuple[str, ...] = ()
    overlay: str = ""
    # folder のとき、取り込み元の絶対パス（Files の許可ルートの中）
    origin_path: str = ""


def _bundled_root() -> Path:
    return Path(__file__).parent / "bundled"


BUNDLED = (
    SkillEntry(
        id="controldeck-image",
        name="画像制作",
        summary="用途から画面寸法・構図・安全領域を先に決めて、MediaForge へ渡す手順。",
        version="1.0.0",
        source="bundled",
        license="MIT",
    ),
    SkillEntry(
        id="controldeck-pixel-art",
        name="ドット絵・アニメ素材",
        summary="サイズ・パレット・向き・出力を決めて media.sprite.*（生成・アニメ・VFX・後処理）へ渡す手順。1 枚絵は controldeck-image。",
        version="1.0.0",
        source="bundled",
        license="MIT",
    ),
    SkillEntry(
        id="controldeck-addon-development",
        name="Add-on 開発",
        summary="AONEXIS Add-on の契約・安全境界・UI 規約と、実画面で確かめてから完成とする手順。",
        version="1.0.0",
        source="bundled",
        license="MIT",
    ),
    SkillEntry(
        id="controldeck-development",
        name="開発の作業場",
        summary="読む順・手本探し・守ること・完了の条件（./deck.sh dev-check）・報告の型。間違いの少ない開発の進め方。",
        version="1.0.0",
        source="bundled",
        license="MIT",
    ),
    SkillEntry(
        id="controldeck-ops",
        name="本番の復旧",
        summary="本番が動かない・更新後に壊れたときの順番（状態→ログ→前の版へ戻す→直した版を入れる→再起動は原因の後）と、してはいけないこと。",
        version="1.0.0",
        source="bundled",
        license="MIT",
    ),
    SkillEntry(
        id="controldeck-sound-effects",
        name="効果音制作",
        summary="音源・素材感・空間・長さを組み立ててから SonicForge へ渡す手順。",
        version="1.0.0",
        source="bundled",
        license="MIT",
    ),
    SkillEntry(
        id="controldeck-music",
        name="音楽制作",
        summary="使用場面・曲調・BPM・展開・ループ条件を決めてから SonicForge へ渡す手順。",
        version="1.0.0",
        source="bundled",
        license="MIT",
    ),
    SkillEntry(
        id="controldeck-cast-voice",
        name="キャラクターの声づくり",
        summary="人物の設定と台詞を書き、取り込み→声の依頼→利用者が画面で聴いて採用→全台詞を作る手順。Irodori の注意つき。",
        version="1.0.0",
        source="bundled",
        requires="SonicForge（声）が入っていて有効で動いていること。立ち絵も作るなら MediaForge。無い環境ではスキルは使えない扱いになります（設定の機能から入れてください）。",
        license="MIT",
        execution=ExecutionRequirement(
            addon_id="sonic-forge",
            tool_ids=("sonic.voice.create", "sonic.voice.list", "sonic.transcribe"),
            capability_path="", capability="", schema_version="",
            executor_ids=("sonic.voice.cast",),
        ),
    ),
    SkillEntry(
        id="controldeck-3d-scene",
        name="3D シーン制作",
        summary="用途・寸法・ポリゴン数・材質・書き出し形式を決めて、3D Studio へ渡す手順。",
        version="1.0.0",
        source="bundled",
        license="MIT",
    ),
)


EXTERNAL = (
    SkillEntry(
        id="blender-skills",
        name="Blender Skills",
        summary="94種の制作知識を保持し、ControlDeck対応の blender-director で3D制作を実行。実行範囲は型付き7操作・画像材質・GLB書き出し。",
        version="2026.07.10-cd1",
        source="git",
        repository="https://github.com/arjun988/blender-skills",
        ref="8f778d2405a214b508d4c7d80742be8e43acdd52",
        # references は skills の中にある（SKILL.md が ../references/ で参照する）。
        subpaths=(".claude/skills",),
        requires=(
            "MediaForgeとそのBlender基本環境、利用者のAdd-on実行権限。Blender GUIの常駐やBlenderMCPは不要。"
            "任意Python・リギング・シミュレーション等は未対応。上流94種を全操作対応として公開しません。"
        ),
        license="MIT",
        adapter="mediaforge-blender",
        execution=ExecutionRequirement(
            addon_id="media-forge",
            tool_ids=("media.capabilities", "media.scene.create", "media.scene.edit", "media.scene.snapshot",
                      "media.scene.material", "media.scene.export", "media.job.status", "media.job.cancel"),
            capability_path="/api/v1/capabilities",
            capability="3d.scene_recipe",
            schema_version="media-forge.scene-recipe@1",
        ),
    ),
)


# Papercraft（設計書 3 章。commit は 2026-12-02 に GitHub の API で確かめた固定）。導入は利用者が画面で押す。
# three.js は管理領域へ版固定で置き（skills/assets.py）、渡すときに雛形の読み込み先を置き場へ向ける（skills/views.py。段 5）。
EXTERNAL = EXTERNAL + (
    SkillEntry(
        id="papercraft",
        name="Papercraft",
        summary="ゲーム・動く場面・Web ページ・動画を「飛び出す絵本の紙細工」の見た目で作る手順（three.js か Canvas/SVG/CSS）。",
        version="0.7.0",
        source="git",
        repository="https://github.com/xikhar/papercraft",
        ref="30e9aaff8aa244e2237f3ea8921952dcd2e8cda8",
        subpaths=("skills/papercraft",),
        requires="台本（capture.py など）には Python・Playwright・Pillow・numpy・Chrome・ffmpeg が要ります（担い手の環境に無ければ使えません）。three.js は管理領域に版固定で置いたものを渡します（外へは読みに行きません）。",
        license="MIT",
        assets=("three",),
        overlay="papercraft-offline",
    ),
)


ALL: tuple[SkillEntry, ...] = BUNDLED + EXTERNAL
BY_ID = {entry.id: entry for entry in ALL}


def bundled_source(skill_id: str) -> Path:
    return _bundled_root() / skill_id
