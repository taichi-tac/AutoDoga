---
name: video-style-kit
description: 日本語の解説動画を「ジャンルプリセット」で自動編集する Claude Code Skill。文字起こし・無音カット・テロップ焼き込み・SE/BGM 合成・60秒ショート候補生成までを 1 コマンドで実行する。トリガー語：「動画編集して」「テロップつけて」「ショート作って」「動画スタイル」など。
license: MIT
version: 0.1.0
---

# video-style-kit

Claude Code から自然言語で呼び出せる、ローカル動画編集スキルです。

## 何ができるか

入力: 1 本の動画ファイル（.mp4 / .mov）
出力:
- `output.mp4` — テロップ焼き込み・無音カット済の本編
- `shorts/short_01.mp4`〜`short_03.mp4` — 60 秒ショート候補 3 本（理由付き）
- `edit_plan.json` — 編集の全判断を記録した透明な計画ファイル

## いつ起動するか（Claude Code の判定基準）

ユーザーが次のような発話をしたとき、このスキルを使ってください：

- 「この動画を編集して」「動画スタイルで仕上げて」
- 「テロップつけて」「字幕入れて」
- 「ショート動画作って」「切り抜き作って」
- 「ビジネス解説風に編集して」
- 動画ファイル (.mp4/.mov) のパスとともに編集依頼があったとき

## 使い方

### Claude Code から（推奨）

```
> ~/Videos/interview.mp4 をビジネス解説プリセットで編集して
```

Claude Code は以下を実行します：

1. `video-style-kit` CLI が依存環境を満たすか確認
2. プリセット名（business-explainer 等）をユーザーに確認
3. `python -m video_style_kit run <input> --preset business-explainer` を起動
4. 出力ファイルパスとログをユーザーに提示
5. ショート候補 3 本の選定理由を提示

### コマンドラインから

```bash
# 本編編集
python -m video_style_kit run input.mp4 --preset business-explainer

# ショート候補のみ抽出
python -m video_style_kit shorts input.mp4 --count 3

# 利用可能なプリセット一覧
python -m video_style_kit presets
```

## ジャンルプリセット

| プリセット | 想定ジャンル |
|------------|--------------|
| business-explainer | YouTube運用解説・自己啓発・ビジネス系（高密度テロップ、キーワード黄色強調） |
| education | 教育・講義系（章立て字幕、ゆっくり目のカット） |
| gaming-reaction | ゲーム実況・リアクション（速いカット、大字幕） |
| cooking | 料理・工程系（工程番号字幕） |
| podcast-video | ポッドキャスト動画化（最小編集、話者名字幕） |

ユーザー定義プリセットは `~/.config/video-style-kit/presets/*.json` に置けば自動で読み込まれます。

## 編集の判断はどこで行われるか（透明性）

このスキルは「LLM がブラックボックスで編集する」のではなく、**判断を `edit_plan.json` に記録した上で ffmpeg がレンダリングする** 2段階方式です。

```
input.mp4
  ↓ [Whisper] 文字起こし (transcript.json)
  ↓ [auto-editor] 無音・冗長カット (cuts.json)
  ↓ [Claude API] 編集判断 (edit_plan.json)
       - 強調語の抽出
       - セクション分割
       - ショート候補3本＋理由
       - SE/BGM 配置タイミング
  ↓ [ASS subtitles] テロップ生成
  ↓ [ffmpeg] 合成
  ↓ output.mp4 + edit_plan.json
```

`edit_plan.json` は人間が直接編集してから再レンダリングできます：

```bash
python -m video_style_kit render --plan edit_plan.json --input input.mp4
```

## 依存

- Python 3.11+
- ffmpeg 6.0+（`brew install ffmpeg`）
- faster-whisper（`pip install faster-whisper`）
- auto-editor（`pip install auto-editor`）
- anthropic SDK（`pip install anthropic`）
- ANTHROPIC_API_KEY 環境変数（または Claude Code セッション内呼出し）

`install.sh` で一括インストールできます。

## ライセンスと素材

- スキル本体: MIT
- 同梱 SE: [OtoLogic](https://otologic.jp/) — CC BY 4.0
- 同梱 BGM: [甘茶の音楽工房](https://amachamusic.chagasi.com/) — 要クレジット
- 同梱フォント: 源ノ角ゴシック — SIL Open Font License

詳細は `credits.txt` 参照。

## 制限事項

- 完全自動で「人気動画化」する魔法ではありません。LLM は候補を出し、ルールが最終決定します
- 30 分以上の素材は M2 MacBook Air 16GB だと文字起こし工程が長時間化します
- 効果音ラボの SE は再配布不可のため同梱していません。必要ならランタイム取得オプションを有効にしてください
- 「特定 YouTuber 風」の名前は意図的に避けています。ジャンル特性で命名しています
