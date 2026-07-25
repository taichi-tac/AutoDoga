# Video-Style-Kit Web App

ローカルブラウザで動く動画エディタ。**サブスクリプション内で完結** を基本に設計。

## 起動

`bash install.sh`(リポジトリルート)を実行済みなら `gradio`/`openai` は
`[webapp]` extra として自動インストールされています。まだの場合のみ:

```bash
./.venv/bin/pip install -e ".[webapp]"
```

```bash
# 起動
./.venv/bin/python -m webapp.app
```

→ ブラウザが `http://localhost:7860` を自動で開きます。

## 4 タブ構成

### ① キャラ作成

**手動モード (推奨)**:
1. キャラ名 + 説明を入力 → 「6 プロンプトを生成」
2. 生成された 6 プロンプトを Codex / ChatGPT / Sora / Nano Banana などに順番に貼る
3. 生成された 6 枚を同じ順番でアップロード → 「保存」

**自動モード**: OpenAI gpt-image-1 で 6 枚一括生成 (~$1.10)

### ② 背景作成

キャラフォルダに背景アセット 2 枚 (`background.png` = 部屋のみ、`whiteboard.png` = ホワイトボード単体・透過背景) を追加。手動/自動モードあり。ホワイトボードは合成時に固定座標で重ねるので位置ズレしない。

### ③ 動画生成

音声 → 文字起こし → 編集プラン → レンダー。編集プランの生成方式は 3 択:

- **Claude CLI (サブスク)** — `claude -p` を subprocess で呼び出し、SKILL を実行。追加コストなし
- **既存 edit_plan.json をアップロード** — 別途 Claude Code などで作った plan を投入
- **OpenAI API (GPT-4o、有料)** — 完全自動化したい場合

### ④ ライブラリ

生成済みキャラ + 動画の一覧。

## 前提

- Python 3.11+ (venv 済み)
- `ffmpeg` インストール済み
- `claude` CLI インストール済み + `claude login` 完了 (Claude CLI モード時のみ)
- OpenAI API キー (OpenAI モード時のみ)

## コスト目安

| 用途 | Claude CLI (サブスク) | OpenAI API |
|---|---|---|
| Editorial (100s 動画) | ⭕ 無料 | ~$0.10 |
| キャラ 6 枚 | ⭕ 手動でサブスク活用 | ~$1.10 |
| 背景 2 枚 | ⭕ 手動でサブスク活用 | ~$0.40 |
| **合計** | **⭕ 実質無料** | ~$1.60/1 動画 |

## 出力

- キャラ + 背景: `avatar/parts_<キャラ名>/`
- 動画: `webapp_out/<音声ファイル名>/output.mp4`
