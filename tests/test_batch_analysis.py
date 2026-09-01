from __future__ import annotations

import csv
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from PIL import Image

from stegtool.analysis import save_comparison_figure as real_save_comparison_figure
from stegtool.batch import MAX_LABEL_LENGTH, save_batch_analysis
from stegtool.core import SteganographyError, embed_file


class BatchAnalysisTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.cover = self.root / "cover.png"
        Image.new("RGB", (200, 160), (41, 98, 145)).save(self.cover)

    def tearDown(self) -> None:
        self.temp.cleanup()

    def make_stego(self, suffix: str, payload: bytes, *, folder: Path | None = None) -> Path:
        folder = folder or self.root
        folder.mkdir(parents=True, exist_ok=True)
        secret = folder / f"secret{suffix}"
        secret.write_bytes(payload)
        stego = folder / f"stego_{suffix.lstrip('.').lower()}.png"
        embed_file(self.cover, secret, stego)
        return stego

    def test_complete_bundle_and_zip(self) -> None:
        txt = self.make_stego(".txt", b"hello batch analysis")
        pdf = self.make_stego(".pdf", bytes(range(128)))
        output = self.root / "analysis"

        result = save_batch_analysis(
            self.cover,
            [txt, pdf],
            output,
            create_zip=True,
        )

        self.assertEqual(result.successful_count, 2)
        self.assertEqual(result.failed_count, 0)
        expected = {
            "txt_comparison.png",
            "txt_metrics.json",
            "pdf_comparison.png",
            "pdf_metrics.json",
            "results.csv",
            "summary.json",
            "analysis_summary.md",
        }
        self.assertEqual({path.name for path in output.iterdir()}, expected)
        for name in ("txt_comparison.png", "pdf_comparison.png"):
            with Image.open(output / name) as image:
                self.assertEqual(image.size, (1800, 1150))

        summary = json.loads((output / "summary.json").read_text(encoding="utf-8"))
        self.assertEqual(summary["schema_version"], 1)
        self.assertEqual(summary["successful_count"], 2)
        self.assertTrue(summary["all_analyses_passed"])
        self.assertEqual(summary["analysis_summary"], "analysis_summary.md")
        self.assertEqual(len(summary["tests"]), 2)
        for item, summary_row in zip(result.items, summary["tests"], strict=True):
            metrics = json.loads(Path(item.metrics_path).read_text(encoding="utf-8"))
            self.assertEqual(
                metrics["visual_quality_explanation"],
                item.explanations.visual_quality,
            )
            self.assertEqual(
                metrics["file_size_explanation"],
                item.explanations.file_size,
            )
            self.assertEqual(
                metrics["changed_bounds_caption"],
                item.explanations.changed_bounds,
            )
            self.assertEqual(
                summary_row["visual_quality_explanation"],
                item.explanations.visual_quality,
            )
            self.assertEqual(
                summary_row["file_size_explanation"],
                item.explanations.file_size,
            )
            self.assertEqual(
                summary_row["changed_bounds_caption"],
                item.explanations.changed_bounds,
            )

        markdown_path = Path(result.analysis_summary_path or "")
        self.assertTrue(markdown_path.is_file())
        markdown = markdown_path.read_text(encoding="utf-8")
        self.assertLess(markdown.index("## T1 - TXT"), markdown.index("## T2 - PDF"))
        for index, item in enumerate(result.items):
            heading = f"## {item.test_id} - {item.label.upper()}"
            section_start = markdown.index(heading)
            if index + 1 < len(result.items):
                next_item = result.items[index + 1]
                section_end = markdown.index(
                    f"## {next_item.test_id} - {next_item.label.upper()}",
                    section_start + len(heading),
                )
            else:
                section_end = len(markdown)
            section = markdown[section_start:section_end]
            figure_name = Path(item.figure_path).name
            metrics_name = Path(item.metrics_path).name
            self.assertIn(item.explanations.changed_bounds, section)
            self.assertIn(item.explanations.visual_quality, section)
            self.assertIn(item.explanations.file_size, section)
            self.assertIn(f"[{figure_name}]({figure_name})", section)
            self.assertIn(f"[{metrics_name}]({metrics_name})", section)
        self.assertNotIn(str(self.root), markdown)

        with (output / "results.csv").open(newline="", encoding="utf-8") as handle:
            rows = list(csv.DictReader(handle))
        self.assertEqual([row["label"] for row in rows], ["txt", "pdf"])
        self.assertTrue(all(row["status"] == "PASS" for row in rows))

        archive_path = Path(result.zip_path or "")
        self.assertTrue(archive_path.is_file())
        with zipfile.ZipFile(archive_path) as archive:
            self.assertIsNone(archive.testzip())
            self.assertEqual(
                set(archive.namelist()),
                {f"analysis/{name}" for name in expected},
            )
            self.assertEqual(
                archive.namelist(),
                sorted(archive.namelist(), key=str.casefold),
            )

        exported_text = (output / "summary.json").read_text(encoding="utf-8")
        exported_text += (output / "txt_metrics.json").read_text(encoding="utf-8")
        self.assertNotIn(str(self.root), exported_text)

    def test_ordinary_same_size_png_is_valid_visual_analysis(self) -> None:
        ordinary = self.root / "ordinary.png"
        Image.new("RGB", (200, 160), (45, 98, 145)).save(ordinary)
        output = self.root / "ordinary_analysis"

        result = save_batch_analysis(
            self.cover,
            [ordinary],
            output,
            create_zip=False,
        )

        self.assertEqual(result.successful_count, 1)
        metrics = json.loads((output / "ordinary_metrics.json").read_text(encoding="utf-8"))
        self.assertEqual(metrics["payload_metadata_status"], "UNAVAILABLE")
        self.assertGreater(metrics["changed_pixels"], 0)
        self.assertGreater(metrics["mse"], 0)
        self.assertGreater(metrics["max_channel_difference"], 1)
        self.assertIsInstance(metrics["psnr_db"], float)
        self.assertNotIn("valid tool header", metrics["visual_quality_explanation"])
        self.assertNotIn("payload bits sequentially", metrics["visual_quality_explanation"])
        markdown = (output / "analysis_summary.md").read_text(encoding="utf-8")
        self.assertNotIn("valid tool header", markdown)

    def test_dimension_mismatch_fails_before_publication(self) -> None:
        valid = self.make_stego(".txt", b"valid")
        wrong = self.root / "wrong.png"
        Image.new("RGB", (40, 40), (1, 2, 3)).save(wrong)
        output = self.root / "analysis"

        with self.assertRaises(SteganographyError):
            save_batch_analysis(
                self.cover,
                [valid, wrong],
                output,
                create_zip=True,
            )

        self.assertFalse(output.exists())
        self.assertFalse((self.root / "analysis.zip").exists())

    def test_duplicate_paths_and_labels_are_handled_safely(self) -> None:
        first_folder = self.root / "one"
        second_folder = self.root / "two"
        first = self.make_stego(".txt", b"one", folder=first_folder)
        second = self.make_stego(".txt", b"two", folder=second_folder)
        first_plain = first_folder / "stego.png"
        second_plain = second_folder / "stego.png"
        first.rename(first_plain)
        second.rename(second_plain)

        output = self.root / "analysis"
        result = save_batch_analysis(
            self.cover,
            [first_plain, first_plain, second_plain],
            output,
            create_zip=False,
        )

        self.assertEqual(result.successful_count, 2)
        self.assertEqual([item.label for item in result.items], ["txt", "txt_2"])
        self.assertTrue((output / "txt_comparison.png").is_file())
        self.assertTrue((output / "txt_2_comparison.png").is_file())

    def test_existing_output_requires_explicit_overwrite(self) -> None:
        stego = self.make_stego(".txt", b"first")
        output = self.root / "analysis"
        save_batch_analysis(self.cover, [stego], output, create_zip=True)

        with self.assertRaises(FileExistsError):
            save_batch_analysis(self.cover, [stego], output, create_zip=True)

        replaced = save_batch_analysis(
            self.cover,
            [stego],
            output,
            create_zip=True,
            overwrite=True,
        )
        self.assertEqual(replaced.successful_count, 1)

    def test_overwrite_removes_only_stale_manifest_artifacts(self) -> None:
        txt = self.make_stego(".txt", b"first")
        pdf = self.make_stego(".pdf", b"second")
        output = self.root / "analysis"
        save_batch_analysis(self.cover, [txt, pdf], output, create_zip=True)
        sentinel = output / "my_notes.txt"
        sentinel.write_text("keep me", encoding="utf-8")

        save_batch_analysis(
            self.cover,
            [txt],
            output,
            create_zip=False,
            overwrite=True,
        )

        self.assertTrue((output / "txt_comparison.png").is_file())
        self.assertFalse((output / "pdf_comparison.png").exists())
        self.assertFalse((output / "pdf_metrics.json").exists())
        self.assertFalse((self.root / "analysis.zip").exists())
        self.assertEqual(sentinel.read_text(encoding="utf-8"), "keep me")
        markdown = (output / "analysis_summary.md").read_text(encoding="utf-8")
        self.assertIn("## T1 - TXT", markdown)
        self.assertNotIn("## T2 - PDF", markdown)

    def test_analysis_outputs_cannot_replace_input_images(self) -> None:
        stego = self.make_stego(".txt", b"protect the cover")
        collision_cover = self.root / "txt_comparison.png"
        collision_cover.write_bytes(self.cover.read_bytes())
        original_bytes = collision_cover.read_bytes()

        with self.assertRaisesRegex(SteganographyError, "replace an input image"):
            save_batch_analysis(
                collision_cover,
                [stego],
                self.root,
                create_zip=False,
                overwrite=True,
            )

        self.assertEqual(collision_cover.read_bytes(), original_bytes)

    def test_csv_escapes_formula_like_filenames_but_json_keeps_metadata(self) -> None:
        secret = self.root / "=formula.txt"
        secret.write_text("safe CSV export", encoding="utf-8")
        stego = self.root / "+stego.png"
        embed_file(self.cover, secret, stego)
        output = self.root / "analysis"

        save_batch_analysis(self.cover, [stego], output, create_zip=False)

        with (output / "results.csv").open(newline="", encoding="utf-8") as handle:
            row = next(csv.DictReader(handle))
        self.assertEqual(row["stego_filename"], "'+stego.png")
        self.assertEqual(row["embedded_filename"], "'=formula.txt")
        metrics_name = row["metrics_json"]
        metrics = json.loads((output / metrics_name).read_text(encoding="utf-8"))
        self.assertEqual(metrics["embedded_filename"], "=formula.txt")
        summary = json.loads((output / "summary.json").read_text(encoding="utf-8"))
        self.assertEqual(summary["tests"][0]["stego_filename"], "+stego.png")
        self.assertEqual(summary["tests"][0]["embedded_filename"], "=formula.txt")

    def test_long_labels_are_bounded(self) -> None:
        stego = self.make_stego(".txt", b"long label")
        long_stego = self.root / ("a" * 180 + ".png")
        long_stego.write_bytes(stego.read_bytes())
        output = self.root / "analysis"

        result = save_batch_analysis(self.cover, [long_stego], output, create_zip=False)

        self.assertLessEqual(len(result.items[0].label), MAX_LABEL_LENGTH)
        self.assertTrue(Path(result.items[0].figure_path).is_file())

    def test_mid_render_failure_keeps_existing_bundle_unchanged(self) -> None:
        txt = self.make_stego(".txt", b"existing")
        pdf = self.make_stego(".pdf", b"will fail")
        output = self.root / "analysis"
        save_batch_analysis(self.cover, [txt], output, create_zip=True)
        before = {path.name: path.read_bytes() for path in output.iterdir() if path.is_file()}
        zip_before = (self.root / "analysis.zip").read_bytes()
        calls = 0

        def fail_on_second(*args, **kwargs):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise OSError("simulated renderer failure")
            return real_save_comparison_figure(*args, **kwargs)

        with patch("stegtool.batch.save_comparison_figure", side_effect=fail_on_second):
            with self.assertRaisesRegex(OSError, "simulated renderer failure"):
                save_batch_analysis(
                    self.cover,
                    [txt, pdf],
                    output,
                    create_zip=True,
                    overwrite=True,
                )

        after = {path.name: path.read_bytes() for path in output.iterdir() if path.is_file()}
        self.assertEqual(after, before)
        self.assertEqual((self.root / "analysis.zip").read_bytes(), zip_before)

    def test_publication_failure_rolls_back_existing_bundle(self) -> None:
        stego = self.make_stego(".txt", b"rollback")
        output = self.root / "analysis"
        save_batch_analysis(self.cover, [stego], output, create_zip=True)
        before = {path.name: path.read_bytes() for path in output.iterdir() if path.is_file()}
        zip_before = (self.root / "analysis.zip").read_bytes()
        real_replace = os.replace
        failed = False

        def fail_once_on_staged_summary(source, destination):
            nonlocal failed
            source_path = Path(source)
            if not failed and source_path.name == "summary.json" and ".batch-analysis-" in str(source_path):
                failed = True
                raise OSError("simulated publication failure")
            return real_replace(source, destination)

        with patch("stegtool.batch.os.replace", side_effect=fail_once_on_staged_summary):
            with self.assertRaisesRegex(OSError, "simulated publication failure"):
                save_batch_analysis(
                    self.cover,
                    [stego],
                    output,
                    create_zip=True,
                    overwrite=True,
                )

        after = {path.name: path.read_bytes() for path in output.iterdir() if path.is_file()}
        self.assertEqual(after, before)
        self.assertEqual((self.root / "analysis.zip").read_bytes(), zip_before)

    def test_invalid_inputs_do_not_create_outputs(self) -> None:
        ordinary_text = self.root / "not_an_image.png"
        ordinary_text.write_text("not a PNG", encoding="utf-8")
        output = self.root / "analysis"
        with self.assertRaises(SteganographyError):
            save_batch_analysis(self.cover, [ordinary_text], output)
        self.assertFalse(output.exists())

        with self.assertRaises(SteganographyError):
            save_batch_analysis(self.cover, [], output)
        self.assertFalse(output.exists())

    def test_markdown_generation_failure_does_not_publish_partial_outputs(self) -> None:
        stego = self.make_stego(".txt", b"report failure")
        output = self.root / "analysis"

        with patch(
            "stegtool.batch._write_analysis_summary",
            side_effect=OSError("simulated Markdown failure"),
        ):
            with self.assertRaisesRegex(OSError, "simulated Markdown failure"):
                save_batch_analysis(self.cover, [stego], output, create_zip=True)

        self.assertFalse(output.exists())
        self.assertFalse((self.root / "analysis.zip").exists())

    def test_zip_generation_failure_keeps_existing_bundle_unchanged(self) -> None:
        stego = self.make_stego(".txt", b"existing report")
        output = self.root / "analysis"
        save_batch_analysis(self.cover, [stego], output, create_zip=True)
        before = {path.name: path.read_bytes() for path in output.iterdir() if path.is_file()}
        zip_before = (self.root / "analysis.zip").read_bytes()

        with patch(
            "stegtool.batch._write_deterministic_zip",
            side_effect=OSError("simulated ZIP failure"),
        ):
            with self.assertRaisesRegex(OSError, "simulated ZIP failure"):
                save_batch_analysis(
                    self.cover,
                    [stego],
                    output,
                    create_zip=True,
                    overwrite=True,
                )

        after = {path.name: path.read_bytes() for path in output.iterdir() if path.is_file()}
        self.assertEqual(after, before)
        self.assertEqual((self.root / "analysis.zip").read_bytes(), zip_before)


if __name__ == "__main__":
    unittest.main()
