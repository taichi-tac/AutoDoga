# video-style-kit — `/video-create` Skill

> 日本語ナレーション音声を、ベレー帽アザラシのアバター付き解説動画に変換する Claude Code Skill。
> **Anthropic API キー不要** — editorial は Claude Code の中で完結します。

## 30 秒インストール

```bash
git clone https://github.com/taichi-tac/AutoDoga.git ~/AutoDoga
cd ~/AutoDoga/video-style-kit
bash install.sh
```

セットアップ後、**Claude Code を一度再起動**してから：

```
/video-create ~/Downloads/narration.mp3
```

## 事前に必要なもの

| 必須 | 内容 | 入手方法 |
|---|---|---|
| Claude Code | 実行環境 | https://claude.com/claude-code |
| Python 3.11+ | venv 構築 | `brew install python@3.11` |
| ffmpeg | 動画合成 | `brew install ffmpeg`（install.sh が自動で入れる） |
| Node 22+ | HyperFrames | `brew install node` |

**API キーは不要** — editorial 工程は Claude Code 自身が担当します。

## 何が起きるか

```
入力: narration.mp3
  ↓ [Whisper / kotoba-whisper] 日本語文字起こし → transcript.json
  ↓ [Claude Code agent] editorial（scene_track / emphasis / avatar_hints 決定）→ edit_plan.json
  ↓ [HyperFrames] HTML テンプレ → Headless Chrome → ffmpeg
出力: out/output.mp4 （1920×1080 / 30fps、アバター付き解説動画）
```

3 分のナレーションで約 3 分のレンダリング時間（M2 MacBook Air 16GB）。

## アバター

`avatar/parts_v3/` に同梱済み（再書き出し不要）：
- ベレー帽アザラシキャラクター
- 体は静止 1 枚、頭は scene 境界で表情切替、目だけ 4.6 秒周期でまばたき
- 目レイヤー分離設計（`*_head.png` + `eyes_open.png` + `eyes_closed.png`）

別キャラ：

```bash
~/AutoDoga/video-style-kit/bin/vsk video input.mp3 \
    --avatar ~/path/to/your_avatar_dir \
    --transcript out/transcript.json \
    --plan out/edit_plan.json \
    --output ./out
```

## 手動実行（Skill 経由でなく直接）

3 ステップで実行：

```bash
# Step 1: Whisper（API キー不要）
bin/vsk transcribe input.mp3 -o out/transcript.json

# Step 2: 人間 or Claude が out/edit_plan.json を作る
# （SKILL.md の Step 2 スキーマ参照）

# Step 3: レンダリング（API キー不要）
bin/vsk video input.mp3 \
    --transcript out/transcript.json \
    --plan out/edit_plan.json \
    --output ./out
```

## トラブルシュート

```bash
bin/vsk doctor    # 依存チェック
```

| エラー | 原因 | 対処 |
|---|---|---|
| `vsk: command not found` | Skill 未登録 | `bash install.sh` を再実行 |
| `node not found` | Node 未インストール | `brew install node` |
| `ffmpeg not found` | ffmpeg 未インストール | `brew install ffmpeg` |
| まばたきしない | parts_v3 未バンドル | `ls avatar/parts_v3/eyes_*.png` で確認 |

## ライセンス

- スキル本体: **MIT**
- アバター画像: 社内利用のみ
- 詳細は `credits.txt` 参照
