# video-style-kit — `/video-create` Skill + タイムラインエディタ

> 日本語ナレーション音声を、アバター付き解説動画に変換するツール。
> **Anthropic API キー不要** — editorial は Claude Code / Claude CLI サブスクの中で完結します。
> Claude Code から `/video-create` で使うか、ブラウザで動くタイムラインエディタ (webapp) で使うかを選べます。

## 30 秒インストール

```bash
git clone https://github.com/taichi-tac/AutoDoga.git ~/AutoDoga
cd ~/AutoDoga/video-style-kit
bash install.sh
```

`install.sh` が Python / ffmpeg / Node / `claude` CLI を確認し、`.venv` を作って依存を入れます
（CLI スキルと webapp 両方に必要なものを一括インストール）。

## 初回のみ: キャラクターを作る

**アバター素材はリポジトリに同梱されていません**（ライセンス上の理由 — 各自で用意します）。
セットアップ後、一番最初にやることはキャラクター作成です:

```bash
./.venv/bin/python -m webapp.app
```

ブラウザが自動で開くので、**①キャラ作成 → ②背景作成** タブに沿って進めてください。
Codex / ChatGPT / Sora などの画像生成ツールで 6 枚のレイヤー画像を作り、アップロードするだけです。
（CLI だけで作りたい場合は `bin/vsk character-prompts` でプロンプトを自動生成できます — 詳細は `SKILL.md`）

アバターが `avatar/<キャラ名>/` にできたら準備完了です。

## 使い方は 2 通り

### ① Claude Code から `/video-create`（ターミナル派向け）

```
/video-create ~/Downloads/narration.mp3
```

Whisper 文字起こし → Claude Code が editorial（構成案）を作成 → レンダリング、まで全自動。
**Claude Code を一度再起動**してから使ってください。

### ② ブラウザのタイムラインエディタ（GUI で微調整したい人向け）

```bash
./.venv/bin/python -m webapp.app
```

`http://localhost:7860` が自動で開きます。5 つのタブで完結:

| タブ | できること |
|---|---|
| ①キャラ作成 / ②背景作成 | アバターと部屋背景を作る（初回のみ） |
| ③動画生成 | 音声から動画を自動生成（Claude CLI か OpenAI で editorial） |
| ④ライブラリ | 作ったキャラ・生成済み動画の一覧 |
| ⑤タイムライン編集 | 字幕・イラスト・❌⭕💡❓スタンプ・アバターの位置や時刻をドラッグで調整、BGMの音量調整・試聴、修正内容を反映して再生成 |

③で生成が終わると自動で⑤が開き、そのまま微調整できます。

## 事前に必要なもの

| 必須 | 内容 | 入手方法 |
|---|---|---|
| Claude Code | `/video-create` の実行環境（webapp のみなら無くても可） | https://claude.com/claude-code |
| Python 3.11+ | venv 構築 | `install.sh` が自動検出（3.13→3.12→3.11 の順で確認） |
| ffmpeg | 動画・音声合成 | `brew install ffmpeg`（install.sh が自動で入れる） |
| Node 22+ | HyperFrames（レンダリング本体） | `brew install node`（install.sh が自動で入れる） |
| `claude` CLI | webapp の「Claude CLI」editorial モード（OpenAI モードなら不要） | Claude Code に付属 |

**Anthropic / OpenAI の API キーは不要**（`/video-create` も webapp の Claude CLI モードも、
Claude のサブスク内で完結します。webapp で OpenAI モードを使う場合のみ OpenAI API キーが必要）。

## 何が起きるか

```
入力: narration.mp3
  ↓ [Whisper] 日本語文字起こし → transcript.json
  ↓ [Claude / GPT-4o] editorial（scene_track / emphasis / avatar_hints 決定）→ edit_plan.json
  ↓ [HyperFrames] HTML テンプレ → Headless Chrome → ffmpeg
出力: output.mp4（1920×1080 / 30fps、アバター付き解説動画）
```

3 分のナレーションで約 3〜5 分のレンダリング時間（M2 MacBook Air 16GB 目安）。

## 別のアバターを使う（CLI）

```bash
~/AutoDoga/video-style-kit/bin/vsk video input.mp3 \
    --avatar ~/path/to/your_avatar_dir \
    --transcript out/transcript.json \
    --plan out/edit_plan.json \
    --output ./out
```

## 手動実行（Skill 経由でなく直接、CLI のみ）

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
| `.venv` 作成で `ensurepip`/`pyexpat` エラー | システムの `python3` が壊れている(稀に `brew upgrade` 後に発生) | `brew install python@3.12` などで別バージョンを入れて `bash install.sh` 再実行(自動でフォールバックします) |
| `node not found` | Node 未インストール | `brew install node` |
| `ffmpeg not found` | ffmpeg 未インストール | `brew install ffmpeg` |
| まばたきしない | アバターの目レイヤーが無い | `ls avatar/<キャラ名>/eyes_*.png` で確認 |
| webapp が `gradio`/`openai` で ImportError | `[webapp]` extra 未インストール | `./.venv/bin/pip install -e ".[webapp]"` |
| BGM/効果音が鳴らない | `assets/library/se/` に音声ファイルが無い（ライセンス上同梱していない） | SKILL.md「配布時の準備」参照 |

## ライセンス

- スキル本体: **MIT**
- アバター画像: 各自が用意したものを利用（リポジトリには同梱していません）
- 詳細は `credits.txt` 参照
