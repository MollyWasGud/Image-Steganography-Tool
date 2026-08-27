"""Tkinter graphical interface for hiding, extracting and analyzing files."""

from __future__ import annotations

from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from PIL import Image, ImageTk

from .analysis import save_comparison_figure
from .core import ALLOWED_EXTENSIONS, SteganographyError, embed_file, extract_file, max_payload_bytes


IMAGE_FILTERS = [("Image files", "*.png *.jpg *.jpeg *.bmp *.tif *.tiff"), ("All files", "*.*")]
SECRET_FILTERS = [
    ("Supported secret files", "*.txt *.pdf *.doc *.docx *.png *.jpg *.jpeg"),
    ("All files", "*.*"),
]


def _format_bytes(value: int) -> str:
    if value >= 1024 * 1024:
        return f"{value / (1024 * 1024):.2f} MiB"
    if value >= 1024:
        return f"{value / 1024:.2f} KiB"
    return f"{value} bytes"


class SteganographyApp(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title("Image Steganography Tool")
        self.geometry("1040x720")
        self.minsize(900, 620)
        self.configure(bg="#eef3f8")
        self._preview_photo: ImageTk.PhotoImage | None = None
        self._configure_style()
        self._build_ui()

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
        notebook.pack(fill="both", expand=True, padx=24, pady=(8, 24))
        self.hide_tab = ttk.Frame(notebook, padding=22, style="Card.TFrame")
        self.extract_tab = ttk.Frame(notebook, padding=22, style="Card.TFrame")
        self.analyze_tab = ttk.Frame(notebook, padding=22, style="Card.TFrame")
        notebook.add(self.hide_tab, text="  Hide File  ")
        notebook.add(self.extract_tab, text="  Extract File  ")
        notebook.add(self.analyze_tab, text="  Analyze Images  ")
        self._build_hide_tab()
        self._build_extract_tab()
        self._build_analyze_tab()

    def _path_row(self, parent, row: int, label: str, variable: tk.StringVar, command) -> None:
        ttk.Label(parent, text=label, style="Section.TLabel").grid(row=row, column=0, sticky="w", pady=(8, 4))
        entry = ttk.Entry(parent, textvariable=variable)
        entry.grid(row=row + 1, column=0, sticky="ew", padx=(0, 10), pady=(0, 8))
        ttk.Button(parent, text="Browse...", command=command).grid(row=row + 1, column=1, sticky="ew", pady=(0, 8))

    def _build_hide_tab(self) -> None:
        self.hide_tab.columnconfigure(0, weight=1)
        self.cover_var = tk.StringVar()
        self.secret_var = tk.StringVar()
        self.stego_output_var = tk.StringVar(value=str(Path.cwd() / "stego.png"))
        self.capacity_var = tk.StringVar(value="Choose a cover image and secret file to calculate capacity.")
        self._path_row(self.hide_tab, 0, "1. Cover image", self.cover_var, self._choose_cover)
        self._path_row(self.hide_tab, 2, "2. Secret file", self.secret_var, self._choose_secret)
        self._path_row(self.hide_tab, 4, "3. Stego PNG output", self.stego_output_var, self._choose_stego_output)
        ttk.Label(self.hide_tab, textvariable=self.capacity_var, style="Status.TLabel", wraplength=850).grid(
            row=6, column=0, columnspan=2, sticky="w", pady=(12, 12)
        )
        ttk.Button(self.hide_tab, text="Hide Secret File", style="Accent.TButton", command=self._hide).grid(
            row=7, column=0, sticky="w", pady=(6, 10)
        )
        ttk.Label(
            self.hide_tab,
            text="Supported payloads: " + ", ".join(sorted(ALLOWED_EXTENSIONS)) + ". Output is always lossless PNG.",
            style="Subtitle.TLabel",
        ).grid(row=8, column=0, columnspan=2, sticky="w", pady=(8, 0))

    def _build_extract_tab(self) -> None:
        self.extract_tab.columnconfigure(0, weight=1)
        self.extract_stego_var = tk.StringVar()
        self.extract_dir_var = tk.StringVar(value=str(Path.cwd() / "extracted"))
        self._path_row(self.extract_tab, 0, "1. Stego image", self.extract_stego_var, self._choose_extract_stego)
        self._path_row(self.extract_tab, 2, "2. Output folder", self.extract_dir_var, self._choose_extract_dir)
        ttk.Button(self.extract_tab, text="Extract and Verify File", style="Accent.TButton", command=self._extract).grid(
            row=4, column=0, sticky="w", pady=(18, 10)
        )
        ttk.Label(
            self.extract_tab,
            text="The embedded CRC32 checksum is verified before the recovered file is saved.",
            style="Subtitle.TLabel",
        ).grid(row=5, column=0, columnspan=2, sticky="w")

    def _build_analyze_tab(self) -> None:
        self.analyze_tab.columnconfigure(0, weight=1)
        self.analysis_cover_var = tk.StringVar()
        self.analysis_stego_var = tk.StringVar()
        self.analysis_output_var = tk.StringVar(value=str(Path.cwd() / "comparison.png"))
        self.analysis_status_var = tk.StringVar(value="Select matching cover and stego images.")
        self._path_row(self.analyze_tab, 0, "1. Original cover image", self.analysis_cover_var, self._choose_analysis_cover)
        self._path_row(self.analyze_tab, 2, "2. Stego image", self.analysis_stego_var, self._choose_analysis_stego)
        self._path_row(self.analyze_tab, 4, "3. Analysis figure output", self.analysis_output_var, self._choose_analysis_output)
        ttk.Button(self.analyze_tab, text="Analyze and Save Figure", style="Accent.TButton", command=self._analyze).grid(
            row=6, column=0, sticky="w", pady=(14, 8)
        )
        ttk.Label(self.analyze_tab, textvariable=self.analysis_status_var, style="Status.TLabel", wraplength=850).grid(
            row=7, column=0, columnspan=2, sticky="w", pady=(4, 8)
        )

    def _choose_cover(self) -> None:
        path = filedialog.askopenfilename(title="Choose cover image", filetypes=IMAGE_FILTERS)
        if path:
            self.cover_var.set(path)
            self._update_capacity()

    def _choose_secret(self) -> None:
        path = filedialog.askopenfilename(title="Choose secret file", filetypes=SECRET_FILTERS)
        if path:
            self.secret_var.set(path)
            self._update_capacity()

    def _choose_stego_output(self) -> None:
        path = filedialog.asksaveasfilename(title="Save stego image", defaultextension=".png", filetypes=[("PNG image", "*.png")])
        if path:
            self.stego_output_var.set(path)

    def _choose_extract_stego(self) -> None:
        path = filedialog.askopenfilename(title="Choose stego image", filetypes=[("PNG image", "*.png")])
        if path:
            self.extract_stego_var.set(path)

    def _choose_extract_dir(self) -> None:
        path = filedialog.askdirectory(title="Choose extraction folder")
        if path:
            self.extract_dir_var.set(path)

    def _choose_analysis_cover(self) -> None:
        path = filedialog.askopenfilename(title="Choose original cover", filetypes=IMAGE_FILTERS)
        if path:
            self.analysis_cover_var.set(path)

    def _choose_analysis_stego(self) -> None:
        path = filedialog.askopenfilename(title="Choose stego image", filetypes=[("PNG image", "*.png")])
        if path:
            self.analysis_stego_var.set(path)

    def _choose_analysis_output(self) -> None:
        path = filedialog.asksaveasfilename(title="Save analysis figure", defaultextension=".png", filetypes=[("PNG image", "*.png")])
        if path:
            self.analysis_output_var.set(path)

    def _update_capacity(self) -> None:
        cover = Path(self.cover_var.get())
        secret = Path(self.secret_var.get())
        if not cover.is_file():
            return
        try:
            capacity = max_payload_bytes(cover, secret.name if secret.name else "secret.txt")
            if secret.is_file():
                used = secret.stat().st_size
                status = "fits" if used <= capacity else "does not fit"
                self.capacity_var.set(
                    f"Capacity: {_format_bytes(capacity)} | Secret: {_format_bytes(used)} | Result: {status}."
                )
            else:
                self.capacity_var.set(f"Available payload capacity: {_format_bytes(capacity)}.")
        except SteganographyError as exc:
            self.capacity_var.set(str(exc))

    def _hide(self) -> None:
        try:
            result = embed_file(self.cover_var.get(), self.secret_var.get(), self.stego_output_var.get())
            messagebox.showinfo(
                "Stego image created",
                f"Saved: {result.output_path}\nHidden: {_format_bytes(result.secret_bytes)}\nCRC32: {result.crc32}",
            )
            self.extract_stego_var.set(result.output_path)
            self.analysis_cover_var.set(result.cover_path)
            self.analysis_stego_var.set(result.output_path)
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

    def _analyze(self) -> None:
        try:
            result = save_comparison_figure(
                self.analysis_cover_var.get(),
                self.analysis_stego_var.get(),
                self.analysis_output_var.get(),
            )
            psnr = "infinite" if result.psnr_db is None else f"{result.psnr_db:.2f} dB"
            self.analysis_status_var.set(
                f"Saved {self.analysis_output_var.get()} | Changed pixels: {result.changed_pixels_percent:.4f}% | "
                f"MSE: {result.mse:.8f} | PSNR: {psnr} | Size change: {result.file_size_change_percent:+.2f}%"
            )
            messagebox.showinfo("Analysis complete", self.analysis_status_var.get())
        except (SteganographyError, OSError) as exc:
            messagebox.showerror("Analysis failed", str(exc))


def main() -> None:
    app = SteganographyApp()
    app.mainloop()


if __name__ == "__main__":
    main()

