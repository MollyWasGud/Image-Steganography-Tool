"""Batch analysis exports for cover and stego image collections."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
import csv
import hashlib
import json
import os
import re
import tempfile
import zipfile

from PIL import Image, UnidentifiedImageError

from .analysis import (
    AnalysisExplanations,
    AnalysisResult,
    build_explanations,
    save_comparison_figure,
)
from .core import SteganographyError, StegoMetadata, inspect_stego


ProgressCallback = Callable[[int, int, str], None]

SUMMARY_METHOD = "RGB pixel comparison of one original cover and selected stego PNGs"
MAX_LABEL_LENGTH = 96

CSV_FIELDS = (
    "test_id",
    "status",
    "label",
    "stego_filename",
    "payload_metadata_status",
    "embedded_filename",
    "secret_bytes",
    "crc32",
    "width",
    "height",
    "cover_bytes",
    "stego_bytes",
    "file_size_difference_bytes",
    "file_size_change_percent",
    "changed_pixels",
    "changed_pixels_percent",
    "changed_channels",
    "changed_channels_percent",
    "mse",
    "psnr_db",
    "max_channel_difference",
    "analysis_figure",
    "metrics_json",
)


@dataclass(frozen=True)
class BatchItemResult:
    test_id: str
    label: str
    stego_path: str
    embedded_filename: str | None
    secret_bytes: int | None
    crc32: str | None
    metadata_available: bool
    figure_path: str
    metrics_path: str
    analysis: AnalysisResult
    explanations: AnalysisExplanations | None = None


@dataclass(frozen=True)
class BatchAnalysisResult:
    cover_path: str
    output_directory: str
    items: tuple[BatchItemResult, ...]
    results_csv_path: str
    summary_json_path: str
    zip_path: str | None
    analysis_summary_path: str | None = None

    @property
    def successful_count(self) -> int:
        return len(self.items)

    @property
    def failed_count(self) -> int:
        return 0


@dataclass(frozen=True)
class _PreparedItem:
    path: Path
    label: str
    metadata: StegoMetadata | None


def _read_image_info(path: Path) -> tuple[tuple[int, int], str, str | None]:
    try:
        with Image.open(path) as image:
            image.load()
            return image.size, image.mode, image.format
    except (FileNotFoundError, PermissionError, UnidentifiedImageError, OSError) as exc:
        raise SteganographyError(f"Cannot open image '{path}': {exc}") from exc


def _safe_label(stego_path: Path, metadata: StegoMetadata | None, used: set[str]) -> str:
    label = stego_path.stem
    if label.lower().startswith("stego_"):
        label = label[6:]
    elif label.lower() == "stego" and metadata is not None:
        label = Path(metadata.filename).suffix.lstrip(".") or Path(metadata.filename).stem

    label = re.sub(r"[^a-z0-9_-]+", "_", label.lower()).strip("_-.") or "stego"
    if len(label) > MAX_LABEL_LENGTH:
        digest = hashlib.sha256(label.encode("utf-8")).hexdigest()[:8]
        label = f"{label[: MAX_LABEL_LENGTH - len(digest) - 1]}-{digest}"

    candidate = label
    suffix = 2
    while candidate.casefold() in used:
        numbered_suffix = f"_{suffix}"
        candidate = f"{label[: MAX_LABEL_LENGTH - len(numbered_suffix)]}{numbered_suffix}"
        suffix += 1
    used.add(candidate.casefold())
    return candidate


def _prepare_inputs(
    cover_path: Path,
    stego_paths: Iterable[str | Path],
) -> tuple[tuple[int, int], str, list[_PreparedItem]]:
    if not cover_path.is_file():
        raise SteganographyError(f"Cover image does not exist: {cover_path}")
    cover_size, cover_mode, _ = _read_image_info(cover_path)
    cover_resolved = cover_path.resolve()

    unique_paths: list[Path] = []
    seen_paths: set[str] = set()
    for value in stego_paths:
        path = Path(value)
        if not path.is_file():
            raise SteganographyError(f"Stego image does not exist: {path}")
        if path.suffix.lower() != ".png":
            raise SteganographyError(f"Batch stego input must be a PNG image: {path.name}")
        resolved = path.resolve()
        if resolved == cover_resolved:
            raise SteganographyError("The original cover cannot also be selected as a stego image.")
        key = os.path.normcase(str(resolved))
        if key not in seen_paths:
            seen_paths.add(key)
            unique_paths.append(resolved)

    if not unique_paths:
        raise SteganographyError("Select at least one stego PNG for batch analysis.")

    prepared: list[_PreparedItem] = []
    used_labels: set[str] = set()
    for path in unique_paths:
        size, _, image_format = _read_image_info(path)
        if image_format != "PNG":
            raise SteganographyError(f"File is not a valid PNG image: {path.name}")
        if size != cover_size:
            raise SteganographyError(
                f"'{path.name}' has dimensions {size}, but the cover is {cover_size}."
            )
        try:
            metadata = inspect_stego(path)
        except SteganographyError:
            metadata = None
        prepared.append(
            _PreparedItem(
                path=path,
                label=_safe_label(path, metadata, used_labels),
                metadata=metadata,
            )
        )
    return cover_size, cover_mode, prepared


def _metrics_payload(
    item: BatchItemResult,
    *,
    cover_filename: str,
    stego_filename: str,
) -> dict[str, object]:
    metrics = item.analysis.to_dict()
    metrics["cover_path"] = cover_filename
    metrics["stego_path"] = stego_filename
    explanations = _item_explanations(item)
    return {
        "schema_version": 1,
        "test_id": item.test_id,
        "status": "PASS",
        "label": item.label,
        "payload_metadata_status": "AVAILABLE" if item.metadata_available else "UNAVAILABLE",
        "embedded_filename": item.embedded_filename,
        "secret_bytes": item.secret_bytes,
        "crc32": item.crc32,
        **metrics,
        "changed_bounds_caption": explanations.changed_bounds,
        "visual_quality_explanation": explanations.visual_quality,
        "file_size_explanation": explanations.file_size,
    }


def _item_explanations(item: BatchItemResult) -> AnalysisExplanations:
    """Return the explanations calculated for an item, with a safe fallback."""

    if item.explanations is not None:
        return item.explanations
    return build_explanations(
        item.analysis,
        tool_header_detected=item.metadata_available,
    )


def _result_row(
    item: BatchItemResult,
    *,
    escape_for_csv: bool = True,
) -> dict[str, object]:
    result = item.analysis
    stego_filename = Path(item.stego_path).name
    embedded_filename = item.embedded_filename or ""
    if escape_for_csv:
        stego_filename = _csv_safe_text(stego_filename)
        embedded_filename = _csv_safe_text(embedded_filename)
    return {
        "test_id": item.test_id,
        "status": "PASS",
        "label": item.label,
        "stego_filename": stego_filename,
        "payload_metadata_status": "AVAILABLE" if item.metadata_available else "UNAVAILABLE",
        "embedded_filename": embedded_filename,
        "secret_bytes": item.secret_bytes if item.secret_bytes is not None else "",
        "crc32": item.crc32 or "",
        "width": result.width,
        "height": result.height,
        "cover_bytes": result.cover_file_bytes,
        "stego_bytes": result.stego_file_bytes,
        "file_size_difference_bytes": result.file_size_difference_bytes,
        "file_size_change_percent": round(result.file_size_change_percent, 6),
        "changed_pixels": result.changed_pixels,
        "changed_pixels_percent": round(result.changed_pixels_percent, 6),
        "changed_channels": result.changed_channels,
        "changed_channels_percent": round(result.changed_channels_percent, 6),
        "mse": round(result.mse, 10),
        "psnr_db": round(result.psnr_db, 4) if result.psnr_db is not None else "infinite",
        "max_channel_difference": result.max_channel_difference,
        "analysis_figure": Path(item.figure_path).name,
        "metrics_json": Path(item.metrics_path).name,
    }


def _summary_row(item: BatchItemResult) -> dict[str, object]:
    """Add report wording to the compact numeric row used by summary.json."""

    explanations = _item_explanations(item)
    return {
        **_result_row(item, escape_for_csv=False),
        "changed_pixel_bounds": item.analysis.to_dict()["changed_pixel_bounds"],
        "changed_bounds_caption": explanations.changed_bounds,
        "visual_quality_explanation": explanations.visual_quality,
        "file_size_explanation": explanations.file_size,
    }


def _csv_safe_text(value: str) -> str:
    """Prevent spreadsheet programs from treating filenames as formulas."""

    if value.startswith(("=", "+", "-", "@", "\t", "\r")):
        return "'" + value
    return value


def _markdown_code(value: str) -> str:
    """Format untrusted filename text as a safe Markdown code span."""

    text = re.sub(r"[\r\n]+", " ", value)
    longest_run = max((len(run) for run in re.findall(r"`+", text)), default=0)
    fence = "`" * (longest_run + 1)
    padding = " " if text.startswith((" ", "`")) or text.endswith((" ", "`")) else ""
    return f"{fence}{padding}{text}{padding}{fence}"


def _write_analysis_summary(
    path: Path,
    *,
    cover_filename: str,
    items: list[BatchItemResult],
) -> None:
    """Write a deterministic, report-friendly explanation of every Batch result."""

    first_result = items[0].analysis
    lines = [
        "# Image Steganography Batch Analysis Summary",
        "",
        "This file translates the exported measurements into report-ready explanations.",
        "",
        "## Cover image",
        "",
        f"- File: {_markdown_code(cover_filename)}",
        f"- Dimensions: {first_result.width} x {first_result.height} pixels",
        f"- Format: {(first_result.cover_format or 'unknown').upper()}",
        f"- Stored size: {first_result.cover_file_bytes:,} bytes",
        f"- Stego images analyzed: {len(items)}",
        "",
        "> PASS means that image comparison completed successfully. It does not prove "
        "encryption, payload authenticity, or successful extraction.",
    ]

    for item in items:
        result = item.analysis
        explanations = _item_explanations(item)
        psnr = "Infinite (images identical)" if result.psnr_db is None else f"{result.psnr_db:.2f} dB"
        size_sign = "+" if result.file_size_difference_bytes > 0 else ""
        metadata_status = "Detected" if item.metadata_available else "Not detected"
        embedded_filename = (
            _markdown_code(item.embedded_filename)
            if item.embedded_filename is not None
            else "Not available"
        )
        secret_size = f"{item.secret_bytes:,} bytes" if item.secret_bytes is not None else "Not available"
        crc32 = _markdown_code(item.crc32) if item.crc32 is not None else "Not available"
        lines.extend(
            [
                "",
                f"## {item.test_id} - {item.label.upper()}",
                "",
                f"- Stego image: {_markdown_code(Path(item.stego_path).name)}",
                f"- Embedded filename: {embedded_filename}",
                f"- Payload header: {metadata_status}",
                f"- Declared secret size: {secret_size}",
                f"- Declared CRC32: {crc32}",
                f"- Changed pixels: {result.changed_pixels_percent:.4f}% "
                f"({result.changed_pixels:,} of {result.width * result.height:,})",
                f"- Changed-pixel location: {explanations.changed_bounds}",
                f"- MSE: {result.mse:.8f}",
                f"- PSNR: {psnr}",
                f"- Maximum RGB channel difference: {result.max_channel_difference} / 255",
                f"- File-size change: {size_sign}{result.file_size_difference_bytes:,} bytes "
                f"({result.file_size_change_percent:+.2f}%)",
                f"- Comparison figure: [{Path(item.figure_path).name}]({Path(item.figure_path).name})",
                f"- Metrics JSON: [{Path(item.metrics_path).name}]({Path(item.metrics_path).name})",
                "",
                "### Visual-quality interpretation",
                "",
                explanations.visual_quality,
                "",
                "### File-size interpretation",
                "",
                explanations.file_size,
            ]
        )

    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _previous_artifacts(output_directory: Path) -> tuple[set[str], Path | None]:
    """Read only tool-owned artifact paths from a prior valid summary."""

    summary_path = output_directory / "summary.json"
    if not summary_path.is_file():
        return set(), None
    try:
        summary = json.loads(summary_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return set(), None
    if not isinstance(summary, dict):
        return set(), None
    if summary.get("schema_version") != 1 or summary.get("method") != SUMMARY_METHOD:
        return set(), None
    tests = summary.get("tests")
    if not isinstance(tests, list):
        return set(), None

    names: set[str] = set()
    for row in tests:
        if not isinstance(row, dict):
            continue
        for field, suffix in (
            ("analysis_figure", "_comparison.png"),
            ("metrics_json", "_metrics.json"),
        ):
            value = row.get(field)
            if not isinstance(value, str) or value != Path(value).name:
                continue
            if value.lower().endswith(suffix):
                names.add(value)

    analysis_summary = summary.get("analysis_summary")
    if analysis_summary == "analysis_summary.md":
        names.add(analysis_summary)

    archive_path: Path | None = None
    archive = summary.get("archive")
    expected_archive = f"{output_directory.name}.zip"
    if isinstance(archive, str) and archive == expected_archive:
        archive_path = output_directory.parent / archive
    return names, archive_path


def _path_key(path: Path) -> str:
    return os.path.normcase(str(path.resolve()))


def _publish_artifacts(
    *,
    staged_directory: Path,
    output_directory: Path,
    stale_names: set[str],
    staged_zip: Path | None,
    zip_path: Path | None,
    stale_zip_path: Path | None,
    backup_root: Path,
) -> None:
    """Publish staged files and restore prior files if publication fails."""

    output_existed = output_directory.exists()
    output_directory.mkdir(parents=True, exist_ok=True)
    folder_backup = backup_root / "folder"
    sibling_backup = backup_root / "sibling"
    folder_backup.mkdir(parents=True)
    sibling_backup.mkdir(parents=True)

    staged_files = sorted(staged_directory.iterdir(), key=lambda item: item.name.casefold())
    destinations = [output_directory / path.name for path in staged_files]
    stale_paths = [output_directory / name for name in sorted(stale_names, key=str.casefold)]
    paths_to_backup = {path for path in (*destinations, *stale_paths) if path.exists()}
    if zip_path is not None and zip_path.exists():
        paths_to_backup.add(zip_path)
    if stale_zip_path is not None and stale_zip_path.exists():
        paths_to_backup.add(stale_zip_path)

    backups: list[tuple[Path, Path]] = []
    published: list[Path] = []
    try:
        for destination in sorted(paths_to_backup, key=lambda path: str(path).casefold()):
            backup_directory = (
                sibling_backup
                if destination == zip_path or destination == stale_zip_path
                else folder_backup
            )
            backup = backup_directory / destination.name
            os.replace(destination, backup)
            backups.append((destination, backup))

        for staged_path, destination in zip(staged_files, destinations, strict=True):
            os.replace(staged_path, destination)
            published.append(destination)
        if staged_zip is not None and zip_path is not None:
            os.replace(staged_zip, zip_path)
            published.append(zip_path)
    except Exception:
        for destination in reversed(published):
            try:
                destination.unlink(missing_ok=True)
            except OSError:
                pass
        for destination, backup in reversed(backups):
            try:
                os.replace(backup, destination)
            except OSError:
                pass
        if not output_existed:
            try:
                output_directory.rmdir()
            except OSError:
                pass
        raise


def _write_json(path: Path, value: object) -> None:
    path.write_text(
        json.dumps(value, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )


def _write_csv(path: Path, rows: list[dict[str, object]]) -> None:
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=CSV_FIELDS)
        writer.writeheader()
        writer.writerows(rows)


def _write_deterministic_zip(artifact_directory: Path, zip_path: Path) -> None:
    root_name = artifact_directory.name
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for path in sorted(artifact_directory.iterdir(), key=lambda item: item.name.casefold()):
            if not path.is_file():
                continue
            info = zipfile.ZipInfo(f"{root_name}/{path.name}", date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            archive.writestr(info, path.read_bytes())


def save_batch_analysis(
    cover_path: str | Path,
    stego_paths: Iterable[str | Path],
    output_directory: str | Path,
    *,
    create_zip: bool = True,
    overwrite: bool = False,
    progress_callback: ProgressCallback | None = None,
) -> BatchAnalysisResult:
    """Analyze multiple stego PNGs and export a portable evidence bundle.

    Inputs are fully validated before any report artifact is published. Exact duplicate
    stego paths are analyzed once, while filename collisions receive numeric suffixes.
    """

    cover_path = Path(cover_path).resolve()
    output_directory = Path(output_directory).resolve()
    if output_directory.exists() and not output_directory.is_dir():
        raise SteganographyError(f"Analysis output is not a folder: {output_directory}")

    cover_size, cover_mode, prepared = _prepare_inputs(cover_path, stego_paths)
    final_names: list[str] = []
    for item in prepared:
        final_names.extend((f"{item.label}_comparison.png", f"{item.label}_metrics.json"))
    final_names.extend(("results.csv", "summary.json", "analysis_summary.md"))
    zip_path = output_directory.parent / f"{output_directory.name}.zip" if create_zip else None
    previous_names, previous_zip_path = (
        _previous_artifacts(output_directory) if overwrite else (set(), None)
    )
    stale_names = previous_names.difference(final_names)
    stale_zip_path = previous_zip_path if previous_zip_path != zip_path else None

    source_keys = {_path_key(cover_path), *(_path_key(item.path) for item in prepared)}
    planned_paths = [output_directory / name for name in (*final_names, *stale_names)]
    if zip_path is not None:
        planned_paths.append(zip_path)
    if stale_zip_path is not None:
        planned_paths.append(stale_zip_path)
    collisions = [path for path in planned_paths if _path_key(path) in source_keys]
    if collisions:
        names = ", ".join(sorted({path.name for path in collisions}, key=str.casefold))
        raise SteganographyError(
            f"Analysis output would replace an input image ({names}). Choose a separate output folder."
        )

    conflicts = [output_directory / name for name in final_names if (output_directory / name).exists()]
    if zip_path is not None and zip_path.exists():
        conflicts.append(zip_path)
    if conflicts and not overwrite:
        preview = ", ".join(path.name for path in conflicts[:5])
        if len(conflicts) > 5:
            preview += f", and {len(conflicts) - 5} more"
        raise FileExistsError(f"Analysis output already exists ({preview}). Enable overwrite to replace it.")

    output_directory.parent.mkdir(parents=True, exist_ok=True)
    items: list[BatchItemResult] = []
    total = len(prepared)
    with tempfile.TemporaryDirectory(
        prefix=".batch-analysis-",
        dir=output_directory.parent,
    ) as temporary:
        temporary_root = Path(temporary)
        staged_directory = temporary_root / output_directory.name
        staged_directory.mkdir()

        for index, prepared_item in enumerate(prepared, start=1):
            figure_name = f"{prepared_item.label}_comparison.png"
            metrics_name = f"{prepared_item.label}_metrics.json"
            final_figure = output_directory / figure_name
            final_metrics = output_directory / metrics_name
            title_subject = (
                prepared_item.metadata.filename
                if prepared_item.metadata is not None
                else prepared_item.path.name
            )
            analysis = save_comparison_figure(
                cover_path,
                prepared_item.path,
                staged_directory / figure_name,
                title=f"Cover vs Stego Analysis - {title_subject}",
            )
            explanations = build_explanations(
                analysis,
                tool_header_detected=prepared_item.metadata is not None,
            )
            item = BatchItemResult(
                test_id=f"T{index}",
                label=prepared_item.label,
                stego_path=str(prepared_item.path),
                embedded_filename=(
                    prepared_item.metadata.filename if prepared_item.metadata is not None else None
                ),
                secret_bytes=(
                    prepared_item.metadata.secret_bytes if prepared_item.metadata is not None else None
                ),
                crc32=prepared_item.metadata.crc32 if prepared_item.metadata is not None else None,
                metadata_available=prepared_item.metadata is not None,
                figure_path=str(final_figure),
                metrics_path=str(final_metrics),
                analysis=analysis,
                explanations=explanations,
            )
            _write_json(
                staged_directory / metrics_name,
                _metrics_payload(
                    item,
                    cover_filename=cover_path.name,
                    stego_filename=prepared_item.path.name,
                ),
            )
            items.append(item)
            if progress_callback is not None:
                progress_callback(index, total, prepared_item.path.name)

        rows = [_result_row(item) for item in items]
        summary_rows = [_summary_row(item) for item in items]
        _write_csv(staged_directory / "results.csv", rows)
        _write_analysis_summary(
            staged_directory / "analysis_summary.md",
            cover_filename=cover_path.name,
            items=items,
        )
        summary = {
            "schema_version": 1,
            "method": SUMMARY_METHOD,
            "interpretation": (
                "PASS means the image analysis completed; it does not prove encryption "
                "or payload authenticity."
            ),
            "cover": {
                "filename": cover_path.name,
                "width": cover_size[0],
                "height": cover_size[1],
                "source_mode": cover_mode,
                "analysis_mode": "RGB",
                "file_bytes": cover_path.stat().st_size,
            },
            "successful_count": len(items),
            "failed_count": 0,
            "all_analyses_passed": True,
            "archive": zip_path.name if zip_path is not None else None,
            "analysis_summary": "analysis_summary.md",
            "tests": summary_rows,
        }
        _write_json(staged_directory / "summary.json", summary)

        staged_zip: Path | None = None
        if zip_path is not None:
            staged_zip = temporary_root / "analysis.zip"
            _write_deterministic_zip(staged_directory, staged_zip)

        _publish_artifacts(
            staged_directory=staged_directory,
            output_directory=output_directory,
            stale_names=stale_names,
            staged_zip=staged_zip,
            zip_path=zip_path,
            stale_zip_path=stale_zip_path,
            backup_root=temporary_root / "backup",
        )

    return BatchAnalysisResult(
        cover_path=str(cover_path),
        output_directory=str(output_directory),
        items=tuple(items),
        results_csv_path=str(output_directory / "results.csv"),
        summary_json_path=str(output_directory / "summary.json"),
        zip_path=str(zip_path) if zip_path is not None else None,
        analysis_summary_path=str(output_directory / "analysis_summary.md"),
    )
