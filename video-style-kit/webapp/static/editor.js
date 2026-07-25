// タイムライン編集エディタ — gr.HTML(js_on_load=...) に丸ごと読み込まれる。
//
// 設計方針:
//   - gr.HTML は <script> タグを実行しない(innerHTML描画のため)ので、
//     このファイルの中身は Python 側で文字列として読み込み、js_on_load
//     としてそのまま渡す。
//   - 動画選択・プレビュー・タイムライン編集・保存まで、すべて editorMain()
//     に集約する。js_on_load は初回マウント時に一度だけ実行されるが、
//     `watch('value', ...)` で Python 側の value 更新(③動画生成タブが
//     完了した時など)のたびに editorMain() を再実行し、新しい config
//     (initialVideo 等)を反映して自動的にプレビューを開く。
//   - iframe は composition/index.html をそのまま読み込む(同一オリジン、
//     Gradio の allowed_paths 経由)。iframe の中身(GSAP タイムライン)は
//     一切書き換えず、親ページ側から `iframe.contentWindow.__timelines
//     .main.seek(t)` を呼ぶだけ。ドラッグハンドル等は iframe の外側(兄弟要素)
//     に重ねて配置する。
//
// element: gr.HTML コンポーネントのルートDOM
// props: 現在のコンポーネントのprops (value等)
async function editorMain(element, props) {
  const cfg = JSON.parse(element.querySelector('#editor-config').dataset.config);
  const TRACK_LABELS = {
    scene_track: 'シーン/スライド',
    overlays: 'オーバーレイ',
    negations: '❌ (否定)',
    affirmations: '⭕ (肯定)',
    insights: '💡 (気づき)',
    surprises: '❓ (意外)',
    emphasis: '強調ハイライト',
    captions: '字幕 (参照のみ)',
  };
  const TRACK_ORDER = ['scene_track', 'overlays', 'negations', 'affirmations', 'insights', 'surprises', 'emphasis', 'captions'];
  const DISPLAY_W = 960; // 親ページ側でのプレビュー表示幅(px)

  const state = {
    videoName: null,
    avatarName: null,
    elements: [],       // edit_meta.json の elements (+ emphasis) を統合したもの
    duration: 0,
    width: 1920,
    height: 1080,
    scale: DISPLAY_W / 1920,
    indexUrl: null,
    cacheBust: 0,
    playhead: 0,
    pendingEdits: {},    // id -> {fields...}
    versions: [],
  };

  // ── DOM構築 ──────────────────────────────────────────────
  element.innerHTML = '';
  const root = document.createElement('div');
  root.style.cssText = 'font-family:sans-serif;font-size:13px;';
  element.appendChild(root);

  const toolbar = document.createElement('div');
  toolbar.style.cssText = 'display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin-bottom:8px;';
  root.appendChild(toolbar);

  function makeSelect(options, placeholder) {
    const sel = document.createElement('select');
    sel.style.cssText = 'padding:4px 8px;';
    const ph = document.createElement('option');
    ph.textContent = placeholder;
    ph.value = '';
    sel.appendChild(ph);
    for (const o of options) {
      const opt = document.createElement('option');
      opt.value = o;
      opt.textContent = o;
      sel.appendChild(opt);
    }
    return sel;
  }

  const videoSelect = makeSelect(cfg.videos, '動画を選択');
  const avatarSelect = makeSelect(cfg.avatars, 'アバターを選択 (プレビュー再構築用)');
  const openBtn = document.createElement('button');
  openBtn.textContent = '開く';
  const rebuildBtn = document.createElement('button');
  rebuildBtn.textContent = 'プレビュー再構築';
  rebuildBtn.disabled = true;
  const saveBtn = document.createElement('button');
  saveBtn.textContent = 'バージョン保存';
  saveBtn.disabled = true;
  const versionSelect = makeSelect([], 'バージョン履歴');
  const revertBtn = document.createElement('button');
  revertBtn.textContent = 'このバージョンに戻す';
  revertBtn.disabled = true;
  const renderBtn = document.createElement('button');
  renderBtn.textContent = 'このプランで動画生成';
  renderBtn.disabled = true;
  renderBtn.style.cssText = 'margin-left:auto;font-weight:bold;';

  // BGM オン/オフ。ドラッグ編集の pendingEdits とは別系統 — プレビュー上で
  // 視覚的に確認できるものが無く(実際にミックスされるのは動画生成時のみ)、
  // 「プレビュー再構築 → バージョン保存」の2段階を踏む理由が無いので、
  // 変更したら即 edit_plan.json に書き込む単純なトグルにしている。
  const bgmLabel = document.createElement('label');
  bgmLabel.style.cssText = 'display:flex;align-items:center;gap:4px;font-size:13px;color:#333;';
  const bgmCheckbox = document.createElement('input');
  bgmCheckbox.type = 'checkbox';
  bgmCheckbox.disabled = true;
  bgmLabel.append(bgmCheckbox, document.createTextNode('BGMを使用する'));

  // BGM 音量。0.08 が長年のデフォルト(ナレーションの ~-22dB)。スライダー
  // は 0〜0.30 の生の ffmpeg volume 係数を直接表す — 単位を作らず
  // _mix_bgm がそのまま使う値そのものにして変換の食い違いを避けている。
  const bgmVolLabel = document.createElement('label');
  bgmVolLabel.style.cssText = 'display:flex;align-items:center;gap:4px;font-size:13px;color:#333;';
  const bgmVolSlider = document.createElement('input');
  bgmVolSlider.type = 'range';
  bgmVolSlider.min = '0'; bgmVolSlider.max = '0.3'; bgmVolSlider.step = '0.01';
  bgmVolSlider.value = '0.08';
  bgmVolSlider.disabled = true;
  bgmVolSlider.style.width = '80px';
  const bgmVolValue = document.createElement('span');
  bgmVolValue.textContent = '0.08';
  bgmVolLabel.append(document.createTextNode('BGM音量'), bgmVolSlider, bgmVolValue);

  // 実際にミックスされた音声(BGM込み)をその場で聴けるプレビュー。動画
  // 生成前に「BGMが大きすぎないか」を確認できるようにするためのもの —
  // iframe内の <audio data-track-index="10"> (プレビュー再構築のたびに
  // _mix_bgm が作る実ファイル) をそのまま再生するだけで、別途プレイヤー
  // を実装しない。
  const previewAudioBtn = document.createElement('button');
  previewAudioBtn.textContent = '▶ 音声プレビュー';
  previewAudioBtn.disabled = true;

  toolbar.append(
    videoSelect, avatarSelect, openBtn, rebuildBtn, saveBtn, versionSelect, revertBtn,
    bgmLabel, bgmVolLabel, previewAudioBtn, renderBtn
  );

  const status = document.createElement('div');
  status.style.cssText = 'color:#666;margin-bottom:8px;min-height:1.2em;';
  root.appendChild(status);

  const stageWrap = document.createElement('div');
  stageWrap.style.cssText = 'position:relative;width:' + DISPLAY_W + 'px;';
  root.appendChild(stageWrap);

  const iframeHolder = document.createElement('div');
  iframeHolder.style.cssText = 'position:relative;width:' + DISPLAY_W + 'px;height:' + Math.round(DISPLAY_W * 9 / 16) + 'px;background:#111;overflow:hidden;';
  stageWrap.appendChild(iframeHolder);

  let iframeEl = null;
  const dragLayer = document.createElement('div');
  dragLayer.style.cssText = 'position:absolute;left:0;top:0;width:100%;height:100%;pointer-events:none;';
  stageWrap.appendChild(dragLayer);

  const scrubber = document.createElement('input');
  scrubber.type = 'range';
  scrubber.min = '0';
  scrubber.max = '1';
  scrubber.step = '0.01';
  scrubber.value = '0';
  scrubber.style.cssText = 'width:' + DISPLAY_W + 'px;margin-top:4px;';
  root.appendChild(scrubber);

  const noteBox = document.createElement('div');
  noteBox.style.cssText = 'color:#a15c00;font-size:12px;margin:4px 0;min-height:1.2em;';
  root.appendChild(noteBox);

  const timelineWrap = document.createElement('div');
  timelineWrap.style.cssText = 'margin-top:8px;border:1px solid #ddd;border-radius:6px;overflow-x:auto;';
  root.appendChild(timelineWrap);

  const PX_PER_SEC = 40;
  const TRACK_H = 28;
  const timelineInner = document.createElement('div');
  timelineInner.style.cssText = 'position:relative;';
  timelineWrap.appendChild(timelineInner);

  function setStatus(msg) { status.textContent = msg; }

  // ── 選択中の要素の時刻/位置を編集内容としてマージ ──────────
  function recordEdit(id, patch) {
    state.pendingEdits[id] = Object.assign({}, state.pendingEdits[id] || {}, patch);
    saveBtn.disabled = false;
    rebuildBtn.disabled = false;
  }

  // ── iframe をロードして GSAP タイムラインへの参照を確保 ────
  async function loadIframe() {
    iframeHolder.innerHTML = '';
    const f = document.createElement('iframe');
    f.src = cfg.fileUrlPrefix + state.indexUrl + '?v=' + state.cacheBust;
    // 音声プレビュー(▶ 音声プレビュー ボタン)が iframe 内の <audio> を
    // 直接 .play() するため、この Permissions Policy が無いとブラウザの
    // 自動再生制限に静かにブロックされる(親側のクリックというユーザー
    // 操作があっても、iframe 自身のブラウジングコンテキストには自動で
    // 継承されない)。
    f.setAttribute('allow', 'autoplay');
    f.style.cssText = 'position:absolute;left:0;top:0;width:' + state.width + 'px;height:' + state.height + 'px;'
      + 'transform:scale(' + state.scale + ');transform-origin:top left;border:0;';
    iframeHolder.appendChild(f);
    iframeEl = f;
    await new Promise((resolve) => { f.onload = resolve; });
    // composition.html.j2 の GSAP タイムラインが window.__timelines.main に
    // 公開されるまで少し待つ(フォント読み込み等で数百msかかることがある)。
    await new Promise((resolve) => setTimeout(resolve, 300));
  }

  // composition.html.j2 の `.clip[data-start][data-duration]` 要素
  // (scene / caption-box / tr-chapter / negation-slot / avatar-head 等)
  // は、通常は実際の `npx hyperframes render` の実行時に外部のランタイム
  // が時間帯に応じて表示/非表示を切り替える設計になっている
  // (テンプレート自身にはそのCSS/JSが無い — 唯一 overlay と一部の
  // reveal 系だけは GSAP の __mainTimeline 上で明示的にフェード
  // in/out が登録されている)。iframeでブラウザに直接読み込むだけの
  // このプレビューでは、その外部ランタイムが存在しないため全ての
  // clip 要素が常時表示されてしまう(報告された「めちゃくちゃ重複」
  // の直接の原因)。ここで簡易的に同じ時間ゲーティングを自前で再現する。
  function applyClipGating(t) {
    if (!iframeEl || !iframeEl.contentDocument) return;
    const clips = iframeEl.contentDocument.querySelectorAll('.clip[data-start]');
    clips.forEach((el) => {
      const start = parseFloat(el.dataset.start);
      const duration = parseFloat(el.dataset.duration || '0');
      const active = t >= start && t < start + duration;
      el.style.display = active ? '' : 'none';
    });
  }

  function seekTo(t) {
    state.playhead = t;
    scrubber.value = String(t);
    try {
      // composition.html.j2 exposes its GSAP timeline as
      // `window.__timelines["main"]` (for the real hyperframes render
      // runtime), NOT `window.__mainTimeline` — that name is only a
      // local `const` inside the template's own <script>, invisible
      // from contentWindow. Using the wrong name here made every
      // `.seek()` call silently no-op inside this try/catch, so
      // overlay/caption fade-ins (driven purely by GSAP tweens) never
      // actually ran and stayed stuck at their initial opacity:0.
      const timelines = iframeEl && iframeEl.contentWindow.__timelines;
      if (timelines && timelines.main) {
        timelines.main.seek(t);
      }
      applyClipGating(t);
    } catch (e) { /* iframe not ready yet — ignore */ }
    renderDragHandles();
    renderPlayheadLine();
  }

  scrubber.addEventListener('input', () => seekTo(parseFloat(scrubber.value)));

  // ── ドラッグハンドル(プレビュー上の位置編集) ────────────
  // 見た目を強めにして見つけやすくしている(薄い点線1本だと存在に
  // 気づきにくいという指摘があったため): 太めの実線 + ラベルタグ +
  // ドロップシャドウで、プレビュー上に「掴める枠」であることを
  // はっきり示す。
  function renderDragHandles() {
    dragLayer.innerHTML = '';
    for (const el of state.elements) {
      if (el.x_px === undefined) continue; // 位置を持たない要素(caption等)はスキップ
      const active = el.start <= state.playhead && state.playhead < el.end;
      if (!active) continue;
      const editableXY = el.editable_fields.includes('x') || el.editable_fields.includes('y');
      if (!editableXY) continue;
      const handle = document.createElement('div');
      // ほとんどの要素(overlay/sting)は el.x_px/y_px がボックスの
      // 左上原点。キャプションは composition.html.j2 側で
      // transform:translate(-50%,-50%) の中心原点にしているため(見た目上
      // テキストを囲うには非正方形のボックスが要る)、backend.py の
      // edit_meta が `anchor:"center"` を返す場合はここで左上座標に
      // 変換する。ボックスサイズも size_px(正方形)ではなく width_px/
      // height_px(あれば)を使い、キャプションの実際のテキスト幅に近い
      // 横長の枠にする — これが無いと枠がテキストを囲わず違和感が出る。
      const boxW = (el.width_px !== undefined ? el.width_px : el.size_px) * state.scale;
      const boxH = (el.height_px !== undefined ? el.height_px : el.size_px) * state.scale;
      const isCenterAnchor = el.anchor === 'center';
      const leftPx = (el.x_px * state.scale) - (isCenterAnchor ? boxW / 2 : 0);
      const topPx = (el.y_px * state.scale) - (isCenterAnchor ? boxH / 2 : 0);
      handle.style.cssText = 'position:absolute;border:3px solid #2196f3;border-radius:6px;'
        + 'cursor:move;pointer-events:auto;box-sizing:border-box;'
        + 'left:' + leftPx + 'px;top:' + topPx + 'px;'
        + 'width:' + boxW + 'px;height:' + boxH + 'px;background:rgba(33,150,243,0.15);'
        + 'box-shadow:0 0 0 1px rgba(255,255,255,0.8), 0 2px 6px rgba(0,0,0,0.3);';
      const tag = document.createElement('div');
      tag.textContent = '⇕ ' + (el.label || el.id);
      tag.style.cssText = 'position:absolute;top:-22px;left:0;background:#2196f3;color:#fff;'
        + 'font-size:11px;padding:2px 6px;border-radius:4px;white-space:nowrap;pointer-events:none;';
      handle.appendChild(tag);
      handle.title = el.label || el.id;
      handle.dataset.planId = el.id;
      handle.dataset.anchor = isCenterAnchor ? 'center' : 'topleft';
      handle.dataset.boxWPx = boxW / state.scale;
      handle.dataset.boxHPx = boxH / state.scale;
      wireDrag(handle, el);
      dragLayer.appendChild(handle);
    }
  }

  function wireDrag(handle, el) {
    handle.addEventListener('pointerdown', (downEv) => {
      downEv.preventDefault();
      const startX = downEv.clientX, startY = downEv.clientY;
      const origLeft = parseFloat(handle.style.left), origTop = parseFloat(handle.style.top);
      // 実際の見た目(❌マークやイラスト本体、字幕、スライド文字)は iframe
      // の中にあり、このハンドルはその上に重ねた別要素でしかないため、
      // ハンドルだけ動かすと「枠は動くのに中身は動いていない」ように見える。
      // composition.html.j2 側の該当要素(data-plan-id を持つ)を同じ量だけ
      // 一緒に動かしてライブ追従させる。実際のレンダリング反映は引き続き
      // 「プレビュー再構築」時のみ。トラックごとに iframe 側要素の位置の
      // 持ち方が違う(下記3方式)ため、ここで吸収する:
      //  - overlays/negations 等: 通常の left/top (左上原点、既に inline
      //    style で持っている)
      //  - captions: left/top + transform:translate(-50%,-50%) (中心原点。
      //    初回ドラッグ時は inline style が無いので明示的に付与する)
      //  - scene_track: 元々 left/top を持たず、CSS transform:translate(dx,dy)
      //    で中心からのオフセットを表現する方式なので、現在の translate
      //    値を読み取ってそこからの差分を積む
      // scene_track の plan_id は `.scene`(ホワイトボード・背景を含む
      // シーン全体のラッパー)と `.slide`(中の文字コンテンツだけ)の
      // 両方についている。`.scene` の方が DOM 上で先に出てくるため、
      // 素の `[data-plan-id=...]` だと意図せずシーン全体(ホワイト
      // ボードごと)を掴んでしまう。`.slide` だけを狙うようスコープする。
      const liveSelector = el.track === 'scene_track'
        ? '.slide[data-plan-id="' + el.id + '"]'
        : '[data-plan-id="' + el.id + '"]';
      const liveEl = (iframeEl && iframeEl.contentDocument)
        ? iframeEl.contentDocument.querySelector(liveSelector)
        : null;
      let liveMode = 'topleft', liveOrigLeft = null, liveOrigTop = null;
      let sceneOrigDx = 0, sceneOrigDy = 0;
      if (liveEl) {
        if (el.track === 'captions') {
          liveMode = 'center';
          if (!liveEl.style.left) {
            liveEl.style.left = el.x_px + 'px';
            liveEl.style.top = el.y_px + 'px';
            liveEl.style.right = 'auto';
            liveEl.style.bottom = 'auto';
            liveEl.style.transform = 'translate(-50%,-50%)';
          }
          liveOrigLeft = parseFloat(liveEl.style.left);
          liveOrigTop = parseFloat(liveEl.style.top);
        } else if (el.track === 'scene_track' || el.track === 'avatar') {
          liveMode = 'transform';
          const m = /translate\(([-\d.]+)px,\s*([-\d.]+)px\)/.exec(liveEl.style.transform || '');
          sceneOrigDx = m ? parseFloat(m[1]) : 0;
          sceneOrigDy = m ? parseFloat(m[2]) : 0;
        } else {
          liveOrigLeft = parseFloat(liveEl.style.left);
          liveOrigTop = parseFloat(liveEl.style.top);
        }
      }
      function onMove(ev) {
        const dx = ev.clientX - startX, dy = ev.clientY - startY;
        handle.style.left = (origLeft + dx) + 'px';
        handle.style.top = (origTop + dy) + 'px';
        if (!liveEl) return;
        if (liveMode === 'transform') {
          liveEl.style.transform = 'translate(' + (sceneOrigDx + dx / state.scale) + 'px,' + (sceneOrigDy + dy / state.scale) + 'px)';
        } else if (liveOrigLeft !== null) {
          liveEl.style.left = (liveOrigLeft + dx / state.scale) + 'px';
          liveEl.style.top = (liveOrigTop + dy / state.scale) + 'px';
        }
      }
      function onUp() {
        document.removeEventListener('pointermove', onMove);
        document.removeEventListener('pointerup', onUp);
        // ハンドルの CSS left/top はボックスの左上。center アンカーの
        // 要素(キャプション)は el.x_px/y_px が「テキストの中心」を指す
        // 約束なので、半分足し戻して中心座標に変換する(renderDragHandles
        // が描画時に引いた分の逆算)。
        const isCenterAnchor = handle.dataset.anchor === 'center';
        const boxWPx = parseFloat(handle.dataset.boxWPx || 0);
        const boxHPx = parseFloat(handle.dataset.boxHPx || 0);
        const rawXPx = parseFloat(handle.style.left) / state.scale;
        const rawYPx = parseFloat(handle.style.top) / state.scale;
        const newXPx = Math.round(isCenterAnchor ? rawXPx + boxWPx / 2 : rawXPx);
        const newYPx = Math.round(isCenterAnchor ? rawYPx + boxHPx / 2 : rawYPx);
        el.x_px = newXPx; el.y_px = newYPx;
        recordEdit(el.id, { x: newXPx + 'px', y: newYPx + 'px', x_locked: true, y_locked: true });
        setStatus(el.label + ' の位置を変更 (未保存・プレビュー再構築で反映)');
      }
      document.addEventListener('pointermove', onMove);
      document.addEventListener('pointerup', onUp);
    });
  }

  // ── タイムライン(トラック + クリップ) ──────────────────
  function renderPlayheadLine() {
    let line = timelineInner.querySelector('.playhead-line');
    if (!line) {
      line = document.createElement('div');
      line.className = 'playhead-line';
      line.style.cssText = 'position:absolute;top:0;bottom:0;width:2px;background:#e53935;pointer-events:none;z-index:5;';
      timelineInner.appendChild(line);
    }
    line.style.left = (state.playhead * PX_PER_SEC) + 'px';
    line.style.height = (TRACK_ORDER.length * (TRACK_H + 4)) + 'px';
  }

  function renderTimeline() {
    timelineInner.querySelectorAll('.track-row, .track-label').forEach((n) => n.remove());
    const totalW = Math.max(DISPLAY_W, state.duration * PX_PER_SEC + 40);
    timelineInner.style.width = totalW + 'px';
    timelineInner.style.height = (TRACK_ORDER.length * (TRACK_H + 4) + 4) + 'px';

    TRACK_ORDER.forEach((trackKey, rowIdx) => {
      const row = document.createElement('div');
      row.className = 'track-row';
      row.style.cssText = 'position:absolute;left:0;top:' + (rowIdx * (TRACK_H + 4)) + 'px;'
        + 'width:100%;height:' + TRACK_H + 'px;border-bottom:1px solid #eee;';
      timelineInner.appendChild(row);

      const label = document.createElement('div');
      label.className = 'track-label';
      label.textContent = TRACK_LABELS[trackKey] || trackKey;
      label.style.cssText = 'position:absolute;left:2px;top:' + (rowIdx * (TRACK_H + 4)) + 'px;'
        + 'font-size:10px;color:#999;pointer-events:none;z-index:1;';
      timelineInner.appendChild(label);

      const items = state.elements.filter((e) => e.track === trackKey);
      for (const el of items) {
        renderClip(row, el, el.editable_fields.length === 0);
      }
    });
    renderPlayheadLine();
  }

  function renderClip(row, el, readonly) {
    const clip = document.createElement('div');
    const left = el.start * PX_PER_SEC;
    const width = Math.max(16, (el.end - el.start) * PX_PER_SEC);
    clip.style.cssText = 'position:absolute;left:' + left + 'px;top:2px;width:' + width + 'px;height:' + (TRACK_H - 4) + 'px;'
      + 'border-radius:4px;font-size:10px;overflow:hidden;white-space:nowrap;padding:2px 4px;box-sizing:border-box;'
      + (readonly
        ? 'background:#eee;color:#999;cursor:default;'
        : 'background:#bbdefb;color:#0d47a1;cursor:grab;border:1px solid #64b5f6;');
    clip.textContent = el.label || el.id;
    clip.title = el.note ? (el.label + '\n⚠ ' + el.note) : el.label;
    row.appendChild(clip);

    // テキスト内容自体が編集可能な要素(字幕)はダブルクリックで
    // インライン入力を開く。位置/時刻のドラッグとは独立した操作。
    if (el.editable_fields.includes('text')) {
      clip.addEventListener('dblclick', (ev) => {
        ev.stopPropagation();
        openTextEditor(el, clip);
      });
    }
    if (readonly) return;

    // クリップ本体のドラッグ = 開始/終了を維持したまま移動。
    // ただし negations/affirmations/insights/surprises のような短い
    // (~1.8秒) sting は、プレビュー上でその時刻ぴったりにスクラバーを
    // 合わせないと要素自体が画面に存在せずドラッグハンドルも出ない
    // (=プレビュー上でクリックしても普通のテキスト選択になってしまう)。
    // ここで「ほぼ動かさないクリック」を検出したら、代わりに再生位置を
    // そのクリップの中央時刻へシークして要素を選びやすくする。
    clip.addEventListener('pointerdown', (downEv) => {
      if (downEv.target !== clip) return; // リサイズハンドルのイベントと衝突させない
      downEv.preventDefault();
      const startX = downEv.clientX;
      const origStart = el.start, origEnd = el.end;
      let moved = false;
      function onMove(ev) {
        const dtSec = (ev.clientX - startX) / PX_PER_SEC;
        if (Math.abs(ev.clientX - startX) > 3) moved = true;
        const dur = origEnd - origStart;
        let newStart = Math.max(0, origStart + dtSec);
        let newEnd = newStart + dur;
        if (newEnd > state.duration) { newEnd = state.duration; newStart = newEnd - dur; }
        el.start = newStart; el.end = newEnd;
        clip.style.left = (newStart * PX_PER_SEC) + 'px';
      }
      function onUp() {
        document.removeEventListener('pointermove', onMove);
        document.removeEventListener('pointerup', onUp);
        if (moved) {
          applyTimeEdit(el);
        } else {
          seekTo((origStart + origEnd) / 2);
        }
      }
      document.addEventListener('pointermove', onMove);
      document.addEventListener('pointerup', onUp);
    });

    // 右端ハンドル = 終了時刻のみ変更
    const rHandle = document.createElement('div');
    rHandle.style.cssText = 'position:absolute;right:0;top:0;width:6px;height:100%;cursor:ew-resize;background:rgba(0,0,0,0.15);';
    clip.appendChild(rHandle);
    rHandle.addEventListener('pointerdown', (downEv) => {
      downEv.preventDefault(); downEv.stopPropagation();
      const startX = downEv.clientX;
      const origEnd = el.end;
      function onMove(ev) {
        const dtSec = (ev.clientX - startX) / PX_PER_SEC;
        el.end = Math.max(el.start + 0.1, Math.min(state.duration, origEnd + dtSec));
        clip.style.width = Math.max(16, (el.end - el.start) * PX_PER_SEC) + 'px';
      }
      function onUp() {
        document.removeEventListener('pointermove', onMove);
        document.removeEventListener('pointerup', onUp);
        applyTimeEdit(el);
      }
      document.addEventListener('pointermove', onMove);
      document.addEventListener('pointerup', onUp);
    });

    // 左端ハンドル = 開始時刻のみ変更
    const lHandle = document.createElement('div');
    lHandle.style.cssText = 'position:absolute;left:0;top:0;width:6px;height:100%;cursor:ew-resize;background:rgba(0,0,0,0.15);';
    clip.appendChild(lHandle);
    lHandle.addEventListener('pointerdown', (downEv) => {
      downEv.preventDefault(); downEv.stopPropagation();
      const startX = downEv.clientX;
      const origStart = el.start;
      function onMove(ev) {
        const dtSec = (ev.clientX - startX) / PX_PER_SEC;
        el.start = Math.max(0, Math.min(el.end - 0.1, origStart + dtSec));
        clip.style.left = (el.start * PX_PER_SEC) + 'px';
        clip.style.width = Math.max(16, (el.end - el.start) * PX_PER_SEC) + 'px';
      }
      function onUp() {
        document.removeEventListener('pointermove', onMove);
        document.removeEventListener('pointerup', onUp);
        applyTimeEdit(el);
      }
      document.addEventListener('pointermove', onMove);
      document.addEventListener('pointerup', onUp);
    });
  }

  function applyTimeEdit(el) {
    if (el.track === 'scene_track' || el.track === 'overlays' || el.track === 'emphasis' || el.track === 'captions') {
      recordEdit(el.id, { start: round3(el.start), end: round3(el.end) });
    } else {
      // negations/affirmations/insights/surprises: at + duration.
      // duration_locked tells backend.py to trust this human-set length
      // instead of flooring it to 1.8s (that floor exists only to catch
      // LLM-chosen durations that are unintentionally too short — see
      // `_flatten_stings` in backend.py).
      recordEdit(el.id, { at: round3(el.start), duration: round3(el.end - el.start), duration_locked: true });
    }
    setStatus(el.label + ' の時刻を変更 (未保存・プレビュー再構築で反映)');
    if (el.note) { noteBox.textContent = '⚠ ' + el.label + ': ' + el.note; }
  }

  // 字幕クリップのダブルクリックで開くインラインテキスト編集。
  // ネイティブの prompt() は使わない(ヘッドレス自動テストで固まる上、
  // ページ全体をブロックする UX も良くないため)。
  function openTextEditor(el, clip) {
    const rect = clip.getBoundingClientRect();
    const input = document.createElement('input');
    input.type = 'text';
    input.value = el.text || el.label || '';
    input.style.cssText = 'position:fixed;left:' + rect.left + 'px;top:' + (rect.bottom + 4) + 'px;'
      + 'z-index:1000;font-size:12px;padding:2px 4px;min-width:160px;border:2px solid #2196f3;border-radius:3px;';
    document.body.appendChild(input);
    input.focus();
    input.select();
    let committed = false;
    function commit() {
      // Enter で確定 → input.remove() がフォーカス中の要素を消すため
      // 'blur' も発火し、そのハンドラが再度 commit() を呼んで二重に
      // remove() してしまう(既に外れたノードへの remove は例外になる)。
      // ここで一度だけ実行されるようガードする。
      if (committed) return;
      committed = true;
      const newText = input.value;
      input.remove();
      if (newText === (el.text || el.label || '')) return;
      el.text = newText; el.label = newText;
      clip.textContent = newText;
      clip.title = newText;
      recordEdit(el.id, { text: newText });
      setStatus(el.label + ' のテキストを変更 (未保存・プレビュー再構築で反映)');
      // ライブプレビューにも反映(iframe内の実要素のテキストを直接差し替え)
      try {
        const liveEl = iframeEl && iframeEl.contentDocument
          ? iframeEl.contentDocument.querySelector('[data-plan-id="' + el.id + '"] .caption')
          : null;
        if (liveEl) liveEl.textContent = newText;
      } catch (e) { /* ignore */ }
    }
    input.addEventListener('keydown', (ev) => {
      if (ev.key === 'Enter') { ev.preventDefault(); commit(); }
      if (ev.key === 'Escape') { ev.preventDefault(); committed = true; input.remove(); }
    });
    input.addEventListener('blur', commit);
  }

  function round3(n) { return Math.round(n * 1000) / 1000; }

  function pendingEditsList() {
    return Object.keys(state.pendingEdits).map((id) => Object.assign({ id }, state.pendingEdits[id]));
  }

  // ── サーバー呼び出し ──────────────────────────────────────
  async function doOpen() {
    const video = videoSelect.value, avatar = avatarSelect.value;
    if (!video) { setStatus('動画を選択してください'); return; }
    state.videoName = video; state.avatarName = avatar;
    setStatus('プレビューを構築中…');
    openBtn.disabled = true;
    try {
      const res = await server.rebuild_preview(video, avatar, '[]');
      applyServerResult(res);
      state.pendingEdits = {};
      saveBtn.disabled = true; rebuildBtn.disabled = false; renderBtn.disabled = false;
      await refreshVersions();
      // Tell the BGM-upload widget (a separate, real gr.File component —
      // it needs Gradio's own upload endpoint, which this custom HTML
      // block can't provide) which project is now open.
      trigger('opened', { video: video });
      setStatus('読み込み完了: ' + video);
    } catch (e) {
      setStatus('❌ 読み込み失敗: ' + String(e));
    } finally {
      openBtn.disabled = false;
    }
  }

  async function doRebuild() {
    setStatus('プレビュー再構築中…');
    rebuildBtn.disabled = true;
    try {
      const res = await server.rebuild_preview(state.videoName, state.avatarName, JSON.stringify(pendingEditsList()));
      applyServerResult(res);
      setStatus('プレビューを更新しました');
    } catch (e) {
      setStatus('❌ 再構築失敗: ' + String(e));
    } finally {
      rebuildBtn.disabled = false;
    }
  }

  async function applyServerResult(res) {
    state.indexUrl = res.index_url;
    state.cacheBust = res.cache_bust;
    state.duration = res.duration_seconds;
    state.width = res.width; state.height = res.height;
    state.elements = res.elements;
    bgmCheckbox.checked = !!res.bgm;
    bgmCheckbox.disabled = false;
    if (typeof res.bgm_volume === 'number') {
      bgmVolSlider.value = String(res.bgm_volume);
      bgmVolValue.textContent = res.bgm_volume.toFixed(2);
    }
    bgmVolSlider.disabled = false;
    previewAudioBtn.disabled = false;
    previewAudioBtn.textContent = '▶ 音声プレビュー';
    scrubber.max = String(state.duration);
    await loadIframe();
    renderTimeline();
    seekTo(Math.min(state.playhead, state.duration));
  }

  async function refreshVersions() {
    try {
      const versions = await server.list_versions(state.videoName);
      versionSelect.innerHTML = '';
      const ph = document.createElement('option'); ph.value = ''; ph.textContent = 'バージョン履歴 (' + versions.length + ')';
      versionSelect.appendChild(ph);
      for (const v of versions) {
        const opt = document.createElement('option');
        opt.value = String(v.version);
        opt.textContent = 'v' + v.version + (v.note ? ' — ' + v.note : '');
        versionSelect.appendChild(opt);
      }
      revertBtn.disabled = versions.length === 0;
    } catch (e) { /* versions is best-effort */ }
  }

  openBtn.addEventListener('click', doOpen);
  rebuildBtn.addEventListener('click', doRebuild);
  bgmCheckbox.addEventListener('change', async () => {
    const enabled = bgmCheckbox.checked;
    bgmCheckbox.disabled = true;
    try {
      await server.set_bgm(state.videoName, enabled);
      setStatus((enabled ? 'BGMをONにしました' : 'BGMをOFFにしました') + '(保存済み・次の動画生成/プレビュー再構築から反映)');
    } catch (e) {
      bgmCheckbox.checked = !enabled;
      setStatus('❌ BGM設定の変更に失敗: ' + String(e));
    } finally {
      bgmCheckbox.disabled = false;
    }
  });

  bgmVolSlider.addEventListener('input', () => {
    bgmVolValue.textContent = parseFloat(bgmVolSlider.value).toFixed(2);
  });
  bgmVolSlider.addEventListener('change', async () => {
    const vol = parseFloat(bgmVolSlider.value);
    bgmVolSlider.disabled = true;
    try {
      await server.set_bgm_volume(state.videoName, vol);
      setStatus('BGM音量を ' + vol.toFixed(2) + ' にしました(保存済み・次の動画生成/プレビュー再構築から反映)');
    } catch (e) {
      setStatus('❌ BGM音量の変更に失敗: ' + String(e));
    } finally {
      bgmVolSlider.disabled = false;
    }
  });

  // iframe 内の実際の音声(BGMミックス込み)をそのまま再生/一時停止する
  // だけの単純なプレイヤー。再生位置はスクラバーの現在地から始める。
  previewAudioBtn.addEventListener('click', async () => {
    const audioEl = iframeEl && iframeEl.contentDocument
      ? iframeEl.contentDocument.querySelector('audio[data-track-index="10"]')
      : null;
    if (!audioEl) { setStatus('❌ プレビュー音声が見つかりません(先にプレビューを開いてください)'); return; }
    if (audioEl.paused) {
      audioEl.currentTime = state.playhead;
      // .play() はブラウザの自動再生制限で拒否されることがあり(iframe
      // 内メディアの再生はここで気づかず無視すると、ボタン表示だけ
      // 「⏸ 停止」になって実際には何も鳴らず、次のクリックでも
      // audioEl.paused が true のままなので再生し直そうとして
      // 「停止ボタンが効かない」ように見えてしまう)、必ず結果を待って
      // 失敗時は表示を元に戻す。
      //
      // ボタンを再生中は disabled にしておくのも重要: HTMLMediaElement
      // の `paused` は play() を呼んだ瞬間に同期的に false になる仕様
      // なので、play() の Promise が解決する前に連打すると、2回目の
      // クリックが「もう再生中」と誤認して pause() を呼んでしまい、
      // 1回目の play() が
      // "AbortError: play() request was interrupted by a call to
      // pause()" で中断される — 実際に鳴っているはずの音が鳴らない
      // (無音になる)原因になる。disabled にして連打自体を防ぐ。
      previewAudioBtn.disabled = true;
      try {
        await audioEl.play();
        audioEl.addEventListener('ended', () => { previewAudioBtn.textContent = '▶ 音声プレビュー'; }, { once: true });
        previewAudioBtn.textContent = '⏸ 停止';
      } catch (e) {
        setStatus('❌ 音声の再生に失敗しました(ブラウザの自動再生制限の可能性): ' + String(e));
      } finally {
        previewAudioBtn.disabled = false;
      }
    } else {
      audioEl.pause();
      previewAudioBtn.textContent = '▶ 音声プレビュー';
    }
  });

  saveBtn.addEventListener('click', () => {
    setStatus('保存中…');
    trigger('save', { video: state.videoName, edits: JSON.stringify(pendingEditsList()) });
    // trigger() は片方向通知(Python側の完了を待てない)なので、ローカルの
    // 未保存状態はここでクリアしつつ、少し待ってからバージョン一覧を
    // 再取得する(ファイルI/Oはローカルなので通常1〜2秒で終わる想定)。
    state.pendingEdits = {};
    saveBtn.disabled = true;
    setTimeout(refreshVersions, 1500);
  });

  revertBtn.addEventListener('click', () => {
    if (!versionSelect.value) { setStatus('戻すバージョンを選択してください'); return; }
    setStatus('バージョンを復元中…');
    trigger('revert', { video: state.videoName, version: versionSelect.value });
    setTimeout(refreshVersions, 1500);
  });

  renderBtn.addEventListener('click', () => {
    if (!confirm('現在のプランでフル動画生成を開始します。数分かかります。よろしいですか？')) return;
    setStatus('動画生成をリクエストしました (完了まで画面はブロックされません)');
    // ドラッグした位置/時刻はここまで pendingEdits(メモリ上)にしか
    // 無い — 「プレビュー再構築」しても edit_plan.json には書かれず、
    // 別途「バージョン保存」を押すまでディスクに残らない。「今のプラン
    // で動画生成」を押した時点の見た目をそのまま焼き込みたいので、
    // 保存済みかどうかに関わらず今の pendingEdits を必ず一緒に送り、
    // Python 側 (on_start_render) でレンダー前に新バージョンとして
    // 保存させる — バージョン保存を別途押す一手間を無くす。
    // イベント名は 'render' ではなく 'startRender' — gr.HTML/Component は
    // 既に `.render()` という組み込みメソッドを持っており、同名だと
    // __getattr__ に処理が渡らず組み込みメソッドの方が優先されてしまう。
    trigger('startRender', {
      video: state.videoName,
      avatar: state.avatarName,
      edits: JSON.stringify(pendingEditsList()),
    });
    state.pendingEdits = {};
    saveBtn.disabled = true;
    setTimeout(refreshVersions, 1500);
  });

  // save/revert/startRender の結果通知を Python 側から受け取るための
  // イベント。`trigger()` を呼んだ側(このJS)はその戻り値を待たない
  // 片方向通知なので、結果はここでは待たない — Python 側が別途
  // gr.Markdown 等を更新する。

  // ── 動画生成完了後の自動オープン ──────────────────────────
  // ③動画生成タブでレンダリングが完了すると、Python側がこの
  // gr.HTML の value を「initialVideo 付きの新しい config」に更新する
  // (`_editor_initial_html(initial_video=...)`、app.py の vid_btn.click
  // 出力に edit_stage を含めている)。value 更新は html_template の
  // 再レンダリング(=このDOMを丸ごと作り直す editorMain の再実行)を
  // 経由するので、cfg.initialVideo があれば選択→開くまで自動で行う。
  if (cfg.initialVideo && cfg.videos.includes(cfg.initialVideo)) {
    videoSelect.value = cfg.initialVideo;
    if (cfg.initialAvatar && cfg.avatars.includes(cfg.initialAvatar)) {
      avatarSelect.value = cfg.initialAvatar;
    }
    setStatus('動画生成が完了しました。プレビューを自動で開いています…');
    doOpen();
  }
}

editorMain(element, props);
// Python 側で value が更新されるたび(動画生成完了時など)に
// editorMain を再実行し、新しい config(initialVideo 等)を反映する。
// html_template のデフォルト("${value}")により、value 更新時点で
// element の中身は既に新しい config-div に差し替わっている — その
// 差し替え後に呼ばれるのが watch() のコールバックなので安全。
watch('value', () => editorMain(element, props));
