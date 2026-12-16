from __future__ import annotations

import json
import math
import os
import re
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable

import cv2
import numpy as np
from PIL import Image

from matting import MattingSettings, analyze_background, apply_matting


@dataclass
class VideoInfo:
    path: str
    width: int
    height: int
    fps: float
    frame_count: int
    duration: float


@dataclass
class ExportSettings:
    start_time: float
    end_time: float
    target_fps: float
    crop_x: int
    crop_y: int
    crop_width: int
    crop_height: int
    output_width: int
    output_height: int
    enable_matting: bool
    lock_first_frame_settings: bool
    matting: MattingSettings
    gif_width: int = 0
    gif_height: int = 0
    gif_transparent_background: bool = False
    source_images: tuple[str, ...] = ()


def _video_backends() -> tuple[tuple[str, int], ...]:
    """Prefer bundled FFmpeg, then Windows codecs, then OpenCV auto-detect."""
    candidates = (
        ("FFmpeg", cv2.CAP_FFMPEG),
        ("Windows Media Foundation", cv2.CAP_MSMF),
        ("自动后端", cv2.CAP_ANY),
    )
    seen: set[int] = set()
    result: list[tuple[str, int]] = []
    for name, backend in candidates:
        if backend not in seen:
            seen.add(backend)
            result.append((name, backend))
    return tuple(result)


def _video_error(path: str, attempted: list[str]) -> RuntimeError:
    source = Path(path)
    try:
        size_text = f"{source.stat().st_size / (1024 * 1024):.1f} MB"
    except OSError:
        size_text = "无法读取大小"
    return RuntimeError(
        f"无法打开视频：{source.name}\n"
        f"文件大小：{size_text}\n"
        f"已尝试：{'、'.join(attempted)}\n"
        "请确认文件已下载/复制完成且没有损坏；若仍失败，请提供该视频文件路径以检查具体编码。"
    )


def open_video(path: str) -> cv2.VideoCapture:
    attempted: list[str] = []
    for name, backend in _video_backends():
        attempted.append(name)
        cap = cv2.VideoCapture(path, backend)
        if cap.isOpened():
            return cap
        cap.release()
    raise _video_error(path, attempted)


def probe_video(path: str) -> VideoInfo:
    attempted: list[str] = []
    for name, backend in _video_backends():
        attempted.append(name)
        cap = cv2.VideoCapture(path, backend)
        try:
            if not cap.isOpened():
                continue
            width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
            height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
            fps = float(cap.get(cv2.CAP_PROP_FPS))
            count = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
            if width > 0 and height > 0 and fps > 0 and count > 0:
                return VideoInfo(
                    path=os.path.abspath(path),
                    width=width,
                    height=height,
                    fps=fps,
                    frame_count=count,
                    duration=count / fps,
                )
        finally:
            cap.release()
    raise _video_error(path, attempted)


def read_frame(path: str, time_seconds: float) -> np.ndarray:
    cap = open_video(path)
    try:
        cap.set(cv2.CAP_PROP_POS_MSEC, max(0.0, time_seconds) * 1000.0)
        ok, frame = cap.read()
        if not ok:
            # Some decoders do not seek reliably to the final timestamp.
            cap.set(cv2.CAP_PROP_POS_FRAMES, max(0, int(cap.get(cv2.CAP_PROP_FRAME_COUNT)) - 1))
            ok, frame = cap.read()
        if not ok:
            raise RuntimeError("无法读取所选时间的画面。")
        return frame
    finally:
        cap.release()


def natural_sort_paths(paths: list[str] | tuple[str, ...]) -> tuple[str, ...]:
    def key(path: str):
        return [
            int(part) if part.isdigit() else part.casefold()
            for part in re.split(r"(\d+)", os.path.abspath(path))
        ]

    return tuple(sorted((os.path.abspath(path) for path in paths), key=key))


def read_image(path: str) -> np.ndarray:
    data = np.fromfile(path, dtype=np.uint8)
    image = cv2.imdecode(data, cv2.IMREAD_UNCHANGED)
    if image is None:
        raise RuntimeError(f"无法读取图片：{Path(path).name}")
    if image.ndim == 2:
        return cv2.cvtColor(image, cv2.COLOR_GRAY2BGR)
    if image.shape[2] == 4:
        return cv2.cvtColor(image, cv2.COLOR_BGRA2BGR)
    return image[:, :, :3]


def probe_image_sequence(paths: list[str] | tuple[str, ...], fps: float = 12.0) -> tuple[VideoInfo, tuple[str, ...]]:
    ordered = natural_sort_paths(paths)
    if not ordered:
        raise ValueError("没有选择图片。")
    first = read_image(ordered[0])
    height, width = first.shape[:2]
    source_fps = max(float(fps), 0.001)
    frame_count = len(ordered)
    duration = (frame_count - 1) / source_fps if frame_count > 1 else 1.0 / source_fps
    return (
        VideoInfo(
            path=ordered[0],
            width=width,
            height=height,
            fps=source_fps,
            frame_count=frame_count,
            duration=duration,
        ),
        ordered,
    )


def crop_and_resize(frame: np.ndarray, settings: ExportSettings) -> np.ndarray:
    height, width = frame.shape[:2]
    x = min(max(settings.crop_x, 0), max(0, width - 1))
    y = min(max(settings.crop_y, 0), max(0, height - 1))
    crop_width = settings.crop_width if settings.crop_width > 0 else width - x
    crop_height = settings.crop_height if settings.crop_height > 0 else height - y
    right = min(width, x + crop_width)
    bottom = min(height, y + crop_height)
    result = frame[y:bottom, x:right]
    if result.size == 0:
        raise ValueError("裁切范围为空，请检查 X、Y、宽度和高度。")
    target_width = settings.output_width if settings.output_width > 0 else result.shape[1]
    target_height = settings.output_height if settings.output_height > 0 else result.shape[0]
    if (target_width, target_height) != (result.shape[1], result.shape[0]):
        interpolation = cv2.INTER_AREA if target_width < result.shape[1] or target_height < result.shape[0] else cv2.INTER_LANCZOS4
        result = cv2.resize(result, (target_width, target_height), interpolation=interpolation)
    return result


def safe_imwrite_png(path: Path, bgra: np.ndarray) -> None:
    ok, encoded = cv2.imencode(".png", bgra, [cv2.IMWRITE_PNG_COMPRESSION, 4])
    if not ok:
        raise RuntimeError(f"PNG 编码失败: {path.name}")
    path.write_bytes(encoded.tobytes())


def unique_output_folder(video_path: str) -> Path:
    source = Path(video_path)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    base = source.parent / f"{source.stem}_序列帧抠图_{stamp}"
    candidate = base
    suffix = 2
    while candidate.exists():
        candidate = Path(f"{base}_{suffix}")
        suffix += 1
    candidate.mkdir(parents=True)
    return candidate


def create_gif_preview(
    folder: Path,
    frame_count: int,
    target_fps: float,
    max_frames: int = 120,
    max_dimension: int = 480,
    max_preview_fps: float = 20.0,
    output_width: int = 0,
    output_height: int = 0,
    transparent_background: bool = False,
) -> dict:
    """Create a compact, full-duration GIF from exported transparent PNGs."""
    if frame_count <= 0:
        raise ValueError("没有可用于 GIF 预览的序列帧。")
    if output_width < 0 or output_height < 0:
        raise ValueError("GIF 输出尺寸不能是负数。")
    fps_step = max(1, int(math.ceil(target_fps / max(max_preview_fps, 1.0))))
    count_step = max(1, int(math.ceil(frame_count / max(max_frames, 1))))
    sample_step = max(fps_step, count_step)
    selected_indices = list(range(1, frame_count + 1, sample_step))
    gif_frames: list[Image.Image] = []

    for frame_index in selected_indices:
        frame_path = folder / f"frame_{frame_index:06d}.png"
        with Image.open(frame_path) as source:
            rgba = source.convert("RGBA")
            source_width, source_height = rgba.size
            if output_width > 0 and output_height > 0:
                target_size = (output_width, output_height)
            elif output_width > 0:
                target_size = (output_width, max(1, round(source_height * output_width / source_width)))
            elif output_height > 0:
                target_size = (max(1, round(source_width * output_height / source_height)), output_height)
            else:
                scale = min(1.0, max_dimension / max(source_width, source_height))
                target_size = (
                    max(1, round(source_width * scale)),
                    max(1, round(source_height * scale)),
                )
            if rgba.size != target_size:
                rgba = rgba.resize(target_size, Image.Resampling.LANCZOS)
            width, height = rgba.size
            if transparent_background:
                alpha = np.asarray(rgba.getchannel("A"))
                paletted = rgba.convert("RGB").quantize(
                    colors=255,
                    method=Image.Quantize.MEDIANCUT,
                    dither=Image.Dither.FLOYDSTEINBERG,
                )
                pixels = np.asarray(paletted).copy()
                pixels[alpha < 128] = 255
                transparent_frame = Image.fromarray(pixels.astype(np.uint8), mode="P")
                palette = paletted.getpalette()[: 255 * 3]
                transparent_frame.putpalette(palette + [0, 0, 0])
                transparent_frame.info["transparency"] = 255
                gif_frames.append(transparent_frame)
            else:
                yy, xx = np.indices((height, width))
                checker = ((xx // 12 + yy // 12) % 2)[:, :, None]
                light = np.full((height, width, 3), 235, dtype=np.uint8)
                dark = np.full((height, width, 3), 195, dtype=np.uint8)
                background = Image.fromarray(np.where(checker == 0, light, dark).astype(np.uint8), mode="RGB")
                background.paste(rgba, (0, 0), rgba)
                gif_frames.append(
                    background.convert("P", palette=Image.Palette.ADAPTIVE, colors=256, dither=Image.Dither.FLOYDSTEINBERG)
                )

    if not gif_frames:
        raise RuntimeError("GIF 预览没有生成任何画面。")
    duration_ms = max(10, int(round(1000.0 * sample_step / target_fps)))
    gif_path = folder / "预览.gif"
    save_options = {
        "save_all": True,
        "append_images": gif_frames[1:],
        "duration": duration_ms,
        "loop": 0,
        "disposal": 2,
        "optimize": False,
    }
    # Pillow 9.x attempts int(None) when a transparency key is present with a
    # None value. Only provide it for the transparent GIF mode.
    if transparent_background:
        save_options["transparency"] = 255
    gif_frames[0].save(gif_path, **save_options)
    width, height = gif_frames[0].size
    return {
        "created": True,
        "file": gif_path.name,
        "source_frames": frame_count,
        "gif_frames": len(gif_frames),
        "sample_step": sample_step,
        "frame_duration_ms": duration_ms,
        "width": width,
        "height": height,
        "transparent_background": transparent_background,
    }


def export_sequence(
    video: VideoInfo,
    settings: ExportSettings,
    progress: Callable[[int, int, str], None],
    should_cancel: Callable[[], bool],
) -> tuple[Path, int]:
    if settings.target_fps <= 0:
        raise ValueError("输出 FPS 必须大于 0。")
    if not settings.source_images and settings.end_time <= settings.start_time:
        raise ValueError("结束时间必须晚于开始时间。")

    folder = unique_output_folder(video.path)
    cap = None
    image_indices: list[int] | None = None
    if settings.source_images:
        last_index = len(settings.source_images) - 1
        start_index = min(max(int(round(settings.start_time * video.fps)), 0), last_index)
        end_index = min(max(int(round(settings.end_time * video.fps)), start_index), last_index)
        image_indices = list(range(start_index, end_index + 1))
        total = len(image_indices)
    else:
        cap = open_video(video.path)
        span = settings.end_time - settings.start_time
        total = max(1, int(math.floor(span * settings.target_fps + 1e-7)) + 1)
    first_settings: MattingSettings | None = None
    written = 0
    try:
        for index in range(total):
            if should_cancel():
                break
            if image_indices is not None:
                source_index = image_indices[index]
                frame = read_image(settings.source_images[source_index])
            else:
                assert cap is not None
                timestamp = min(settings.end_time, settings.start_time + index / settings.target_fps)
                cap.set(cv2.CAP_PROP_POS_MSEC, timestamp * 1000.0)
                ok, frame = cap.read()
                if not ok:
                    progress(index + 1, total, f"跳过无法读取的画面 {timestamp:.3f}s")
                    continue

            frame = crop_and_resize(frame, settings)
            if settings.enable_matting:
                current = settings.matting
                if current.mode == "auto":
                    if first_settings is None or not settings.lock_first_frame_settings:
                        current = analyze_background(
                            frame,
                            recover_foreground=current.recover_foreground,
                            preserve_enclosed=current.preserve_enclosed,
                            edge_cleanup=current.edge_cleanup,
                            edge_trim_pixels=current.edge_trim_pixels,
                        )
                        if first_settings is None:
                            first_settings = current
                    else:
                        current = first_settings
                bgra = apply_matting(frame, current)
            else:
                alpha = np.full(frame.shape[:2], 255, dtype=np.uint8)
                bgra = np.dstack((frame, alpha))

            written += 1
            safe_imwrite_png(folder / f"frame_{written:06d}.png", bgra)
            progress(index + 1, total, f"正在输出第 {index + 1}/{total} 帧")
    except Exception:
        if written == 0:
            try:
                folder.rmdir()
            except OSError:
                pass
        raise
    finally:
        if cap is not None:
            cap.release()

    gif_preview = None
    if written > 0:
        progress(total, total, "正在生成 GIF 预览...")
        try:
            gif_preview = create_gif_preview(
                folder,
                written,
                settings.target_fps,
                output_width=settings.gif_width,
                output_height=settings.gif_height,
                transparent_background=settings.gif_transparent_background,
            )
            progress(total, total, "GIF 预览已生成")
        except Exception as exc:
            gif_preview = {"created": False, "error": str(exc)}
            progress(total, total, f"GIF 预览生成失败：{exc}")

    manifest = {
        "tool": "抠图工具_视频序列帧输出",
        "version": "2.5",
        "author": "by_catxuan",
        "source_type": "image_sequence" if settings.source_images else "video",
        "source_files": list(settings.source_images) if settings.source_images else [video.path],
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "video": asdict(video),
        "settings": asdict(settings),
        "written_frames": written,
        "gif_preview": gif_preview,
        "cancelled": should_cancel(),
    }
    (folder / "处理参数.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return folder, written
