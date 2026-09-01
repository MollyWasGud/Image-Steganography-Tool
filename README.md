# Image Steganography Tool

A Python application that hides one file inside an image using RGB least-significant-bit (LSB) steganography. It can recover the hidden file and compare the original cover image with the resulting stego image.

## Features

- Graphical interface with Hide, Extract, and Analyze tabs.
- Command-line interface for repeatable use.
- Supports `.txt`, `.pdf`, `.doc`, `.docx`, `.png`, `.jpg`, and `.jpeg` secret files.
- Accepts common cover formats including PNG, JPG, JPEG, BMP, TIF, and TIFF.
- Saves every stego image as a lossless PNG.
- Shows a cover-image preview, exact payload-capacity meter, and inline validation before hiding.
- Stores the original filename, byte length, and CRC32 integrity value.
- Produces side-by-side previews, amplified difference maps, RGB histograms, MSE, PSNR, changed-pixel percentage, and file-size comparisons.
- Displays the generated single-analysis figure, key measurements, and plain-language interpretations directly in the GUI.
- Batch-analyzes multiple stego PNGs and automatically exports comparison figures, JSON, CSV, a readable Markdown summary, and an optional ZIP without command-line work.
- Preserves the alpha channel of transparent cover images.

## Requirements

- Python 3.10 or later
- Pillow (installed from `requirements.txt`)
- Tkinter, normally included with the official Python installer for Windows

## Installation

Open PowerShell or a terminal in this project folder and run:

```powershell
python -m pip install -r requirements.txt
```

If `python` is not recognized on Windows, use `py` instead.

## Run the graphical application

```powershell
python run_gui.py
```

The interface contains three tabs:

1. **Hide File** - select a cover image, a supported secret file, and a new `.png` output path. Confirm that the capacity meter says **Ready**, then click **Hide Secret File**.
2. **Extract File** - select a stego PNG and an output directory. The CRC32 value is verified before the recovered file is saved.
3. **Analyze Images** - use **Single analysis** for an on-screen result with explanations, or **Batch analysis** to export results for several stego PNGs at once.

## Quick example

Place a cover image and a small text file in a convenient working folder. They do not need to be stored inside this repository.

1. Select `cover.png` as the cover image.
2. Select `secret.txt` as the secret file.
3. Choose `stego.png` as the output.
4. Click **Hide Secret File**.
5. Open the **Extract File** tab and recover the file from `stego.png`.

The selected secret must be smaller than the capacity displayed by the application.

## Automatic GUI analysis exports

Open **Analyze Images** after creating one or more stego PNGs.

### Single analysis

Select the exact original cover, its matching stego PNG, and a comparison PNG output. Clicking **Analyze and Save Figure + JSON** creates both:

```text
comparison.png
comparison_metrics.json
```

If the figure is named `txt_comparison.png`, the companion file is named `txt_metrics.json`.

After the export finishes, the GUI also shows:

- A thumbnail of the report-ready comparison figure.
- Changed pixels, maximum RGB difference, MSE, PSNR, file-size difference, and dimensions.
- A visual-quality explanation based on the actual channel difference and changed-pixel bounds.
- A file-format and compression explanation for why the stored file size may increase or decrease.
- **Open Result** and **Open Folder** buttons for quick access to the evidence files.

Changed row and column numbers are zero-based. For stego images made by this tool, a changed region near the top is consistent with its documented sequential, row-major embedding order. The changed-pixel percentage describes how much of the complete image changed; the maximum RGB difference describes the strength of each channel change.

The companion metrics JSON records the inclusive `changed_pixel_bounds` together with the detected cover and stego image formats. These additive fields keep the on-screen explanation and exported evidence based on the same comparison data.

### Batch analysis

1. Select the exact original cover used for every selected stego image.
2. Click **Browse** beside **Stego PNGs** and select one or more PNGs.
3. Choose a new or dedicated analysis output folder (recommended).
4. Leave **Also create a shareable ZIP** selected if you want a compressed copy.
5. Click **Analyze and Export All**.

For stego files named `stego_txt.png` and `stego_pdf.png`, the application produces:

```text
analysis/
├── txt_comparison.png
├── txt_metrics.json
├── pdf_comparison.png
├── pdf_metrics.json
├── results.csv
├── summary.json
└── analysis_summary.md

analysis.zip  # optional; saved beside the analysis folder
```

All inputs are checked before report files are published. Exact duplicate selections are analyzed once, filename collisions receive numeric suffixes, and local absolute paths are omitted from the JSON, CSV, and Markdown exports for safer sharing. If you approve replacing an existing bundle, files recorded in its previous `summary.json` are refreshed while unrelated files in the folder are kept. Input images are never overwritten by analysis exports.

Each metrics JSON and `summary.json` includes the same visual-quality and file-size explanations shown by Single analysis. Open `analysis_summary.md` for one human-readable, report-friendly document containing every selected stego image's measurements, evidence-file links, and both explanation paragraphs in Batch processing order. The optional ZIP includes this Markdown file automatically.

In each comparison figure, white pixels in the changed-pixel mask indicate locations where at least one RGB channel differs. The displayed changed region is cropped, zoomed, and stretched so sparse LSB changes remain visible; it is explicitly marked **not to scale**. Use the changed-pixel percentage for the true proportion of modified pixels.

`results.csv` and `summary.json` record image-analysis success. They do not prove encryption or cryptographic authentication. Functional verification requires comparing the original secret files with separately extracted copies. Workflow illustrations and deliberate capacity-failure evidence are separate demonstrations rather than normal Batch Analysis outputs.

## Command-line usage

The following examples assume the named files are in the current directory:

```powershell
python -m stegtool.cli capacity cover.png --filename secret.txt
python -m stegtool.cli hide cover.png secret.txt stego.png
python -m stegtool.cli inspect stego.png
python -m stegtool.cli extract stego.png recovered
python -m stegtool.cli analyze cover.png stego.png --figure comparison.png --json metrics.json
```

Run the general help command:

```powershell
python -m stegtool.cli --help
```

Subcommand-specific help is also available, for example:

```powershell
python -m stegtool.cli hide --help
```

## How it works

The embedded byte stream has this layout:

```text
magic (4) | version (1) | filename length (2) | payload length (8) | CRC32 (4) | UTF-8 filename | file bytes
```

Each stream bit replaces one least-significant bit in an RGB channel, proceeding in row-major order. The alpha channel is not used. Approximate payload capacity is:

```text
floor(width x height x 3 / 8) - 19 header bytes - UTF-8 filename bytes
```

## Important limitations

- Do not convert the stego PNG to JPEG.
- Do not resize, crop, recolor, optimize, or recompress the stego image.
- Messaging and social-media applications may modify uploaded images; send the stego PNG as a document/file when possible.
- Steganography conceals the presence of data but does not encrypt it. Anyone with this tool can extract the hidden file.
- CRC32 detects accidental corruption; it is not a password or cryptographic authentication mechanism.

## Privacy

Do not commit personal secret files, generated stego images, recovered files, or analysis evidence to a public repository. The included `.gitignore` excludes common generated filenames, but unusual filenames may still appear as untracked files. Check the exact staged contents before every commit:

```powershell
git status
git diff --cached --name-status
```

The shareable Batch Analysis exports omit absolute local paths, but they include the embedded file's original name, declared byte size, and CRC32 value. The comparison-figure title may also contain that original name. Rename sensitive files before hiding them, or do not share the generated analysis bundle.
