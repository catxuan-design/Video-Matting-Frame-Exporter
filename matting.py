from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np


@dataclass
class MattingSettings:
    mode: str = "auto"  # auto, solid, dark
    background_bgr: tuple[int, int, int] = (0, 0, 0)
    tolerance: float = 0.08
    edge_cleanup: float = 0.25
    # Keep the legacy field name for stored settings, but retain fractional
    # pixels so 0.1 px adjustments produce an actual alpha change.
    edge_trim_pixels: float = 1.0
    use_brightness: bool = False
    recover_foreground: bool = True
    preserve_enclosed: bool = True


def _color_distance(frame: np.ndarray, background_bgr: tuple[int, int, int]) -> np.ndarray:
    source = frame.astype(np.float32) / 255.0
    background = np.asarray(background_bgr, dtype=np.float32) / 255.0
    delta = source - background
    # BGR weights corresponding to BT.601 RGB weights.
    return np.sqrt(0.114 * delta[:, :, 0] ** 2 + 0.587 * delta[:, :, 1] ** 2 + 0.299 * delta[:, :, 2] ** 2)


def detect_border_color(frame: np.ndarray) -> tuple[int, int, int]:
    height, width = frame.shape[:2]
    step_x = max(1, width // 64)
    step_y = max(1, height // 64)
    samples = np.concatenate(
        (
            frame[0, ::step_x],
            frame[-1, ::step_x],
            frame[::step_y, 0],
            frame[::step_y, -1],
        ),
        axis=0,
    )
    quantized = (samples >> 3).astype(np.int32)
    keys = quantized[:, 0] | (quantized[:, 1] << 5) | (quantized[:, 2] << 10)
    _, inverse, counts = np.unique(keys, return_inverse=True, return_counts=True)
    winner = int(np.argmax(counts))
    selected = samples[inverse == winner]
    mean = np.rint(selected.mean(axis=0)).astype(np.uint8)
    return int(mean[0]), int(mean[1]), int(mean[2])


def analyze_background(
    frame: np.ndarray,
    recover_foreground: bool = True,
    preserve_enclosed: bool = True,
    edge_cleanup: float = 0.25,
    edge_trim_pixels: float = 1.0,
) -> MattingSettings:
    background = detect_border_color(frame)
    distance = _color_distance(frame, background)
    edge = np.concatenate((distance[0], distance[-1], distance[:, 0], distance[:, -1]))
    close = edge[edge <= 0.18]
    noise = float(np.percentile(close, 95)) if close.size else 0.01
    tolerance = max(0.035, min(0.30, noise * 2.2 + 0.015))
    return MattingSettings(
        mode="solid",
        background_bgr=background,
        tolerance=tolerance,
        edge_cleanup=edge_cleanup,
        edge_trim_pixels=edge_trim_pixels,
        recover_foreground=recover_foreground,
        preserve_enclosed=preserve_enclosed,
    )


def _connected_edge_background(candidate: np.ndarray) -> np.ndarray:
    count, labels = cv2.connectedComponents(candidate.astype(np.uint8), connectivity=4)
    if count <= 1:
        return np.zeros(candidate.shape, dtype=bool)
    edge_labels = np.unique(np.concatenate((labels[0], labels[-1], labels[:, 0], labels[:, -1])))
    edge_labels = edge_labels[edge_labels != 0]
    return np.isin(labels, edge_labels)


def _edge_trim_value(value: object) -> float:
    """Return a finite, bounded trim value even for stale UI/settings data."""
    try:
        trim = float(value)
    except (TypeError, ValueError):
        return 0.0
    if not np.isfinite(trim):
        return 0.0
    return float(np.clip(trim, 0.0, 10.0))


def _edge_contrast_protection(source: np.ndarray) -> np.ndarray:
    """Protect clear subject contours while keeping low-contrast fringes removable."""
    height, width = source.shape[:2]
    if min(height, width) < 3:
        return np.zeros((height, width), dtype=np.float32)
    luminance = 0.114 * source[:, :, 0] + 0.587 * source[:, :, 1] + 0.299 * source[:, :, 2]
    luminance = cv2.GaussianBlur(luminance.astype(np.float32), (3, 3), 0)
    dx = cv2.Sobel(luminance, cv2.CV_32F, 1, 0, ksize=3)
    dy = cv2.Sobel(luminance, cv2.CV_32F, 0, 1, ksize=3)
    # A Sobel step response is approximately four times the luminance change.
    contrast = cv2.magnitude(dx, dy) * 0.25
    strength = np.clip((contrast - 0.45) / 0.35, 0.0, 1.0)
    strength = strength * strength * (3.0 - 2.0 * strength)
    # Cover the first interior pixel as well; that is where trim beyond the
    # initial fringe-cleanup pixel would otherwise start consuming the shape.
    return cv2.dilate(strength, np.ones((3, 3), dtype=np.uint8))


def _trim_alpha_subpixel(alpha: np.ndarray, trim_pixels: float, source: np.ndarray) -> np.ndarray:
    """Contract alpha by a continuous number of pixels without losing antialiasing."""
    if trim_pixels <= 0.0 or alpha.size == 0:
        return alpha
    foreground = alpha >= 0.5
    if not np.any(foreground):
        return alpha

    # Padding makes the canvas boundary a background boundary, matching the
    # previous erode(..., borderValue=0) contract for a full-frame foreground.
    padded = np.pad(foreground.astype(np.uint8), 1, mode="constant")
    inside_distance = cv2.distanceTransform(padded, cv2.DIST_L2, 5)[1:-1, 1:-1]
    protection = _edge_contrast_protection(source)
    # Always allow the first pixel of cleanup to remove a practical fringe.
    # At stronger trim values, a clear subject contour stops further erosion.
    effective_trim = np.minimum(trim_pixels, 1.0) + np.maximum(trim_pixels - 1.0, 0.0) * (1.0 - protection)
    trimmed = alpha.copy()

    # Distance is one at the outermost foreground pixel. This gives a 1 px
    # trim the same practical contract as erosion, while fractional values
    # retain proportional coverage (for example, 0.1 -> 90% at that pixel).
    coverage = np.clip(inside_distance - effective_trim, 0.0, 1.0)
    trimmed[foreground] = alpha[foreground] * coverage[foreground]

    # Keep pre-existing subpixel coverage outside the binary core continuous
    # too, instead of rounding it away before the distance-field operation.
    exterior = ~foreground
    if np.any(exterior):
        trimmed[exterior] = alpha[exterior] * np.clip(1.0 - effective_trim[exterior], 0.0, 1.0)
    return trimmed


def _remove_edge_specks(alpha: np.ndarray) -> np.ndarray:
    """Remove only compact, tiny islands and enclosed holes when a main subject exists."""
    height, width = alpha.shape
    if min(height, width) < 3:
        return alpha
    foreground = (alpha >= 0.55).astype(np.uint8)
    count, labels, stats, _ = cv2.connectedComponentsWithStats(foreground, connectivity=8)
    areas = stats[1:, cv2.CC_STAT_AREA]
    largest = int(areas.max()) if areas.size else 0
    max_noise_area = min(16, max(4, int(round(height * width * 0.0005))))
    # Do not mistake a genuinely small image/object for noise.
    if largest < max(16, max_noise_area * 4):
        return alpha

    cleaned = alpha.copy()
    for label in range(1, count):
        area = int(stats[label, cv2.CC_STAT_AREA])
        component_width = int(stats[label, cv2.CC_STAT_WIDTH])
        component_height = int(stats[label, cv2.CC_STAT_HEIGHT])
        is_compact_noise = area == 1 or (component_width >= 2 and component_height >= 2)
        if label != int(np.argmax(areas)) + 1 and area <= max_noise_area and is_compact_noise:
            cleaned[labels == label] = 0.0

    # Fill only tiny compact holes. Long one-pixel details are left untouched.
    inverse = (cleaned < 0.45).astype(np.uint8)
    hole_count, hole_labels, hole_stats, _ = cv2.connectedComponentsWithStats(inverse, connectivity=8)
    for label in range(1, hole_count):
        left = int(hole_stats[label, cv2.CC_STAT_LEFT])
        top = int(hole_stats[label, cv2.CC_STAT_TOP])
        component_width = int(hole_stats[label, cv2.CC_STAT_WIDTH])
        component_height = int(hole_stats[label, cv2.CC_STAT_HEIGHT])
        area = int(hole_stats[label, cv2.CC_STAT_AREA])
        touches_canvas = left == 0 or top == 0 or left + component_width == width or top + component_height == height
        if not touches_canvas and 4 <= area <= max_noise_area and component_width >= 2 and component_height >= 2:
            cleaned[hole_labels == label] = 1.0
    return cleaned


def _smooth_alpha_boundary(alpha: np.ndarray) -> np.ndarray:
    """Lightly smooth only already-antialiased boundary coverage."""
    if min(alpha.shape) < 3:
        return alpha
    edge = (alpha > 0.01) & (alpha < 0.99)
    if not np.any(edge):
        return alpha
    blurred = cv2.GaussianBlur(alpha, (3, 3), 0)
    smoothed = alpha.copy()
    smoothed[edge] = alpha[edge] * 0.88 + blurred[edge] * 0.12
    return np.clip(smoothed, 0.0, 1.0)


def _recover_edge_colors(
    source: np.ndarray,
    original_alpha: np.ndarray,
    final_alpha: np.ndarray,
    background: np.ndarray,
) -> np.ndarray:
    """Undo known background contamination without dividing by a tiny alpha."""
    edge = (original_alpha >= 0.08) & (original_alpha < 0.999) & (final_alpha > 0.01)
    if not np.any(edge):
        return source
    safe_alpha = np.maximum(original_alpha[:, :, None], 0.08)
    recovered = np.clip((source - (1.0 - original_alpha[:, :, None]) * background) / safe_alpha, 0.0, 1.0)
    # At the weakest useful coverages, ease into recovery to avoid coloured
    # spikes from noisy input while still removing visible white background.
    strength = np.clip((original_alpha - 0.08) / 0.22, 0.0, 1.0)[:, :, None]
    blended = source * (1.0 - strength) + recovered * strength
    source = source.copy()
    source[edge] = blended[edge]
    return source


def apply_matting(frame_bgr: np.ndarray, settings: MattingSettings) -> np.ndarray:
    source = frame_bgr.astype(np.float32) / 255.0
    if settings.mode in ("auto", "solid"):
        background = np.asarray(settings.background_bgr, dtype=np.float32) / 255.0
        distance = _color_distance(frame_bgr, settings.background_bgr)
        outer = max(float(settings.tolerance), 0.001)
        base_inner = outer * 0.25
        base_t = np.clip((distance - base_inner) / max(outer - base_inner, 1e-6), 0.0, 1.0)
        alpha = base_t * base_t * (3.0 - 2.0 * base_t)

        # Keep color tolerance as the hard foreground boundary. Edge cleanup
        # changes only the alpha curve of the candidate region connected to the
        # canvas edge. Even when enclosed-color protection is disabled, this
        # separate control cannot further alter an enclosed/internal color.
        cleanup = float(np.clip(settings.edge_cleanup, 0.0, 0.95))
        edge_connected = _connected_edge_background(distance < outer)
        if abs(cleanup - 0.25) > 1e-6:
            cleanup_inner = outer * cleanup
            cleanup_t = np.clip(
                (distance - cleanup_inner) / max(outer - cleanup_inner, 1e-6),
                0.0,
                1.0,
            )
            cleanup_alpha = cleanup_t * cleanup_t * (3.0 - 2.0 * cleanup_t)
            alpha[edge_connected] = cleanup_alpha[edge_connected]
        connected = None
        if settings.preserve_enclosed:
            connected = edge_connected
            alpha[~connected] = 1.0
    else:
        background = np.zeros(3, dtype=np.float32)
        if settings.use_brightness:
            dark_signal = 0.114 * source[:, :, 0] + 0.587 * source[:, :, 1] + 0.299 * source[:, :, 2]
        else:
            dark_signal = source.max(axis=2)
        # A hard cutoff leaves a visible alpha step at the dark-background
        # threshold. Remap the remaining range continuously so the threshold
        # stays adjustable without breaking the transparent edge.
        threshold = float(np.clip(settings.tolerance, 0.0, 0.99))
        alpha = np.clip((dark_signal - threshold) / max(1.0 - threshold, 1e-6), 0.0, 1.0)
    original_alpha = np.clip(alpha, 0.0, 1.0).astype(np.float32, copy=True)
    edge_trim_pixels = _edge_trim_value(settings.edge_trim_pixels)
    if edge_trim_pixels > 0.0:
        alpha = _trim_alpha_subpixel(original_alpha, edge_trim_pixels, source)
    else:
        alpha = original_alpha
    alpha = _remove_edge_specks(alpha)
    alpha = _smooth_alpha_boundary(alpha)
    if settings.recover_foreground:
        source = _recover_edge_colors(source, original_alpha, alpha, background)

    bgr = np.rint(source * 255.0).astype(np.uint8)
    a = np.rint(np.clip(alpha, 0.0, 1.0) * 255.0).astype(np.uint8)
    return np.dstack((bgr, a))


def composite_checkerboard(bgra: np.ndarray, cell: int = 12) -> np.ndarray:
    height, width = bgra.shape[:2]
    yy, xx = np.indices((height, width))
    checker = ((xx // cell + yy // cell) % 2)[:, :, None]
    light = np.full((height, width, 3), 235, dtype=np.uint8)
    dark = np.full((height, width, 3), 195, dtype=np.uint8)
    background = np.where(checker == 0, light, dark).astype(np.float32)
    alpha = bgra[:, :, 3:4].astype(np.float32) / 255.0
    return np.rint(bgra[:, :, :3].astype(np.float32) * alpha + background * (1.0 - alpha)).astype(np.uint8)
