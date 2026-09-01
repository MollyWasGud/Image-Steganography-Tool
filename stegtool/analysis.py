"""Quantitative and visual comparison of cover and stego images."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from pathlib import Path
import json
import math

from PIL import Image, ImageChops, ImageDraw, ImageFont, ImageOps

from .core import SteganographyError


CHANNELS = (("Red", (220, 58, 69)), ("Green", (36, 155, 94)), ("Blue", (47, 111, 237)))


@dataclass(frozen=True)
class ChangedPixelBounds:
    """Inclusive, zero-based bounds of pixels that differ between two images."""

    left: int
    top: int
    right: int
    bottom: int

    def to_pillow_bbox(self) -> tuple[int, int, int, int]:
        """Return Pillow's exclusive-right, exclusive-bottom crop coordinates."""

        return (self.left, self.top, self.right + 1, self.bottom + 1)


@dataclass(frozen=True)
class AnalysisResult:
    cover_path: str
    stego_path: str
    width: int
    height: int
    cover_file_bytes: int
    stego_file_bytes: int
    file_size_difference_bytes: int
    file_size_change_percent: float
    changed_pixels: int
    changed_pixels_percent: float
    changed_channels: int
    changed_channels_percent: float
    mse: float
    psnr_db: float | None
    max_channel_difference: int
    changed_pixel_bounds: ChangedPixelBounds | None = None
    cover_format: str | None = None
    stego_format: str | None = None

    def to_dict(self) -> dict[str, object]:
        data = asdict(self)
        data["psnr_db"] = self.psnr_db if self.psnr_db is not None else "infinite"
        return data


@dataclass(frozen=True)
class AnalysisExplanations:
    """Plain-language interpretations derived from one analysis result."""

    changed_bounds: str
    visual_quality: str
    file_size: str


def _load_rgb_with_format(path: str | Path) -> tuple[Image.Image, str | None]:
    try:
        with Image.open(path) as image:
            image.load()
            return image.convert("RGB"), image.format
    except (FileNotFoundError, PermissionError, OSError) as exc:
        raise SteganographyError(f"Cannot open image '{path}': {exc}") from exc


def _load_rgb(path: str | Path) -> Image.Image:
    image, _ = _load_rgb_with_format(path)
    return image


def _analyze_pair(
    cover_path: str | Path,
    stego_path: str | Path,
    *,
    include_mask: bool = False,
) -> tuple[AnalysisResult, Image.Image, Image.Image, Image.Image | None]:
    """Analyze one pair once and optionally build its binary changed-pixel mask."""

    cover_path = Path(cover_path)
    stego_path = Path(stego_path)
    cover, cover_format = _load_rgb_with_format(cover_path)
    stego, stego_format = _load_rgb_with_format(stego_path)
    if cover.size != stego.size:
        raise SteganographyError(
            f"Images must have the same dimensions; got {cover.size} and {stego.size}."
        )

    cover_bytes = cover.tobytes()
    stego_bytes = stego.tobytes()
    squared_error = 0
    changed_channels = 0
    max_difference = 0
    changed_pixels = 0
    minimum_x = cover.width
    minimum_y = cover.height
    maximum_x = -1
    maximum_y = -1
    mask_bytes = bytearray(cover.width * cover.height) if include_mask else None

    for offset in range(0, len(cover_bytes), 3):
        pixel_changed = False
        for channel in range(3):
            difference = abs(cover_bytes[offset + channel] - stego_bytes[offset + channel])
            squared_error += difference * difference
            if difference:
                changed_channels += 1
                pixel_changed = True
                max_difference = max(max_difference, difference)
        if pixel_changed:
            changed_pixels += 1
            pixel_index = offset // 3
            x = pixel_index % cover.width
            y = pixel_index // cover.width
            minimum_x = min(minimum_x, x)
            minimum_y = min(minimum_y, y)
            maximum_x = max(maximum_x, x)
            maximum_y = max(maximum_y, y)
            if mask_bytes is not None:
                mask_bytes[pixel_index] = 255

    total_pixels = cover.width * cover.height
    total_channels = total_pixels * 3
    mse = squared_error / total_channels if total_channels else 0.0
    psnr = None if mse == 0 else 10 * math.log10((255 * 255) / mse)
    cover_size = cover_path.stat().st_size
    stego_size = stego_path.stat().st_size
    size_difference = stego_size - cover_size

    changed_bounds = None
    if changed_pixels:
        changed_bounds = ChangedPixelBounds(
            left=minimum_x,
            top=minimum_y,
            right=maximum_x,
            bottom=maximum_y,
        )

    result = AnalysisResult(
        cover_path=str(cover_path.resolve()),
        stego_path=str(stego_path.resolve()),
        width=cover.width,
        height=cover.height,
        cover_file_bytes=cover_size,
        stego_file_bytes=stego_size,
        file_size_difference_bytes=size_difference,
        file_size_change_percent=(size_difference / cover_size * 100) if cover_size else 0.0,
        changed_pixels=changed_pixels,
        changed_pixels_percent=(changed_pixels / total_pixels * 100) if total_pixels else 0.0,
        changed_channels=changed_channels,
        changed_channels_percent=(changed_channels / total_channels * 100)
        if total_channels
        else 0.0,
        mse=mse,
        psnr_db=psnr,
        max_channel_difference=max_difference,
        changed_pixel_bounds=changed_bounds,
        cover_format=cover_format,
        stego_format=stego_format,
    )
    change_mask = None
    if mask_bytes is not None:
        change_mask = Image.frombytes("L", cover.size, bytes(mask_bytes))
    return result, cover, stego, change_mask


def compare_images(cover_path: str | Path, stego_path: str | Path) -> AnalysisResult:
    result, _, _, _ = _analyze_pair(cover_path, stego_path)
    return result


def changed_bounds_caption(result: AnalysisResult) -> str:
    """Return the exact bounds wording shared by reports and the GUI."""

    bounds = result.changed_pixel_bounds
    if bounds is None:
        return "No RGB differences detected"
    if (
        bounds.left == 0
        and bounds.top == 0
        and bounds.right == result.width - 1
        and bounds.bottom == result.height - 1
    ):
        return "Changed-pixel bounds: full image"
    return (
        f"Changed-pixel bounds: x {bounds.left}-{bounds.right}, "
        f"y {bounds.top}-{bounds.bottom}"
    )


def visual_quality_explanation(
    result: AnalysisResult,
    *,
    sequential_embedding: bool = False,
) -> str:
    """Explain visibility and spatial distribution without overstating perception."""

    if result.changed_pixels == 0:
        return (
            "No RGB differences were detected. MSE is 0 and PSNR is infinite, "
            "so the two selected images are identical across the analyzed RGB channels."
        )

    if result.max_channel_difference <= 1:
        visibility = (
            "No obvious difference is expected at normal viewing size: each affected "
            "RGB channel changed by no more than 1 intensity level on the 0-255 scale."
        )
    else:
        visibility = (
            "Visible differences may be possible because some RGB channels changed by up to "
            f"{result.max_channel_difference} intensity levels on the 0-255 scale."
        )

    bounds = result.changed_pixel_bounds
    if bounds is None:
        location = ""
    elif sequential_embedding:
        location = (
            f" Overall, {result.changed_pixels_percent:.4f}% of pixels changed within "
            f"rows {bounds.top}-{bounds.bottom} of {result.height} (zero-based). A valid tool "
            "header was detected, and this tool writes payload bits sequentially from the top. "
            "The difference map magnifies the observed region and is not shown to scale."
        )
    else:
        location = (
            f" Overall, {result.changed_pixels_percent:.4f}% of pixels changed; "
            f"{changed_bounds_caption(result).lower()}. The difference map magnifies "
            "that region and is not shown to scale."
        )
    return visibility + location


def file_size_explanation(result: AnalysisResult) -> str:
    """Explain the measured PNG size delta without treating it as appended data."""

    difference = result.file_size_difference_bytes
    if difference > 0:
        direction = (
            f"The stego file is {difference:,} bytes larger "
            f"({result.file_size_change_percent:+.2f}%)."
        )
    elif difference < 0:
        direction = (
            f"The stego file is {abs(difference):,} bytes smaller "
            f"({result.file_size_change_percent:+.2f}%)."
        )
    else:
        direction = "The cover and stego files have the same stored file size."

    cover_format = (result.cover_format or "unknown").upper()
    stego_format = (result.stego_format or "unknown").upper()
    if cover_format == "PNG" and stego_format == "PNG":
        encoding = (
            "Both files are PNG images. LSB changes can alter lossless PNG compressibility, "
            "so the stored size may rise, fall, or stay similar."
        )
    elif stego_format == "PNG":
        encoding = (
            f"The {cover_format} cover is being compared with a PNG stego file, so format "
            "conversion and PNG compressibility both affect the stored size."
        )
    else:
        encoding = (
            f"The compared formats are {cover_format} and {stego_format}; image encoding "
            "settings and pixel-data compressibility both affect stored size."
        )
    return (
        f"{direction} Image dimensions remain {result.width} x {result.height}. "
        f"{encoding} This difference is not the secret-file size."
    )


def build_explanations(
    result: AnalysisResult,
    *,
    tool_header_detected: bool = False,
) -> AnalysisExplanations:
    """Build all exported explanations from the result's existing measurements.

    A recognizable tool header alone does not prove successful extraction or
    authenticity. Sequential-embedding wording is used only when the measured
    changes also match this tool's LSB behavior near the top of the image.
    """

    bounds = result.changed_pixel_bounds
    sequential_embedding = bool(
        tool_header_detected
        and result.max_channel_difference <= 1
        and bounds is not None
        and bounds.top == 0
    )
    return AnalysisExplanations(
        changed_bounds=changed_bounds_caption(result),
        visual_quality=visual_quality_explanation(
            result,
            sequential_embedding=sequential_embedding,
        ),
        file_size=file_size_explanation(result),
    )


def save_analysis_json(result: AnalysisResult, output_path: str | Path) -> Path:
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(result.to_dict(), indent=2), encoding="utf-8")
    return output_path


def _font(size: int, *, bold: bool = False) -> ImageFont.ImageFont:
    candidates = [
        Path("C:/Windows/Fonts/seguisb.ttf" if bold else "C:/Windows/Fonts/segoeui.ttf"),
        Path(
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
            if bold
            else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
        ),
    ]
    for candidate in candidates:
        if candidate.exists():
            return ImageFont.truetype(str(candidate), size=size)
    return ImageFont.load_default()


def _fit_preview(image: Image.Image, size: tuple[int, int]) -> Image.Image:
    return ImageOps.contain(image, size, method=Image.Resampling.LANCZOS)


def _changed_pixel_mask(cover: Image.Image, stego: Image.Image) -> Image.Image:
    """Return a binary mask where white means any RGB channel changed."""

    raw_difference = ImageChops.difference(cover, stego)
    red, green, blue = raw_difference.split()
    mask = ImageChops.lighter(ImageChops.lighter(red, green), blue)
    return mask.point(lambda value: 255 if value else 0)


def _prepare_difference_panel(
    change_mask: Image.Image,
    size: tuple[int, int],
    changed_bounds: ChangedPixelBounds | None = None,
) -> tuple[Image.Image, str, str]:
    """Create a visible diagnostic crop without changing quantitative metrics."""

    actual_bbox = (
        changed_bounds.to_pillow_bbox()
        if changed_bounds is not None
        else change_mask.getbbox()
    )
    if actual_bbox is None:
        return (
            Image.new("RGB", size, (0, 0, 0)),
            "Changed-pixel mask: full image",
            "No RGB differences detected",
        )

    actual_x1, actual_y1, actual_x2, actual_y2 = actual_bbox
    margin_x = max(4, (actual_x2 - actual_x1) // 20)
    margin_y = max(4, (actual_y2 - actual_y1) // 4)
    crop_bbox = (
        max(0, actual_x1 - margin_x),
        max(0, actual_y1 - margin_y),
        min(change_mask.width, actual_x2 + margin_x),
        min(change_mask.height, actual_y2 + margin_y),
    )
    preview = change_mask.crop(crop_bbox).resize(size, Image.Resampling.NEAREST).convert("RGB")
    full_bbox = (0, 0, change_mask.width, change_mask.height)
    if actual_bbox == full_bbox:
        caption = "Changed-pixel bounds: full image"
    else:
        caption = (
            f"Changed-pixel bounds: x {actual_x1}-{actual_x2 - 1}, "
            f"y {actual_y1}-{actual_y2 - 1}"
        )
    if crop_bbox == full_bbox:
        note = "White = changed | full image stretched to fit | not to scale"
    else:
        note = "White = changed | cropped, zoomed, and stretched | not to scale"
    return preview, caption, note


def _draw_centered(draw: ImageDraw.ImageDraw, xy: tuple[int, int], text: str, font, fill) -> None:
    box = draw.textbbox((0, 0), text, font=font)
    width = box[2] - box[0]
    draw.text((xy[0] - width // 2, xy[1]), text, font=font, fill=fill)


def _draw_metric_card(
    draw: ImageDraw.ImageDraw,
    box: tuple[int, int, int, int],
    label: str,
    value: str,
    detail: str,
) -> None:
    draw.rounded_rectangle(box, radius=16, fill=(245, 248, 252), outline=(213, 223, 235), width=2)
    x1, y1, _, _ = box
    draw.text((x1 + 18, y1 + 14), label.upper(), font=_font(18, bold=True), fill=(74, 91, 112))
    draw.text((x1 + 18, y1 + 44), value, font=_font(30, bold=True), fill=(15, 45, 75))
    draw.text((x1 + 18, y1 + 84), detail, font=_font(16), fill=(84, 98, 115))


def _draw_histogram_panel(
    draw: ImageDraw.ImageDraw,
    box: tuple[int, int, int, int],
    channel_name: str,
    color: tuple[int, int, int],
    cover_hist: list[int],
    stego_hist: list[int],
) -> None:
    x1, y1, x2, y2 = box
    draw.rounded_rectangle(box, radius=14, fill=(255, 255, 255), outline=(216, 224, 234), width=2)
    draw.text((x1 + 18, y1 + 12), f"{channel_name} channel", font=_font(19, bold=True), fill=(30, 45, 65))
    legend_y = y1 + 27
    draw.line((x2 - 225, legend_y, x2 - 195, legend_y), fill=(120, 130, 145), width=3)
    draw.text((x2 - 188, y1 + 17), "Cover", font=_font(14), fill=(80, 90, 105))
    draw.line((x2 - 112, legend_y, x2 - 82, legend_y), fill=color, width=3)
    draw.text((x2 - 75, y1 + 17), "Stego", font=_font(14), fill=(80, 90, 105))
    plot = (x1 + 50, y1 + 58, x2 - 18, y2 - 42)
    px1, py1, px2, py2 = plot
    draw.line((px1, py2, px2, py2), fill=(142, 153, 168), width=2)
    draw.line((px1, py1, px1, py2), fill=(142, 153, 168), width=2)
    for tick in (0, 64, 128, 192, 255):
        tx = px1 + int((px2 - px1) * tick / 255)
        draw.line((tx, py2, tx, py2 + 5), fill=(142, 153, 168), width=1)
        _draw_centered(draw, (tx, py2 + 8), str(tick), _font(13), (88, 98, 112))

    peak = max(max(cover_hist), max(stego_hist), 1)
    cover_points = []
    stego_points = []
    for value in range(256):
        x = px1 + (px2 - px1) * value / 255
        cover_y = py2 - (py2 - py1) * cover_hist[value] / peak
        stego_y = py2 - (py2 - py1) * stego_hist[value] / peak
        cover_points.append((x, cover_y))
        stego_points.append((x, stego_y))
    draw.line(cover_points, fill=(120, 130, 145), width=3)
    draw.line(stego_points, fill=color, width=2)


def save_comparison_figure(
    cover_path: str | Path,
    stego_path: str | Path,
    output_path: str | Path,
    *,
    title: str = "Cover vs Stego Image Analysis",
) -> AnalysisResult:
    """Create a report-ready comparison with previews, metrics and histograms."""
    result, cover, stego, change_mask = _analyze_pair(
        cover_path,
        stego_path,
        include_mask=True,
    )
    if change_mask is None:  # Defensive: include_mask=True always produces a mask.
        raise RuntimeError("Changed-pixel mask was not generated.")
    difference, _, difference_note = _prepare_difference_panel(
        change_mask,
        (496, 225),
        result.changed_pixel_bounds,
    )
    difference_caption = changed_bounds_caption(result)

    canvas = Image.new("RGB", (1800, 1150), (237, 242, 248))
    draw = ImageDraw.Draw(canvas)
    draw.rectangle((0, 0, 1800, 92), fill=(11, 37, 64))
    draw.text((55, 23), title, font=_font(35, bold=True), fill=(255, 255, 255))
    draw.text((55, 97), "Visual preview and RGB frequency distribution", font=_font(19), fill=(70, 88, 107))

    preview_boxes = [
        (55, 140, 575, 452, "Cover image", cover),
        (640, 140, 1160, 452, "Stego image", stego),
    ]
    for x1, y1, x2, y2, label, image in preview_boxes:
        draw.rounded_rectangle((x1, y1, x2, y2), radius=14, fill=(255, 255, 255), outline=(216, 224, 234), width=2)
        preview = _fit_preview(image, (x2 - x1 - 24, y2 - y1 - 62))
        px = x1 + (x2 - x1 - preview.width) // 2
        py = y1 + 15
        canvas.paste(preview, (px, py))
        _draw_centered(draw, ((x1 + x2) // 2, y2 - 38), label, _font(18, bold=True), (31, 52, 75))

    diff_x1, diff_y1, diff_x2, diff_y2 = 1225, 140, 1745, 452
    draw.rounded_rectangle(
        (diff_x1, diff_y1, diff_x2, diff_y2),
        radius=14,
        fill=(255, 255, 255),
        outline=(216, 224, 234),
        width=2,
    )
    dpx = diff_x1 + (diff_x2 - diff_x1 - difference.width) // 2
    dpy = 153
    canvas.paste(difference, (dpx, dpy))
    draw.rectangle(
        (dpx, dpy, dpx + difference.width - 1, dpy + difference.height - 1),
        outline=(216, 224, 234),
        width=1,
    )
    draw.line((1237, 386, 1733, 386), fill=(216, 224, 234), width=1)
    _draw_centered(
        draw,
        ((diff_x1 + diff_x2) // 2, 392),
        difference_caption,
        _font(15, bold=True),
        (31, 52, 75),
    )
    _draw_centered(
        draw,
        ((diff_x1 + diff_x2) // 2, 417),
        difference_note,
        _font(12),
        (100, 116, 135),
    )

    psnr_text = "Infinite" if result.psnr_db is None else f"{result.psnr_db:.2f} dB"
    size_sign = "+" if result.file_size_difference_bytes >= 0 else ""
    metric_width = 410
    gaps = 20
    start_x = 55
    cards = [
        (
            "Pixel changes",
            f"{result.changed_pixels_percent:.4f}%",
            f"{result.changed_pixels:,} of {result.width * result.height:,} pixels",
        ),
        (
            "Image distortion",
            psnr_text,
            f"MSE {result.mse:.8f}; maximum RGB change {result.max_channel_difference}",
        ),
        (
            f"{(result.stego_format or 'Image').upper()} file size",
            f"{result.stego_file_bytes / 1024:.1f} KiB",
            f"{size_sign}{result.file_size_difference_bytes:,} bytes ({result.file_size_change_percent:+.2f}%)",
        ),
        (
            "Dimensions",
            f"{result.width} x {result.height}",
            f"Unchanged; RGB comparison of {result.cover_format or 'unknown'} and {result.stego_format or 'unknown'}",
        ),
    ]
    for index, card in enumerate(cards):
        x1 = start_x + index * (metric_width + gaps)
        _draw_metric_card(draw, (x1, 480, x1 + metric_width, 590), *card)

    cover_hist = cover.histogram()
    stego_hist = stego.histogram()
    panel_width = 550
    for index, (channel_name, color) in enumerate(CHANNELS):
        x1 = 55 + index * (panel_width + 20)
        start = index * 256
        _draw_histogram_panel(
            draw,
            (x1, 625, x1 + panel_width, 1080),
            channel_name,
            color,
            cover_hist[start : start + 256],
            stego_hist[start : start + 256],
        )

    if result.max_channel_difference <= 1:
        footer = (
            "Histogram lines nearly overlap because each affected RGB channel changed "
            "by at most one intensity level."
        )
    else:
        footer = (
            "Histogram differences reflect RGB changes of up to "
            f"{result.max_channel_difference} intensity levels."
        )
    draw.text((55, 1102), footer, font=_font(18), fill=(69, 83, 100))

    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(output_path, format="PNG", optimize=True)
    return result
