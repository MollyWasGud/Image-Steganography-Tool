from __future__ import annotations

from pathlib import Path
import json
import tempfile
import unittest

from PIL import Image

from stegtool.analysis import (
    AnalysisResult,
    ChangedPixelBounds,
    _changed_pixel_mask,
    _prepare_difference_panel,
    build_explanations,
    changed_bounds_caption,
    compare_images,
    file_size_explanation,
    save_analysis_json,
    save_comparison_figure,
    visual_quality_explanation,
)


class AnalysisVisualTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self) -> None:
        self.temp.cleanup()

    def make_result(
        self,
        *,
        size_difference: int = 0,
        size_change_percent: float = 0.0,
        changed_pixels: int = 2,
        changed_pixels_percent: float = 0.04,
        max_channel_difference: int = 1,
        bounds: ChangedPixelBounds | None = ChangedPixelBounds(10, 7, 89, 7),
        cover_format: str | None = "PNG",
        stego_format: str | None = "PNG",
    ) -> AnalysisResult:
        return AnalysisResult(
            cover_path="cover.png",
            stego_path="stego.png",
            width=100,
            height=50,
            cover_file_bytes=10_000,
            stego_file_bytes=10_000 + size_difference,
            file_size_difference_bytes=size_difference,
            file_size_change_percent=size_change_percent,
            changed_pixels=changed_pixels,
            changed_pixels_percent=changed_pixels_percent,
            changed_channels=3 if changed_pixels else 0,
            changed_channels_percent=0.02 if changed_pixels else 0.0,
            mse=0.0002 if changed_pixels else 0.0,
            psnr_db=85.0 if changed_pixels else None,
            max_channel_difference=max_channel_difference,
            changed_pixel_bounds=bounds,
            cover_format=cover_format,
            stego_format=stego_format,
        )

    def test_sparse_changes_become_one_binary_white_mask(self) -> None:
        cover = Image.new("RGB", (100, 50), (100, 100, 100))
        stego = cover.copy()
        stego.putpixel((10, 7), (100, 100, 101))
        stego.putpixel((89, 7), (101, 101, 100))

        mask = _changed_pixel_mask(cover, stego)
        preview, caption, note = _prepare_difference_panel(mask, (496, 225))

        self.assertEqual(mask.mode, "L")
        self.assertEqual(mask.getbbox(), (10, 7, 90, 8))
        histogram = mask.histogram()
        self.assertEqual({index for index, count in enumerate(histogram) if count}, {0, 255})
        self.assertEqual(histogram[255], 2)
        self.assertEqual(preview.size, (496, 225))
        preview_colors = {color for _, color in preview.getcolors(maxcolors=256) or []}
        self.assertTrue(preview_colors.issubset({(0, 0, 0), (255, 255, 255)}))
        self.assertEqual(caption, "Changed-pixel bounds: x 10-89, y 7-7")
        self.assertEqual(
            note,
            "White = changed | cropped, zoomed, and stretched | not to scale",
        )

    def test_dense_top_band_remains_visible_after_resize(self) -> None:
        cover = Image.new("RGB", (100, 100), (80, 90, 100))
        stego = cover.copy()
        for y in range(40):
            for x in range(100):
                stego.putpixel((x, y), (81, 91, 101))

        mask = _changed_pixel_mask(cover, stego)
        preview, caption, note = _prepare_difference_panel(mask, (496, 225))

        self.assertEqual(mask.getbbox(), (0, 0, 100, 40))
        self.assertEqual(mask.histogram()[255], 4_000)
        preview_colors = {color for _, color in preview.getcolors(maxcolors=256) or []}
        self.assertIn((255, 255, 255), preview_colors)
        self.assertIn((0, 0, 0), preview_colors)
        self.assertEqual(caption, "Changed-pixel bounds: x 0-99, y 0-39")
        self.assertIn("not to scale", note)
        self.assertNotIn("affected", caption + note)

    def test_identical_images_show_black_panel_and_explicit_message(self) -> None:
        image = Image.new("RGB", (40, 30), (10, 20, 30))

        mask = _changed_pixel_mask(image, image.copy())
        preview, caption, note = _prepare_difference_panel(mask, (496, 225))

        self.assertIsNone(mask.getbbox())
        self.assertEqual(preview.getbbox(), None)
        self.assertEqual(caption, "Changed-pixel mask: full image")
        self.assertEqual(note, "No RGB differences detected")

    def test_visual_change_does_not_alter_metrics_or_output_dimensions(self) -> None:
        cover_path = self.root / "cover.png"
        stego_path = self.root / "stego.png"
        output_path = self.root / "comparison.png"
        cover = Image.new("RGB", (100, 50), (100, 100, 100))
        stego = cover.copy()
        stego.putpixel((10, 7), (100, 100, 101))
        stego.putpixel((89, 7), (101, 101, 100))
        cover.save(cover_path)
        stego.save(stego_path)

        expected = compare_images(cover_path, stego_path)
        returned = save_comparison_figure(cover_path, stego_path, output_path)

        self.assertEqual(returned, expected)
        self.assertEqual(returned.changed_pixels, 2)
        self.assertEqual(returned.changed_channels, 3)
        self.assertAlmostEqual(returned.mse, 0.0002)
        self.assertEqual(returned.cover_format, "PNG")
        self.assertEqual(returned.stego_format, "PNG")
        self.assertEqual(
            returned.changed_pixel_bounds,
            ChangedPixelBounds(left=10, top=7, right=89, bottom=7),
        )
        with Image.open(output_path) as result_image:
            self.assertEqual(result_image.size, (1800, 1150))

    def test_sparse_dense_and_identical_analysis_bounds(self) -> None:
        cases = (
            (
                "sparse",
                (100, 50),
                ((10, 7), (89, 7)),
                ChangedPixelBounds(10, 7, 89, 7),
                "Changed-pixel bounds: x 10-89, y 7-7",
            ),
            (
                "dense",
                (100, 100),
                tuple((x, y) for y in range(40) for x in range(100)),
                ChangedPixelBounds(0, 0, 99, 39),
                "Changed-pixel bounds: x 0-99, y 0-39",
            ),
            (
                "identical",
                (40, 30),
                (),
                None,
                "No RGB differences detected",
            ),
        )
        for name, size, changed_coordinates, expected_bounds, expected_caption in cases:
            with self.subTest(name=name):
                cover = Image.new("RGB", size, (80, 90, 100))
                stego = cover.copy()
                for coordinate in changed_coordinates:
                    stego.putpixel(coordinate, (81, 91, 101))
                cover_path = self.root / f"{name}_cover.png"
                stego_path = self.root / f"{name}_stego.png"
                cover.save(cover_path)
                stego.save(stego_path)

                result = compare_images(cover_path, stego_path)

                self.assertEqual(result.changed_pixel_bounds, expected_bounds)
                self.assertEqual(changed_bounds_caption(result), expected_caption)
                if expected_bounds is not None:
                    self.assertEqual(
                        expected_bounds.to_pillow_bbox(),
                        (
                            expected_bounds.left,
                            expected_bounds.top,
                            expected_bounds.right + 1,
                            expected_bounds.bottom + 1,
                        ),
                    )

    def test_analysis_json_serializes_bounds_and_infinite_psnr(self) -> None:
        changed = self.make_result()
        identical = self.make_result(
            changed_pixels=0,
            changed_pixels_percent=0.0,
            max_channel_difference=0,
            bounds=None,
        )

        changed_path = save_analysis_json(changed, self.root / "changed.json")
        identical_path = save_analysis_json(identical, self.root / "identical.json")
        changed_json = json.loads(changed_path.read_text(encoding="utf-8"))
        identical_json = json.loads(identical_path.read_text(encoding="utf-8"))

        self.assertEqual(
            changed_json["changed_pixel_bounds"],
            {"left": 10, "top": 7, "right": 89, "bottom": 7},
        )
        self.assertEqual(changed_json["psnr_db"], 85.0)
        self.assertEqual(changed_json["cover_format"], "PNG")
        self.assertEqual(changed_json["stego_format"], "PNG")
        self.assertIsNone(identical_json["changed_pixel_bounds"])
        self.assertEqual(identical_json["psnr_db"], "infinite")
        self.assertEqual(identical_json["cover_format"], "PNG")
        self.assertEqual(identical_json["stego_format"], "PNG")

    def test_visual_explanation_distinguishes_sequential_and_generic_analysis(self) -> None:
        result = self.make_result(changed_pixels_percent=0.04)

        sequential = visual_quality_explanation(result, sequential_embedding=True)
        generic = visual_quality_explanation(result, sequential_embedding=False)

        self.assertIn("rows 7-7 of 50 (zero-based)", sequential)
        self.assertIn("A valid tool header was detected", sequential)
        self.assertIn("writes payload bits sequentially from the top", sequential)
        self.assertNotIn("Changed-pixel bounds", sequential)
        self.assertIn("changed-pixel bounds: x 10-89, y 7-7", generic)
        self.assertNotIn("valid tool header", generic)
        self.assertNotIn("payload bits sequentially", generic)
        self.assertIn("not shown to scale", sequential)
        self.assertIn("not shown to scale", generic)

    def test_shared_explanation_builder_applies_the_sequential_evidence_gate(self) -> None:
        result = self.make_result(bounds=ChangedPixelBounds(0, 0, 89, 1))

        sequential = build_explanations(result, tool_header_detected=True)
        generic = build_explanations(result, tool_header_detected=False)
        unsafe = build_explanations(
            self.make_result(
                max_channel_difference=12,
                bounds=ChangedPixelBounds(0, 0, 89, 1),
            ),
            tool_header_detected=True,
        )

        self.assertEqual(
            sequential.changed_bounds,
            "Changed-pixel bounds: x 0-89, y 0-1",
        )
        self.assertIn("A valid tool header was detected", sequential.visual_quality)
        self.assertIn("writes payload bits sequentially from the top", sequential.visual_quality)
        self.assertNotIn("valid tool header", generic.visual_quality)
        self.assertNotIn("payload bits sequentially", generic.visual_quality)
        self.assertNotIn("valid tool header", unsafe.visual_quality)
        self.assertIn("Visible differences may be possible", unsafe.visual_quality)
        self.assertEqual(sequential.file_size, file_size_explanation(result))

    def test_visual_explanation_handles_identical_and_non_lsb_changes(self) -> None:
        identical = self.make_result(
            changed_pixels=0,
            changed_pixels_percent=0.0,
            max_channel_difference=0,
            bounds=None,
        )
        generic_change = self.make_result(max_channel_difference=12)

        identical_text = visual_quality_explanation(identical)
        generic_text = visual_quality_explanation(generic_change)

        self.assertIn("identical across the analyzed RGB channels", identical_text)
        self.assertNotIn("pixel-for-pixel identical", identical_text)
        self.assertIn("MSE is 0", identical_text)
        self.assertIn("PSNR is infinite", identical_text)
        self.assertIn("Visible differences may be possible", generic_text)
        self.assertIn("up to 12 intensity levels", generic_text)
        self.assertNotIn("sequential embedding", generic_text)

    def test_file_size_explanation_covers_positive_negative_and_zero_changes(self) -> None:
        larger = file_size_explanation(
            self.make_result(size_difference=1_234, size_change_percent=12.34)
        )
        smaller = file_size_explanation(
            self.make_result(size_difference=-500, size_change_percent=-5.0)
        )
        unchanged = file_size_explanation(self.make_result())

        self.assertTrue(larger.startswith("The stego file is 1,234 bytes larger (+12.34%)."))
        self.assertTrue(smaller.startswith("The stego file is 500 bytes smaller (-5.00%)."))
        self.assertTrue(
            unchanged.startswith("The cover and stego files have the same stored file size.")
        )
        for explanation in (larger, smaller, unchanged):
            with self.subTest(explanation=explanation):
                self.assertIn("Image dimensions remain 100 x 50", explanation)
                self.assertIn("Both files are PNG images", explanation)
                self.assertIn("lossless PNG compressibility", explanation)
                self.assertIn("not the secret-file size", explanation)

    def test_file_size_explanation_uses_actual_image_formats(self) -> None:
        png_to_png = file_size_explanation(
            self.make_result(cover_format="PNG", stego_format="PNG")
        )
        jpeg_to_png = file_size_explanation(
            self.make_result(cover_format="JPEG", stego_format="PNG")
        )
        non_png_pair = file_size_explanation(
            self.make_result(cover_format="BMP", stego_format="JPEG")
        )

        self.assertIn("Both files are PNG images", png_to_png)
        self.assertIn("LSB changes can alter lossless PNG compressibility", png_to_png)
        self.assertNotIn("format conversion", png_to_png)

        self.assertIn("The JPEG cover is being compared with a PNG stego file", jpeg_to_png)
        self.assertIn("format conversion and PNG compressibility", jpeg_to_png)

        self.assertIn("The compared formats are BMP and JPEG", non_png_pair)
        self.assertIn("image encoding settings", non_png_pair)
        self.assertIn("pixel-data compressibility", non_png_pair)


if __name__ == "__main__":
    unittest.main()
