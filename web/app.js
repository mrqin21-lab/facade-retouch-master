/* 外墙精修大师 V1.1 — 极简 3 步流 · 自动 4K · 右键拖动 · 旋转微调 · 一键直存 */
(() => {
  "use strict";

  const $ = (id) => document.getElementById(id);
  const isMac = /mac/i.test(navigator.platform || navigator.userAgent || "");
  const modKey = isMac ? "Cmd" : "Ctrl";

  const state = {
    server: null,
    tool: "hand", // hand | rect | polygon | brush
    peekRaw: false,
    peekKjl: false,

    scale: 1,
    offsetX: 0,
    offsetY: 0,
    imgW: 0,
    imgH: 0,

    imgComposed: null,
    imgRaw: null,
    imgKjlAligned: null,
    imgLoadedVersion: -1,
    imgLoadedBaseVer: -1,
    imgLoadedKjlKey: "",

    selectedId: null,
    undoStack: [],
    redoStack: [],

    spaceDown: false,
    panning: false,
    panStartX: 0,
    panStartY: 0,
    panOriginX: 0,
    panOriginY: 0,

    rectStart: null,
    rectCur: null,
    polyPoints: [],
    mouseImg: null,
    mouseScreen: null,
    brushDrawing: false,
    brushStrokes: [],
    brushRadius: 28,

    pendingFmt: "png",
    lastExportPath: "",

    // 模式 A：直接拖选区虚线框 8 个白色控制点改大小（绝不扯变形里面的酷家乐原图）
    draggingRectHandle: null, // nw|n|ne|e|se|s|sw|w
    rectResizeStartShape: null,
    rectResizeStartImg: null,

    // 模式 B：PS 式「半透明手动对齐」（实时拖动位置 + 拖四边独立拉宽拉高）
    manualAlignOn: false,
    manualAlignImg: null, // 按自动基准矩阵 H_patch 渲染的纯酷家乐局部原图
    manualAlignBgImg: null, // 不含当前编辑图层的干净合成底图
    manualAlignLayerId: null,
    manualAlignAlpha: 0.55,
    manualDraft: null, // { dx, dy, sx, sy, angle }
    maDragMode: null, // move | n | s | e | w
    maDragStartImg: null,
    maDragStartDraft: null,
  };

  const canvas = $("mainCanvas");
  const ctx = canvas.getContext("2d");
  let updateTimer = null;
  let globalTimer = null;
  let nudgeUndoTimer = null;
  let nudgeUndoOpen = false;
  let imageLoadSeq = 0;
  let mutationSeq = 0;
  let layerFlushBusy = false;
  let pendingLayerUpdate = null; // { id, patch }
  let globalFlushBusy = false;
  let pendingGlobal = null; // { clarity, sharpen }

  function showToast(msg, ms = 2400) {
    const el = $("toast");
    el.textContent = msg;
    el.classList.remove("hidden");
    clearTimeout(showToast._t);
    showToast._t = setTimeout(() => el.classList.add("hidden"), ms);
  }

  function showSaveBanner(path, infoText) {
    state.lastExportPath = path;
    $("saveBannerText").textContent = infoText;
    $("saveBanner").classList.remove("hidden");
    clearTimeout(showSaveBanner._t);
    showSaveBanner._t = setTimeout(() => $("saveBanner").classList.add("hidden"), 7500);
  }

  function setBusy(on, text = "正在处理...", sub = "本地显卡全速运行中，请稍候") {
    const el = $("busyOverlay");
    if (on) {
      $("busyText").textContent = text;
      $("busySub").textContent = sub;
      el.classList.remove("hidden");
    } else {
      el.classList.add("hidden");
    }
  }

  const DISCONNECT_MSG = "本地后台引擎已断开，请关闭窗口后重新双击桌面“外墙精修大师”打开";

  function normalizeNetErr(err) {
    if (err && (err.name === "TypeError" || /failed to fetch/i.test(String(err.message || "")))) {
      return new Error(DISCONNECT_MSG);
    }
    return err;
  }

  async function apiJson(url, payload, opts = {}) {
    let res;
    try {
      res = await fetch(url, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload || {}),
        ...opts,
      });
    } catch (err) {
      throw normalizeNetErr(err);
    }
    const data = await res.json();
    if (!res.ok || data.ok === false) {
      throw new Error(data.error || `请求失败 (${res.status})`);
    }
    return data;
  }

  function fmtSize(sz) {
    if (!sz || sz.length !== 2) return "";
    const tag = Math.max(sz[0], sz[1]) >= 3400 ? "4K " : Math.max(sz[0], sz[1]) >= 1900 ? "2K " : "";
    return `${tag}${sz[0]}×${sz[1]}`;
  }

  function shortDir(path) {
    if (!path) return "";
    if (path.length <= 24) return path;
    return "…" + path.slice(-22);
  }

  function cloneLayers(layers) {
    return JSON.parse(JSON.stringify(layers || []));
  }

  function makeSnapshot() {
    if (!state.server) return null;
    return {
      layers: cloneLayers(state.server.layers),
      clarity: Number(state.server.clarity ?? 0),
      sharpen: Number(state.server.sharpen ?? 0),
    };
  }

  function pushUndo(snap = null) {
    const entry = snap || makeSnapshot();
    if (!entry) return;
    state.undoStack.push(entry);
    if (state.undoStack.length > 40) state.undoStack.shift();
    state.redoStack = [];
    syncUndoButtons();
  }

  function syncUndoButtons() {
    $("btnUndo").disabled = state.undoStack.length === 0;
    $("btnRedo").disabled = state.redoStack.length === 0;
  }

  // 为滑块绑定连续拖动单次撤销记录：开始拖动记录快照，首次 input 时压入撤销栈
  function bindUndoSlider(el, onInputValue) {
    let pendingSnap = null;
    let pushed = false;
    const reset = () => { pendingSnap = null; pushed = false; };
    el.addEventListener("pointerdown", () => {
      pendingSnap = makeSnapshot();
      pushed = false;
    });
    el.addEventListener("keydown", () => {
      if (!pendingSnap) {
        pendingSnap = makeSnapshot();
        pushed = false;
      }
    });
    el.addEventListener("input", (e) => {
      if (!pushed) {
        pushUndo(pendingSnap || makeSnapshot());
        pushed = true;
      }
      onInputValue(e);
    });
    el.addEventListener("pointerup", reset);
    el.addEventListener("change", reset);
    el.addEventListener("blur", reset);
  }

  function clearPendingMutations() {
    clearTimeout(updateTimer);
    clearTimeout(globalTimer);
    clearTimeout(nudgeUndoTimer);
    updateTimer = null;
    globalTimer = null;
    nudgeUndoTimer = null;
    nudgeUndoOpen = false;
    pendingLayerUpdate = null;
    pendingGlobal = null;
  }

  // ---------------- 图像加载与坐标换算 ----------------

  function loadImage(url) {
    return new Promise((resolve, reject) => {
      const im = new Image();
      im.onload = () => resolve(im);
      im.onerror = reject;
      im.src = url;
    });
  }

  async function syncImagesFromServer(fitOnFirst = false) {
    const s = state.server;
    if (!s || !s.has_doubao) return;
    const reqSeq = ++imageLoadSeq;
    const targetVer = s.version;
    const targetBaseVer = s.base_version;

    const tasks = [];
    let loadedComp = null;
    let loadedRaw = null;
    if (targetVer !== state.imgLoadedVersion || !state.imgComposed) {
      tasks.push(
        loadImage(`/api/image/composed?v=${targetVer}`).then((im) => {
          loadedComp = im;
        })
      );
    }
    if (targetBaseVer !== state.imgLoadedBaseVer || !state.imgRaw) {
      tasks.push(
        loadImage(`/api/image/raw?v=${targetBaseVer}`).then((im) => {
          loadedRaw = im;
        })
      );
    }
    if (tasks.length) await Promise.all(tasks);

    // 防止慢返回的旧图覆盖最新画面
    if (loadedComp && targetVer >= state.imgLoadedVersion) {
      state.imgComposed = loadedComp;
      state.imgLoadedVersion = targetVer;
    }
    if (loadedRaw && targetBaseVer >= state.imgLoadedBaseVer) {
      state.imgRaw = loadedRaw;
      state.imgLoadedBaseVer = targetBaseVer;
    }
    if (reqSeq !== imageLoadSeq) return;

    const prevW = state.imgW;
    state.imgW = s.base_size ? s.base_size[0] : (state.imgComposed ? state.imgComposed.naturalWidth : 0);
    state.imgH = s.base_size ? s.base_size[1] : (state.imgComposed ? state.imgComposed.naturalHeight : 0);

    $("emptyState").classList.add("hidden");
    canvas.classList.remove("hidden");
    resizeCanvas();

    if (fitOnFirst || (prevW === 0 && state.imgW > 0)) {
      fitToWindow();
    } else if (prevW > 0 && prevW !== state.imgW) {
      const ratio = prevW / state.imgW;
      state.scale *= ratio;
      render();
    } else {
      render();
    }
    $("canvasResText").textContent = fmtSize([state.imgW, state.imgH]);
    updateZoomText();
  }

  function resizeCanvas() {
    const stage = $("canvasStage");
    const dpr = window.devicePixelRatio || 1;
    const w = stage.clientWidth;
    const h = stage.clientHeight - 28;
    canvas.style.width = `${w}px`;
    canvas.style.height = `${h}px`;
    canvas.style.marginBottom = "28px";
    canvas.width = Math.max(1, Math.round(w * dpr));
    canvas.height = Math.max(1, Math.round(h * dpr));
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  }

  function getViewSize() {
    return { vw: canvas.clientWidth || 1, vh: canvas.clientHeight || 1 };
  }

  function fitToWindow() {
    if (!state.imgW || !state.imgH) return;
    const { vw, vh } = getViewSize();
    const pad = 26;
    const sx = (vw - pad * 2) / state.imgW;
    const sy = (vh - pad * 2) / state.imgH;
    state.scale = Math.max(0.05, Math.min(sx, sy));
    state.offsetX = (vw - state.imgW * state.scale) * 0.5;
    state.offsetY = (vh - state.imgH * state.scale) * 0.5;
    updateZoomText();
    render();
  }

  function setZoom100() {
    if (!state.imgW || !state.imgH) return;
    const { vw, vh } = getViewSize();
    const cxImg = (vw * 0.5 - state.offsetX) / state.scale;
    const cyImg = (vh * 0.5 - state.offsetY) / state.scale;
    state.scale = 1.0;
    state.offsetX = vw * 0.5 - cxImg * state.scale;
    state.offsetY = vh * 0.5 - cyImg * state.scale;
    updateZoomText();
    render();
  }

  function screenToImg(sx, sy) {
    return { x: (sx - state.offsetX) / state.scale, y: (sy - state.offsetY) / state.scale };
  }

  function imgToScreen(ix, iy) {
    return { x: ix * state.scale + state.offsetX, y: iy * state.scale + state.offsetY };
  }

  function clampImgPt(pt) {
    return { x: Math.max(0, Math.min(state.imgW, pt.x)), y: Math.max(0, Math.min(state.imgH, pt.y)) };
  }

  function updateZoomText() {
    $("zoomText").textContent = `${Math.round(state.scale * 100)}%`;
  }

  // ---------------- 画布渲染 ----------------

  function render() {
    const { vw, vh } = getViewSize();
    ctx.clearRect(0, 0, vw, vh);
    if (!state.imgComposed || !state.imgW) return;

    const dx = state.offsetX;
    const dy = state.offsetY;
    const dw = state.imgW * state.scale;
    const dh = state.imgH * state.scale;

    ctx.save();
    ctx.shadowColor = "rgba(0,0,0,0.55)";
    ctx.shadowBlur = 24;
    ctx.fillStyle = "#0e1116";
    ctx.fillRect(dx, dy, dw, dh);
    ctx.restore();

    ctx.imageSmoothingEnabled = state.scale < 1.8;
    ctx.imageSmoothingQuality = "high";

    if (state.peekRaw && state.imgRaw) {
      ctx.drawImage(state.imgRaw, dx, dy, dw, dh);
      drawCornerLabel(dx + 12, dy + 12, "豆包原图（松开 \\ 恢复成品）", "#f08c6e");
    } else if (state.manualAlignOn && state.manualDraft) {
      // 半透明手动对齐底层显示不含当前图层的干净合成底图，避免旧补丁重影干扰
      const bgImg = state.manualAlignBgImg || state.imgRaw || state.imgComposed;
      ctx.drawImage(bgImg, dx, dy, dw, dh);
      const sel = state.server && state.server.layers.find((x) => x.id === state.manualAlignLayerId);
      if (sel && sel.work_box && state.manualAlignImg) {
        drawManualAlignOverlay(sel);
      }
    } else {
      ctx.drawImage(state.imgComposed, dx, dy, dw, dh);
    }

    if (state.selectedId && state.server && !state.peekRaw && !state.manualAlignOn) {
      const sel = state.server.layers.find((x) => x.id === state.selectedId);
      if (sel && sel.visible) {
        drawLayerOutline(sel, true);
        if (sel.shape && sel.shape.type === "rect") drawRectResizeHandles(sel.shape);
      }
    }

    // 按住 Q 键半透明透视对照酷家乐原图（支持边对照边拉框）
    if (state.peekKjl && state.imgKjlAligned && !state.peekRaw) {
      ctx.save();
      ctx.globalAlpha = 0.55;
      ctx.drawImage(state.imgKjlAligned, dx, dy, dw, dh);
      ctx.restore();
      drawCornerLabel(dx + 12, Math.max(12, dy + 12), "透视酷家乐原图（松开 Q 恢复）", "#6eb4ff");
    }

    if (state.rectStart && state.rectCur) {
      const p1 = imgToScreen(state.rectStart.x, state.rectStart.y);
      const p2 = imgToScreen(state.rectCur.x, state.rectCur.y);
      ctx.save();
      ctx.fillStyle = "rgba(238, 198, 116, 0.14)";
      ctx.strokeStyle = "#eec674";
      ctx.lineWidth = 2;
      ctx.setLineDash([6, 4]);
      ctx.fillRect(p1.x, p1.y, p2.x - p1.x, p2.y - p1.y);
      ctx.strokeRect(p1.x, p1.y, p2.x - p1.x, p2.y - p1.y);
      ctx.restore();
    }

    if (state.polyPoints.length > 0) {
      ctx.save();
      ctx.strokeStyle = "#eec674";
      ctx.fillStyle = "rgba(238, 198, 116, 0.14)";
      ctx.lineWidth = 2;
      ctx.beginPath();
      state.polyPoints.forEach((p, idx) => {
        const sp = imgToScreen(p[0], p[1]);
        if (idx === 0) ctx.moveTo(sp.x, sp.y);
        else ctx.lineTo(sp.x, sp.y);
      });
      if (state.mouseImg) {
        const mp = imgToScreen(state.mouseImg.x, state.mouseImg.y);
        ctx.lineTo(mp.x, mp.y);
      }
      if (state.polyPoints.length >= 3) ctx.closePath();
      ctx.fill();
      ctx.stroke();

      state.polyPoints.forEach((p, idx) => {
        const sp = imgToScreen(p[0], p[1]);
        ctx.beginPath();
        ctx.arc(sp.x, sp.y, idx === 0 ? 5.5 : 4, 0, Math.PI * 2);
        ctx.fillStyle = idx === 0 ? "#4ad998" : "#eec674";
        ctx.fill();
        ctx.strokeStyle = "#161b23";
        ctx.lineWidth = 1.5;
        ctx.stroke();
      });
      ctx.restore();
    }

    if (state.brushStrokes.length > 0) {
      ctx.save();
      ctx.lineCap = "round";
      ctx.lineJoin = "round";
      ctx.strokeStyle = "rgba(238, 198, 116, 0.42)";
      ctx.fillStyle = "rgba(238, 198, 116, 0.42)";
      for (const st of state.brushStrokes) {
        const rScr = Math.max(1.5, st.radius * state.scale);
        if (st.points.length === 1) {
          const sp = imgToScreen(st.points[0][0], st.points[0][1]);
          ctx.beginPath();
          ctx.arc(sp.x, sp.y, rScr, 0, Math.PI * 2);
          ctx.fill();
        } else if (st.points.length >= 2) {
          ctx.lineWidth = rScr * 2;
          ctx.beginPath();
          st.points.forEach((p, i) => {
            const sp = imgToScreen(p[0], p[1]);
            if (i === 0) ctx.moveTo(sp.x, sp.y);
            else ctx.lineTo(sp.x, sp.y);
          });
          ctx.stroke();
        }
      }
      ctx.restore();
    }

    if (state.tool === "brush" && !state.spaceDown && state.mouseScreen) {
      ctx.save();
      ctx.strokeStyle = "#eec674";
      ctx.lineWidth = 1.6;
      ctx.beginPath();
      ctx.arc(state.mouseScreen.x, state.mouseScreen.y, state.brushRadius * state.scale, 0, Math.PI * 2);
      ctx.stroke();
      ctx.restore();
    }
  }

  function measureLabel(text) {
    ctx.save();
    ctx.font = '600 11px "Microsoft YaHei UI", sans-serif';
    const w = ctx.measureText(text).width + 18;
    ctx.restore();
    return w;
  }

  function drawCornerLabel(x, y, text, color) {
    ctx.save();
    ctx.font = '600 11px "Microsoft YaHei UI", sans-serif';
    const w = ctx.measureText(text).width + 18;
    ctx.fillStyle = "rgba(15, 19, 25, 0.80)";
    ctx.strokeStyle = "rgba(255,255,255,0.14)";
    ctx.lineWidth = 1;
    roundRect(ctx, x, y, w, 24, 5);
    ctx.fill();
    ctx.stroke();
    ctx.fillStyle = color;
    ctx.fillText(text, x + 9, y + 16);
    ctx.restore();
  }

  function roundRect(c, x, y, w, h, r) {
    c.beginPath();
    c.moveTo(x + r, y);
    c.arcTo(x + w, y, x + w, y + h, r);
    c.arcTo(x + w, y + h, x, y + h, r);
    c.arcTo(x, y + h, x, y, r);
    c.arcTo(x, y, x + w, y, r);
    c.closePath();
  }

  // ---- 模式 A：选中矩形虚线框 8 个白色控制点（只改选区大小，绝不扯变形里面的图） ----
  function getRectHandlePts(sh) {
    const x0 = sh.x, y0 = sh.y, x1 = sh.x + sh.w, y1 = sh.y + sh.h;
    const xm = (x0 + x1) * 0.5, ym = (y0 + y1) * 0.5;
    return [
      { id: "nw", x: x0, y: y0, cursor: "nwse-resize" },
      { id: "n",  x: xm, y: y0, cursor: "ns-resize" },
      { id: "ne", x: x1, y: y0, cursor: "nesw-resize" },
      { id: "e",  x: x1, y: ym, cursor: "ew-resize" },
      { id: "se", x: x1, y: y1, cursor: "nwse-resize" },
      { id: "s",  x: xm, y: y1, cursor: "ns-resize" },
      { id: "sw", x: x0, y: y1, cursor: "nesw-resize" },
      { id: "w",  x: x0, y: ym, cursor: "ew-resize" },
    ];
  }

  function drawRectResizeHandles(sh) {
    const pts = getRectHandlePts(sh);
    ctx.save();
    for (const h of pts) {
      const sp = imgToScreen(h.x, h.y);
      ctx.fillStyle = "#f4f7fc";
      ctx.strokeStyle = "#1b222e";
      ctx.lineWidth = 1.6;
      ctx.fillRect(sp.x - 4.5, sp.y - 4.5, 9, 9);
      ctx.strokeRect(sp.x - 4.5, sp.y - 4.5, 9, 9);
    }
    ctx.restore();
  }

  function hitRectResizeHandle(sx, sy) {
    if (state.manualAlignOn || !state.selectedId || !state.server) return null;
    const sel = state.server.layers.find((x) => x.id === state.selectedId);
    if (!sel || !sel.visible || !sel.shape || sel.shape.type !== "rect") return null;
    for (const h of getRectHandlePts(sel.shape)) {
      const sp = imgToScreen(h.x, h.y);
      if (Math.hypot(sx - sp.x, sy - sp.y) <= 9) return h;
    }
    return null;
  }

  // ---- 模式 B：PS 式半透明手动对齐（与后端共用稳定锚点 + 支持旋转命中） ----
  function getLayerPivotImg(sel) {
    if (Array.isArray(sel.align_pivot_global) && sel.align_pivot_global.length === 2) {
      return { x: Number(sel.align_pivot_global[0]), y: Number(sel.align_pivot_global[1]) };
    }
    const [wx0, wy0, wx1, wy1] = sel.work_box;
    const bp = sel.bbox_in_patch || [0, 0, wx1 - wx0, wy1 - wy0];
    return {
      x: wx0 + (Number(bp[0]) + Number(bp[2])) * 0.5,
      y: wy0 + (Number(bp[1]) + Number(bp[3])) * 0.5,
    };
  }

  function getManualAlignBoxImg(sel) {
    const [wx0, wy0, wx1, wy1] = sel.work_box;
    const bp = sel.bbox_in_patch || [0, 0, wx1 - wx0, wy1 - wy0];
    const pivot = getLayerPivotImg(sel);
    const d = state.manualDraft;
    // 选区框相对于固定锚点的偏移（旋转与缩放围绕 pivot 进行）
    const relX0 = (wx0 + Number(bp[0]) - pivot.x) * d.sx;
    const relY0 = (wy0 + Number(bp[1]) - pivot.y) * d.sy;
    const relX1 = (wx0 + Number(bp[2]) - pivot.x) * d.sx;
    const relY1 = (wy0 + Number(bp[3]) - pivot.y) * d.sy;
    const ncx = pivot.x + d.dx;
    const ncy = pivot.y + d.dy;
    return {
      pivotX: pivot.x,
      pivotY: pivot.y,
      ncx,
      ncy,
      relX0,
      relY0,
      relX1,
      relY1,
      origW: Number(bp[2]) - Number(bp[0]),
      origH: Number(bp[3]) - Number(bp[1]),
      angleRad: (Number(d.angle || 0) * Math.PI) / 180,
    };
  }

  function drawManualAlignOverlay(sel) {
    const [wx0, wy0, wx1, wy1] = sel.work_box;
    const d = state.manualDraft;
    const box = getManualAlignBoxImg(sel);

    // 1. 以固定锚点为原点将纯酷家乐局部原图实时变换叠在干净底图上
    ctx.save();
    ctx.globalAlpha = state.manualAlignAlpha;
    const pScr = imgToScreen(box.ncx, box.ncy);
    ctx.translate(pScr.x, pScr.y);
    ctx.rotate(box.angleRad);
    ctx.scale(d.sx * state.scale, d.sy * state.scale);
    ctx.drawImage(
      state.manualAlignImg,
      wx0 - box.pivotX,
      wy0 - box.pivotY,
      wx1 - wx0,
      wy1 - wy0
    );
    ctx.restore();

    // 2. 在旋转坐标系下绘制金色边框与 4 条边中点拉宽/拉高把手
    const lx0 = box.relX0 * state.scale;
    const ly0 = box.relY0 * state.scale;
    const lx1 = box.relX1 * state.scale;
    const ly1 = box.relY1 * state.scale;
    const lmx = (lx0 + lx1) * 0.5;
    const lmy = (ly0 + ly1) * 0.5;
    ctx.save();
    ctx.translate(pScr.x, pScr.y);
    ctx.rotate(box.angleRad);
    ctx.strokeStyle = "#eec674";
    ctx.lineWidth = 2;
    ctx.strokeRect(lx0, ly0, lx1 - lx0, ly1 - ly0);

    const edges = [
      { x: lmx, y: ly0, w: 26, h: 7 },
      { x: lmx, y: ly1, w: 26, h: 7 },
      { x: lx0, y: lmy, w: 7, h: 26 },
      { x: lx1, y: lmy, w: 7, h: 26 },
    ];
    for (const e of edges) {
      ctx.fillStyle = "#eec674";
      ctx.strokeStyle = "#161b23";
      ctx.lineWidth = 1.5;
      roundRect(ctx, e.x - e.w * 0.5, e.y - e.h * 0.5, e.w, e.h, 3.5);
      ctx.fill();
      ctx.stroke();
    }
    ctx.restore();
  }

  function hitManualAlignHandle(sx, sy) {
    if (!state.manualAlignOn || !state.manualDraft || !state.server) return null;
    const sel = state.server.layers.find((x) => x.id === state.manualAlignLayerId);
    if (!sel || !sel.work_box) return null;
    const box = getManualAlignBoxImg(sel);
    const pScr = imgToScreen(box.ncx, box.ncy);
    // 将屏幕坐标逆旋转到局部未旋转屏幕坐标系再做命中判断
    const vx = sx - pScr.x;
    const vy = sy - pScr.y;
    const c = Math.cos(-box.angleRad);
    const s = Math.sin(-box.angleRad);
    const lx = vx * c - vy * s;
    const ly = vx * s + vy * c;

    const lx0 = box.relX0 * state.scale;
    const ly0 = box.relY0 * state.scale;
    const lx1 = box.relX1 * state.scale;
    const ly1 = box.relY1 * state.scale;
    const lmx = (lx0 + lx1) * 0.5;
    const lmy = (ly0 + ly1) * 0.5;
    if (Math.abs(lx - lmx) <= 18 && Math.abs(ly - ly0) <= 10) return { mode: "n", cursor: "ns-resize" };
    if (Math.abs(lx - lmx) <= 18 && Math.abs(ly - ly1) <= 10) return { mode: "s", cursor: "ns-resize" };
    if (Math.abs(ly - lmy) <= 18 && Math.abs(lx - lx0) <= 10) return { mode: "w", cursor: "ew-resize" };
    if (Math.abs(ly - lmy) <= 18 && Math.abs(lx - lx1) <= 10) return { mode: "e", cursor: "ew-resize" };
    if (lx >= lx0 && lx <= lx1 && ly >= ly0 && ly <= ly1) return { mode: "move", cursor: "move" };
    return null;
  }

  function drawLayerOutline(layer, selected) {
    const sh = layer.shape;
    if (!sh) return;
    ctx.save();
    ctx.strokeStyle = selected ? "rgba(238, 198, 116, 0.72)" : "rgba(110, 175, 255, 0.45)";
    ctx.lineWidth = selected ? 1.4 : 1;
    ctx.setLineDash([5, 4]);
    if (sh.type === "rect") {
      const p1 = imgToScreen(sh.x, sh.y);
      ctx.strokeRect(p1.x, p1.y, sh.w * state.scale, sh.h * state.scale);
    } else if (sh.type === "polygon" && sh.points && sh.points.length >= 2) {
      ctx.beginPath();
      sh.points.forEach((p, idx) => {
        const sp = imgToScreen(p[0], p[1]);
        if (idx === 0) ctx.moveTo(sp.x, sp.y);
        else ctx.lineTo(sp.x, sp.y);
      });
      ctx.closePath();
      ctx.stroke();
    }
    ctx.restore();
  }

  // ---------------- UI 状态同步 ----------------

  function syncUI() {
    const s = state.server;
    if (!s) return;

    if (s.has_kjl) {
      $("badgeKjl").textContent = fmtSize(s.kjl_size);
      $("badgeKjl").classList.remove("hidden");
      $("dropKjl").classList.add("loaded");
      $("dropKjlMeta").textContent = `✓ ${s.kjl_name} (${fmtSize(s.kjl_size)})`;
    }
    if (s.has_doubao) {
      $("badgeDoubao").textContent = fmtSize(s.doubao_size);
      $("badgeDoubao").classList.remove("hidden");
      $("dropDoubao").classList.add("loaded");
      $("dropDoubaoMeta").textContent = `✓ ${s.doubao_name} (${fmtSize(s.doubao_size)})`;
    }

    const chip = $("globalAlignChip");
    if (s.has_kjl && s.has_doubao && s.global_align && s.global_align.level) {
      chip.classList.remove("hidden");
      const lv = s.global_align.level;
      chip.classList.toggle("warn", lv === "可微调");
      $("globalAlignText").textContent = `对齐：${lv}`;
    } else {
      chip.classList.add("hidden");
    }

    $("chkAuto4k").checked = Boolean(s.auto_4k);
    $("saveDirMini").textContent = `保存至：${shortDir(s.export_dir)} (${s.export_format.toUpperCase()})`;
    $("saveDirMini").title = `当前保存位置：${s.export_dir}\n点击修改保存位置`;

    if (s.upscaler) {
      $("engineTag").textContent = s.upscaler.available ? "显卡 4K 加速" : "软件高清放大";
      $("gpuTip").textContent = s.upscaler.available ? "已就绪：RTX 显卡 4K 超分" : "已就绪：高清放大模式";
    }

    document.querySelectorAll("[data-upscale]").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.upscale === s.upscale_mode);
    });
    if (s.upscale_info && s.upscale_info.dst_size) {
      const ds = fmtSize(s.upscale_info.dst_size);
      const t = s.upscale_info.elapsed_sec ? `，耗时 ${s.upscale_info.elapsed_sec}s` : "";
      $("upscaleInfo").textContent =
        s.upscale_mode === "none"
          ? `当前为原尺寸 (${ds})，可点上方「4K 高保真」拉回真 4K。`
          : `已提升至 ${ds}${t} · 默认已加通透清晰度。`;
    }

    $("sliderClarity").value = Math.round((s.clarity || 0) * 100);
    $("valClarity").textContent = Math.round((s.clarity || 0) * 100);
    $("sliderSharpen").value = Math.round((s.sharpen || 0) * 100);
    $("valSharpen").textContent = Math.round((s.sharpen || 0) * 100);

    $("btnQuickSave").disabled = !s.has_doubao;
    $("btnCopyWechat").disabled = !s.has_doubao;
    $("btnSwap").classList.toggle("hidden", !(s.has_kjl && s.has_doubao));
    $("btnReset").classList.toggle("hidden", !(s.has_kjl || s.has_doubao));

    if (!s.has_kjl && !s.has_doubao) {
      $("statusHint").textContent = `同时拖入两张图自动识别 · 自动 4K · 拉框即修 · ${modKey}+C 发微信 · ${modKey}+S 保存`;
    } else if (!s.has_kjl) {
      $("statusHint").textContent = "已导入豆包图 · 请再拖入酷家乐原图即可拉框救细节";
    } else if (!s.has_doubao) {
      $("statusHint").textContent = "已导入酷家乐原图 · 请再拖入豆包渲染图";
    } else {
      $("statusHint").textContent = `拉框即修 · 按住 Q 透视原图 · 右键拖动 · ${modKey}+C 复制发微信 · ${modKey}+S 保存 · 方向键微移`;
    }

    renderLayerList();
    renderLayerEditor();
    syncUndoButtons();
  }

  function renderLayerList() {
    const list = $("layerList");
    const layers = state.server ? state.server.layers : [];
    $("layerCount").textContent = `${layers.length} 处`;

    if (!layers.length) {
      list.innerHTML = `<div class="layer-empty">直接在图上<b>拉框</b>即可无损修复浮雕/福字/金线<br/>（右键或按住空格可拖动画面）</div>`;
      return;
    }

    list.innerHTML = "";
    for (let i = layers.length - 1; i >= 0; i--) {
      const layer = layers[i];
      const item = document.createElement("div");
      item.className = `layer-item${layer.id === state.selectedId ? " active" : ""}`;

      const eyeBtn = document.createElement("button");
      eyeBtn.className = `layer-eye${layer.visible ? "" : " off"}`;
      eyeBtn.title = layer.visible ? "隐藏此修复区" : "显示此修复区";
      eyeBtn.innerHTML = layer.visible ? "◉" : "○";
      eyeBtn.onclick = (e) => {
        e.stopPropagation();
        updateLayerImmediate(layer.id, { visible: !layer.visible }, true);
      };

      const meta = document.createElement("div");
      meta.className = "layer-meta";
      const nameEl = document.createElement("div");
      nameEl.className = "layer-name";
      nameEl.textContent = layer.name;
      nameEl.title = "双击重命名";
      nameEl.ondblclick = (e) => {
        e.stopPropagation();
        const nv = prompt("重命名此修复区域：", layer.name);
        if (nv && nv.trim()) updateLayerImmediate(layer.id, { name: nv.trim() }, true);
      };

      const sub = document.createElement("div");
      sub.className = "layer-sub";
      const modeTxt = layer.mode === "keep_color" ? "保原色" : "融光影";
      const lv = (layer.align && layer.align.level) || "良好";
      const qClass = lv === "精准" ? "good" : lv === "良好" ? "ok" : "warn";
      sub.innerHTML = `<span>${modeTxt}</span><span class="q-pill ${qClass}">${lv}</span>`;
      meta.appendChild(nameEl);
      meta.appendChild(sub);

      const delBtn = document.createElement("button");
      delBtn.className = "layer-del";
      delBtn.title = "删除此修复区";
      delBtn.innerHTML = "×";
      delBtn.onclick = async (e) => {
        e.stopPropagation();
        clearPendingMutations();
        pushUndo();
        const mySeq = ++mutationSeq;
        const data = await apiJson("/api/layers/delete", { id: layer.id });
        if (mySeq !== mutationSeq) return;
        state.server = data.state;
        if (state.selectedId === layer.id) state.selectedId = null;
        await syncImagesFromServer();
        syncUI();
      };

      item.appendChild(eyeBtn);
      item.appendChild(meta);
      item.appendChild(delBtn);
      item.onclick = () => {
        state.selectedId = layer.id;
        syncUI();
        render();
      };
      list.appendChild(item);
    }
  }

  function renderLayerEditor() {
    const box = $("layerEditor");
    const layer = state.server && state.server.layers.find((x) => x.id === state.selectedId);
    if (!layer) {
      box.classList.add("hidden");
      return;
    }
    box.classList.remove("hidden");
    $("editorTitle").textContent = layer.name;

    document.querySelectorAll("[data-align-mode]").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.alignMode === (layer.align_mode || "ortho"));
    });
    const maBtn = $("btnToggleManualAlign");
    const isMa = state.manualAlignOn && state.manualAlignLayerId === layer.id;
    maBtn.classList.toggle("active", isMa);
    maBtn.querySelector("span").textContent = isMa ? "✓ 半透明手动对齐中..." : "✋ 半透明手动对齐";

    document.querySelectorAll("[data-blend-mode]").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.blendMode === layer.mode);
    });
    $("colorKeepRow").classList.toggle("hidden", layer.mode !== "keep_color");

    $("sliderDetailGain").value = layer.detail_gain;
    $("valDetailGain").textContent = Number(layer.detail_gain).toFixed(2);
    $("sliderGrain").value = Math.round(layer.grain_weight * 100);
    $("valGrain").textContent = `${Math.round(layer.grain_weight * 100)}%`;
    $("sliderFeather").value = Math.round(layer.feather);
    $("valFeather").textContent = `${Math.round(layer.feather)} px`;
    $("sliderOpacity").value = Math.round(layer.opacity * 100);
    $("valOpacity").textContent = `${Math.round(layer.opacity * 100)}%`;
    $("sliderColorKeep").value = Math.round((layer.color_keep || 0.85) * 100);
    $("valColorKeep").textContent = `${Math.round((layer.color_keep || 0.85) * 100)}%`;

    const ang = Number(layer.manual_angle || 0).toFixed(1);
    $("nudgeReadout").textContent =
      `X:${Math.round(layer.manual_dx || 0)} Y:${Math.round(layer.manual_dy || 0)} ${ang}°`;
  }

  // ---------------- 后端操作 ----------------

  async function ensureKjlAlignedLoaded() {
    const s = state.server;
    if (!s || !s.has_kjl || !s.has_doubao) return;
    const key = `${s.base_version}|${s.kjl_name}|${s.upscale_mode}`;
    if (state.imgKjlAligned && state.imgLoadedKjlKey === key) return;
    try {
      const im = await loadImage(`/api/image/kjl_aligned?k=${encodeURIComponent(key)}&t=${Date.now()}`);
      state.imgKjlAligned = im;
      state.imgLoadedKjlKey = key;
    } catch (_) {}
  }

  async function afterImagesLoaded(fit) {
    state.imgLoadedKjlKey = "";
    state.imgKjlAligned = null;
    await syncImagesFromServer(fit);
    syncUI();

    const defMode = (state.server.default_upscale_mode && state.server.default_upscale_mode !== "none")
      ? state.server.default_upscale_mode
      : "4k_fidelity";
    if (
      state.server.has_doubao &&
      state.server.auto_4k &&
      state.server.upscale_mode === "none" &&
      state.server.upscaler &&
      state.server.upscaler.available &&
      state.server.doubao_size &&
      Math.max(state.server.doubao_size[0], state.server.doubao_size[1]) < 3400
    ) {
      await switchUpscale(defMode, true);
    }
    if (state.server.has_kjl && state.server.has_doubao) {
      setTool("rect");
      showToast("已就绪！直接拉框修复（按住 Q 可透视对照酷家乐原图）");
    }
  }

  async function uploadSmartFiles(fileList) {
    const files = Array.from(fileList || []).filter((f) => f && /^image\//i.test(f.type || "") || /\.(jpe?g|png|webp|jfif|bmp)$/i.test(f.name || ""));
    if (!files.length) return;
    setBusy(true, files.length >= 2 ? "正在智能识别双图..." : "正在智能识别并导入...", "自动分辨酷家乐白底原图与豆包渲染图");
    try {
      const fd = new FormData();
      files.slice(0, 2).forEach((f) => fd.append("files", f));
      const res = await fetch("/api/upload_smart", { method: "POST", body: fd });
      const data = await res.json();
      if (!res.ok || !data.ok) throw new Error(data.error || "导入失败");
      state.server = data.state;
      state.undoStack = [];
      state.redoStack = [];
      state.selectedId = null;
      await afterImagesLoaded(true);
      if (data.assigned && data.assigned.kjl && data.assigned.doubao) {
        showToast(`已自动识别：酷家乐(${data.assigned.kjl}) + 豆包(${data.assigned.doubao})`, 3200);
      }
    } catch (err) {
      showToast(normalizeNetErr(err).message, 4200);
    } finally {
      setBusy(false);
    }
  }

  async function copyWechat() {
    if (!state.server || !state.server.has_doubao) {
      showToast("当前没有可复制的图片");
      return;
    }
    setBusy(true, "正在复制高清成品到剪贴板...", `复制完直接去微信 ${modKey}+V 发送`);
    try {
      const data = await apiJson("/api/copy_clipboard", {});
      showToast(`✓ 已复制 (${data.size[0]}×${data.size[1]})，切到微信直接 ${modKey}+V 发送！`, 3400);
    } catch (err) {
      showToast(err.message, 4000);
    } finally {
      setBusy(false);
    }
  }

  async function swapImages() {
    setBusy(true, "正在互换两张图并重新对齐...", "稍候 1 秒");
    try {
      const data = await apiJson("/api/swap_images", {});
      state.server = data.state;
      state.selectedId = null;
      state.undoStack = [];
      state.redoStack = [];
      await afterImagesLoaded(true);
      showToast("已互换酷家乐原图与豆包渲染图");
    } catch (err) {
      showToast(err.message, 3500);
    } finally {
      setBusy(false);
    }
  }

  async function resetWorkspace() {
    try {
      const data = await apiJson("/api/reset", {});
      state.server = data.state;
      state.selectedId = null;
      state.manualAlignOn = false;
      state.manualAlignImg = null;
      state.manualAlignBgImg = null;
      $("manualAlignBar").classList.add("hidden");
      clearPendingMutations();
      state.undoStack = [];
      state.redoStack = [];
      state.imgComposed = null;
      state.imgRaw = null;
      state.imgKjlAligned = null;
      state.imgLoadedVersion = -1;
      state.imgLoadedBaseVer = -1;
      state.imgLoadedKjlKey = "";
      state.imgW = 0;
      state.imgH = 0;
      $("badgeKjl").classList.add("hidden");
      $("badgeDoubao").classList.add("hidden");
      $("dropKjl").classList.remove("loaded");
      $("dropDoubao").classList.remove("loaded");
      $("dropKjlMeta").textContent = "";
      $("dropDoubaoMeta").textContent = "";
      $("canvasResText").textContent = "—";
      canvas.classList.add("hidden");
      $("emptyState").classList.remove("hidden");
      setTool("hand");
      syncUI();
      showToast("已清空，可以拖入下一单双图了");
    } catch (err) {
      showToast(err.message, 3500);
    }
  }

  async function saveDefaultEnhance() {
    if (!state.server) return;
    const c = Number($("sliderClarity").value) / 100;
    const s = Number($("sliderSharpen").value) / 100;
    const mode = state.server.upscale_mode || "4k_fidelity";
    try {
      const data = await apiJson("/api/settings", {
        default_upscale_mode: mode,
        default_clarity: c,
        default_sharpen: s,
      });
      state.server = data.state;
      showToast(`已记住默认画质：清晰度 ${Math.round(c * 100)} / 微锐化 ${Math.round(s * 100)}`, 2800);
    } catch (err) {
      showToast(err.message, 3500);
    }
  }

  async function uploadFile(kind, file) {
    if (!file) return;
    setBusy(true, kind === "kjl" ? "正在导入酷家乐原图..." : "正在导入豆包渲染图...", "准备自动对齐画布");
    try {
      const fd = new FormData();
      fd.append("kind", kind);
      fd.append("file", file);
      const res = await fetch("/api/upload", { method: "POST", body: fd });
      const data = await res.json();
      if (!res.ok || !data.ok) throw new Error(data.error || "导入失败");
      state.server = data.state;
      state.undoStack = [];
      state.redoStack = [];
      state.selectedId = null;
      await afterImagesLoaded(kind === "doubao");
      if (!(state.server.has_kjl && state.server.has_doubao)) {
        showToast(kind === "kjl" ? "酷家乐原图已就绪" : "豆包渲染图已导入");
      }
    } catch (err) {
      showToast(normalizeNetErr(err).message, 4500);
    } finally {
      setBusy(false);
    }
  }

  async function switchUpscale(mode, silent = false) {
    if (!state.server || !state.server.has_doubao) {
      showToast("请先导入豆包渲染图");
      return;
    }
    if (state.server.upscale_mode === mode) return;
    const label = mode === "4k_fidelity" ? "4K 高保真" : mode === "4k_sharp" ? "4K 极锐版" : "原尺寸";
    setBusy(true, mode === "none" ? "正在切回原尺寸..." : `正在自动生成 ${label}...`, mode === "none" ? "瞬间完成" : "通常 8–15 秒，请稍候");
    try {
      clearPendingMutations();
      const mySeq = ++mutationSeq;
      const data = await apiJson("/api/upscale", { mode });
      if (mySeq !== mutationSeq) return;
      state.server = data.state;
      // 跨分辨率切换后清空撤销栈，避免旧分辨率快照错位
      state.undoStack = [];
      state.redoStack = [];
      await syncImagesFromServer();
      syncUI();
      syncUndoButtons();
      if (!silent) {
        const t = data.info && data.info.elapsed_sec ? `（${data.info.elapsed_sec}s）` : "";
        showToast(`已切换至 ${label}${t}`);
      }
    } catch (err) {
      showToast(err.message, 3600);
    } finally {
      setBusy(false);
    }
  }

  async function addLayer(shape) {
    if (!state.server || !state.server.has_kjl || !state.server.has_doubao) {
      showToast("请先同时导入「酷家乐原图」和「豆包渲染图」");
      return;
    }
    setBusy(true, "正在局部精准对齐并无损融合...", "自动去歪 · 平面拟合零重影");
    try {
      clearPendingMutations();
      pushUndo();
      const mySeq = ++mutationSeq;
      const data = await apiJson("/api/layers/add", { shape });
      if (mySeq !== mutationSeq) return;
      state.server = data.state;
      state.selectedId = data.layer.id;
      await syncImagesFromServer();
      syncUI();
      showToast(`已修复「${data.layer.name}」（对齐：${data.layer.align.level}）`);
    } catch (err) {
      showToast(err.message, 3600);
    } finally {
      setBusy(false);
    }
  }

  async function updateLayerImmediate(id, patch, saveUndo = false) {
    clearTimeout(updateTimer);
    updateTimer = null;
    if (pendingLayerUpdate && pendingLayerUpdate.id === id) {
      patch = { ...pendingLayerUpdate.patch, ...patch };
      pendingLayerUpdate = null;
    }
    if (saveUndo) pushUndo();
    const mySeq = ++mutationSeq;
    try {
      const data = await apiJson("/api/layers/update", { id, ...patch });
      if (mySeq !== mutationSeq) return;
      state.server = data.state;
      await syncImagesFromServer();
      syncUI();
    } catch (err) {
      showToast(err.message, 3200);
    }
  }

  async function flushLayerUpdate() {
    if (layerFlushBusy || !pendingLayerUpdate) return;
    const job = pendingLayerUpdate;
    pendingLayerUpdate = null;
    layerFlushBusy = true;
    const mySeq = ++mutationSeq;
    try {
      const data = await apiJson("/api/layers/update", { id: job.id, ...job.patch });
      if (mySeq === mutationSeq) {
        state.server = data.state;
        await syncImagesFromServer();
        syncUI();
      }
    } catch (err) {
      showToast(err.message, 3200);
    } finally {
      layerFlushBusy = false;
      if (pendingLayerUpdate) flushLayerUpdate();
    }
  }

  function updateLayerDebounced(id, patch) {
    const layer = state.server && state.server.layers.find((x) => x.id === id);
    if (layer) Object.assign(layer, patch);
    renderLayerEditor();
    if (pendingLayerUpdate && pendingLayerUpdate.id === id) {
      pendingLayerUpdate.patch = { ...pendingLayerUpdate.patch, ...patch };
    } else {
      pendingLayerUpdate = { id, patch: { ...patch } };
    }
    clearTimeout(updateTimer);
    updateTimer = setTimeout(flushLayerUpdate, 80);
  }

  async function quickSave() {
    if (!state.server || !state.server.has_doubao) {
      showToast("当前没有可保存的图片");
      return;
    }
    setBusy(true, "正在一键保存高清成品...", `保存至 ${state.server.export_dir}`);
    try {
      const data = await apiJson("/api/export", {});
      showSaveBanner(data.path, `${data.filename} (${data.size[0]}×${data.size[1]}, ${data.size_mb} MB)`);
    } catch (err) {
      showToast(err.message, 3800);
    } finally {
      setBusy(false);
    }
  }

  async function doUndo() {
    if (!state.undoStack.length) return;
    clearPendingMutations();
    state.redoStack.push(makeSnapshot());
    const prev = state.undoStack.pop();
    const mySeq = ++mutationSeq;
    const payload = Array.isArray(prev)
      ? { layers: prev }
      : { layers: prev.layers, clarity: prev.clarity, sharpen: prev.sharpen };
    try {
      const data = await apiJson("/api/layers/restore", payload);
      if (mySeq !== mutationSeq) return;
      state.server = data.state;
      if (!state.server.layers.some((x) => x.id === state.selectedId)) {
        state.selectedId = state.server.layers.length ? state.server.layers[state.server.layers.length - 1].id : null;
      }
      await syncImagesFromServer();
      syncUI();
      syncUndoButtons();
      showToast("已撤销");
    } catch (err) {
      showToast(err.message, 3200);
    }
  }

  async function doRedo() {
    if (!state.redoStack.length) return;
    clearPendingMutations();
    state.undoStack.push(makeSnapshot());
    const next = state.redoStack.pop();
    const mySeq = ++mutationSeq;
    const payload = Array.isArray(next)
      ? { layers: next }
      : { layers: next.layers, clarity: next.clarity, sharpen: next.sharpen };
    try {
      const data = await apiJson("/api/layers/restore", payload);
      if (mySeq !== mutationSeq) return;
      state.server = data.state;
      await syncImagesFromServer();
      syncUI();
      syncUndoButtons();
      showToast("已重做");
    } catch (err) {
      showToast(err.message, 3200);
    }
  }

  // ---------------- 工具切换 ----------------

  function setTool(tool) {
    state.tool = tool;
    state.polyPoints = [];
    state.rectStart = null;
    state.rectCur = null;
    state.brushStrokes = [];
    document.querySelectorAll(".tool-btn[data-tool]").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.tool === tool);
    });
    canvas.classList.remove("mode-rect", "mode-polygon", "mode-brush");
    if (tool === "rect") canvas.classList.add("mode-rect");
    if (tool === "polygon") canvas.classList.add("mode-polygon");
    if (tool === "brush") canvas.classList.add("mode-brush");
    $("brushBar").classList.toggle("hidden", tool !== "brush");
    $("polyBar").classList.toggle("hidden", tool !== "polygon");
    syncUI();
    render();
  }

  function finishPolygon() {
    if (state.polyPoints.length < 3) {
      showToast("多边形至少需要 3 个点");
      return;
    }
    const pts = state.polyPoints.slice();
    state.polyPoints = [];
    render();
    addLayer({ type: "polygon", points: pts });
  }

  function finishBrush() {
    if (!state.brushStrokes.length) {
      showToast("请先在需要修复的部位涂抹");
      return;
    }
    const strokes = state.brushStrokes.slice();
    state.brushStrokes = [];
    render();
    addLayer({ type: "brush", radius: state.brushRadius, strokes });
  }

  // ---------------- 保存设置弹窗 ----------------

  function openSettingsModal() {
    if (!state.server) return;
    state.pendingFmt = state.server.export_format || "png";
    $("inputExportDir").value = state.server.export_dir || "";
    $("btnDirKjl").classList.toggle("hidden", !state.server.kjl_root_dir);
    document.querySelectorAll("[data-fmt]").forEach((b) => {
      b.classList.toggle("active", b.dataset.fmt === state.pendingFmt);
    });
    $("settingsModal").classList.remove("hidden");
  }

  $("btnOpenSettings").onclick = openSettingsModal;
  $("saveDirMini").onclick = openSettingsModal;
  $("btnCloseSettings").onclick = () => $("settingsModal").classList.add("hidden");
  $("btnCancelSettings").onclick = () => $("settingsModal").classList.add("hidden");

  document.querySelectorAll("[data-fmt]").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.pendingFmt = btn.dataset.fmt;
      document.querySelectorAll("[data-fmt]").forEach((b) => b.classList.toggle("active", b === btn));
    });
  });

  $("btnBrowseDir").onclick = async () => {
    try {
      const data = await apiJson("/api/choose_export_dir", {});
      if (!data.cancelled && data.export_dir) {
        state.server = data.state;
        $("inputExportDir").value = data.export_dir;
        syncUI();
        showToast("已选中并记住新文件夹");
      }
    } catch (err) {
      showToast(err.message, 3500);
    }
  };

  $("btnDirDesktop").onclick = () => {
    if (state.server && state.server.desktop_dir) $("inputExportDir").value = state.server.desktop_dir;
  };
  $("btnDirKjl").onclick = () => {
    if (state.server && state.server.kjl_root_dir) $("inputExportDir").value = state.server.kjl_root_dir;
  };
  $("btnDirDefault").onclick = () => {
    if (state.server && state.server.default_export_dir) {
      $("inputExportDir").value = state.server.default_export_dir;
    }
  };

  $("btnSaveSettings").onclick = async () => {
    const dir = $("inputExportDir").value.trim();
    try {
      const data = await apiJson("/api/settings", { export_dir: dir, export_format: state.pendingFmt });
      state.server = data.state;
      syncUI();
      $("settingsModal").classList.add("hidden");
      showToast("保存位置与格式已永久记住");
    } catch (err) {
      showToast(err.message, 3600);
    }
  };

  $("btnBannerOpen").onclick = () => {
    apiJson("/api/open_folder", { path: state.lastExportPath }).catch(() => {});
  };
  $("btnBannerClose").onclick = () => $("saveBanner").classList.add("hidden");

  $("chkAuto4k").onchange = async (e) => {
    try {
      const data = await apiJson("/api/settings", { auto_4k: e.target.checked });
      state.server = data.state;
      showToast(e.target.checked ? "已开启：导入自动 4K" : "已关闭：导入保留原尺寸");
    } catch (err) {
      showToast(err.message);
    }
  };

  // ---------------- 其余事件绑定 ----------------

  function bindUploadCard(cardEl, inputEl, kind) {
    cardEl.addEventListener("click", () => inputEl.click());
    inputEl.addEventListener("change", () => {
      if (inputEl.files && inputEl.files[0]) {
        uploadFile(kind, inputEl.files[0]);
        inputEl.value = "";
      }
    });
    cardEl.addEventListener("dragover", (e) => {
      e.preventDefault();
      cardEl.classList.add("dragover");
    });
    cardEl.addEventListener("dragleave", () => cardEl.classList.remove("dragover"));
    cardEl.addEventListener("drop", (e) => {
      e.preventDefault();
      e.stopPropagation();
      dragDepth = 0;
      $("globalDropOverlay").classList.add("hidden");
      cardEl.classList.remove("dragover");
      const files = e.dataTransfer && e.dataTransfer.files;
      if (!files || !files.length) return;
      if (files.length >= 2) {
        uploadSmartFiles(files);
      } else {
        uploadFile(kind, files[0]);
      }
    });
  }

  bindUploadCard($("dropKjl"), $("inputKjl"), "kjl");
  bindUploadCard($("dropDoubao"), $("inputDoubao"), "doubao");
  $("btnUploadKjl").onclick = () => $("inputKjl").click();
  $("btnUploadDoubao").onclick = () => $("inputDoubao").click();
  $("btnQuickSave").onclick = quickSave;
  $("btnCopyWechat").onclick = copyWechat;
  $("btnSwap").onclick = swapImages;
  $("btnReset").onclick = resetWorkspace;
  $("btnSaveDefaultEnhance").onclick = saveDefaultEnhance;

  // 左侧「透视Q」按钮支持按住查看
  const btnPeekKjl = $("btnPeekKjl");
  const startPeekKjl = async () => {
    await ensureKjlAlignedLoaded();
    if (state.imgKjlAligned) {
      state.peekKjl = true;
      btnPeekKjl.classList.add("active");
      render();
    } else {
      showToast("请先同时导入酷家乐原图和豆包图");
    }
  };
  const stopPeekKjl = () => {
    state.peekKjl = false;
    btnPeekKjl.classList.remove("active");
    render();
  };
  btnPeekKjl.addEventListener("mousedown", startPeekKjl);
  btnPeekKjl.addEventListener("mouseup", stopPeekKjl);
  btnPeekKjl.addEventListener("mouseleave", stopPeekKjl);

  // 全窗口智能双图拖放（一次拖两张图自动分辨酷家乐与豆包）
  let dragDepth = 0;
  window.addEventListener("dragenter", (e) => {
    if (e.dataTransfer && Array.from(e.dataTransfer.types || []).includes("Files")) {
      e.preventDefault();
      dragDepth++;
      $("globalDropOverlay").classList.remove("hidden");
    }
  });
  window.addEventListener("dragover", (e) => {
    if (e.dataTransfer && Array.from(e.dataTransfer.types || []).includes("Files")) {
      e.preventDefault();
    }
  });
  window.addEventListener("dragleave", () => {
    dragDepth = Math.max(0, dragDepth - 1);
    if (dragDepth === 0) $("globalDropOverlay").classList.add("hidden");
  });
  window.addEventListener("drop", (e) => {
    if (e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files.length > 0) {
      e.preventDefault();
      dragDepth = 0;
      $("globalDropOverlay").classList.add("hidden");
      uploadSmartFiles(e.dataTransfer.files);
    }
  });

  document.querySelectorAll("[data-upscale]").forEach((btn) => {
    btn.addEventListener("click", () => switchUpscale(btn.dataset.upscale));
  });
  document.querySelectorAll(".tool-btn[data-tool]").forEach((btn) => {
    btn.addEventListener("click", () => setTool(btn.dataset.tool));
  });

  // 左侧「原图\」按钮按住查看豆包原图（已彻底移除中间黄色对比竖线）
  const btnPeekRaw = $("btnPeekRaw");
  const startPeekRaw = () => {
    if (state.imgRaw) {
      state.peekRaw = true;
      btnPeekRaw.classList.add("active");
      render();
    }
  };
  const stopPeekRaw = () => {
    state.peekRaw = false;
    btnPeekRaw.classList.remove("active");
    render();
  };
  btnPeekRaw.addEventListener("mousedown", startPeekRaw);
  btnPeekRaw.addEventListener("mouseup", stopPeekRaw);
  btnPeekRaw.addEventListener("mouseleave", stopPeekRaw);
  $("btnFit").onclick = fitToWindow;
  $("btn100").onclick = setZoom100;
  $("btnUndo").onclick = doUndo;
  $("btnRedo").onclick = doRedo;

  $("brushSize").oninput = (e) => {
    state.brushRadius = Number(e.target.value);
    $("brushSizeVal").textContent = `${state.brushRadius} px`;
    render();
  };
  $("btnBrushApply").onclick = finishBrush;
  $("btnBrushClear").onclick = () => { state.brushStrokes = []; render(); };
  $("btnPolyFinish").onclick = finishPolygon;
  $("btnPolyCancel").onclick = () => { state.polyPoints = []; render(); };

  async function flushGlobalEnhance() {
    if (globalFlushBusy || !pendingGlobal) return;
    if (!state.server || !state.server.has_doubao) {
      pendingGlobal = null;
      return;
    }
    const job = pendingGlobal;
    pendingGlobal = null;
    globalFlushBusy = true;
    const mySeq = ++mutationSeq;
    try {
      const data = await apiJson("/api/global_enhance", job);
      if (mySeq === mutationSeq) {
        state.server = data.state;
        await syncImagesFromServer();
      }
    } catch (err) {
      showToast(err.message, 3200);
    } finally {
      globalFlushBusy = false;
      if (pendingGlobal) flushGlobalEnhance();
    }
  }

  function onGlobalSlider() {
    const c = Number($("sliderClarity").value) / 100;
    const s = Number($("sliderSharpen").value) / 100;
    $("valClarity").textContent = Math.round(c * 100);
    $("valSharpen").textContent = Math.round(s * 100);
    if (state.server) {
      state.server.clarity = c;
      state.server.sharpen = s;
    }
    pendingGlobal = { clarity: c, sharpen: s };
    clearTimeout(globalTimer);
    globalTimer = setTimeout(flushGlobalEnhance, 90);
  }
  bindUndoSlider($("sliderClarity"), onGlobalSlider);
  bindUndoSlider($("sliderSharpen"), onGlobalSlider);

  document.querySelectorAll("[data-align-mode]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      if (!state.selectedId) return;
      const am = btn.dataset.alignMode;
      setBusy(true, am === "ortho" ? "正在按正立面竖直保正对齐..." : "正在按斜墙透视模式对齐...", "重新贴合边缘");
      try {
        await updateLayerImmediate(state.selectedId, { align_mode: am }, true);
        showToast(am === "ortho" ? "已切换为正立面拉直（竖线 0° 笔直）" : "已切换为斜墙透视对齐");
      } finally {
        setBusy(false);
      }
    });
  });

  // ---- PS 式半透明手动对齐进入/确认/重置/取消 ----
  async function enterManualAlign() {
    if (!state.selectedId || !state.server) return;
    const layer = state.server.layers.find((x) => x.id === state.selectedId);
    if (!layer || !layer.work_box) return;
    setBusy(true, "正在加载半透明对照图...", "请稍候");
    try {
      const ts = Date.now();
      const [im, bgIm] = await Promise.all([
        loadImage(`/api/layer_patch/${encodeURIComponent(layer.id)}?v=${state.server.version}&t=${ts}`),
        loadImage(`/api/image/composed?exclude=${encodeURIComponent(layer.id)}&v=${state.server.version}&t=${ts}`),
      ]);
      state.manualAlignImg = im;
      state.manualAlignBgImg = bgIm;
      state.manualAlignLayerId = layer.id;
      state.manualAlignOn = true;
      state.manualDraft = {
        dx: Number(layer.manual_dx || 0),
        dy: Number(layer.manual_dy || 0),
        sx: Number(layer.manual_scale || 1) * Number(layer.manual_scale_x || 1),
        sy: Number(layer.manual_scale || 1) * Number(layer.manual_scale_y || 1),
        angle: Number(layer.manual_angle || 0),
      };
      $("manualAlignBar").classList.remove("hidden");
      renderLayerEditor();
      render();
      showToast("拖中间移位置，拖四边拉宽拉高，对严实后点「确认并融合」", 3400);
    } catch (err) {
      showToast("加载局部对照图失败：" + err.message, 3400);
    } finally {
      setBusy(false);
    }
  }

  function exitManualAlign() {
    state.manualAlignOn = false;
    state.manualAlignImg = null;
    state.manualAlignBgImg = null;
    state.manualAlignLayerId = null;
    state.manualDraft = null;
    state.maDragMode = null;
    $("manualAlignBar").classList.add("hidden");
    canvas.style.cursor = "";
    renderLayerEditor();
    render();
  }

  async function applyManualAlign() {
    if (!state.manualAlignOn || !state.manualDraft || !state.manualAlignLayerId) return;
    const id = state.manualAlignLayerId;
    const d = state.manualDraft;
    setBusy(true, "正在按手动对齐位置 4K 无损融合...", "请稍候");
    try {
      await updateLayerImmediate(id, {
        manual_dx: Math.round(d.dx * 10) / 10,
        manual_dy: Math.round(d.dy * 10) / 10,
        manual_scale: 1.0,
        manual_scale_x: Math.round(d.sx * 10000) / 10000,
        manual_scale_y: Math.round(d.sy * 10000) / 10000,
        manual_angle: Math.round(d.angle * 100) / 100,
      }, true);
      exitManualAlign();
      showToast("✓ 已按你的手动位置精准融合");
    } finally {
      setBusy(false);
    }
  }

  $("btnToggleManualAlign").onclick = () => {
    if (state.manualAlignOn) {
      exitManualAlign();
    } else {
      enterManualAlign();
    }
  };
  $("manualAlignAlpha").oninput = (e) => {
    state.manualAlignAlpha = Number(e.target.value) / 100;
    render();
  };
  $("btnManualAlignApply").onclick = applyManualAlign;
  $("btnManualAlignReset").onclick = () => {
    if (!state.manualDraft) return;
    state.manualDraft = { dx: 0, dy: 0, sx: 1.0, sy: 1.0, angle: 0.0 };
    render();
  };
  $("btnManualAlignCancel").onclick = exitManualAlign;

  document.querySelectorAll("[data-blend-mode]").forEach((btn) => {
    btn.addEventListener("click", () => {
      if (!state.selectedId) return;
      updateLayerImmediate(state.selectedId, { mode: btn.dataset.blendMode }, true);
    });
  });

  bindUndoSlider($("sliderDetailGain"), (e) => {
    if (!state.selectedId) return;
    updateLayerDebounced(state.selectedId, { detail_gain: Number(e.target.value) });
  });
  bindUndoSlider($("sliderGrain"), (e) => {
    if (!state.selectedId) return;
    updateLayerDebounced(state.selectedId, { grain_weight: Number(e.target.value) / 100 });
  });
  bindUndoSlider($("sliderFeather"), (e) => {
    if (!state.selectedId) return;
    updateLayerDebounced(state.selectedId, { feather: Number(e.target.value) });
  });
  bindUndoSlider($("sliderOpacity"), (e) => {
    if (!state.selectedId) return;
    updateLayerDebounced(state.selectedId, { opacity: Number(e.target.value) / 100 });
  });
  bindUndoSlider($("sliderColorKeep"), (e) => {
    if (!state.selectedId) return;
    updateLayerDebounced(state.selectedId, { color_keep: Number(e.target.value) / 100 });
  });

  $("btnRealign").onclick = async () => {
    if (!state.selectedId) return;
    setBusy(true, "正在重新自动对齐此区域...", "去歪校验与边缘拟合");
    try {
      clearPendingMutations();
      pushUndo();
      const mySeq = ++mutationSeq;
      const data = await apiJson("/api/layers/realign", { id: state.selectedId });
      if (mySeq !== mutationSeq) return;
      state.server = data.state;
      await syncImagesFromServer();
      syncUI();
      showToast(`重新对齐完成（${data.layer.align.level}）`);
    } catch (err) {
      showToast(err.message);
    } finally {
      setBusy(false);
    }
  };

  function nudgeSelected(dx, dy, dScale = 0, dAngle = 0) {
    if (!state.selectedId || !state.server) return;
    const layer = state.server.layers.find((x) => x.id === state.selectedId);
    if (!layer) return;
    // 连续方向键/按钮微移 900ms 内归并为单次撤销点
    if (!nudgeUndoOpen) {
      pushUndo();
      nudgeUndoOpen = true;
    }
    clearTimeout(nudgeUndoTimer);
    nudgeUndoTimer = setTimeout(() => { nudgeUndoOpen = false; }, 900);
    const patch = {
      manual_dx: (layer.manual_dx || 0) + dx,
      manual_dy: (layer.manual_dy || 0) + dy,
      manual_scale: Math.max(0.85, Math.min(1.15, Number((layer.manual_scale || 1) + dScale))),
      manual_angle: Number(((layer.manual_angle || 0) + dAngle).toFixed(2)),
    };
    updateLayerDebounced(layer.id, patch);
  }

  document.querySelectorAll(".dpad-btn[data-dx]").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      const mult = e.shiftKey ? 5 : 1;
      nudgeSelected(Number(btn.dataset.dx) * mult, Number(btn.dataset.dy) * mult);
    });
  });
  $("btnNudgeReset").onclick = () => {
    if (!state.selectedId) return;
    updateLayerImmediate(
      state.selectedId,
      {
        manual_dx: 0,
        manual_dy: 0,
        manual_scale: 1.0,
        manual_scale_x: 1.0,
        manual_scale_y: 1.0,
        manual_angle: 0.0,
      },
      true
    );
    showToast("已重置位置、旋转、缩放与对齐");
  };
  $("btnScaleDown").onclick = (e) => nudgeSelected(0, 0, e.shiftKey ? -0.02 : -0.005);
  $("btnScaleUp").onclick = (e) => nudgeSelected(0, 0, e.shiftKey ? 0.02 : 0.005);
  $("btnRotLeft").onclick = (e) => nudgeSelected(0, 0, 0, e.shiftKey ? -1.0 : -0.2);
  $("btnRotRight").onclick = (e) => nudgeSelected(0, 0, 0, e.shiftKey ? 1.0 : 0.2);

  // ---------------- 画布鼠标与滚轮（支持右键直接拖动画布，无对比竖线） ----------------

  canvas.addEventListener("contextmenu", (e) => e.preventDefault());

  canvas.addEventListener("mousedown", (e) => {
    if (!state.imgW) return;
    const rect = canvas.getBoundingClientRect();
    const sx = e.clientX - rect.left;
    const sy = e.clientY - rect.top;
    const pt = clampImgPt(screenToImg(sx, sy));

    // 右键、中键或空格均直接拖动画布
    if (e.button === 2 || e.button === 1 || (e.button === 0 && state.spaceDown)) {
      state.panning = true;
      state.panStartX = sx;
      state.panStartY = sy;
      state.panOriginX = state.offsetX;
      state.panOriginY = state.offsetY;
      canvas.classList.add("dragging");
      return;
    }

    if (e.button !== 0) return;

    // 优先检测「✋ 半透明手动对齐」拖动/四边拉伸
    if (state.manualAlignOn && state.manualDraft) {
      const mh = hitManualAlignHandle(sx, sy);
      if (mh) {
        state.maDragMode = mh.mode;
        state.maDragStartImg = pt;
        state.maDragStartDraft = { ...state.manualDraft };
        canvas.style.cursor = mh.cursor;
        return;
      }
    }

    // 优先检测选区虚线框 8 个白色控制点（只改选区范围，绝不扯变形里面的图！）
    const rh = hitRectResizeHandle(sx, sy);
    if (rh) {
      const sel = state.server.layers.find((x) => x.id === state.selectedId);
      state.draggingRectHandle = rh.id;
      state.rectResizeStartShape = { ...sel.shape };
      state.rectResizeStartImg = pt;
      pushUndo();
      return;
    }

    if (state.tool === "hand") {
      state.panning = true;
      state.panStartX = sx;
      state.panStartY = sy;
      state.panOriginX = state.offsetX;
      state.panOriginY = state.offsetY;
      canvas.classList.add("dragging");
    } else if (state.tool === "rect") {
      state.rectStart = pt;
      state.rectCur = pt;
    } else if (state.tool === "polygon") {
      if (state.polyPoints.length >= 3) {
        const firstScr = imgToScreen(state.polyPoints[0][0], state.polyPoints[0][1]);
        if (Math.hypot(sx - firstScr.x, sy - firstScr.y) <= 12) {
          finishPolygon();
          return;
        }
      }
      state.polyPoints.push([pt.x, pt.y]);
      render();
    } else if (state.tool === "brush") {
      state.brushDrawing = true;
      state.brushStrokes.push({ radius: state.brushRadius, points: [[pt.x, pt.y]] });
      render();
    }
  });

  window.addEventListener("mousemove", (e) => {
    if (!state.imgW) return;
    const rect = canvas.getBoundingClientRect();
    const sx = e.clientX - rect.left;
    const sy = e.clientY - rect.top;
    state.mouseScreen = { x: sx, y: sy };
    state.mouseImg = clampImgPt(screenToImg(sx, sy));

    // 模式 B：实时拖动半透明酷家乐原图或沿旋转局部轴拖四边独立拉宽拉高
    if (state.maDragMode && state.manualAlignOn && state.manualDraft && state.server) {
      const sel = state.server.layers.find((x) => x.id === state.manualAlignLayerId);
      const dx = state.mouseImg.x - state.maDragStartImg.x;
      const dy = state.mouseImg.y - state.maDragStartImg.y;
      const sd = state.maDragStartDraft;
      if (state.maDragMode === "move") {
        state.manualDraft.dx = sd.dx + dx;
        state.manualDraft.dy = sd.dy + dy;
      } else if (sel && sel.bbox_in_patch && sel.work_box) {
        const [wx0, wy0] = sel.work_box;
        const bp = sel.bbox_in_patch;
        const origW = Math.max(12, Number(bp[2]) - Number(bp[0]));
        const origH = Math.max(12, Number(bp[3]) - Number(bp[1]));
        // 真实四边相对固定锚点的偏移，确保先单边拉大选区框后再拉边也能 100% 钉死对边
        const pivot = getLayerPivotImg(sel);
        const leftRel = wx0 + Number(bp[0]) - pivot.x;
        const rightRel = wx0 + Number(bp[2]) - pivot.x;
        const topRel = wy0 + Number(bp[1]) - pivot.y;
        const bottomRel = wy0 + Number(bp[3]) - pivot.y;

        const rad = (Number(sd.angle || 0) * Math.PI) / 180;
        const c = Math.cos(rad);
        const s = Math.sin(rad);
        // 把屏幕位移投影到旋转后的局部 X/Y 轴
        const localDx = dx * c + dy * s;
        const localDy = -dx * s + dy * c;
        if (state.maDragMode === "e") {
          const nsx = Math.max(0.70, Math.min(1.35, sd.sx + localDx / origW));
          const shift = -leftRel * (nsx - sd.sx);
          state.manualDraft.sx = nsx;
          state.manualDraft.dx = sd.dx + shift * c;
          state.manualDraft.dy = sd.dy + shift * s;
        } else if (state.maDragMode === "w") {
          const nsx = Math.max(0.70, Math.min(1.35, sd.sx - localDx / origW));
          const shift = -rightRel * (nsx - sd.sx);
          state.manualDraft.sx = nsx;
          state.manualDraft.dx = sd.dx + shift * c;
          state.manualDraft.dy = sd.dy + shift * s;
        } else if (state.maDragMode === "s") {
          const nsy = Math.max(0.70, Math.min(1.35, sd.sy + localDy / origH));
          const shift = -topRel * (nsy - sd.sy);
          state.manualDraft.sy = nsy;
          state.manualDraft.dx = sd.dx - shift * s;
          state.manualDraft.dy = sd.dy + shift * c;
        } else if (state.maDragMode === "n") {
          const nsy = Math.max(0.70, Math.min(1.35, sd.sy - localDy / origH));
          const shift = -bottomRel * (nsy - sd.sy);
          state.manualDraft.sy = nsy;
          state.manualDraft.dx = sd.dx - shift * s;
          state.manualDraft.dy = sd.dy + shift * c;
        }
      }
      render();
      return;
    }

    // 模式 A：实时拖动矩形虚线框 8 点改变选区范围（不扯图）
    if (state.draggingRectHandle && state.selectedId && state.server) {
      const sel = state.server.layers.find((x) => x.id === state.selectedId);
      if (sel) {
        const s0 = state.rectResizeStartShape;
        const dx = state.mouseImg.x - state.rectResizeStartImg.x;
        const dy = state.mouseImg.y - state.rectResizeStartImg.y;
        let x0 = s0.x, y0 = s0.y, x1 = s0.x + s0.w, y1 = s0.y + s0.h;
        const hid = state.draggingRectHandle;
        if (hid.includes("w")) x0 = Math.max(0, Math.min(x1 - 12, x0 + dx));
        if (hid.includes("e")) x1 = Math.min(state.imgW, Math.max(x0 + 12, x1 + dx));
        if (hid.includes("n")) y0 = Math.max(0, Math.min(y1 - 12, y0 + dy));
        if (hid.includes("s")) y1 = Math.min(state.imgH, Math.max(y0 + 12, y1 + dy));
        sel.shape = { type: "rect", x: x0, y: y0, w: x1 - x0, h: y1 - y0 };
        render();
      }
      return;
    }

    if (state.panning) {
      state.offsetX = state.panOriginX + (sx - state.panStartX);
      state.offsetY = state.panOriginY + (sy - state.panStartY);
      render();
      return;
    }
    if (state.rectStart) {
      state.rectCur = state.mouseImg;
      render();
      return;
    }
    if (state.brushDrawing && state.brushStrokes.length > 0) {
      const cur = state.brushStrokes[state.brushStrokes.length - 1];
      const last = cur.points[cur.points.length - 1];
      if (Math.hypot(state.mouseImg.x - last[0], state.mouseImg.y - last[1]) >= 2) {
        cur.points.push([state.mouseImg.x, state.mouseImg.y]);
      }
      render();
      return;
    }
    if (state.manualAlignOn) {
      const mh = hitManualAlignHandle(sx, sy);
      canvas.style.cursor = mh ? mh.cursor : (state.spaceDown ? "grab" : "");
    } else {
      const rh = hitRectResizeHandle(sx, sy);
      canvas.style.cursor = rh ? rh.cursor : (state.spaceDown ? "grab" : "");
    }
    if (state.tool === "polygon" || state.tool === "brush") render();
  });

  window.addEventListener("mouseup", () => {
    if (state.maDragMode) {
      state.maDragMode = null;
      canvas.style.cursor = "";
      return;
    }
    if (state.draggingRectHandle && state.selectedId && state.server) {
      const sel = state.server.layers.find((x) => x.id === state.selectedId);
      state.draggingRectHandle = null;
      if (sel) {
        updateLayerImmediate(sel.id, { shape: sel.shape }, false);
      }
      render();
      return;
    }
    if (state.panning) { state.panning = false; canvas.classList.remove("dragging"); return; }
    if (state.rectStart && state.rectCur) {
      const x = Math.min(state.rectStart.x, state.rectCur.x);
      const y = Math.min(state.rectStart.y, state.rectCur.y);
      const w = Math.abs(state.rectCur.x - state.rectStart.x);
      const h = Math.abs(state.rectCur.y - state.rectStart.y);
      state.rectStart = null;
      state.rectCur = null;
      render();
      if (w >= 14 && h >= 14) addLayer({ type: "rect", x, y, w, h });
    }
    if (state.brushDrawing) state.brushDrawing = false;
  });

  canvas.addEventListener("dblclick", () => {
    if (state.tool === "polygon" && state.polyPoints.length >= 3) finishPolygon();
  });

  canvas.addEventListener(
    "wheel",
    (e) => {
      if (!state.imgW) return;
      e.preventDefault();
      const rect = canvas.getBoundingClientRect();
      const sx = e.clientX - rect.left;
      const sy = e.clientY - rect.top;
      const ix = (sx - state.offsetX) / state.scale;
      const iy = (sy - state.offsetY) / state.scale;
      const factor = e.deltaY < 0 ? 1.15 : 1 / 1.15;
      state.scale = Math.max(0.08, Math.min(6.0, state.scale * factor));
      state.offsetX = sx - ix * state.scale;
      state.offsetY = sy - iy * state.scale;
      updateZoomText();
      render();
    },
    { passive: false }
  );

  // ---------------- 键盘快捷键 ----------------

  window.addEventListener("keydown", (e) => {
    if (e.target && (e.target.tagName === "INPUT" || e.target.tagName === "TEXTAREA")) return;

    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "s") {
      e.preventDefault();
      quickSave();
      return;
    }
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "c") {
      const sel = window.getSelection && window.getSelection().toString();
      if (!sel && state.server && state.server.has_doubao) {
        e.preventDefault();
        copyWechat();
        return;
      }
    }
    if (e.key.toLowerCase() === "q" && !e.repeat && !state.peekKjl) {
      startPeekKjl();
      return;
    }
    if (e.code === "Space" && !state.spaceDown) {
      state.spaceDown = true;
      canvas.style.cursor = "grab";
      e.preventDefault();
      return;
    }
    if (e.key === "\\" && !state.peekRaw) {
      state.peekRaw = true;
      render();
      return;
    }
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "z") {
      e.preventDefault();
      if (e.shiftKey) doRedo();
      else doUndo();
      return;
    }
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "y") {
      e.preventDefault();
      doRedo();
      return;
    }
    if (e.key === "Enter" && state.manualAlignOn) {
      applyManualAlign();
      return;
    }
    if (e.key === "Enter" && state.tool === "polygon" && state.polyPoints.length >= 3) {
      finishPolygon();
      return;
    }
    if (e.key === "Escape") {
      if (state.manualAlignOn) {
        exitManualAlign();
        return;
      }
      state.polyPoints = [];
      state.rectStart = null;
      state.rectCur = null;
      state.brushStrokes = [];
      $("settingsModal").classList.add("hidden");
      render();
      return;
    }
    if (state.selectedId && ["ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight"].includes(e.key)) {
      e.preventDefault();
      const step = e.shiftKey ? 5 : 1;
      if (e.key === "ArrowUp") nudgeSelected(0, -step);
      if (e.key === "ArrowDown") nudgeSelected(0, step);
      if (e.key === "ArrowLeft") nudgeSelected(-step, 0);
      if (e.key === "ArrowRight") nudgeSelected(step, 0);
      return;
    }
    const k = e.key.toLowerCase();
    if (k === "v") setTool("hand");
    else if (k === "r") setTool("rect");
    else if (k === "p") setTool("polygon");
    else if (k === "b") setTool("brush");
    else if (k === "0") fitToWindow();
    else if (k === "1") setZoom100();
  });

  window.addEventListener("keyup", (e) => {
    if (e.code === "Space") {
      state.spaceDown = false;
      canvas.style.cursor = "";
      render();
    }
    if (e.key === "\\") {
      state.peekRaw = false;
      render();
    }
    if (e.key.toLowerCase() === "q") {
      stopPeekKjl();
    }
  });

  window.addEventListener("resize", () => {
    if (state.imgW) { resizeCanvas(); render(); }
  });

  // ---------------- 初始化与心跳 ----------------

  async function init() {
    try {
      const res = await fetch("/api/status");
      state.server = await res.json();
      syncUI();
      if (state.server.has_doubao) {
        await syncImagesFromServer(true);
      }
    } catch (err) {
      showToast("连接本地引擎失败，请重启软件", 4000);
    }
    const ping = () => fetch("/api/ping", { method: "POST" }).catch(() => {});
    ping();
    setInterval(ping, 4000);

    // 切回窗口或恢复可见时立即补发心跳，防止省电节流
    document.addEventListener("visibilitychange", () => {
      if (document.visibilityState === "visible") ping();
    });
    window.addEventListener("focus", ping);

    // 非 Windows 平台（如 macOS）由前端上报窗口尺寸位置，供下次启动恢复
    const isWinPlatform = /Win/i.test(navigator.platform || navigator.userAgent || "");
    const buildWindowStatePayload = () => {
      const availW = Number(screen.availWidth || 1920);
      const availH = Number(screen.availHeight || 1080);
      const ow = Math.round(Number(window.outerWidth || 0));
      const oh = Math.round(Number(window.outerHeight || 0));
      const sx = Math.round(Number(window.screenX ?? window.screenLeft ?? 0));
      const sy = Math.round(Number(window.screenY ?? window.screenTop ?? 0));
      const maximized = ow >= availW - 12 && oh >= availH - 12;
      return {
        maximized,
        x: sx,
        y: sy,
        width: ow,
        height: oh,
      };
    };
    let winStateTimer = null;
    const reportWindowState = (useBeacon = false) => {
      if (isWinPlatform) return;
      const payload = buildWindowStatePayload();
      if (payload.width < 640 || payload.height < 480) return;
      const body = JSON.stringify(payload);
      if (useBeacon && navigator.sendBeacon) {
        try {
          navigator.sendBeacon("/api/window_state", new Blob([body], { type: "application/json" }));
          return;
        } catch (_) {}
      }
      fetch("/api/window_state", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body,
      }).catch(() => {});
    };
    if (!isWinPlatform) {
      window.addEventListener("resize", () => {
        clearTimeout(winStateTimer);
        winStateTimer = setTimeout(() => reportWindowState(false), 600);
      });
    }

    // 窗口真正关闭时通知后端优雅退出
    const sendBye = () => {
      try {
        if (!isWinPlatform) reportWindowState(true);
        if (navigator.sendBeacon) {
          navigator.sendBeacon("/api/bye", "");
        }
      } catch (_) {}
    };
    window.addEventListener("pagehide", sendBye);
    window.addEventListener("beforeunload", sendBye);
  }

  init();
})();
