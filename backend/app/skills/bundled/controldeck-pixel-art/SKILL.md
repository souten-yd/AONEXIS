---
name: controldeck-pixel-art
description: Use when making 2D pixel-art game assets with AONEXIS MediaForge — sprites, 4/8-direction characters, walk/attack animations, spell/fire/explosion effects, sprite sheets, GIF/APNG, RGB565 for M5Stack. Triggers on "pixel art", "sprite sheet", "ドット絵", "スプライト", "アニメーション", "爆発", "エフェクト", "RGB565". For a single non-pixel image (background, title art, portrait) use controldeck-image instead.
license: MIT
metadata:
  author: AONEXIS
  version: "1.0.0"
  upstream: "knowledge adapted from with-pebbly/aseprite-ai-artist cd1bd2fa (MIT, Copyright (c) 2026 with-pebbly) and skulitom/Pixelbolt 60c5083 (MIT)"
---

# 2D ドット絵・アニメ素材

実行先は `media.sprite.*`（MediaForge）。GPU を使うのは `generate` と、動作が `walk|run|attack|hit|die|explode|custom` の `animate` だけ。後処理・`vfx`・手続き型の `animate` は CPU。Aseprite は使わない。
**ここに書いてある道具と引数だけが使える。無い操作を書かない。** 契約の正は MediaForge の `docs/design-game-asset-authoring.md` §8.3、例は `docs/game2d-howto.md`。

**画像スキルとの使い分け**: ドット絵・スプライト・アニメ・エフェクトはこのスキル（`media.sprite.*`）。背景・タイトル絵・立ち絵・アイコンなど 1 枚絵は `controldeck-image`（`media.generate`）。同じ素材を両方で作らない。

## 道具を選ぶ

| やりたいこと | 道具 | GPU |
|---|---|---|
| 爆発・火・煙・水・魔法・雷・氷・回復などの**エフェクト** | `media.sprite.vfx` | 不要 |
| キャラ・物を**文から作る**（`kind=sprite` 1 体、`kind=turnaround` 4/8 方向） | `media.sprite.generate` | 要 |
| できた 1 体を**動かす** | `media.sprite.animate` | `idle bob bounce breathe shake flash` は不要、他は要 |
| 手元の画像（複数ならアニメのコマ）を**ドット絵に整える** | `media.sprite.postprocess` | 不要 |

迷ったら: エフェクトは必ず `vfx`。人や生き物は `generate`→`animate`。**VFX を画像モデルで作り直さない**。先に `{"list": true, "find": "explosion"}` で preset を探す。

## 呼ぶ前に決めること（順番どおり）

1. **用途と大きさ**（`sprite.size`）。下の表。
2. **パレット**（`sprite.palette`: `pico8`・`gameboy`・`["#rrggbb", ...]`）。同じ世界の全素材・アニメの全コマで同じものにする。
3. **向き**。2D 横スクロールは 1 方向（`sprite`）＋左右反転で足りる。`turnaround` は `directions` 4 または 8。
4. **出力**（`outputs`）。エンジンへ渡す＝`sheet`（PNG＋Aseprite 互換 JSON）、確認・共有＝`gif`/`apng`、M5Stack 等＝`rgb565`（透明は 0xF81F）。既定は静止 `png`、アニメ `sheet`+`gif`。

| 素材 | `size`（px） | 色数 |
|---|---|---|
| アイテム・アイコン | 16 / 24 | 8〜16 |
| 小さい敵・NPC | 24 / 32 | 8〜16 |
| 主人公・普通の敵 | 32 / 48 | 12〜24 |
| 大型の敵・ボス | 64 / 96 / 128 | 16〜32 |
| エフェクト | 32〜96 | 5〜12（暗→明の 1 本のランプ） |

陰影は 3〜5 段。影は寒色寄り・光は暖色寄りに色相をずらし、最暗は黒でなく暗い有彩色。近い色を重ねない。

## 呼び方の流れ

1. キャラ: `media.sprite.generate {"prompt": "青い鎧の小さな騎士", "name": "knight", "sprite": {"size": 32, "palette": "pico8", "outline": "auto"}}`。返事の `asset_ids[0]`（整えた PNG）と `source_asset_id`（元の大きな画像）。prompt は「何が・どの向きで・どんな色か」だけ。「ドット絵風」を重ねない。**見てから**動かす。
2. 動かす: `media.sprite.animate {"base_asset_id": "<source_asset_id>", "action": "walk", "frames": 4, "name": "knight_walk", "sprite": {"size": 32, "palette": "pico8"}}`。基準が 256px 未満だと 422 `base_too_small`。`idle|bob|bounce|breathe|shake|flash` は手続き型（`method=procedural`・色が増えない）、他は 1 コマずつ編集（`method=keyframes`）。コマ数の目安: idle 2〜4、walk 4 または 6〜8（偶数・ループ）、attack 3〜6、die 4〜6。`animation.align: "foot"` で足元をそろえる。
3. エフェクト: `media.sprite.vfx {"list": true, "find": "explosion"}` → `media.sprite.vfx {"preset": "fire-explosion", "size": [64,64], "frames": 8, "name": "boom", "outputs": ["sheet","gif"]}`。寸法を変えると切り取られるので返事の警告を読む。近い preset が無いときだけ `source`（Pixelbolt の JSON。`preset` と排他）を書く。`sprite` を渡すと他素材とパレット・大きさをそろえられる。Node が無いと 503 `vfx_runtime_missing`。
4. 外から来た絵: `media.sprite.postprocess {"asset_ids": ["asset_..."], "name": "hero", "sprite": {"size": 32, "palette": "pico8"}}`。
5. プロジェクトへ置く: `media.pack`。

## 品質の確かめ方

主の PNG を**必ず目で見る**（機械の合格は良い絵を意味しない）。返事の `report.warnings` と `checks[]`:

- 半透明の画素・孤立画素が多い → `sprite.colors` を減らす／`outline` を足す
- ループの継ぎ目・色のぶれ・足元のずれ → `seed` を変える、`frames` を増やす、`animation.align` を見直す
- 1 倍で主題が読めない → 大きさを上げるか細部を減らす（1 倍と 1 色のシルエットで確かめる）
- 単発のエフェクトは最後のコマが空か。ループは最終→先頭が滑らかか
- 422 の `code`（`unknown_palette`・`frame_size_mismatch`・`too_many_frames` など）は引数を直す。同じ呼び出しを繰り返さない

## してはいけないこと

- AONEXIS の外へ画像・プロンプトを送らない（MediaForge はローカルだけで動く）。
- 生成のたびにモデルを選ばせない（`model_id` は既定のまま）。
- `vfx` で作れる物を `generate` で作らない。
- パレット・格子を素材ごとにばらばらにしない。
- 未対応（動画モデル・Pixel Art LoRA・タイル・自動の見た目評価）を約束しない。
