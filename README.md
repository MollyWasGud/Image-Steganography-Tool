# Image Steganography Tool

A Python application that hides one file inside an image using RGB least-significant-bit (LSB) steganography. It can recover the hidden file and compare the original cover image with the resulting stego image.

## Features

- Graphical interface with Hide, Extract, and Analyze tabs.
- Command-line interface for repeatable use.
- Supports `.txt`, `.pdf`, `.doc`, `.docx`, `.png`, `.jpg`, and `.jpeg` secret files.
- Accepts common cover formats including PNG, JPG, JPEG, BMP, TIF, and TIFF.
- Saves every stego image as a lossless PNG.
- Checks image capacity before writing an output file.
- Stores the original filename, byte length, and CRC32 integrity value.
- Prevents accidental overwrites during hiding and extraction.
- Produces side-by-side previews, amplified difference maps, RGB histograms, MSE, PSNR, changed-pixel percentage, and file-size comparisons.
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

1. **Hide File** - select a cover image, a supported secret file, and a new `.png` output path. Then click **Hide Secret File**.
2. **Extract File** - select a stego PNG and an output directory. The CRC32 value is verified before the recovered file is saved.
3. **Analyze Images** - select the original cover and its matching stego PNG to save a comparison figure and view image-quality and file-size measurements.

## Quick example

Place a cover image and a small text file in a convenient working folder. They do not need to be stored inside this repository.

1. Select `cover.png` as the cover image.
2. Select `secret.txt` as the secret file.
3. Choose `stego.png` as the output.
4. Click **Hide Secret File**.
5. Open the **Extract File** tab and recover the file from `stego.png`.

The selected secret must be smaller than the capacity displayed by the application.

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

Do not commit personal secret files or generated stego images to a public repository. The included `.gitignore` excludes common generated filenames, but you are still responsible for checking staged files before every commit:

```powershell
git status
```
