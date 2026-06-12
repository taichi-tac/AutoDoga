# video-style-kit

> Claude Code から自然言語で操作できる、透明で再現可能な日本語動画編集スキル。

OpusClip / Vizard / CapCut のような SaaS ではなく、**ローカルで動き、編集判断が `edit_plan.json` で確認できる** ことを優先しています。

## 30 秒インストール

```bash
git clone https://github.com/taichi-tac/video-style-kit.git
cd video-style-kit
bash install.sh
```

## 最小実行例

```bash
python -m video_style_kit run ~/Videos/lecture.mp4 \
    --preset business-explainer \
    --output ./out/
```

出力：
- `out/output.mp4` — 編集済み本編
- `out/shorts/short_01.mp4`〜`short_03.mp4` — ショート候補
- `out/edit_plan.json` — 編集計画（人間が編集して再レンダリング可）

## Claude Code から使う

```
> ~/Videos/lecture.mp4 をビジネス解説プリセットで編集して
```

詳細は `SKILL.md`。

## Claude editorial（任意）

`ANTHROPIC_API_KEY` を設定すると、editorial pass が Claude (Opus 4.7) に切り替わり、
強調語選び・セクション分割・ショート候補選定の質が上がります。

```bash
video-style-kit setup        # 対話的にキーを ~/.zshrc に保存（chmod 600）
video-style-kit doctor       # 状態確認
```

キーがない場合は **rule-based heuristic で必ず動きます**。fallback 設計なのでスキル
配布先のユーザーが自分のキーを持っていなくてもパイプラインは止まりません。

## 特徴

| 特徴 | このスキル | OpusClip / Vizard / CapCut |
|------|-----------|---------------------------|
| 編集判断の可視化 | ✅ JSON で全記録 | ❌ ブラックボックス |
| ローカル動作 | ✅ クラウド送信なし | ❌ アップロード必須 |
| Git 管理 | ✅ プリセットも `edit_plan` も Git | ❌ |
| 価格 | 無料 OSS | 月額課金 |
| 日本語特化 | ✅ kotoba-whisper, 源ノ角ゴシック | △ 多言語汎用 |
| 完全自動度 | △ 人間確認前提 | ✅ ワンクリック |

## 開発状況

このリポジトリは MVP（M1）段階です。

**M1 完了**:
- 文字起こし（faster-whisper / kotoba-whisper-v2.0）
- 無音カット（auto-editor）
- Claude API による編集判断 JSON 生成
- ASS 字幕焼き込み（libass + 源ノ角ゴシック）
- ffmpeg 合成（SE + BGM + sidechaincompress + loudnorm -14 LUFS）
- 60 秒ショート候補 3 本生成
- business-explainer プリセット

**ロードマップ**:
- M2: 教育・ゲーム・料理・ポッドキャスト プリセット追加
- M3: Style Extraction Assistant（参考動画からプリセット候補抽出）
- M4: Remotion 統合（高品質キネティックタイポグラフィ）
- M5: FCPXML / Premiere XML 出力

## ライセンス

スキル本体: **MIT**
同梱素材は `credits.txt` を参照。
