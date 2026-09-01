"""Tkinter graphical interface for hiding, extracting and analyzing files."""

from __future__ import annotations

from dataclasses import dataclass
import math
import os
from pathlib import Path
import queue
import subprocess
import sys
import threading
import tkinter as tk
from tkinter import filedialog, font as tkfont, messagebox, ttk

from PIL import Image, ImageOps, ImageTk

from .analysis import (
    AnalysisResult,
    build_explanations,
    save_analysis_json,
    save_comparison_figure,
)
from .batch import BatchAnalysisResult, save_batch_analysis
from .core import (
    ALLOWED_EXTENSIONS,
    SteganographyError,
    embed_file,
    extract_file,
    inspect_stego,
    max_payload_bytes,
)


IMAGE_FILTERS = [("Image files", "*.png *.jpg *.jpeg *.bmp *.tif *.tiff"), ("All files", "*.*")]
SECRET_FILTERS = [
    ("Supported secret files", "*.txt *.pdf *.doc *.docx *.png *.jpg *.jpeg"),
    ("All files", "*.*"),
]

CAPACITY_TRACK_COLOR = "#dce5ee"
CAPACITY_OK_COLOR = "#159447"
CAPACITY_OVERFLOW_COLOR = "#c62828"
CAPACITY_OVERFLOW_MARKER_COLOR = "#f79009"


def _format_bytes(value: int) -> str:
    if value >= 1024 * 1024:
        return f"{value / (1024 * 1024):.2f} MiB"
    if value >= 1024:
        return f"{value / 1024:.2f} KiB"
    return f"{value} bytes"


def _display_filename(path: str | Path, *, max_characters: int = 48) -> str:
    """Return a bounded middle-ellipsis label while preserving the real path elsewhere."""

    name = Path(path).name
    if len(name) <= max_characters:
        return name
    if max_characters < 5:
        return name[:max_characters]
    left = (max_characters - 1) // 2
    right = max_characters - left - 1
    return f"{name[:left]}…{name[-right:]}"


@dataclass(frozen=True)
class HideInputState:
    """Presentation state for pre-click hide validation."""

    ready: bool
    level: str
    message: str
    capacity_bytes: int | None = None
    secret_bytes: int | None = None
    used_percent: float = 0.0


@dataclass(frozen=True)
class CapacityMeterState:
    """Theme-independent drawing values for the Hide-tab capacity meter."""

    fill_percent: float
    fill_color: str
    label: str
    overflow: bool


def _capacity_meter_state(
    used_percent: float,
    *,
    active: bool,
    overflow: bool,
) -> CapacityMeterState:
    if not active:
        return CapacityMeterState(0.0, CAPACITY_TRACK_COLOR, "", False)
    if overflow:
        if math.isfinite(used_percent):
            label = f"OVER CAPACITY (+{max(0.0, used_percent - 100):.2f}%)"
        else:
            label = "OVER CAPACITY"
        return CapacityMeterState(100.0, CAPACITY_OVERFLOW_COLOR, label, True)
    return CapacityMeterState(
        min(max(used_percent, 0.0), 100.0),
        CAPACITY_OK_COLOR,
        "",
        False,
    )


class CapacityMeter(tk.Canvas):
    """A capacity bar whose warning colour is not overridden by native ttk themes."""

    def __init__(self, parent) -> None:
        super().__init__(
            parent,
            height=24,
            background=CAPACITY_TRACK_COLOR,
            borderwidth=0,
            highlightthickness=0,
        )
        self._meter_state = _capacity_meter_state(0.0, active=False, overflow=False)
        self._overflow_font = tkfont.Font(family="Segoe UI", size=9, weight="bold")
        self.bind("<Configure>", self._redraw)

    def set_usage(self, used_percent: float, *, active: bool, overflow: bool) -> None:
        self._meter_state = _capacity_meter_state(
            used_percent,
            active=active,
            overflow=overflow,
        )
        self._redraw()

    def _redraw(self, event=None) -> None:
        self.delete("all")
        width = max(1, int(event.width) if event is not None else self.winfo_width())
        height = max(1, int(event.height) if event is not None else self.winfo_height())
        self.create_rectangle(
            0,
            0,
            width - 1,
            height - 1,
            fill=CAPACITY_TRACK_COLOR,
            outline="#b9c7d6",
        )
        state = self._meter_state
        if state.fill_percent > 0:
            fill_width = min(width, max(2, round(width * state.fill_percent / 100)))
            self.create_rectangle(1, 1, fill_width - 1, height - 2, fill=state.fill_color, outline="")
        if state.overflow:
            marker_width = max(7, round(width * 0.008))
            self.create_rectangle(
                width - marker_width,
                0,
                width,
                height,
                fill=CAPACITY_OVERFLOW_MARKER_COLOR,
                outline="",
            )
            label = state.label
            if self._overflow_font.measure(label) > width - 24:
                label = "OVER CAPACITY"
            if self._overflow_font.measure(label) > width - 24:
                label = "OVER"
            self.create_text(
                width // 2,
                height // 2,
                text=label,
                fill="#ffffff",
                font=self._overflow_font,
            )


def _validate_hide_inputs(
    cover_text: str,
    secret_text: str,
    output_text: str,
) -> HideInputState:
    """Validate the Hide tab without creating or modifying any output."""

    if not cover_text.strip():
        return HideInputState(False, "neutral", "Select a cover image to begin.")
    cover = Path(cover_text.strip())
    if not cover.is_file():
        return HideInputState(False, "error", "Cover image not found. Choose an existing image.")

    if not secret_text.strip():
        try:
            max_payload_bytes(cover, "secret.txt")
        except SteganographyError as exc:
            return HideInputState(False, "error", str(exc))
        return HideInputState(False, "neutral", "Cover selected. Now choose a secret file.")
    secret = Path(secret_text.strip())
    if not secret.is_file():
        return HideInputState(False, "error", "Secret file not found. Choose an existing file.")
    if secret.suffix.lower() not in ALLOWED_EXTENSIONS:
        supported = ", ".join(sorted(ALLOWED_EXTENSIONS))
        return HideInputState(
            False,
            "error",
            f"Unsupported secret type. Choose one of: {supported}.",
        )

    try:
        capacity = max_payload_bytes(cover, secret.name)
        used = secret.stat().st_size
    except (SteganographyError, OSError) as exc:
        return HideInputState(False, "error", str(exc))
    used_percent = (
        (used / capacity * 100)
        if capacity
        else (0.0 if used == 0 else float("inf"))
    )

    if not output_text.strip():
        return HideInputState(
            False,
            "error",
            "Choose where to save the stego PNG.",
            capacity,
            used,
            used_percent,
        )
    output = Path(output_text.strip())
    if output.suffix.lower() != ".png":
        return HideInputState(
            False,
            "error",
            "Stego output must end with .png so the hidden data is preserved.",
            capacity,
            used,
            used_percent,
        )
    if output.resolve() in {cover.resolve(), secret.resolve()}:
        return HideInputState(
            False,
            "error",
            "Output must be a new file, different from the cover and secret files.",
            capacity,
            used,
            used_percent,
        )
    if used > capacity:
        return HideInputState(
            False,
            "error",
            f"Secret is too large by {_format_bytes(used - capacity)}. Choose a larger cover or smaller secret.",
            capacity,
            used,
            used_percent,
        )
    return HideInputState(
        True,
        "success",
        "Ready — the secret fits in this cover.",
        capacity,
        used,
        used_percent,
    )


class SteganographyApp(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title("Image Steganography Tool")
        self.geometry("1180x820")
        self.minsize(1000, 800)
        self.configure(bg="#eef3f8")
        self.cover_preview_photo: ImageTk.PhotoImage | None = None
        self.analysis_preview_photo: ImageTk.PhotoImage | None = None
        self._cover_preview_path = ""
        self._hide_validation_after_id: str | None = None
        self.last_analysis_result_path: Path | None = None
        self._batch_events: queue.Queue[tuple[str, object]] = queue.Queue()
        self._batch_running = False
        self.batch_stego_paths: tuple[str, ...] = ()
        self._configure_style()
        self._build_ui()
        self.protocol("WM_DELETE_WINDOW", self._on_close)

    def _configure_style(self) -> None:
        style = ttk.Style(self)
        if "vista" in style.theme_names():
            style.theme_use("vista")
        style.configure("Title.TLabel", font=("Segoe UI Semibold", 24), foreground="#0b2545")
        style.configure("Subtitle.TLabel", font=("Segoe UI", 10), foreground="#516377")
        style.configure("Card.TFrame", background="#ffffff")
        style.configure("Section.TLabel", font=("Segoe UI Semibold", 12), foreground="#173b61", background="#ffffff")
        style.configure("Status.TLabel", font=("Consolas", 9), foreground="#2f4358", background="#ffffff")
        style.configure("Accent.TButton", font=("Segoe UI Semibold", 10))
        style.configure("Panel.TFrame", background="#f6f9fc")
        style.configure("PanelTitle.TLabel", font=("Segoe UI Semibold", 10), foreground="#173b61", background="#f6f9fc")
        style.configure("PanelText.TLabel", font=("Segoe UI", 9), foreground="#40556d", background="#f6f9fc")
        style.configure("Neutral.TLabel", font=("Segoe UI Semibold", 9), foreground="#53687e", background="#ffffff")
        style.configure("Success.TLabel", font=("Segoe UI Semibold", 9), foreground="#16734b", background="#ffffff")
        style.configure("Error.TLabel", font=("Segoe UI Semibold", 9), foreground="#b42318", background="#ffffff")
        style.configure("Metric.TFrame", background="#f6f9fc")
        style.configure("MetricName.TLabel", font=("Segoe UI Semibold", 8), foreground="#60748a", background="#f6f9fc")
        style.configure("MetricValue.TLabel", font=("Segoe UI Semibold", 11), foreground="#12395e", background="#f6f9fc")
        style.configure("Result.TLabelframe", background="#ffffff")
        style.configure("Result.TLabelframe.Label", font=("Segoe UI Semibold", 11), foreground="#173b61", background="#ffffff")

    def _build_ui(self) -> None:
        header = ttk.Frame(self, padding=(24, 18, 24, 8))
        header.pack(fill="x")
        ttk.Label(header, text="Image Steganography Tool", style="Title.TLabel").pack(anchor="w")
        ttk.Label(
            header,
            text="Hide and recover files with RGB least-significant-bit encoding, then compare image quality.",
            style="Subtitle.TLabel",
        ).pack(anchor="w", pady=(2, 0))

        notebook = ttk.Notebook(self)
        notebook.pack(fill="both", expand=True, padx=24, pady=(8, 16))
        self.hide_tab = ttk.Frame(notebook, padding=22, style="Card.TFrame")
        self.extract_tab = ttk.Frame(notebook, padding=22, style="Card.TFrame")
        self.analyze_tab = ttk.Frame(notebook, padding=22, style="Card.TFrame")
        notebook.add(self.hide_tab, text="  Hide File  ")
        notebook.add(self.extract_tab, text="  Extract File  ")
        notebook.add(self.analyze_tab, text="  Analyze Images  ")
        self._build_hide_tab()
        self._build_extract_tab()
        self._build_analyze_tab()
        for entry in (
            self.stego_output_entry,
            self.extract_dir_entry,
            self.analysis_output_entry,
            self.batch_output_entry,
        ):
            self._reveal_filename(entry)

    def _path_row(
        self,
        parent,
        row: int,
        label: str,
        variable: tk.StringVar,
        command,
        *,
        readonly: bool = False,
    ) -> tuple[ttk.Entry, ttk.Button]:
        ttk.Label(parent, text=label, style="Section.TLabel").grid(row=row, column=0, sticky="w", pady=(8, 4))
        entry = ttk.Entry(parent, textvariable=variable)
        if readonly:
            entry.state(["readonly"])
        entry.grid(row=row + 1, column=0, sticky="ew", padx=(0, 10), pady=(0, 8))
        button = ttk.Button(parent, text="Browse...", command=command)
        button.grid(row=row + 1, column=1, sticky="ew", pady=(0, 8))
        return entry, button

    def _reveal_filename(self, entry: ttk.Entry) -> None:
        """Scroll a full, copyable path field so its filename is visible."""

        self.after_idle(entry.xview_moveto, 1.0)

    def _thumbnail_photo(
        self,
        path: str | Path,
        size: tuple[int, int],
        *,
        background: tuple[int, int, int] = (232, 238, 245),
    ) -> ImageTk.PhotoImage:
        """Create an EXIF-aware, aspect-preserving thumbnail on a fixed canvas."""

        with Image.open(path) as source:
            source.load()
            image = ImageOps.exif_transpose(source).convert("RGBA")
        backdrop = Image.new("RGBA", image.size, (*background, 255))
        backdrop.alpha_composite(image)
        contained = ImageOps.contain(backdrop.convert("RGB"), size, Image.Resampling.LANCZOS)
        canvas = Image.new("RGB", size, background)
        offset = ((size[0] - contained.width) // 2, (size[1] - contained.height) // 2)
        canvas.paste(contained, offset)
        return ImageTk.PhotoImage(canvas)

    def _update_cover_preview(self, path_text: str) -> None:
        self.cover_preview_photo = None
        path = Path(path_text) if path_text.strip() else None
        self.cover_filename_var.set(
            _display_filename(path, max_characters=34) if path is not None else "No cover selected"
        )
        if path is None:
            self.cover_preview_label.configure(
                image="",
                text="Choose a cover image\nto see a preview",
            )
            return
        try:
            photo = self._thumbnail_photo(path, (180, 180))
        except (FileNotFoundError, PermissionError, OSError):
            self.cover_preview_label.configure(image="", text="Preview unavailable")
            return
        self.cover_preview_photo = photo
        self.cover_preview_label.configure(image=photo, text="")

    def _open_path(self, path: Path) -> None:
        if not path.exists():
            messagebox.showerror("Cannot open", f"The path no longer exists:\n{path}")
            return
        try:
            if os.name == "nt":
                os.startfile(str(path))
            elif sys.platform == "darwin":
                subprocess.Popen(["open", str(path)])
            else:
                subprocess.Popen(["xdg-open", str(path)])
        except OSError as exc:
            messagebox.showerror("Cannot open", str(exc))

    def _build_hide_tab(self) -> None:
        self.hide_tab.columnconfigure(0, weight=1)
        self.cover_var = tk.StringVar()
        self.secret_var = tk.StringVar()
        self.stego_output_var = tk.StringVar(value=str(Path.cwd() / "stego.png"))
        self.capacity_summary_var = tk.StringVar(value="Capacity will appear after both files are selected.")
        self.hide_validation_var = tk.StringVar(value="Select a cover image to begin.")
        self.cover_filename_var = tk.StringVar(value="No cover selected")

        form = ttk.Frame(self.hide_tab, style="Card.TFrame")
        form.grid(row=0, column=0, sticky="nsew", padx=(0, 24))
        form.columnconfigure(0, weight=1)
        self.cover_entry, _ = self._path_row(form, 0, "1. Cover image", self.cover_var, self._choose_cover)
        self.secret_entry, _ = self._path_row(form, 2, "2. Secret file", self.secret_var, self._choose_secret)
        self.stego_output_entry, _ = self._path_row(
            form,
            4,
            "3. Stego PNG output",
            self.stego_output_var,
            self._choose_stego_output,
        )

        capacity_panel = ttk.Frame(form, padding=(14, 12), style="Panel.TFrame")
        capacity_panel.grid(row=6, column=0, columnspan=2, sticky="ew", pady=(10, 10))
        capacity_panel.columnconfigure(0, weight=1)
        ttk.Label(capacity_panel, text="Payload capacity", style="PanelTitle.TLabel").grid(
            row=0,
            column=0,
            sticky="w",
        )
        self.capacity_progress = CapacityMeter(capacity_panel)
        self.capacity_progress.grid(row=1, column=0, sticky="ew", pady=(7, 5))
        ttk.Label(
            capacity_panel,
            textvariable=self.capacity_summary_var,
            style="PanelText.TLabel",
            wraplength=650,
        ).grid(row=2, column=0, sticky="w")

        self.hide_validation_label = ttk.Label(
            form,
            textvariable=self.hide_validation_var,
            style="Neutral.TLabel",
            wraplength=680,
        )
        self.hide_validation_label.grid(row=7, column=0, columnspan=2, sticky="w", pady=(2, 8))
        self.hide_button = ttk.Button(
            form,
            text="Hide Secret File",
            style="Accent.TButton",
            command=self._hide,
        )
        self.hide_button.grid(row=8, column=0, sticky="w", pady=(6, 10))
        self.hide_button.state(["disabled"])
        ttk.Label(
            form,
            text="Supported payloads: " + ", ".join(sorted(ALLOWED_EXTENSIONS)) + ". Output is always lossless PNG.",
            style="Subtitle.TLabel",
            wraplength=680,
        ).grid(row=9, column=0, columnspan=2, sticky="w", pady=(8, 0))

        preview_panel = ttk.LabelFrame(
            self.hide_tab,
            text="Cover preview",
            padding=14,
            style="Result.TLabelframe",
        )
        preview_panel.grid(row=0, column=1, sticky="n", pady=(8, 0))
        preview_holder = tk.Frame(
            preview_panel,
            width=182,
            height=182,
            bg="#e8eef5",
            highlightbackground="#cfd9e5",
            highlightthickness=1,
        )
        preview_holder.pack_propagate(False)
        preview_holder.pack()
        self.cover_preview_label = tk.Label(
            preview_holder,
            text="Choose a cover image\nto see a preview",
            bg="#e8eef5",
            fg="#60748a",
            font=("Segoe UI", 10),
            justify="center",
        )
        self.cover_preview_label.pack(fill="both", expand=True)
        ttk.Label(
            preview_panel,
            textvariable=self.cover_filename_var,
            style="Section.TLabel",
            wraplength=200,
            justify="center",
        ).pack(pady=(10, 2))
        ttk.Label(
            preview_panel,
            text="The full path remains available in the field.",
            style="Subtitle.TLabel",
            wraplength=200,
            justify="center",
        ).pack()

        self.cover_var.trace_add("write", self._schedule_hide_validation)
        self.secret_var.trace_add("write", self._schedule_hide_validation)
        self.stego_output_var.trace_add("write", self._schedule_hide_validation)
        self._refresh_hide_state()

    def _build_extract_tab(self) -> None:
        self.extract_tab.columnconfigure(0, weight=1)
        self.extract_stego_var = tk.StringVar()
        self.extract_dir_var = tk.StringVar(value=str(Path.cwd() / "extracted"))
        self.extract_stego_entry, _ = self._path_row(
            self.extract_tab,
            0,
            "1. Stego image",
            self.extract_stego_var,
            self._choose_extract_stego,
        )
        self.extract_dir_entry, _ = self._path_row(
            self.extract_tab,
            2,
            "2. Output folder",
            self.extract_dir_var,
            self._choose_extract_dir,
        )
        ttk.Button(
            self.extract_tab,
            text="Extract and Verify File",
            style="Accent.TButton",
            command=self._extract,
        ).grid(row=4, column=0, sticky="w", pady=(18, 10))
        ttk.Label(
            self.extract_tab,
            text="The embedded CRC32 checksum is verified before the recovered file is saved.",
            style="Subtitle.TLabel",
        ).grid(row=5, column=0, columnspan=2, sticky="w")

    def _build_analyze_tab(self) -> None:
        self.analyze_tab.columnconfigure(0, weight=1)
        self.analyze_tab.rowconfigure(0, weight=1)
        analysis_notebook = ttk.Notebook(self.analyze_tab)
        analysis_notebook.grid(row=0, column=0, sticky="nsew")
        self.single_analysis_tab = ttk.Frame(analysis_notebook, padding=16, style="Card.TFrame")
        self.batch_analysis_tab = ttk.Frame(analysis_notebook, padding=16, style="Card.TFrame")
        analysis_notebook.add(self.single_analysis_tab, text="  Single analysis  ")
        analysis_notebook.add(self.batch_analysis_tab, text="  Batch analysis  ")

        self.single_analysis_tab.columnconfigure(0, weight=3)
        self.single_analysis_tab.columnconfigure(1, weight=2)
        self.single_analysis_tab.rowconfigure(0, weight=1)
        self.analysis_cover_var = tk.StringVar()
        self.analysis_stego_var = tk.StringVar()
        self.analysis_output_var = tk.StringVar(value=str(Path.cwd() / "comparison.png"))
        self.analysis_status_var = tk.StringVar(value="Select matching cover and stego images.")

        analysis_controls = ttk.Frame(self.single_analysis_tab, style="Card.TFrame")
        analysis_controls.grid(row=0, column=0, sticky="nsew", padx=(0, 18))
        analysis_controls.columnconfigure(0, weight=1)
        self.analysis_cover_entry, _ = self._path_row(
            analysis_controls,
            0,
            "1. Original cover image",
            self.analysis_cover_var,
            self._choose_analysis_cover,
        )
        self.analysis_stego_entry, _ = self._path_row(
            analysis_controls,
            2,
            "2. Stego image",
            self.analysis_stego_var,
            self._choose_analysis_stego,
        )
        self.analysis_output_entry, _ = self._path_row(
            analysis_controls,
            4,
            "3. Analysis figure output",
            self.analysis_output_var,
            self._choose_analysis_output,
        )
        self.single_analyze_button = ttk.Button(
            analysis_controls,
            text="Analyze and Save Figure + JSON",
            style="Accent.TButton",
            command=self._analyze,
        )
        self.single_analyze_button.grid(
            row=6, column=0, sticky="w", pady=(14, 8)
        )
        ttk.Label(
            analysis_controls,
            textvariable=self.analysis_status_var,
            style="Status.TLabel",
            wraplength=620,
        ).grid(
            row=7, column=0, columnspan=2, sticky="w", pady=(4, 8)
        )

        result_panel = ttk.LabelFrame(
            self.single_analysis_tab,
            text="Analysis result",
            padding=12,
            style="Result.TLabelframe",
        )
        result_panel.grid(row=0, column=1, sticky="nsew")
        result_panel.columnconfigure(0, weight=1)
        result_panel.columnconfigure(1, weight=0)

        result_preview_holder = tk.Frame(
            result_panel,
            width=390,
            height=249,
            bg="#e8eef5",
            highlightbackground="#cfd9e5",
            highlightthickness=1,
        )
        result_preview_holder.grid(row=0, column=0, columnspan=2, sticky="n", pady=(0, 7))
        result_preview_holder.grid_propagate(False)
        self.analysis_preview_label = tk.Label(
            result_preview_holder,
            text="Run a single analysis to preview\nthe report-ready comparison figure.",
            bg="#e8eef5",
            fg="#60748a",
            font=("Segoe UI", 10),
            justify="center",
        )
        self.analysis_preview_label.place(relx=0.5, rely=0.5, anchor="center")
        self.analysis_filename_var = tk.StringVar(value="No analysis generated yet")
        ttk.Label(
            result_panel,
            textvariable=self.analysis_filename_var,
            style="Section.TLabel",
            wraplength=205,
            justify="left",
        ).grid(row=1, column=0, sticky="w", pady=(0, 8))

        metrics_frame = ttk.Frame(result_panel, style="Card.TFrame")
        metrics_frame.grid(row=2, column=0, columnspan=2, sticky="ew")
        metrics_frame.columnconfigure(0, weight=1)
        metrics_frame.columnconfigure(1, weight=1)
        metric_specs = (
            ("changed", "CHANGED PIXELS"),
            ("max_difference", "MAX RGB DIFFERENCE"),
            ("mse", "MSE"),
            ("psnr", "PSNR"),
            ("size", "FILE-SIZE CHANGE"),
            ("dimensions", "DIMENSIONS"),
        )
        self.analysis_metric_vars: dict[str, tk.StringVar] = {}
        for index, (key, label) in enumerate(metric_specs):
            metric = ttk.Frame(metrics_frame, padding=(9, 7), style="Metric.TFrame")
            metric.grid(
                row=index // 2,
                column=index % 2,
                sticky="nsew",
                padx=(0 if index % 2 == 0 else 4, 4 if index % 2 == 0 else 0),
                pady=3,
            )
            value_var = tk.StringVar(value="—")
            self.analysis_metric_vars[key] = value_var
            ttk.Label(metric, text=label, style="MetricName.TLabel").pack(anchor="w")
            ttk.Label(metric, textvariable=value_var, style="MetricValue.TLabel").pack(anchor="w", pady=(2, 0))

        self.analysis_visual_explanation_var = tk.StringVar(
            value="Visual-quality interpretation will appear here."
        )
        self.analysis_size_explanation_var = tk.StringVar(
            value="File-size interpretation will appear here."
        )
        interpretation_panel = ttk.LabelFrame(
            analysis_controls,
            text="How to read these results",
            padding=10,
            style="Result.TLabelframe",
        )
        interpretation_panel.grid(row=8, column=0, columnspan=2, sticky="ew", pady=(16, 0))
        interpretation_panel.columnconfigure(0, weight=1)
        ttk.Label(
            interpretation_panel,
            text="Visual-quality interpretation",
            style="Section.TLabel",
        ).grid(row=0, column=0, sticky="w", pady=(0, 2))
        ttk.Label(
            interpretation_panel,
            textvariable=self.analysis_visual_explanation_var,
            style="Subtitle.TLabel",
            wraplength=610,
            justify="left",
        ).grid(row=1, column=0, sticky="ew")
        ttk.Label(
            interpretation_panel,
            text="File-size interpretation",
            style="Section.TLabel",
        ).grid(
            row=2,
            column=0,
            sticky="w",
            pady=(10, 2),
        )
        ttk.Label(
            interpretation_panel,
            textvariable=self.analysis_size_explanation_var,
            style="Subtitle.TLabel",
            wraplength=610,
            justify="left",
        ).grid(row=3, column=0, sticky="ew")

        result_actions = ttk.Frame(result_panel, style="Card.TFrame")
        result_actions.grid(row=1, column=1, sticky="e", padx=(8, 0), pady=(0, 8))
        self.open_analysis_button = ttk.Button(
            result_actions,
            text="Open Result",
            command=self._open_analysis_result,
        )
        self.open_analysis_button.pack(side="left", padx=(0, 8))
        self.open_analysis_folder_button = ttk.Button(
            result_actions,
            text="Open Folder",
            command=self._open_analysis_folder,
        )
        self.open_analysis_folder_button.pack(side="left")
        self.open_analysis_button.state(["disabled"])
        self.open_analysis_folder_button.state(["disabled"])

        self.analysis_cover_var.trace_add("write", self._mark_analysis_stale)
        self.analysis_stego_var.trace_add("write", self._mark_analysis_stale)
        self.analysis_output_var.trace_add("write", self._mark_analysis_stale)

        self.batch_analysis_tab.columnconfigure(0, weight=1)
        self.batch_cover_var = tk.StringVar()
        self.batch_stegos_var = tk.StringVar(value="No stego PNGs selected.")
        self.batch_output_var = tk.StringVar(value=str(Path.cwd() / "analysis"))
        self.batch_zip_var = tk.BooleanVar(value=True)
        self.batch_status_var = tk.StringVar(
            value="Select one cover image and one or more matching stego PNGs."
        )
        self.batch_cover_entry, self.batch_cover_button = self._path_row(
            self.batch_analysis_tab,
            0,
            "1. Original cover image",
            self.batch_cover_var,
            self._choose_batch_cover,
        )
        self.batch_stegos_entry, self.batch_stegos_button = self._path_row(
            self.batch_analysis_tab,
            2,
            "2. Stego PNGs (select one or more)",
            self.batch_stegos_var,
            self._choose_batch_stegos,
            readonly=True,
        )
        self.batch_output_entry, self.batch_output_button = self._path_row(
            self.batch_analysis_tab,
            4,
            "3. Analysis output folder",
            self.batch_output_var,
            self._choose_batch_output,
        )
        self.batch_zip_checkbutton = ttk.Checkbutton(
            self.batch_analysis_tab,
            text="Also create a shareable ZIP beside the analysis folder",
            variable=self.batch_zip_var,
        )
        self.batch_zip_checkbutton.grid(row=6, column=0, columnspan=2, sticky="w", pady=(8, 6))
        self.batch_analyze_button = ttk.Button(
            self.batch_analysis_tab,
            text="Analyze and Export All",
            style="Accent.TButton",
            command=self._start_batch_analysis,
        )
        self.batch_analyze_button.grid(row=7, column=0, sticky="w", pady=(6, 8))
        self.batch_progress = ttk.Progressbar(self.batch_analysis_tab, mode="determinate")
        self.batch_progress.grid(row=8, column=0, columnspan=2, sticky="ew", pady=(4, 8))
        ttk.Label(
            self.batch_analysis_tab,
            textvariable=self.batch_status_var,
            style="Status.TLabel",
            wraplength=800,
        ).grid(row=9, column=0, columnspan=2, sticky="w", pady=(4, 8))
        self._batch_input_widgets = (
            self.batch_cover_entry,
            self.batch_cover_button,
            self.batch_stegos_entry,
            self.batch_stegos_button,
            self.batch_output_entry,
            self.batch_output_button,
            self.batch_zip_checkbutton,
        )

    def _choose_cover(self) -> None:
        path = filedialog.askopenfilename(title="Choose cover image", filetypes=IMAGE_FILTERS)
        if path:
            self.cover_var.set(path)
            self._reveal_filename(self.cover_entry)

    def _choose_secret(self) -> None:
        path = filedialog.askopenfilename(title="Choose secret file", filetypes=SECRET_FILTERS)
        if path:
            self.secret_var.set(path)
            self._reveal_filename(self.secret_entry)

    def _choose_stego_output(self) -> None:
        path = filedialog.asksaveasfilename(
            title="Save stego image",
            defaultextension=".png",
            filetypes=[("PNG image", "*.png")],
        )
        if path:
            self.stego_output_var.set(path)
            self._reveal_filename(self.stego_output_entry)

    def _choose_extract_stego(self) -> None:
        path = filedialog.askopenfilename(title="Choose stego image", filetypes=[("PNG image", "*.png")])
        if path:
            self.extract_stego_var.set(path)
            if hasattr(self, "extract_stego_entry"):
                self._reveal_filename(self.extract_stego_entry)

    def _choose_extract_dir(self) -> None:
        path = filedialog.askdirectory(title="Choose extraction folder")
        if path:
            self.extract_dir_var.set(path)
            if hasattr(self, "extract_dir_entry"):
                self._reveal_filename(self.extract_dir_entry)

    def _choose_analysis_cover(self) -> None:
        path = filedialog.askopenfilename(title="Choose original cover", filetypes=IMAGE_FILTERS)
        if path:
            self.analysis_cover_var.set(path)
            self._reveal_filename(self.analysis_cover_entry)
            if not self._batch_running:
                self.batch_cover_var.set(path)

    def _choose_analysis_stego(self) -> None:
        path = filedialog.askopenfilename(title="Choose stego image", filetypes=[("PNG image", "*.png")])
        if path:
            self.analysis_stego_var.set(path)
            self._reveal_filename(self.analysis_stego_entry)

    def _choose_analysis_output(self) -> None:
        path = filedialog.asksaveasfilename(
            title="Save analysis figure",
            defaultextension=".png",
            filetypes=[("PNG image", "*.png")],
        )
        if path:
            self.analysis_output_var.set(path)
            self._reveal_filename(self.analysis_output_entry)

    def _choose_batch_cover(self) -> None:
        path = filedialog.askopenfilename(title="Choose original cover", filetypes=IMAGE_FILTERS)
        if path:
            self.batch_cover_var.set(path)
            self.analysis_cover_var.set(path)
            self._reveal_filename(self.batch_cover_entry)
            self._reveal_filename(self.analysis_cover_entry)

    def _set_batch_stegos(self, paths: tuple[str, ...]) -> None:
        unique_paths: list[str] = []
        seen: set[str] = set()
        for path in paths:
            key = os.path.normcase(str(Path(path).resolve()))
            if key not in seen:
                seen.add(key)
                unique_paths.append(path)
        self.batch_stego_paths = tuple(unique_paths)
        if not unique_paths:
            self.batch_stegos_var.set("No stego PNGs selected.")
            return
        names = ", ".join(Path(path).name for path in unique_paths)
        self.batch_stegos_var.set(f"{len(unique_paths)} selected: {names}")
        self._reveal_filename(self.batch_stegos_entry)

    def _choose_batch_stegos(self) -> None:
        paths = filedialog.askopenfilenames(
            title="Choose stego PNGs",
            filetypes=[("PNG images", "*.png")],
        )
        if paths:
            self._set_batch_stegos(tuple(paths))

    def _choose_batch_output(self) -> None:
        path = filedialog.askdirectory(
            title="Choose analysis output folder",
            mustexist=False,
        )
        if path:
            self.batch_output_var.set(path)
            self._reveal_filename(self.batch_output_entry)

    def _schedule_hide_validation(self, *_args) -> None:
        if self._hide_validation_after_id is not None:
            self.after_cancel(self._hide_validation_after_id)
        self._hide_validation_after_id = self.after(180, self._refresh_hide_state)

    def _refresh_hide_state(self) -> HideInputState:
        self._hide_validation_after_id = None
        cover_text = self.cover_var.get().strip()
        if cover_text != self._cover_preview_path:
            self._cover_preview_path = cover_text
            self._update_cover_preview(cover_text)

        state = _validate_hide_inputs(
            cover_text,
            self.secret_var.get(),
            self.stego_output_var.get(),
        )
        if state.capacity_bytes is None or state.secret_bytes is None:
            self.capacity_progress.set_usage(0.0, active=False, overflow=False)
            self.capacity_summary_var.set("Capacity will appear after both files are selected.")
        else:
            overflow = state.secret_bytes > state.capacity_bytes
            self.capacity_progress.set_usage(
                state.used_percent,
                active=True,
                overflow=overflow,
            )
            percent_text = "over 100" if state.used_percent == float("inf") else f"{state.used_percent:.2f}"
            self.capacity_summary_var.set(
                f"Secret: {_format_bytes(state.secret_bytes)}  •  Maximum: {_format_bytes(state.capacity_bytes)}  "
                f"•  Used: {percent_text}%"
            )

        self.hide_validation_var.set(state.message)
        label_style = {
            "success": "Success.TLabel",
            "error": "Error.TLabel",
        }.get(state.level, "Neutral.TLabel")
        self.hide_validation_label.configure(style=label_style)
        self.hide_button.state(["!disabled"] if state.ready else ["disabled"])
        return state

    def _hide(self) -> None:
        if self._hide_validation_after_id is not None:
            self.after_cancel(self._hide_validation_after_id)
            self._hide_validation_after_id = None
        state = self._refresh_hide_state()
        if not state.ready:
            messagebox.showerror("Cannot hide file", state.message)
            return
        output_path = Path(self.stego_output_var.get().strip())
        if output_path.exists() and not messagebox.askyesno(
            "Replace existing stego image?",
            f"{output_path.name} already exists. Replace it and continue?",
        ):
            return
        try:
            result = embed_file(self.cover_var.get(), self.secret_var.get(), self.stego_output_var.get())
            self.hide_validation_var.set(
                f"Complete — hidden {_format_bytes(result.secret_bytes)} in {Path(result.output_path).name}."
            )
            self.hide_validation_label.configure(style="Success.TLabel")
            messagebox.showinfo(
                "Stego image created",
                f"Saved: {result.output_path}\nHidden: {_format_bytes(result.secret_bytes)}\nCRC32: {result.crc32}",
            )
            self.extract_stego_var.set(result.output_path)
            self.analysis_cover_var.set(result.cover_path)
            self.analysis_stego_var.set(result.output_path)
            self._reveal_filename(self.extract_stego_entry)
            self._reveal_filename(self.analysis_cover_entry)
            self._reveal_filename(self.analysis_stego_entry)
            if not self._batch_running:
                self.batch_cover_var.set(result.cover_path)
                self._set_batch_stegos((result.output_path,))
        except (SteganographyError, OSError) as exc:
            messagebox.showerror("Hide failed", str(exc))

    def _extract(self) -> None:
        try:
            result = extract_file(self.extract_stego_var.get(), self.extract_dir_var.get(), overwrite=True)
            messagebox.showinfo(
                "Extraction verified",
                f"Recovered: {result.output_path}\nSize: {_format_bytes(result.secret_bytes)}\nCRC32: {result.crc32}",
            )
        except (SteganographyError, OSError) as exc:
            messagebox.showerror("Extraction failed", str(exc))

    def _mark_analysis_stale(self, *_args) -> None:
        if self.last_analysis_result_path is None:
            return
        self._clear_analysis_result()
        self.analysis_status_var.set("Selections changed. Run the analysis again to refresh the results.")

    def _clear_analysis_result(self) -> None:
        self.last_analysis_result_path = None
        self.analysis_preview_photo = None
        self.analysis_preview_label.configure(
            image="",
            text="Run a single analysis to preview\nthe report-ready comparison figure.",
        )
        self.analysis_preview_label.place(relx=0.5, rely=0.5, anchor="center")
        self.analysis_filename_var.set("No analysis generated yet")
        for value_var in self.analysis_metric_vars.values():
            value_var.set("—")
        self.analysis_visual_explanation_var.set("Visual-quality interpretation will appear here.")
        self.analysis_size_explanation_var.set("File-size interpretation will appear here.")
        self.open_analysis_button.state(["disabled"])
        self.open_analysis_folder_button.state(["disabled"])

    def _show_analysis_result(
        self,
        result: AnalysisResult,
        figure_path: Path,
        *,
        tool_header_detected: bool,
    ) -> None:
        explanations = build_explanations(
            result,
            tool_header_detected=tool_header_detected,
        )
        photo = self._thumbnail_photo(figure_path, (388, 247))
        self.analysis_preview_photo = photo
        self.analysis_preview_label.configure(image=photo, text="")
        self.analysis_preview_label.place(relx=0.5, rely=0.5, anchor="center")
        self.analysis_filename_var.set(_display_filename(figure_path, max_characters=28))

        psnr = "Infinite (identical)" if result.psnr_db is None else f"{result.psnr_db:.2f} dB"
        size_sign = "+" if result.file_size_difference_bytes > 0 else ""
        self.analysis_metric_vars["changed"].set(
            f"{result.changed_pixels_percent:.4f}% ({result.changed_pixels:,})"
        )
        self.analysis_metric_vars["max_difference"].set(f"{result.max_channel_difference} / 255")
        self.analysis_metric_vars["mse"].set(f"{result.mse:.8f}")
        self.analysis_metric_vars["psnr"].set(psnr)
        self.analysis_metric_vars["size"].set(
            f"{result.file_size_change_percent:+.2f}% "
            f"({size_sign}{result.file_size_difference_bytes:,} B)"
        )
        self.analysis_metric_vars["dimensions"].set(f"{result.width} x {result.height}")
        self.analysis_visual_explanation_var.set(explanations.visual_quality)
        self.analysis_size_explanation_var.set(explanations.file_size)
        self.last_analysis_result_path = figure_path
        self.open_analysis_button.state(["!disabled"])
        self.open_analysis_folder_button.state(["!disabled"])

    def _open_analysis_result(self) -> None:
        if self.last_analysis_result_path is not None:
            self._open_path(self.last_analysis_result_path)

    def _open_analysis_folder(self) -> None:
        if self.last_analysis_result_path is not None:
            self._open_path(self.last_analysis_result_path.parent)

    def _analyze(self) -> None:
        try:
            cover_path = Path(self.analysis_cover_var.get().strip())
            stego_path = Path(self.analysis_stego_var.get().strip())
            if not cover_path.is_file():
                raise SteganographyError("Choose an existing original cover image.")
            if not stego_path.is_file():
                raise SteganographyError("Choose an existing stego image.")
            output_text = self.analysis_output_var.get().strip()
            if not output_text:
                raise SteganographyError("Choose an analysis figure output path.")
            figure_path = Path(output_text)
            if figure_path.suffix.lower() != ".png":
                raise SteganographyError("Analysis figure output must end with .png.")
            if figure_path.resolve() in {cover_path.resolve(), stego_path.resolve()}:
                raise SteganographyError("Analysis output must not replace either input image.")
            if figure_path.stem.lower().endswith("_comparison"):
                metrics_stem = figure_path.stem[: -len("_comparison")] + "_metrics"
            else:
                metrics_stem = figure_path.stem + "_metrics"
            metrics_path = figure_path.with_name(metrics_stem + ".json")
            existing_outputs = [path.name for path in (figure_path, metrics_path) if path.exists()]
            if existing_outputs and not messagebox.askyesno(
                "Replace existing analysis?",
                "The following analysis output already exists:\n\n"
                + "\n".join(existing_outputs)
                + "\n\nReplace it and continue?",
            ):
                if self.last_analysis_result_path is not None:
                    status = "Analysis cancelled; the previous result remains available."
                else:
                    status = "Analysis cancelled; no files were changed."
                self.analysis_status_var.set(status)
                return
            self._clear_analysis_result()
            self.analysis_status_var.set("Analyzing images and creating the comparison figure...")
            self.update_idletasks()
            result = save_comparison_figure(
                cover_path,
                stego_path,
                figure_path,
            )
            save_analysis_json(result, metrics_path)
            try:
                inspect_stego(stego_path)
            except SteganographyError:
                tool_header_detected = False
            else:
                tool_header_detected = True
            self._show_analysis_result(
                result,
                figure_path,
                tool_header_detected=tool_header_detected,
            )
            self.analysis_status_var.set(
                f"Complete — saved {figure_path.name} and {metrics_path.name}. "
                "The visual and quantitative evidence is shown on the right."
            )
            messagebox.showinfo(
                "Analysis complete",
                f"Saved {figure_path.name} and {metrics_path.name}.\n"
                "The result, measurements, and explanations are now shown in the app.",
            )
        except (SteganographyError, OSError) as exc:
            self._clear_analysis_result()
            self.analysis_status_var.set(f"Analysis failed: {exc}")
            messagebox.showerror("Analysis failed", str(exc))

    def _start_batch_analysis(self) -> None:
        if self._batch_running:
            return
        cover = Path(self.batch_cover_var.get())
        output_text = self.batch_output_var.get().strip()
        if not cover.is_file():
            messagebox.showerror("Batch analysis", "Choose a valid original cover image.")
            return
        if not self.batch_stego_paths:
            messagebox.showerror("Batch analysis", "Select at least one stego PNG.")
            return
        if not output_text:
            messagebox.showerror("Batch analysis", "Choose an analysis output folder.")
            return
        output_directory = Path(output_text)

        zip_path = output_directory.parent / f"{output_directory.name}.zip"
        existing_outputs = False
        if output_directory.is_dir():
            patterns = (
                "*_comparison.png",
                "*_metrics.json",
                "results.csv",
                "summary.json",
                "analysis_summary.md",
            )
            existing_outputs = any(any(output_directory.glob(pattern)) for pattern in patterns)
        if self.batch_zip_var.get() and zip_path.exists():
            existing_outputs = True
        if existing_outputs and not messagebox.askyesno(
            "Replace existing analysis?",
            "This folder already contains generated analysis files. Replace the current bundle and continue? "
            "Outputs recorded by the previous summary will be refreshed; unrelated files will be kept.",
        ):
            return

        while True:
            try:
                self._batch_events.get_nowait()
            except queue.Empty:
                break
        self._batch_running = True
        self.single_analyze_button.state(["disabled"])
        self.batch_analyze_button.state(["disabled"])
        for widget in self._batch_input_widgets:
            widget.state(["disabled"])
        self.batch_progress.configure(maximum=len(self.batch_stego_paths), value=0)
        self.batch_status_var.set(f"Preparing {len(self.batch_stego_paths)} image(s)...")
        worker = threading.Thread(
            target=self._run_batch_worker,
            args=(
                str(cover),
                self.batch_stego_paths,
                str(output_directory),
                self.batch_zip_var.get(),
            ),
            daemon=True,
        )
        worker.start()
        self.after(100, self._poll_batch_events)

    def _run_batch_worker(
        self,
        cover: str,
        stego_paths: tuple[str, ...],
        output_directory: str,
        create_zip: bool,
    ) -> None:
        try:
            result = save_batch_analysis(
                cover,
                stego_paths,
                output_directory,
                create_zip=create_zip,
                overwrite=True,
                progress_callback=lambda completed, total, name: self._batch_events.put(
                    ("progress", (completed, total, name))
                ),
            )
        except Exception as exc:  # surfaced safely on the Tk main thread
            self._batch_events.put(("error", exc))
        else:
            self._batch_events.put(("complete", result))

    def _poll_batch_events(self) -> None:
        while True:
            try:
                kind, payload = self._batch_events.get_nowait()
            except queue.Empty:
                break
            if kind == "progress":
                completed, total, name = payload
                self.batch_progress.configure(maximum=total, value=completed)
                self.batch_status_var.set(f"Analyzed {completed} of {total}: {name}")
            elif kind == "complete":
                self._finish_batch_success(payload)
            elif kind == "error":
                self._finish_batch_error(payload)
        if self._batch_running:
            self.after(100, self._poll_batch_events)

    def _restore_analysis_buttons(self) -> None:
        self._batch_running = False
        self.single_analyze_button.state(["!disabled"])
        self.batch_analyze_button.state(["!disabled"])
        for widget in self._batch_input_widgets:
            widget.state(["!disabled"])

    def _finish_batch_success(self, result: BatchAnalysisResult) -> None:
        self._restore_analysis_buttons()
        archive = f"\nZIP: {result.zip_path}" if result.zip_path else ""
        self.batch_status_var.set(
            f"Complete: {result.successful_count} image(s) analyzed. Output: {result.output_directory}"
        )
        messagebox.showinfo(
            "Batch analysis complete",
            f"Analyzed {result.successful_count} image(s).\n"
            f"Folder: {result.output_directory}\n"
            f"CSV: {result.results_csv_path}\n"
            f"JSON summary: {result.summary_json_path}\n"
            f"Readable summary: {result.analysis_summary_path}{archive}",
        )

    def _finish_batch_error(self, error: Exception) -> None:
        self._restore_analysis_buttons()
        self.batch_progress.configure(value=0)
        self.batch_status_var.set(f"Batch analysis failed: {error}")
        messagebox.showerror("Batch analysis failed", str(error))

    def _on_close(self) -> None:
        if self._batch_running and not messagebox.askyesno(
            "Analysis in progress",
            "Batch analysis is still running. Close the tool and stop this analysis?",
        ):
            return
        self.destroy()


def main() -> None:
    app = SteganographyApp()
    app.mainloop()


if __name__ == "__main__":
    main()
