---
name: video-create
description: 日本語ナレーション音声 (.mp3 / .wav / .m4a) からアバター付きの解説動画を生成する Claude Code Skill。Claude Code 自身が editorial を担当するので Anthropic API キー不要。トリガー語：「動画を作って」「ナレーションから動画」「/video-create」など。
license: MIT
version: 0.3.0
---

# video-create

ナレーション音声を 1 コマンドでアバター付き解説動画にする Skill です。
**Anthropic API キーは不要** — editorial は Claude Code の中で完結します。

## 何ができるか

入力: ナレーション音声 1 本 (`.mp3` / `.wav` / `.m4a` / `.mp4` の audio track)
出力: `output.mp4` — アバター（ベレー帽アザラシ）が右側に立ち、字幕が画面下、スライドが画面中央に表示される 1920×1080 / 30fps の解説動画

## いつ起動するか

- 「/video-create <音声ファイル>」のスラッシュコマンド
- 「この音声を動画にして」「ナレーションから動画作って」
- 「解説動画作って」「アザラシ動画作って」
- 音声ファイル (.mp3 / .wav / .m4a) のパスとともに動画化依頼があったとき

## 実行手順（Claude Code が必ず守る順序）

### Step 1 — Whisper で文字起こし（API キー不要）

```bash
/Users/user/Documents/Cursor/AutoDoga/video-style-kit/bin/vsk transcribe \
    "<入力音声のフルパス>" \
    -o ./out/transcript.json
```

**もし音声テーマが事前に分かっている場合**（ユーザーが「コピーライティング系」「営業ノウハウ系」等と教えてくれた場合）は、`--vocab` で専門用語を先渡しすると Whisper の誤字が大幅に減る:

```bash
/Users/user/Documents/Cursor/AutoDoga/video-style-kit/bin/vsk transcribe \
    "<入力音声のフルパス>" \
    -o ./out/transcript.json \
    --vocab "コピーライティング,セールスレター,認知バイアス,ペルソナ設計"
```

（Whisper に「この動画では次の用語が出てきます: …」というヒントを注入する。専門用語 5〜15 個程度が効果的。）

### Step 2 — Claude が transcript の明白な誤字を訂正する

Whisper (faster-whisper) は日本語のカタカナ専門用語・訓読み漢字・数値表記でよく誤認識する。**edit_plan を書く前に必ず** 以下の観点で全 segment を読み、明らかにおかしい表記を訂正して `out/transcript.corrected.json` として保存する。

**訂正の判断基準**（自信がある場合のみ書き換える）：
- カタカナ専門用語の誤り: `コピーライキング` → `コピーライティング`、`セールスレーター` → `セールスレター`
- 訓読み漢字の同音・類似音誤り: `ミキ` → `幹`、`農科学` → `脳科学`、`土買った/土勝った` → `培った`
- 音は近いが意味不明な語: `密疑` → `秘密`、`雑説` → `挫折`、`量算` → `量産`、`完全飲食` → `完全再現`、`大敵業` → `大手企業`、`地元を離れて状況して` → `地元を離れて上京して`
- 単語の脱字: `売り上げ提名` → `売り上げ低迷`、`買いやさる` → `買い漁る`
- 数値表記の揺れ: `４５００` → `4500`、`いちおくえん` → `1億円`

**red-flag チェックリスト**（読みながら探すサイン）:
1. **意味の通らない熟語**: 「密疑」「雑説」「量算」「完全飲食」など、辞書に載っていない造語っぽいもの
2. **文脈と噛み合わないカタカナ語**: 前後で「ライティング」の話をしているのに「コピーライキング」
3. **文法的におかしい活用**: 「土買った/土勝った」（連用形+動詞終止形の変な連結）
4. **前後で表記が違う同じ用語**: 「セールスレーター」と「セールスレター」の混在

**訂正しないもの**：
- 話者の口癖・方言 (「〜っす」「〜だべ」など)
- 意味は通っているが表現が違うだけの語
- タイムスタンプ (絶対に触らない)
- 全体の segment 数・構造 (追加・削除しない)

**訂正例**（今回の 1-01.mp3 で実際に検出された 15 箇所）:
```
コピーライキング → コピーライティング
セールスレーター → セールスレター
土勝った → 培った
売り上げ提名 → 売り上げ低迷
地元を離れて状況して → 地元を離れて上京して
詳細を販売 → 商材を販売
ミキ → 幹
密疑 → 秘密
雑説 → 挫折
完全飲食 → 完全再現
農科学 → 脳科学
収得 → 習得
量算 → 量産
買いやさる → 買い漁る
大敵業 → 大手企業
```

訂正手順：
1. `out/transcript.json` を Read で読む
2. 各 segment の `text` を検査し、上記基準に該当する誤字を修正
3. 修正がない segment はそのまま。ある segment のみ `text` を書き換える
4. `out/transcript.corrected.json` に Write（フォーマット・キーは元と完全に同じ）
5. 修正した箇所を conversation でユーザーに 3〜5 個の例を示して報告

なお、Whisper の word-level タイムスタンプは維持されるが、修正後の text と word 配列が食い違う可能性があるので、text だけ差し替えて word 配列は元のまま残すこと。字幕分割ロジックは word 配列の text 概念を text の再連結として使うので、多少のズレは吸収される。

### Step 3 — Claude が `edit_plan.json` を作る

`out/transcript.corrected.json` を Read で読み、以下の構造で `out/edit_plan.json` を書き出す：

```json
{
  "sections": [
    {"start": 0.0, "end": 45.2, "title": "導入", "summary": "..."}
  ],
  "emphasis": [
    {"start": 12.4, "end": 12.7, "word": "3倍", "color": "number", "reason": "..."}
  ],
  "se_cues": [],
  "zoom_punches": [],
  "shorts": [],
  "scene_track": [
    {"start": 0.0, "end": 6.0, "layout": "B",
     "slide": {"type": "title", "data": {"main": "今日のテーマ", "sub": "サブ見出し"}}},
    {"start": 6.0, "end": 22.0, "layout": "C",
     "slide": {"type": "number", "data": {"number": "80%", "caption": "が冒頭5秒で離脱"}}},
    {"start": 22.0, "end": 44.0, "layout": "D",
     "slide": {"type": "bullet", "data": {"heading": "3つのポイント",
                                          "items": ["顔", "数字", "矛盾するキーワード"]}}}
  ],
  "avatar_hints": [
    {"start": 0.0, "end": 6.0, "expression": "smile", "reason": "挨拶"},
    {"start": 22.0, "end": 23.5, "expression": "thinking", "reason": "問いかけ"}
  ],
  "broll_keywords": []
}
```

#### `emphasis.color` の使い分け（business-explainer プリセット）

- `keyword` (黄): 主題キーワード、抽象概念
- `number` (赤): 数値・統計・パーセント
- `callout` (シアン): 結論・主張・命令形

#### `scene_track.layout` の使い分け

- `A`: アバター中央、スライドなし（導入・締めくくり）
- `B`: スライド左、アバター右（タイトル提示）
- `C`: スライド左、アバター右（数値や見出し強調）
- `D`: スライド左、アバター右（箇条書き列挙）

#### `slide.type` と `data` のスキーマ

| type | data 必須キー |
|---|---|
| `title` | `main` (大見出し)、`sub` (任意) |
| `number` | `number` (例 "3倍")、`caption` (補足) |
| `bullet` | `heading`、`items` (3-5 個) |
| `quote` | `text`、`attribution` |
| `diagram` | `schema` (`compare` / `3step` / `pyramid` / `pie`)、`labels` |

#### `video_title` + `sections` — 右上バナー(常時表示)

参考チャンネル(『YouTubeの中の人』等)は画面右上に **動画タイトル (常時)** + **章タグ + 章タイトル (章単位で切替)** を配置します。視聴者が「今何の話をしているか」が常にわかる。

```json
{
  "video_title": "セールスコピー本質理論",
  "sections": [
    {"start": 0.0,   "end": 34.4,  "title": "衝撃の事実"},
    {"start": 34.4,  "end": 70.0,  "title": "気づきの瞬間"},
    ...
  ]
}
```

- **`video_title`**: 動画全体を通じて右上に表示 (12-24 文字目安)。テーマの短縮表現
- **`sections[].title`**: 章タイトル (6-14 文字目安)
- **`sections[].tag`**: 章タグ (未指定なら自動で `はじめに` / `解説①/②/③` / `まとめ` を割当)

各 section の start/end は `scene_track` とは独立で、視覚的なチャプター区切りとして機能します。narration の内容に基づき 3〜7 章程度に区切ってください。

#### `overlays` — 意味のあるフラットイラスト装飾

参考チャンネルは **カラフルなフラットイラスト** (人物・オブジェクト・シーン) を活用します。**Twemoji絵文字ではNG** — 意味のある視覚情報にならないため。

**目安**:
- **1 章に 2〜4 個**、それぞれ **5〜15 秒表示**
- narration の**具体的な事象**を可視化 (「毎日12時間パソコンに向かう」→ `illustration:continuous-learning`)
- `layout: A` の区間 (アバターだけの時間) と `layout: B` の title 区間 で使用
- スライド (layout C/D) にも重ねてOKだが、被らない位置に

`edit_plan.json` のトップレベル `overlays` フィールドに、絶対時刻付きの装飾要素を並べる:

```json
"overlays": [
  {"start": 19.0, "end": 22.0,
   "asset": "illustration:positive-attitude",
   "position": {"x": "18%", "y": "22%", "size": "32%",
                "caption": "まず安心してください"},
   "animation": "pop"},
  {"start": 22.5, "end": 25.5,
   "asset": "illustration:thought-process",
   "position": {"x": "18%", "y": "22%", "size": "32%",
                "caption": "結果が出なかった"},
   "animation": "fade"}
]
```

**利用可能なアセット** (`assets/library/manifest.json` に一覧):

- **`illustration:<name>` — unDraw フラットイラスト 46個 (推奨・第1候補)**
  - 例: `thought-process` (悩んでいる女性) / `learning` / `brainstorming` /
    `business-plan` / `success` / `goal` / `growing` / `revenue` /
    `savings` / `celebrating` / `programming` / `presentation` /
    `friendly-guy-avatar` / `worried-about-money` / `warning` /
    `youtube-tutorial` / `video-streaming` / `artificial-intelligence`
  - フルシーン系のカラフルフラットデザイン。**動画の核心的なコンセプトに使う**
- `pictogram:<name>` — Twemoji カラフルピクトグラム 70個 (絵文字風・補助的に)
  - 数値強調・簡単な感情反応など、**サブ的な装飾に限定**
  - 例: `thumbs-up` / `check-mark` / `warning` / `star` / `fire`
- `icon:<name>` — Material Symbols (シンプルアイコン 38個)
  - 情報アイコン用。`trending-up` / `verified` / `psychology` 等

**position の指定** (すべてスライド全体に対する %):
- `x`, `y`: 左上角の座標 (`"8%"` = 左端から画面幅の 8%)
- `size`: 幅 (`"18%"` = 画面幅の 18%)

**animation の種類**:
- `fade` (デフォルト): その場でフェードイン
- `slide-left` / `slide-right`: 横からスライドイン  
- `slide-up`: 下からスライドイン
- `pop`: 拡大 pop-in

**配置ルール (Claude Code が守る)**:

0. **必ず `caption` を付ける** — イラスト単体は抽象的で意味が伝わらない。必ず `position.caption` に 6〜15 文字の日本語ラベルを付け、そのシーンで narration が何を言っているかを一言で説明する。
   - ✅ `{"asset": "illustration:positive-attitude", "caption": "まず安心してください"}` — 見た瞬間に意味がわかる
   - ❌ `{"asset": "illustration:in-thought"}` — 抽象的で何を言いたいか不明
1. **1章あたり 2〜4 個**の overlay を配置。各 **5〜15 秒表示**
2. **意味重視** — narration が説明している具体的なシーン・行動・感情を可視化する (「毎日 12 時間パソコンに向かい」→ `illustration:programming`、「悩んでいた」→ `illustration:thought-process`)
3. **アセットの選択順序**:
   - まず `illustration:` を試す (フラットイラスト第1候補)
   - なければ `pictogram:` or `icon:` で補う
4. **位置** — アバター背景のホワイトボード内 (左〜中央 ~65% 幅) に配置:
   - `x: "12%" 〜 "18%"` (ホワイトボード左端は約 4%、部屋の装飾を避けて中央寄り)
   - `y: "18%" 〜 "24%"`
   - `size: "35%" 〜 "45%"` (イラストはしっかり大きく、視認性優先)
   - アバター（右側 25%）と重ならないよう `x + size < 65%` を目安に
5. **絵文字を並べるだけはNG** — 意味の無い装飾は視聴者離脱を招く
6. 同じアセットを1動画内で **1回まで**
7. **ホワイトボードは常時表示** される (`layout: A` でも背景にホワイトボードが出るので、overlay 用に使える)
8. **オープニング (0-15秒) は 2-3秒間隔で変化を作る** — 冒頭はもっとも離脱率が高い時間帯。**タイトルスライド 1枚を 13秒放置は絶対NG**。narration を細かく区切って overlay を切り替える:
   - 例: 0-4s タイトル、1.8-4.6s 疑問イラスト overlay
   - 5-8s 「こんにちは〜です」illustration + caption
   - 8-11s 「衝撃の数字」illustration
   - 12-15s 「1億円」number slide
9. **caption は画像に「がっつり被さる」ように配置** される (画像下 6% の位置に大きなピンクピル)。画像が出た **0.4秒後に caption が pop-in** する順次登場。ラベルは短くパンチのある文言 (10-15文字目安) にする



視聴者離脱を防ぐには「画面が動き続けている」ことが重要。1 枚のスライドに要素が複数ある場合、**全部を最初に一気に出すのはNG**。各要素を発話のタイミングに合わせて 1 つずつフェードインさせる。

任意フィールド `data.reveal_ats` で **絶対時刻の配列** を渡すと、各要素の出現タイミングを個別指定できる。省略すると従来通り一斉登場（0.2〜0.5s ずらしの CSS デフォルト）。

要素の順序（インデックス）:

| type | 要素順 |
|---|---|
| `title` | `[main, sub?]` |
| `number` | `[number, caption?]` |
| `bullet` | `[heading?, item0, item1, ...]` |
| `diagram(compare)` | `[label0, vs, label1]` |
| `diagram(3step)` | `[step0, arrow0, step1, arrow1, step2]` |
| `diagram(pyramid)` | `[layer0, layer1, layer2, layer3]` |

例:

```json
{
  "start": 45.4, "end": 54.8, "layout": "C",
  "slide": {
    "type": "diagram",
    "data": {
      "schema": "compare",
      "labels": ["枝葉(テクニック)", "幹(本質)"],
      "reveal_ats": [46.5, 48.0, 48.8]
    }
  }
}
```

ナレーターが「**枝葉**ばかり学んで」と言う時に左要素が出て、間で VS、「**幹**を知らない」で右要素が出る。テンポと発話が一致し、動きが継続する。

**設計指針**:
- 各要素の `reveal_at` を、その語がナレーターの声で発話されるタイミング（またはその 0.2〜0.5 秒前）に合わせる
- 3 要素以上あるスライドは必ず `reveal_ats` を指定する（compare, bullet, 3step, pyramid）
- 単一要素のスライド（sub なしの title など）は不要

#### `negations` — ブッブー + ❌/🚫 演出

否定発話 (「ありません」「違います」「NG」「ダメ」「不要」「無理」等) の瞬間に **ブッブー効果音** + **大きな ❌/🚫 マーク** を画面上に pop + shake 表示。参考チャンネル的なテンポと視聴者離脱防止に効果大。

```json
"negations": [
  {"at": 82.55, "kind": "cross",    "duration": 1.3,
   "x": "20%", "y": "35%", "size": "24%"},
  {"at": 152.9, "kind": "prohibit", "duration": 1.2,
   "x": "22%", "y": "30%", "size": "22%"}
]
```

- **`at`**: 否定語が発話される瞬間の時刻 (`transcript.words[].start` を参照 — segment start 禁止)
- **`kind`**: `"cross"` (❌) / `"prohibit"` (🚫)。`cross` は「間違い/違う/NG」、`prohibit` は「禁止/不要/やめよう」の意味合いで使い分け
- **`duration`**: 1.0〜1.5 秒推奨。長すぎると邪魔
- **`x`/`y`**: ホワイトボード中央付近 (`x: 20-30%`, `y: 30-40%` 目安)
- **`size`**: 幅 20-28% 目安 (視聴者にはっきり見える大きさ)
- **`sound`** (省略可、デフォルト `true`): `false` にすると SE 無しでマークだけ

**使いどころ (トリガーワード目安)**:
- 「〜でも**ありません**」「そうじゃ**ない**」「〜では**なく**」→ `cross`
- 「**不要**になります」「必要**ない**」「もう〜し**なくていい**」→ `prohibit`
- 「**NG**」「**ダメ**」「**間違い**」→ `cross`
- 「もう〜する**必要はない**」「**やめよう**」→ `prohibit`

**1動画あたり 3〜6 回**が目安。使いすぎるとうるさい。強い否定・話の転換点にだけ使う。

##### ⚠️ 絶対ルール — 重なる要素は「時間差 1.5s 以上」を確保

視覚的に重なり合う 2 つの要素 (例: pill 見出しと sting の ⭕ / 💡 / ❌) は、**同時に画面に登場させない**。必ず下側の要素が先に登場し、**1.5〜2 秒経ってから** 上側の要素を発火する。

**NG 例**:
- pill scene 開始 `t=66.0` + insight sting `at=66.0` → 同時発火。視聴者は 2 要素の意味を同時に処理できず、混乱する
- title.main と ⭕ label が同じ位置で同瞬間に pop-in → どちらが主役か不明

**正しい例**:
- pill scene 開始 `t=66.0` (pill 「感情の積み重ねが\n価値になる」表示)
- 2 秒経過して pill が定着してから sting 発火 `at=68.0` (💡+「感情の積み重ね」)

**チェック手順**:
1. 各 sting の `at` を、被る背景要素 (pill scene 開始 / overlay start) と比較
2. gap が 1.5 秒未満なら sting の `at` を +1.5〜2 秒ずらす
3. sting duration が scene 端を超えないよう duration も調整
4. 「A ではなく B」構文の ❌ など、**発話タイミングと厳密に紐付いた sting** は例外 (ただし背景も同時に消える設計にする)

##### ⚠️ 絶対ルール — 表示要素は必ずホワイトボード中央に配置

ホワイトボードの片側に大きな空白ができるレイアウトは NG。要素が少なく空白が出る場合は、**残った要素をホワイトボード水平中央に寄せる**。

具体例:
- ❌ bullet 5 項目のうち 2 項目しか表示されておらず、左端に寄って右側が空白
- ✅ 同じ状況で、表示中の要素が全体として中央に来るように配置
- ❌ 単体 pill (title.main) が left-anchored で右側 60% が空白
- ✅ 単体 pill が水平中央に配置される

**実装**: bullet/title/number/diagram すべて `.slide` の flex 中央揃え (`align-items: center`) がデフォルト。カスタム CSS で左寄せしたい場合は「情報量が多くて空白がほぼ生まれない」ケースに限定。

**overlays / stings** についても同様: 単一の要素だけを出す場面では x 座標を **whiteboard 中央 (30-35%)** に配置し、22% など極端な左寄せは 2 要素以上を左右に並べる時のみ使う。

##### ⚠️ 絶対ルール — negation には必ず `label` を付ける

**❌/🚫 単体で画面に浮かせるのは禁止**。視聴者は「何が否定されているか」がわからず、直前に表示されていた別のもの (肯定側のスライド等) に被さって見えて意味が真逆に伝わる。

```json
{"at": 29.15, "kind": "cross", "duration": 1.20,
 "x": "22%", "y": "30%", "size": "20%",
 "label": "広告"}   ← 必ずセットで
```

`label` は否定される概念そのもの (「広告」「再生回数」「商品」「ゴール未定」等) を短く (5-8 文字目安) 入れる。レンダラーは白い四角枠に大きな文字でラベルを描き、その上に ❌ を重ねて、**「WHAT が NG か」が一目でわかる**「シール型」演出を出す。

##### ⚠️ 絶対ルール — 「A ではなく B」構造でのシーン設計

`at` の時刻だけ合わせても、**その時刻に画面上で B(肯定側) のスライド/pill が表示されていると、❌ が B に被さって「B が NG」に見える**。scene_track も対応する必要がある。

正しいシーン設計手順:
1. transcript の word 時刻で A の開始・A の終了・B の開始を取得
2. **A の発話中は layout: A** (肯定側スライドを出さない)。この間は ❌+label が主役
3. **B の発話開始と同時に** layout: C の pill/title で B を初めて表示

具体例 (「広告(A) ではなく 信頼構築(B)」):
- ❌ `[27.0, 33.0] layout:C main:"信頼構築のメディア"` — B が 27.0 から表示され、❌ (at=29.15) が B の上に被さる
- ✅ `[27.0, 30.4] layout:A` (A の話中は無地) → `[30.4, 33.0] layout:C main:"信頼構築のメディア"` (B 開始と同時)

##### ⚠️ 絶対ルール — 「A ではなく B」構造での ❌ 位置

「**A** ではなく **B** です」のような対比構文で ❌ を出すとき、**必ず A の発話中に ❌ が出て A の発話終了と同時に消える** ようにする。B の発話開始時に ❌ が残っていると、視聴者には **「B が否定されている」ように見えて意味が真逆になる**。

**手順** (transcript の word 時刻を全て確認):
1. A の最初の word の `start` を取得 (例: 「再生回数」→ `再` at 9.56s)
2. A の最後の word の `end` を取得 (例: 「数」の end 10.88s)
3. B の最初の word の `start` を取得 (例: 「信」at 11.36s)
4. `negations.at` は A の start (or start-0.1) に設定
5. `negations.duration` は `B.start - negations.at - 0.05` 以下 (0.05s のバッファ)

**具体例**:

| 発話 | word 時刻 | ❌ 設定 |
|---|---|---|
| 「再生回数(**A**)ではなく信頼(**B**)を積み重ねる」 | A: 9.56→10.88 / B: 11.36→ | `at: 9.7, duration: 1.55` (終了11.25、B開始11.36の110ms前) |
| 「広告(**A**)ではなく信頼構築(**B**)のメディア」 | A: 29.10→29.66 / B: 30.44→ | `at: 29.15, duration: 1.20` (終了30.35、B開始30.44の90ms前) |
| 「商品(**A**)ではなくあなたの考え方(**B**)」 | A: 50.06→50.46 / B: 51.18→ | `at: 50.10, duration: 1.00` (終了51.10、B開始51.18の80ms前) |

**❌NG例**:
- ❌ `at: 11.08` (「なく」の時刻に設定) — 1.2秒間表示すると 12.28s まで残り、その間に narrator が「信頼を積み重ね」と発話 → **信頼が否定されているように見える**

**同じ原則を overlay/caption にも適用**: A を表す illustration + caption が B の発話中まで残らないよう調整する。**caption「A」の end ≤ B の word start** を守る。

#### `highlight_ats` — bullet の現行項目ピンクハイライト

参考チャンネル的な「今話している項目だけピンク文字」表現。`bullet.data.highlight_ats` に **items と同数の絶対時刻** を渡すと、各時刻に該当項目が current 化 → 次項目の時刻に戻る。

```json
{"type": "bullet", "data": {
  "heading": "5つの誤解",
  "items": ["集客ツール", "マーケ戦略", "SNS", "デザイン", "販売心理学"],
  "reveal_ats":    [75.0, 75.5, 76.9, 78.2, 80.0, 81.1],
  "highlight_ats": [      75.82, 77.10, 78.42, 80.22, 81.28]
}}
```

`reveal_ats` は `[heading, items...]` (heading 有りの場合)、`highlight_ats` は **items のみ** (heading 分は不要)。

#### ⚠️ 時刻取得の**絶対ルール** — word-level timestamp を使う

`reveal_ats` / `highlight_ats` / スライドの `start`/`end` は必ず **`transcript.words[].start`** から取ること。segment レベルの `start` は 3〜5 秒の誤差があり、発話と大幅にズレる。

**手順**:
1. `transcript.corrected.json` を Read
2. 目的の語を含む segment を見つける
3. その segment の `words[]` を走査し、目的の語が始まる word の `start` を取る
4. その値を `reveal_at` / `highlight_at` に使う

**例**: segment `[75.2-79.9] "実は、集客ツールでも、マーケティング戦略でも、SNS運用ノウハウでも、"` の場合、words を見て:
- `集`が 75.82s → 集客ツールの highlight_at = **75.82**
- `マ`が 77.10s → マーケの highlight_at = **77.10**
- `SN`が 78.42s → SNSの highlight_at = **78.42**

- ✅ `"highlight_ats": [75.82, 77.10, 78.42, 80.22, 81.28]` (word start をそのまま)
- ❌ `"highlight_ats": [76.0, 77.5, 79.0, 80.5, 82.0]` (segment start から目分量で推定 → ズレる)

#### スライド設計のルール（必ず守る）

**1. タイミング厳守 — スライドは「発話と同期」させる**

`number` / `diagram` / `bullet` のスライドは、その内容が **transcript で実際に発話されている区間** に重ねること。先回りして出すと「聞いてないことが映っている」状態になり、視聴者が混乱する。

- ❌ `1億円` のスライドを 5.0-17.4s に置く（ナレーターは 13.5s から発話）
- ✅ `1億円` のスライドを 13.0-17.4s に置く（発話のわずか前から表示）

許容バッファ：発話開始の **-1.0 〜 +0.5 秒** まで。それ以外は別の `title` スライドか `layout: A`（スライドなし）で繋ぐ。

**2. タイトルは2行に改行 (絶対ルール: 各行 ≤ 6 CJK文字)**

`title.main` は 1 行に詰め込まず、意味の切れ目で `\n` を入れて 2 行に割る。**各行は 6 CJK文字以下** を目安に。7文字を超えると自動縮小されるが、視覚バランスは崩れやすい。

- ❌ `"main": "なぜ98%の人は結果が出ないのか?"` （14文字1行、pill/ホワイトボードから overflow）
- ❌ `"main": "なぜ違いが生まれる?"` (9文字1行、pill 枠から overflow)
- ✅ `"main": "なぜ98%の人は\n結果が出ないのか?"` （2行に分割、各行 7-8文字）
- ✅ `"main": "なぜ違いが\n生まれる?"` （2行、5+4文字）

**自動縮小の閾値** (最長行の文字数で決定):
| 最長行 CJK文字数 | フォントサイズ (max) | クラス |
|---|---|---|
| ≤ 6 | 156px | (デフォルト) |
| 7–9 | 124px | `.long` |
| 10–13 | 100px | `.xlong` |
| 14+ | 76px | `.xxlong` |

**⚠️ ダブルチェックルール**: `title` スライドを edit_plan に追加するとき、必ず以下を実行:
1. `main` を `\n` で分割し、各行の文字数を数える
2. **1 行でも 7 文字超えるなら `\n` の位置を再検討する** (半分に近い位置で意味区切りを探す)
3. 例外的に長い専門用語 (「認知バイアス設計論」など) がある場合のみ 1 行 9-10 文字許容

pill 見出し (`data.pill`) は特に狭い枠内に収まるため、**pill を付ける title は各行 ≤ 6 CJK文字を厳守**。

**3. `compare` の labels は短く**

`labels` は各 7 文字以下推奨（CSS の `.long` / `.xlong` で自動縮小されるが、可読性の上限がある）。

- ✅ `"labels": ["枝葉(テクニック)", "幹(本質)"]`
- ❌ `"labels": ["枝葉のテクニックばかり追う人", "幹である本質を学ぶ人"]`

**4. `number` の表記は短く**

`number` フィールドは 7 文字以内目安。長い数字は CSS で自動縮小されるが、`"4500万円"` のように単位込みで一行に収まる範囲が良い。

#### `avatar_hints.expression`

**基本方針: `avatar_hints: []` (空) にする**。表情スワップは head PNG の顔サイズが表情ごとに微妙にズレて「顔が伸縮する」ように見えるため。デフォルトの `neutral` に固定 + 瞬きのみで十分な自然さになる。

**自動 smile ルールは廃止済み**。以前は「動画の最初 3秒 / 最後 3秒 は自動で smile 表情」というルールがハードコードされていたが、smile head は照れた表情に見える (頬にピンクの blush) + head サイズ変化の問題があり、`avatar_hints: []` を指定してもオープニングに勝手に照れ表情が入っていた。**現在は avatar_hints で明示指定した表情のみ有効**。

強い理由がある場合のみ (例: ユーザーが特定シーンで感情表現を明示要求) は `neutral` / `smile` / `surprised` / `thinking` / `pointing` / `serious` / `excited` から選び、**シーン境界に合わせる**こと（utterance ごとに細かく切り替えない）。

### Step 4 — 動画レンダリング（API キー不要）

```bash
/Users/user/Documents/Cursor/AutoDoga/video-style-kit/bin/vsk video \
    "<入力音声のフルパス>" \
    --transcript ./out/transcript.corrected.json \
    --plan ./out/edit_plan.json \
    --output ./out
```

`--transcript` には Step 2 で作った **corrected** ファイルを渡すこと（生の transcript.json を渡すと誤字が字幕にそのまま出る）。

完了すると `./out/output.mp4` に動画が出力されます（標準出力に `done <path> (<秒>s, hyperframes)` が表示される）。

## ユーザーに返すもの

1. 生成された動画のフルパス（`./out/output.mp4`）
2. レンダリング時間
3. macOS なら `open -R ./out/output.mp4` で Finder 表示を提案

## オプション

| 要望 | 追加フラグ（Step 3 で） |
|---|---|
| 縦動画にしたい | `--bg-resolution 1080x1920` |
| 別アバター | `--avatar <パス>` |
| B-roll を入れたい | `--broll`（`PEXELS_API_KEY` 必須） |

無指定時の挙動：
- avatar: リポジトリには同梱されていません（ライセンス上の理由 — 下記「配布時の準備」参照）。
  `--avatar <パス>` で指定するか、事前に `avatar/parts_v3/` を用意しておいてください。
  webapp を使う場合は ①キャラ作成 → ②背景作成 タブで自分のキャラを先に作ってから使います。
- preset: `business-explainer`
- B-roll: 無し（社員は Pexels キー不要）
- 解像度: 1920×1080
- 出力先: `./out/output.mp4`

## 配布時の準備（社員がリポジトリを clone した直後にやること）

以下は **ライセンス上バンドルできない or ブランド固有** の素材です。social プライバシー / 帰属義務の関係で、リポジトリには **同梱していません**。社員は clone 後に自分で用意する必要があります。

### ① BGM

`assets/library/se/bgm_ambient.mp3` に、動画全体の下地となる BGM を配置してください。

推奨条件:
- 長さ 60秒以上 (100秒動画をカバーするため。短いものは自動でループします)
- 落ち着いた ambient / lo-fi / piano 系
- 商用ライセンス OK
- 参考素材: DOVA-SYNDROME (https://dova-s.jp) / 甘茶の音楽工房

配置方法:
```bash
cp ~/Downloads/YourBGM.mp3 assets/library/se/bgm_ambient.mp3
```

BGM 差し替えは `edit_plan.json` の `"bgm"` フィールドで動画ごとに上書き可能:
```json
"bgm": "/path/to/other_bgm.mp3"
```

### ② 効果音 (4種類)

`assets/library/se/` に以下の 4 ファイルを配置してください:

| ファイル名 | 用途 | 目安の音の性質 |
|---|---|---|
| `buzzer_wrong.mp3` | ❌ 否定演出 | ブッブー (クイズ番組の不正解音) |
| `bell_correct.mp3` | ⭕ 正解演出 | ピンポン (2音の正解ベル) |
| `mystery_chime.mp3` | 💡 ひらめき/気づき演出 | チャイム/インスピレーション音 |
| `surprise_sting.mp3` | ❓ 驚き/怪しい演出 | ジャン! (サスペンス的な短い一音) |

参考素材: DOVA-SYNDROME / 効果音ラボ (https://soundeffect-lab.info) / OtoLogic (https://otologic.jp)

### 補助: キャラクター作成プロンプト生成 (`vsk character-prompts`)

自作キャラを 0 から作る場合、以下のコマンドで **GPT-Image / Sora / Nano Banana / Midjourney 用の 6 プロンプト** を自動生成できます。

```bash
vsk character-prompts \
  --description "friendly small dog with red bandana, round eyes, kawaii style" \
  --output ./character_prompts.md
```

追加のオプション:
- `--style "..."` — スタイル差し替え (デフォルト: chibi/kawaii flat vector)
- `--extra-notes "..."` — 全プロンプトに追加される制約 (例: `"keep the bandana always visible"`)

**生成される 6 レイヤー** (必ずこの順番で生成):

| # | ファイル名 | 内容 |
|---|---|---|
| 1 | `head_base.png` | 頭部フル (髪・耳・アクセサリー付き)、目と口の場所だけ空白 |
| 2 | `eyes_open.png` | 目 OPEN の**スプライト単体** (透過、頭ナシ) |
| 3 | `eyes_closed.png` | 目 CLOSED の**スプライト単体** (透過、頭ナシ) |
| 4 | `mouth_open.png` | 口 OPEN の**スプライト単体** (透過、頭ナシ) |
| 5 | `mouth_closed.png` | 口 CLOSED の**スプライト単体** (透過、頭ナシ) |
| 6 | `body.png` | 首から下 (頭・顔ナシ) |

**合成の仕組み**:  `head_base` を常時表示 → 上に `eyes_*` と `mouth_*` を重ねて cross-fade で瞬き / 口パクを表現。目・口スプライトは head_base の目・口位置に**ピクセル単位で一致**する必要があります。

**プロンプトの一貫性を保つコツ**:

1. **同じ会話セッションで連続実行**する (モデルが前の画像を参照して整合性を保つ)
2. 各プロンプトを **順番通り** に貼る (1 → 2 → 3 → …)
3. 出力サイズは **1024×1024 正方形**、**背景は透過 PNG** で
4. 生成後に **目の位置・口の位置がピクセル単位で揃っているか** を確認 (ずれてると瞬き/口パクがおかしくなる)
5. 顔の各画像 (2〜5) は `head_base.png` の目/口の位置に完全に一致させる

**生成後**: 画像を `avatar/parts_v3/` に配置し、`manifest.json` を更新。

### ③ アバターキャラクター

`avatar/parts_v3/` に以下のファイル群を配置してください:

- `<expression>_head.png` (neutral / smile / surprised / thinking / pointing / serious / excited): 表情ごとの頭 (目なし、透明背景)
- `<expression>_body.png`: 体 (neutral のみ使用可)
- `eyes_open.png` / `eyes_closed.png`: 目スプライト (全表情共通位置)
- `background.png` / `whiteboard.png`: 部屋背景 (ホワイトボードなし) / ホワイトボード単体 (透過背景、合成時に固定座標で重ねるので位置ズレしない)
- `manifest.json`: 各ファイルのマッピング

社内キャラクター (ベレー帽アザラシ) は社内配布のみ。外部利用の場合は自作キャラクターを配置。

### 検証

```bash
ls avatar/parts_v3/*.png | wc -l  # 期待値: 20 前後
ls assets/library/se/*.mp3       # 期待値: 5 個 (BGM + 4 SE)
```

## セットアップ（初回のみ・社員向け）

```bash
git clone https://github.com/taichi-tac/AutoDoga.git ~/AutoDoga
cd ~/AutoDoga/video-style-kit
bash install.sh
```

install.sh が以下を行います：
- Python 3.11+ の確認
- ffmpeg の確認（無ければ brew install）
- Node 22+ の確認
- `claude` CLI の確認（webapp の「Claude CLI」編集プランモードに必要。無くても OpenAI モードは使える）
- `.venv` 作成 + 依存のインストール
- このディレクトリを `~/.claude/skills/video-create` にシンボリックリンク

セットアップ完了後、**Claude Code を再起動**すれば `/video-create` がスラッシュコマンドとして使えます。

**その前にキャラクターが必要です** — アバター素材はリポジトリに同梱されていません。`webapp/app.py` を起動して①キャラ作成→②背景作成タブで自分のキャラを作るか、CLI で使う場合は上記「② 効果音」の下にある `vsk character-prompts` の案内に沿って `avatar/parts_v3/` を用意してください。

### 必要なもの

| 必須 | 目的 |
|---|---|
| Claude Code | このスキルの実行環境（あなた、つまりエージェント自身） |
| Python 3.11+ | venv 構築 |
| ffmpeg | 動画合成 |
| Node 22+ | HyperFrames（Headless Chrome） |

**Anthropic API キーは不要** — editorial は Claude Code 内で完結。
**Pexels API キーは任意** — B-roll を使いたい場合のみ。

## トラブルシュート

| 症状 | 対処 |
|---|---|
| `vsk: command not found` | `bash install.sh` を再実行 |
| `node not found` | `brew install node` |
| `ffmpeg not found` | `brew install ffmpeg` |
| まばたきしない | `ls avatar/parts_v3/eyes_*.png` で確認 |
| 字幕の改行がおかしい | edit_plan の `emphasis` を見直してから再 Step 3 |

## このスキルが触れて良いもの・触ってはいけないもの

- ✅ 入力音声を `--output` 配下にコピーして work dir を作る
- ✅ `./out/` 配下に動画と中間ファイルを書き出す
- ❌ ユーザーの音声ファイル本体を上書き / 削除しない
- ❌ システムの `.zshrc` を install.sh 以外で書き換えない
- ❌ `avatar/parts_v3` を編集・削除しない

## アバター仕様（参考）

`avatar/parts_v3/` はベレー帽アザラシキャラクターの 3 層構成 PNG セット：
- `<expression>_head.png`: 頭のみ、目は描かれていない
- `eyes_open.png` / `eyes_closed.png`: 目スプライト（透明背景、全表情で同一位置）
- `<expression>_body.png`: 体（neutral_body のみ使用）
- `background.png` / `whiteboard.png`: 部屋背景 / ホワイトボード単体 (透過背景、固定座標で重ねる)

レンダリング動作：
- 体は 1 枚を静的配置
- 頭は scene 境界で表情切替
- 目は 4.6 秒周期で blink
- 頭の sway は `avatar-head-group` ラッパーに集約

## ライセンス

- スキル本体: **MIT**
- アバター画像: 社内利用のみ
- 詳細は `credits.txt` 参照
