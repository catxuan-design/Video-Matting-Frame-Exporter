"use strict";

const $ = (id) => document.getElementById(id);
const ui = {};
let appState = null;
let previewTimer = null;
let playTimer = null;
let playbackGeneration = 0;
let isPlaying = false;
let pollTimer = null;
let dragStart = null;
let dragMoved = false;
let toastTimer = null;
let previewZoom = 1;
let previewPanX = 0;
let previewPanY = 0;
let previewPanDrag = null;
let exportWasProcessing = false;
const MIN_PREVIEW_ZOOM = 0.5;
const MAX_PREVIEW_ZOOM = 4;
const PREVIEW_ZOOM_STEP = 0.25;

function formatTime(seconds) {
  const value = Math.max(0, Number(seconds) || 0);
  const hours = Math.floor(value / 3600);
  const minutes = Math.floor((value % 3600) / 60);
  const secs = (value % 60).toFixed(3).padStart(6, "0");
  return `${String(hours).padStart(2, "0")}:${String(minutes).padStart(2, "0")}:${secs}`;
}

function showToast(message) {
  ui.toast.textContent = message;
  ui.toast.classList.add("show");
  window.clearTimeout(toastTimer);
  toastTimer = window.setTimeout(() => ui.toast.classList.remove("show"), 4200);
}

async function jsonRequest(path, options = {}) {
  const response = await fetch(path, {
    method: options.method || "GET",
    headers: options.body ? {"Content-Type": "application/json"} : undefined,
    body: options.body ? JSON.stringify(options.body) : undefined,
    cache: "no-store"
  });
  const data = await response.json();
  if (!response.ok || data.ok === false) throw new Error(data.error || `请求失败 (${response.status})`);
  return data;
}

function readInputValue(id) { return $(id).value; }
function readChecked(id) { return $(id).checked; }
function selectedRadio(name) { return document.querySelector(`input[name="${name}"]:checked`).value; }

function formValues() {
  return {
    fps: readInputValue("fps"),
    currentTime: readInputValue("currentTime"),
    startTime: readInputValue("startTime"),
    endTime: readInputValue("endTime"),
    cropX: readInputValue("cropX"), cropY: readInputValue("cropY"), cropW: readInputValue("cropW"), cropH: readInputValue("cropH"),
    outW: readInputValue("outW"), outH: readInputValue("outH"), keepRatio: readChecked("keepRatio"),
    mattingEnabled: readChecked("mattingEnabled"), mode: selectedRadio("mode"),
    backgroundColor: readInputValue("backgroundColor"), tolerance: readInputValue("tolerance"), edgeCleanup: readInputValue("edgeCleanup"), edgeTrimPixels: readInputValue("edgeTrimPixels"),
    recover: readChecked("recover"), preserve: readChecked("preserve"), lockFirst: readChecked("lockFirst"),
    gifW: readInputValue("gifW"), gifH: readInputValue("gifH"), gifTransparent: readChecked("gifTransparent")
  };
}

function applyModeDefaults() {
  const darkMode = selectedRadio("mode") === "dark";
  ui.toleranceLabel.textContent = darkMode ? "暗色阈值" : "容差";
  ui.edgeTrimPixels.value = darkMode ? "0" : "1.0";
  ui.edgeTrimPixelsValue.textContent = `${Number(ui.edgeTrimPixels.value).toFixed(1)}px`;
}

function applyState(state, loaded = false) {
  appState = state;
  document.documentElement.dataset.sessionId = state.sessionId || "";
  ui.sourcePath.value = state.pathText || "";
  ui.statusText.textContent = state.status || "";
  ui.progress.value = Number(state.progress) || 0;
  ui.progressText.textContent = state.progressText || "就绪";
  ui.startExport.disabled = !!state.processing;
  ui.cancelExport.disabled = !state.processing;
  if (loaded && state.video) {
    const info = state.video;
    [ui.currentTime, ui.startTime, ui.endTime].forEach(input => input.max = String(info.duration));
    ui.currentTime.value = "0";
    ui.startTime.value = "0";
    ui.endTime.value = String(info.duration);
    ui.cropX.value = "0"; ui.cropY.value = "0";
    ui.cropW.value = String(info.width); ui.cropH.value = String(info.height);
    setDefaultSizes(info.width, info.height);
    updateTimeLabels();
  }
}

function setDefaultSizes(width, height) {
  width = Math.max(1, Math.round(Number(width) || 1));
  height = Math.max(1, Math.round(Number(height) || 1));
  ui.outW.value = String(width); ui.outH.value = String(height);
  const scale = Math.min(1, 480 / Math.max(width, height));
  ui.gifW.value = String(Math.max(1, Math.round(width * scale)));
  ui.gifH.value = String(Math.max(1, Math.round(height * scale)));
}

function updateTimeLabels() {
  const duration = appState && appState.video ? appState.video.duration : 0;
  ui.timeText.textContent = `${formatTime(ui.currentTime.value)} / ${formatTime(duration)}`;
  ui.startLabel.textContent = `开始 ${formatTime(ui.startTime.value)}`;
  ui.endLabel.textContent = `结束 ${formatTime(ui.endTime.value)}`;
}

function displayImage(element, hint, source) {
  element.onload = () => {
    element.style.display = "block";
    if (hint) hint.style.display = "none";
    if (element === ui.mattedImage) applyPreviewTransform();
    if (element === ui.originalImage) drawCropOverlay();
  };
  element.src = source;
}

function setGridTheme(theme) {
  const dark = theme === "dark";
  ui.mattedStage.classList.toggle("grid-dark", dark);
  ui.mattedStage.classList.toggle("grid-light", !dark);
  ui.lightGrid.classList.toggle("active", !dark);
  ui.darkGrid.classList.toggle("active", dark);
  ui.lightGrid.setAttribute("aria-pressed", String(!dark));
  ui.darkGrid.setAttribute("aria-pressed", String(dark));
}

function setPreviewZoom(value) {
  previewZoom = Math.min(MAX_PREVIEW_ZOOM, Math.max(MIN_PREVIEW_ZOOM, value));
  previewZoom = Math.round(previewZoom / PREVIEW_ZOOM_STEP) * PREVIEW_ZOOM_STEP;
  if (previewZoom <= 1) { previewPanX = 0; previewPanY = 0; }
  applyPreviewTransform();
  ui.zoomValue.textContent = `${Math.round(previewZoom * 100)}%`;
  ui.zoomOut.disabled = previewZoom <= MIN_PREVIEW_ZOOM;
  ui.zoomIn.disabled = previewZoom >= MAX_PREVIEW_ZOOM;
  window.requestAnimationFrame(drawCropOverlay);
}

function previewOverflow(stage, image) {
  return {
    x: Math.max(0, (image.offsetWidth * previewZoom - stage.clientWidth) / 2),
    y: Math.max(0, (image.offsetHeight * previewZoom - stage.clientHeight) / 2)
  };
}

function applyPreviewTransform() {
  if (!ui.mattedStage || !ui.mattedImage) return;
  const overflow = previewOverflow(ui.mattedStage, ui.mattedImage);
  ui.mattedImage.style.setProperty("--preview-zoom", String(previewZoom));
  ui.mattedImage.style.setProperty("--preview-pan-x", `${previewPanX * overflow.x}px`);
  ui.mattedImage.style.setProperty("--preview-pan-y", `${previewPanY * overflow.y}px`);
  ui.mattedStage.classList.toggle("can-pan", previewZoom > 1);
}

function beginPreviewPan(event) {
  if (previewZoom <= 1) return;
  const stage = ui.mattedStage;
  const image = ui.mattedImage;
  if (!image.src || image.style.display === "none") return;
  const overflow = previewOverflow(stage, image);
  previewPanDrag = {stage, startX: event.clientX, startY: event.clientY, panX: previewPanX, panY: previewPanY, overflow};
  stage.classList.add("is-panning");
  stage.setPointerCapture(event.pointerId);
  event.preventDefault();
}

function movePreviewPan(event) {
  if (!previewPanDrag || previewPanDrag.stage !== event.currentTarget) return;
  const drag = previewPanDrag;
  if (drag.overflow.x > 0) previewPanX = Math.max(-1, Math.min(1, drag.panX + (event.clientX - drag.startX) / drag.overflow.x));
  if (drag.overflow.y > 0) previewPanY = Math.max(-1, Math.min(1, drag.panY + (event.clientY - drag.startY) / drag.overflow.y));
  applyPreviewTransform();
}

function endPreviewPan(event) {
  if (!previewPanDrag || previewPanDrag.stage !== event.currentTarget) return;
  previewPanDrag.stage.classList.remove("is-panning");
  previewPanDrag = null;
}

function handlePreviewWheel(event) {
  event.preventDefault();
  setPreviewZoom(previewZoom + (event.deltaY < 0 ? PREVIEW_ZOOM_STEP : -PREVIEW_ZOOM_STEP));
}

function updateColorButton() {
  const color = ui.backgroundColor.value;
  ui.colorButton.style.background = color;
  const r = parseInt(color.slice(1, 3), 16), g = parseInt(color.slice(3, 5), 16), b = parseInt(color.slice(5, 7), 16);
  ui.colorButton.style.color = (r + g + b) / 3 > 150 ? "black" : "white";
}

async function loadPaths(paths) {
  if (!paths || !paths.length) return;
  stopPlayback();
  try {
    const data = await jsonRequest("/api/load", {method: "POST", body: {paths, fps: ui.fps.value}});
    applyState(data.state, true);
    await refreshPreview();
  } catch (error) { showToast(`加载失败：${error.message}`); }
}

async function chooseWithBridge(method) {
  try {
    if (!window.pywebview || !window.pywebview.api || !window.pywebview.api[method]) {
      showToast("请在正式程序窗口中使用文件选择按钮，也可把文件路径粘贴到输入框后点击“重新加载”。");
      return;
    }
    const paths = await window.pywebview.api[method]();
    await loadPaths(paths || []);
  } catch (error) { showToast(error.message); }
}

async function refreshPreview() {
  window.clearTimeout(previewTimer);
  if (!appState || !appState.video || appState.processing) return;
  try {
    const data = await jsonRequest("/api/preview", {method: "POST", body: formValues()});
    displayImage(ui.originalImage, ui.emptyHint, data.original);
    displayImage(ui.mattedImage, ui.matteHint, data.matted);
    ui.statusText.textContent = data.status;
    if (data.auto && selectedRadio("mode") === "auto") {
      ui.backgroundColor.value = data.auto.backgroundColor;
      ui.tolerance.value = String(data.auto.tolerance);
      ui.toleranceValue.textContent = `${data.auto.tolerance.toFixed(1)}%`;
      updateColorButton();
    }
  } catch (error) { showToast(`预览失败：${error.message}`); }
}

function schedulePreview(delay = 120) {
  window.clearTimeout(previewTimer);
  previewTimer = window.setTimeout(refreshPreview, delay);
}

async function refreshOriginal(expectedPlaybackGeneration = null) {
  if (!appState || !appState.video || appState.processing) return;
  try {
    const data = await jsonRequest("/api/original", {method: "POST", body: {currentTime: ui.currentTime.value}});
    if (expectedPlaybackGeneration !== null &&
        (!isPlaying || expectedPlaybackGeneration !== playbackGeneration)) return false;
    displayImage(ui.originalImage, ui.emptyHint, data.original);
    return true;
  } catch (error) {
    if (expectedPlaybackGeneration === null || expectedPlaybackGeneration === playbackGeneration) {
      stopPlayback();
      showToast(`播放失败：${error.message}`);
    }
    return false;
  }
}

function enforceRange(changed) {
  if (!appState || !appState.video) return;
  const gap = Math.max(1 / appState.video.fps, .001);
  let start = Number(ui.startTime.value), end = Number(ui.endTime.value);
  if (changed === "start" && start > end - gap) ui.startTime.value = String(Math.max(0, end - gap));
  if (changed === "end" && end < start + gap) ui.endTime.value = String(Math.min(appState.video.duration, start + gap));
  updateTimeLabels();
  if (changed === "start") schedulePreview(160);
}

function stopPlayback() {
  if (playTimer) window.clearTimeout(playTimer);
  playTimer = null;
  isPlaying = false;
  playbackGeneration += 1;
  ui.playRange.textContent = "▶ 播放选定范围";
}

function togglePlayback() {
  if (isPlaying) { stopPlayback(); return; }
  if (!appState || !appState.video || appState.processing) return;
  const start = Number(ui.startTime.value), end = Number(ui.endTime.value);
  if (end <= start) { showToast("结束时间必须晚于开始时间。"); return; }
  isPlaying = true;
  const generation = ++playbackGeneration;
  ui.currentTime.value = String(start);
  ui.playRange.textContent = "■ 停止播放";
  const step = 1 / Math.min(30, Math.max(1, appState.video.fps));
  const tick = async () => {
    if (!isPlaying || generation !== playbackGeneration) return;
    const refreshed = await refreshOriginal(generation);
    if (!refreshed || !isPlaying || generation !== playbackGeneration) return;
    const next = Number(ui.currentTime.value) + step;
    if (next > end + 1e-6) { stopPlayback(); return; }
    ui.currentTime.value = String(next);
    updateTimeLabels();
    if (isPlaying && generation === playbackGeneration) {
      playTimer = window.setTimeout(tick, step * 1000);
    }
  };
  playTimer = window.setTimeout(tick, 0);
}

function imageGeometry() {
  if (!appState || !appState.video || !ui.originalImage.src) return null;
  const rect = ui.originalImage.getBoundingClientRect();
  const stage = ui.originalStage.getBoundingClientRect();
  return {left: rect.left - stage.left, top: rect.top - stage.top, width: rect.width, height: rect.height, pageLeft: rect.left, pageTop: rect.top};
}

function drawCropOverlay() {
  const box = imageGeometry();
  if (!box || box.width <= 0 || box.height <= 0) { ui.cropOverlay.style.display = "none"; return; }
  const info = appState.video;
  const x = Number(ui.cropX.value) || 0, y = Number(ui.cropY.value) || 0;
  const w = Number(ui.cropW.value) || (info.width - x), h = Number(ui.cropH.value) || (info.height - y);
  Object.assign(ui.cropOverlay.style, {
    display: "block", left: `${box.left + x * box.width / info.width}px`, top: `${box.top + y * box.height / info.height}px`,
    width: `${w * box.width / info.width}px`, height: `${h * box.height / info.height}px`
  });
  ui.cropOverlay.firstElementChild.textContent = `${w} × ${h}`;
}

function pointerInImage(event) {
  const box = imageGeometry();
  if (!box) return null;
  const x = Math.max(0, Math.min(box.width, event.clientX - box.pageLeft));
  const y = Math.max(0, Math.min(box.height, event.clientY - box.pageTop));
  return {x, y, box};
}

function beginCrop(event) {
  if (playTimer || !appState || !appState.video || ui.originalImage.style.display === "none") return;
  const point = pointerInImage(event);
  if (!point) return;
  dragStart = point; dragMoved = false;
  ui.originalStage.setPointerCapture(event.pointerId);
}

function moveCrop(event) {
  if (!dragStart) return;
  const point = pointerInImage(event);
  if (!point) return;
  dragMoved = dragMoved || Math.abs(point.x - dragStart.x) + Math.abs(point.y - dragStart.y) >= 5;
  if (!dragMoved) return;
  Object.assign(ui.dragOverlay.style, {
    display: "block", left: `${point.box.left + Math.min(point.x, dragStart.x)}px`, top: `${point.box.top + Math.min(point.y, dragStart.y)}px`,
    width: `${Math.abs(point.x - dragStart.x)}px`, height: `${Math.abs(point.y - dragStart.y)}px`
  });
}

function endCrop(event) {
  if (!dragStart || !appState || !appState.video) return;
  const start = dragStart, point = pointerInImage(event);
  dragStart = null; ui.dragOverlay.style.display = "none";
  if (!point) return;
  if (dragMoved) {
    const left = Math.min(start.x, point.x), top = Math.min(start.y, point.y);
    const width = Math.abs(start.x - point.x), height = Math.abs(start.y - point.y);
    if (width >= 3 && height >= 3) {
      const info = appState.video;
      const x = Math.max(0, Math.round(left * info.width / point.box.width));
      const y = Math.max(0, Math.round(top * info.height / point.box.height));
      const w = Math.min(info.width - x, Math.max(1, Math.round(width * info.width / point.box.width)));
      const h = Math.min(info.height - y, Math.max(1, Math.round(height * info.height / point.box.height)));
      ui.cropX.value = x; ui.cropY.value = y; ui.cropW.value = w; ui.cropH.value = h;
      setDefaultSizes(w, h);
      ui.statusText.textContent = `已框选裁切区域：X=${x} Y=${y}  ${w}×${h}`;
      drawCropOverlay(); schedulePreview();
    }
  } else {
    const canvas = document.createElement("canvas");
    canvas.width = ui.originalImage.naturalWidth; canvas.height = ui.originalImage.naturalHeight;
    const context = canvas.getContext("2d", {willReadFrequently: true});
    context.drawImage(ui.originalImage, 0, 0);
    const px = Math.min(canvas.width - 1, Math.max(0, Math.floor(point.x * canvas.width / point.box.width)));
    const py = Math.min(canvas.height - 1, Math.max(0, Math.floor(point.y * canvas.height / point.box.height)));
    const [r, g, b] = context.getImageData(px, py, 1, 1).data;
    ui.backgroundColor.value = `#${[r, g, b].map(v => v.toString(16).padStart(2, "0")).join("")}`;
    document.querySelector('input[name="mode"][value="solid"]').checked = true;
    applyModeDefaults(); updateColorButton(); schedulePreview();
  }
}

async function startExport() {
  stopPlayback();
  try {
    const data = await jsonRequest("/api/export", {method: "POST", body: formValues()});
    exportWasProcessing = !!data.state.processing;
    applyState(data.state);
    pollProgress();
  } catch (error) { showToast(`参数错误：${error.message}`); }
}

async function pollProgress() {
  window.clearTimeout(pollTimer);
  try {
    const state = await jsonRequest("/api/state");
    const finishedSuccessfully = exportWasProcessing && !state.processing && !state.lastError;
    applyState(state);
    if (state.lastError) showToast(`处理失败：${state.lastError}`);
    if (finishedSuccessfully) showCompletion(state.outputFolder);
    exportWasProcessing = !!state.processing;
    if (state.processing) pollTimer = window.setTimeout(pollProgress, 250);
  } catch (error) { pollTimer = window.setTimeout(pollProgress, 500); }
}

function showCompletion(outputFolder) {
  ui.completePath.textContent = outputFolder || "输出文件夹";
  if (!ui.completeDialog.open) ui.completeDialog.showModal();
}

async function openOutputFolder() {
  if (window.pywebview && window.pywebview.api && window.pywebview.api.open_output) {
    if (!await window.pywebview.api.open_output()) showToast("完成一次处理后可打开输出文件夹。");
  } else {
    showToast(appState && appState.outputFolder ? appState.outputFolder : "完成一次处理后可打开输出文件夹。");
  }
}

async function initialize() {
  const ids = ["sourcePath","chooseVideo","chooseImages","reloadSource","timeText","currentTime","playRange","setStart","setEnd","startLabel","startTime","endLabel","endTime","fps","cropX","cropY","cropW","cropH","resetCrop","outW","outH","keepRatio","mattingEnabled","backgroundColor","colorButton","toleranceLabel","tolerance","toleranceValue","edgeCleanup","edgeCleanupValue","edgeTrimPixels","edgeTrimPixelsValue","recover","preserve","lockFirst","gifW","gifH","gifTransparent","startExport","cancelExport","openOutput","progress","progressText","statusText","lightGrid","darkGrid","zoomOut","zoomValue","zoomIn","zoomReset","originalStage","originalImage","emptyHint","cropOverlay","dragOverlay","mattedStage","mattedImage","matteHint","completeDialog","completePath","closeComplete","openCompleteOutput","toast"];
  ids.forEach(id => ui[id] = $(id));
  updateColorButton();
  const initialState = await jsonRequest("/api/state");
  applyState(initialState, !!initialState.video);
  if (initialState.video) await refreshPreview();

  ui.chooseVideo.addEventListener("click", () => chooseWithBridge("choose_video"));
  ui.chooseImages.addEventListener("click", () => chooseWithBridge("choose_images"));
  ui.reloadSource.addEventListener("click", () => loadPaths([ui.sourcePath.value]));
  ui.sourcePath.addEventListener("keydown", event => { if (event.key === "Enter") loadPaths([ui.sourcePath.value]); });
  document.addEventListener("dragover", event => { event.preventDefault(); });
  document.addEventListener("drop", event => {
    event.preventDefault();
    const paths = Array.from(event.dataTransfer.files || []).map(file => file.path || "").filter(Boolean);
    if (paths.length) loadPaths(paths);
    else if (window.pywebview && window.pywebview.api) ui.statusText.textContent = "正在读取拖入文件...";
    else showToast("当前浏览器无法取得本地文件完整路径，请在正式程序窗口中使用文件选择按钮。");
  });

  document.querySelectorAll('input[name="fpsPreset"]').forEach(radio => radio.addEventListener("change", () => { ui.fps.value = radio.value; schedulePreview(); }));
  ui.fps.addEventListener("input", () => schedulePreview());
  ui.currentTime.addEventListener("input", () => { stopPlayback(); updateTimeLabels(); window.clearTimeout(previewTimer); previewTimer = window.setTimeout(refreshOriginal, 80); });
  ui.playRange.addEventListener("click", togglePlayback);
  ui.setStart.addEventListener("click", () => { if (!appState || !appState.video) return; ui.startTime.value = Math.min(Number(ui.currentTime.value), Number(ui.endTime.value) - 1 / appState.video.fps); enforceRange("start"); });
  ui.setEnd.addEventListener("click", () => { if (!appState || !appState.video) return; ui.endTime.value = Math.max(Number(ui.currentTime.value), Number(ui.startTime.value) + 1 / appState.video.fps); enforceRange("end"); });
  ui.startTime.addEventListener("input", () => enforceRange("start"));
  ui.endTime.addEventListener("input", () => enforceRange("end"));

  ["cropX","cropY","cropW","cropH","outW","outH","gifW","gifH"].forEach(id => ui[id].addEventListener("input", () => { drawCropOverlay(); schedulePreview(); }));
  ["keepRatio","mattingEnabled","recover","preserve","lockFirst","gifTransparent"].forEach(id => ui[id].addEventListener("change", () => schedulePreview()));
  document.querySelectorAll('input[name="mode"]').forEach(radio => radio.addEventListener("change", () => { applyModeDefaults(); schedulePreview(); }));
  ui.backgroundColor.addEventListener("input", () => { document.querySelector('input[name="mode"][value="solid"]').checked = true; applyModeDefaults(); updateColorButton(); schedulePreview(); });
  ui.tolerance.addEventListener("input", () => { ui.toleranceValue.textContent = `${Number(ui.tolerance.value).toFixed(1).replace(".0", "")}%`; if (selectedRadio("mode") === "auto") { document.querySelector('input[name="mode"][value="solid"]').checked = true; applyModeDefaults(); } schedulePreview(); });
  ui.edgeCleanup.addEventListener("input", () => { ui.edgeCleanupValue.textContent = `${ui.edgeCleanup.value}%`; schedulePreview(); });
  ui.edgeTrimPixels.addEventListener("input", () => { ui.edgeTrimPixelsValue.textContent = `${Number(ui.edgeTrimPixels.value).toFixed(1)}px`; schedulePreview(); });
  ui.resetCrop.addEventListener("click", () => { if (!appState || !appState.video) return; ui.cropX.value = 0; ui.cropY.value = 0; ui.cropW.value = appState.video.width; ui.cropH.value = appState.video.height; setDefaultSizes(appState.video.width, appState.video.height); drawCropOverlay(); schedulePreview(); });

  ui.originalStage.addEventListener("pointerdown", beginCrop);
  ui.originalStage.addEventListener("pointermove", moveCrop);
  ui.originalStage.addEventListener("pointerup", endCrop);
  ui.mattedStage.addEventListener("pointerdown", beginPreviewPan);
  ui.mattedStage.addEventListener("pointermove", movePreviewPan);
  ui.mattedStage.addEventListener("pointerup", endPreviewPan);
  ui.mattedStage.addEventListener("pointercancel", endPreviewPan);
  ui.lightGrid.addEventListener("click", () => setGridTheme("light"));
  ui.darkGrid.addEventListener("click", () => setGridTheme("dark"));
  ui.zoomOut.addEventListener("click", () => setPreviewZoom(previewZoom - PREVIEW_ZOOM_STEP));
  ui.zoomIn.addEventListener("click", () => setPreviewZoom(previewZoom + PREVIEW_ZOOM_STEP));
  ui.zoomReset.addEventListener("click", () => setPreviewZoom(1));
  ui.mattedStage.addEventListener("wheel", handlePreviewWheel, {passive: false});
  setGridTheme("dark");
  setPreviewZoom(1);
  window.addEventListener("resize", applyPreviewTransform);
  ui.startExport.addEventListener("click", startExport);
  ui.cancelExport.addEventListener("click", async () => { await jsonRequest("/api/cancel", {method: "POST", body: {}}); pollProgress(); });
  ui.openOutput.addEventListener("click", openOutputFolder);
  ui.closeComplete.addEventListener("click", () => ui.completeDialog.close());
  ui.openCompleteOutput.addEventListener("click", async () => { await openOutputFolder(); ui.completeDialog.close(); });

  document.documentElement.dataset.firstFrameReady = "true";
  window.dispatchEvent(new CustomEvent("FirstFrameReady", {detail: {sessionId: appState.sessionId}}));
  await jsonRequest("/api/first-frame", {method: "POST", body: {sessionId: appState.sessionId}});
}

window.addEventListener("DOMContentLoaded", () => initialize().catch(error => showToast(`界面初始化失败：${error.message}`)));
window.handleNativeDrop = paths => loadPaths(paths);
