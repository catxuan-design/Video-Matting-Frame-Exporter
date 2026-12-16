from __future__ import annotations

import base64
import json
import os
import threading
import time
import uuid
from dataclasses import asdict
from pathlib import Path
from socketserver import TCPServer
from typing import Any, Dict, Iterable, Optional, Tuple

import cv2
import numpy as np
from flask import Flask, jsonify, request, send_from_directory
from werkzeug.serving import ThreadedWSGIServer

from matting import MattingSettings, analyze_background, apply_matting
from video_pipeline import (
    ExportSettings,
    VideoInfo,
    crop_and_resize,
    export_sequence,
    probe_image_sequence,
    probe_video,
    read_frame,
    read_image,
)


VIDEO_TYPES = (".mp4", ".avi", ".mov", ".mkv", ".wmv", ".flv", ".m4v", ".webm", ".mpg", ".mpeg", ".ts", ".mts", ".m2ts")
IMAGE_TYPES = (".png", ".jpg", ".jpeg", ".bmp", ".webp", ".tif", ".tiff")
APP_TITLE = "抠图工具_视频序列帧输出 v2.5 · by_catxuan"


def format_time(seconds: float) -> str:
    seconds = max(0.0, seconds)
    minutes, sec = divmod(seconds, 60)
    hours, minutes = divmod(int(minutes), 60)
    return f"{hours:02d}:{minutes:02d}:{sec:06.3f}"


def _int_value(value: Any, default: int = 0) -> int:
    text = str(value if value is not None else "").strip()
    return int(text) if text else default


def _float_value(value: Any, default: float = 0.0) -> float:
    text = str(value if value is not None else "").strip()
    try:
        parsed = float(text) if text else default
    except (TypeError, ValueError):
        return default
    return parsed if np.isfinite(parsed) else default


def _encode_image(frame: np.ndarray, extension: str = ".jpg") -> str:
    params = [cv2.IMWRITE_JPEG_QUALITY, 90] if extension == ".jpg" else []
    ok, encoded = cv2.imencode(extension, frame, params)
    if not ok:
        raise RuntimeError("预览图片编码失败")
    mime = "image/jpeg" if extension == ".jpg" else "image/png"
    return "data:{};base64,{}".format(mime, base64.b64encode(encoded.tobytes()).decode("ascii"))


class ToolState:
    def __init__(self, session_id: str) -> None:
        self.session_id = session_id
        self.lock = threading.RLock()
        self.video: Optional[VideoInfo] = None
        self.image_paths: Tuple[str, ...] = ()
        self.output_folder: Optional[Path] = None
        self.cancel_event = threading.Event()
        self.processing = False
        self.progress = 0.0
        self.progress_text = "就绪"
        self.status = "拖入视频、单张图片或多张序列帧开始"
        self.last_error = ""
        self.first_frame_ready = False

    def public_state(self) -> Dict[str, Any]:
        with self.lock:
            info = asdict(self.video) if self.video else None
            return {
                "sessionId": self.session_id,
                "video": info,
                "imageCount": len(self.image_paths),
                "pathText": self._path_text(),
                "status": self.status,
                "processing": self.processing,
                "progress": self.progress,
                "progressText": self.progress_text,
                "outputFolder": str(self.output_folder) if self.output_folder else "",
                "lastError": self.last_error,
                "firstFrameReady": self.first_frame_ready,
            }

    def _path_text(self) -> str:
        if self.image_paths:
            if len(self.image_paths) == 1:
                return self.image_paths[0]
            return "{}  （{} 张序列帧）".format(Path(self.image_paths[0]).parent, len(self.image_paths))
        return self.video.path if self.video else ""

    @staticmethod
    def expand_paths(paths: Iterable[str]) -> Tuple[list, list]:
        images = []
        videos = []
        for raw in paths:
            path = Path(str(raw).strip().strip('"'))
            if path.is_dir():
                try:
                    images.extend(str(child) for child in path.iterdir() if child.is_file() and child.suffix.lower() in IMAGE_TYPES)
                except OSError:
                    continue
            elif path.suffix.lower() in IMAGE_TYPES:
                images.append(str(path))
            elif path.suffix.lower() in VIDEO_TYPES:
                videos.append(str(path))
        return images, videos

    def load_paths(self, paths: Iterable[str], fps: float) -> Dict[str, Any]:
        images, videos = self.expand_paths(paths)
        if images:
            info, ordered = probe_image_sequence(images, fps)
            with self.lock:
                self.video = info
                self.image_paths = ordered
                kind = "单张图片" if len(ordered) == 1 else "图片序列，共 {} 张（文件名自动排序）".format(len(ordered))
                self.status = "{}  {}×{}  {:g} FPS".format(kind, info.width, info.height, info.fps)
                self.last_error = ""
        elif videos:
            info = probe_video(videos[0])
            with self.lock:
                self.video = info
                self.image_paths = ()
                self.status = "{}×{}  {:.3f} FPS  {}".format(info.width, info.height, info.fps, format_time(info.duration))
                self.last_error = ""
        else:
            raise ValueError("请拖入视频、图片，或包含序列帧图片的文件夹。")
        return self.public_state()

    def read_at(self, timestamp: float) -> np.ndarray:
        with self.lock:
            video = self.video
            paths = self.image_paths
        if not video:
            raise ValueError("请先加载视频或图片。")
        if paths:
            index = min(max(int(round(timestamp * video.fps)), 0), len(paths) - 1)
            return read_image(paths[index])
        final_timestamp = max(0.0, video.duration - 1.0 / video.fps)
        return read_frame(video.path, min(max(timestamp, 0.0), final_timestamp))

    def make_settings(self, values: Dict[str, Any]) -> ExportSettings:
        with self.lock:
            video = self.video
            source_images = self.image_paths
        if not video:
            raise ValueError("请先加载视频或图片。")
        crop_x = _int_value(values.get("cropX"))
        crop_y = _int_value(values.get("cropY"))
        crop_w = _int_value(values.get("cropW"))
        crop_h = _int_value(values.get("cropH"))
        out_w = _int_value(values.get("outW"))
        out_h = _int_value(values.get("outH"))
        gif_w = _int_value(values.get("gifW"))
        gif_h = _int_value(values.get("gifH"))
        if min(crop_x, crop_y, crop_w, crop_h, out_w, out_h, gif_w, gif_h) < 0:
            raise ValueError("裁切和输出尺寸不能是负数。")
        if bool(values.get("keepRatio", True)) and (out_w > 0) != (out_h > 0):
            source_w = crop_w or (video.width - crop_x)
            source_h = crop_h or (video.height - crop_y)
            if out_w > 0:
                out_h = max(1, round(out_w * source_h / source_w))
            else:
                out_w = max(1, round(out_h * source_w / source_h))
        color = str(values.get("backgroundColor", "#000000")).lstrip("#")
        if len(color) != 6:
            color = "000000"
        r, g, b = tuple(int(color[index:index + 2], 16) for index in (0, 2, 4))
        mode = str(values.get("mode", "auto"))
        default_edge_trim = 0.0 if mode == "dark" else 1.0
        matte = MattingSettings(
            mode=mode,
            background_bgr=(b, g, r),
            tolerance=_float_value(values.get("tolerance"), 8.0) / 100.0,
            edge_cleanup=_float_value(values.get("edgeCleanup"), 25.0) / 100.0,
            edge_trim_pixels=max(0.0, min(10.0, _float_value(values.get("edgeTrimPixels", values.get("edge_trim_pixels")), default_edge_trim))),
            recover_foreground=bool(values.get("recover", True)),
            preserve_enclosed=bool(values.get("preserve", True)),
        )
        return ExportSettings(
            start_time=_float_value(values.get("startTime")),
            end_time=_float_value(values.get("endTime"), video.duration),
            target_fps=_float_value(values.get("fps"), 12.0),
            crop_x=crop_x,
            crop_y=crop_y,
            crop_width=crop_w,
            crop_height=crop_h,
            output_width=out_w,
            output_height=out_h,
            enable_matting=bool(values.get("mattingEnabled", True)),
            lock_first_frame_settings=bool(values.get("lockFirst", True)),
            matting=matte,
            gif_width=gif_w,
            gif_height=gif_h,
            gif_transparent_background=bool(values.get("gifTransparent", False)),
            source_images=source_images,
        )

    def preview(self, values: Dict[str, Any]) -> Dict[str, Any]:
        current_time = _float_value(values.get("currentTime"))
        start_time = _float_value(values.get("startTime"))
        original = self.read_at(current_time)
        matte_source = self.read_at(start_time)
        settings = self.make_settings(values)
        cropped = crop_and_resize(matte_source, settings)
        effective = settings.matting
        auto = None
        if settings.enable_matting:
            if effective.mode == "auto":
                effective = analyze_background(
                    cropped,
                    effective.recover_foreground,
                    effective.preserve_enclosed,
                    effective.edge_cleanup,
                    effective.edge_trim_pixels,
                )
                b, g, r = effective.background_bgr
                auto = {"backgroundColor": "#{:02x}{:02x}{:02x}".format(r, g, b), "tolerance": effective.tolerance * 100.0}
            result = apply_matting(cropped, effective)
        else:
            result = cropped
        with self.lock:
            self.status = "抠图预览使用开始帧：{}".format(format_time(start_time))
        return {
            "original": _encode_image(original, ".jpg"),
            "matted": _encode_image(result, ".png"),
            "auto": auto,
            "status": self.status,
            "originalWidth": int(original.shape[1]),
            "originalHeight": int(original.shape[0]),
        }

    def original_preview(self, timestamp: float) -> Dict[str, Any]:
        frame = self.read_at(timestamp)
        return {
            "original": _encode_image(frame, ".jpg"),
            "originalWidth": int(frame.shape[1]),
            "originalHeight": int(frame.shape[0]),
        }

    def start_export(self, values: Dict[str, Any]) -> Dict[str, Any]:
        settings = self.make_settings(values)
        with self.lock:
            if self.processing:
                raise RuntimeError("当前已有处理任务正在运行。")
            assert self.video is not None
            video = self.video
            self.processing = True
            self.progress = 0.0
            self.progress_text = "正在准备输出..."
            self.last_error = ""
            self.cancel_event.clear()

        def on_progress(done: int, total: int, text: str) -> None:
            with self.lock:
                self.progress = done * 100.0 / max(1, total)
                self.progress_text = text

        def worker() -> None:
            try:
                folder, count = export_sequence(video, settings, on_progress, self.cancel_event.is_set)
                with self.lock:
                    self.output_folder = folder
                    self.processing = False
                    cancelled = self.cancel_event.is_set()
                    word = "已取消，保留" if cancelled else "处理完成，共输出"
                    gif_text = "，并生成 GIF 预览" if (folder / "预览.gif").exists() else "；未能生成 GIF 预览"
                    self.progress_text = "{} {} 张透明 PNG{}：{}".format(word, count, gif_text, folder)
                    if not cancelled:
                        self.progress = 100.0
            except Exception as exc:
                with self.lock:
                    self.processing = False
                    self.last_error = str(exc)
                    self.progress_text = "处理失败：{}".format(exc)

        threading.Thread(target=worker, name="export-worker", daemon=True).start()
        return self.public_state()


class DesktopBridge:
    def __init__(self, state: ToolState) -> None:
        self.state = state
        self._window = None
        self._drop_document = None

    def attach_native_drop(self, window) -> None:
        """Use pywebview's WebView2 file-drop bridge to receive full paths."""
        self._window = window

        def register_drop_handler() -> None:
            self._drop_document = window.dom.document
            self._drop_document.events.drop += self.handle_native_drop

        window.events.loaded += register_drop_handler

    def handle_native_drop(self, event) -> None:
        files = (event or {}).get("dataTransfer", {}).get("files", [])
        paths = [item.get("pywebviewFullPath", "") for item in files]
        paths = [path for path in paths if path]
        if paths and self._window:
            self._window.evaluate_js("window.handleNativeDrop({})".format(json.dumps(paths, ensure_ascii=False)))

    def choose_video(self):
        import webview

        if not self._window:
            return []
        result = self._window.create_file_dialog(webview.OPEN_DIALOG, allow_multiple=False, file_types=("视频文件 (*.mp4;*.avi;*.mov;*.mkv;*.wmv;*.flv;*.m4v;*.webm;*.mpg;*.mpeg;*.ts;*.mts;*.m2ts)", "所有文件 (*.*)"))
        return list(result or [])

    def choose_images(self):
        import webview

        if not self._window:
            return []
        result = self._window.create_file_dialog(webview.OPEN_DIALOG, allow_multiple=True, file_types=("图片文件 (*.png;*.jpg;*.jpeg;*.bmp;*.webp;*.tif;*.tiff)", "所有文件 (*.*)"))
        return list(result or [])

    def open_output(self):
        folder = self.state.output_folder
        if folder and folder.exists():
            os.startfile(str(folder))
            return True
        return False


def create_app(session_id: Optional[str] = None, state: Optional[ToolState] = None) -> Tuple[Flask, ToolState]:
    static_dir = Path(__file__).resolve().parent / "static"
    app = Flask(__name__, static_folder=None)
    state = state or ToolState(session_id or str(uuid.uuid4()))

    @app.after_request
    def no_cache(response):
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.route("/")
    def index():
        return send_from_directory(str(static_dir), "index.html")

    @app.route("/static/<path:name>")
    def static_file(name):
        return send_from_directory(str(static_dir), name)

    @app.route("/favicon.ico")
    def favicon():
        return send_from_directory(str(static_dir), "favicon.ico", mimetype="image/vnd.microsoft.icon")

    @app.route("/health")
    def health():
        return jsonify(ok=True, sessionId=state.session_id)

    @app.route("/ready")
    def ready():
        return jsonify(ready=True, sessionId=state.session_id, firstFrameReady=state.first_frame_ready)

    @app.route("/api/first-frame", methods=["POST"])
    def first_frame():
        payload = request.get_json(silent=True) or {}
        if payload.get("sessionId") != state.session_id:
            return jsonify(ok=False, error="Session 不匹配"), 409
        state.first_frame_ready = True
        return jsonify(ok=True, sessionId=state.session_id)

    @app.route("/api/state")
    def api_state():
        return jsonify(state.public_state())

    @app.route("/api/load", methods=["POST"])
    def api_load():
        try:
            payload = request.get_json(force=True) or {}
            return jsonify(ok=True, state=state.load_paths(payload.get("paths", []), _float_value(payload.get("fps"), 12.0)))
        except Exception as exc:
            return jsonify(ok=False, error=str(exc)), 400

    @app.route("/api/preview", methods=["POST"])
    def api_preview():
        try:
            return jsonify(ok=True, **state.preview(request.get_json(force=True) or {}))
        except Exception as exc:
            return jsonify(ok=False, error=str(exc)), 400

    @app.route("/api/original", methods=["POST"])
    def api_original():
        try:
            payload = request.get_json(force=True) or {}
            return jsonify(ok=True, **state.original_preview(_float_value(payload.get("currentTime"))))
        except Exception as exc:
            return jsonify(ok=False, error=str(exc)), 400

    @app.route("/api/export", methods=["POST"])
    def api_export():
        try:
            return jsonify(ok=True, state=state.start_export(request.get_json(force=True) or {}))
        except Exception as exc:
            return jsonify(ok=False, error=str(exc)), 400

    @app.route("/api/cancel", methods=["POST"])
    def api_cancel():
        state.cancel_event.set()
        with state.lock:
            state.progress_text = "正在安全停止，已输出的帧会保留..."
        return jsonify(ok=True)

    return app, state


class _LoopbackThreadedWSGIServer(ThreadedWSGIServer):
    def server_bind(self) -> None:
        # HTTPServer.server_bind resolves the numeric loopback address with
        # socket.getfqdn(). Some Windows host names are returned in the active
        # code page and make Python's UTF-8 decoder fail before the UI opens.
        TCPServer.server_bind(self)
        host, port = self.server_address[:2]
        self.server_name = host
        self.server_port = port


class LocalServer:
    def __init__(self, session_id: Optional[str] = None) -> None:
        self.app, self.state = create_app(session_id=session_id)
        self.server = _LoopbackThreadedWSGIServer("127.0.0.1", 0, self.app)
        self.port = int(self.server.server_port)
        self.thread = threading.Thread(target=self.server.serve_forever, name="webui-server", daemon=True)

    @property
    def url(self) -> str:
        return "http://127.0.0.1:{}/".format(self.port)

    def start(self) -> None:
        self.thread.start()

    def stop(self) -> None:
        self.server.shutdown()
        self.thread.join(timeout=5)


def main() -> None:
    import webview

    server = LocalServer()
    smoke_source = os.environ.get("WEBUI_SMOKE_SOURCE", "").strip()
    if smoke_source:
        server.state.load_paths([smoke_source], 12.0)
    bridge = DesktopBridge(server.state)
    server.start()
    session_file = os.environ.get("APP_SESSION_FILE", "").strip()
    if session_file:
        session_path = Path(session_file)
        session_path.parent.mkdir(parents=True, exist_ok=True)
        session_path.write_text(
            '{{"sessionId":"{}","port":{},"pid":{}}}'.format(server.state.session_id, server.port, os.getpid()),
            encoding="utf-8",
        )
    window = webview.create_window(
        APP_TITLE,
        server.url,
        js_api=bridge,
        width=1380,
        height=900,
        min_size=(1120, 900),
        background_color="#f0f0f0",
    )
    bridge.attach_native_drop(window)
    try:
        webview.start(debug=False)
    finally:
        server.stop()
        if session_file:
            try:
                Path(session_file).unlink()
            except OSError:
                pass


if __name__ == "__main__":
    main()
