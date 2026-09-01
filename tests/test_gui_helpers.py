from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from PIL import Image

from stegtool.core import max_payload_bytes
from stegtool.gui import (
    CAPACITY_OK_COLOR,
    CAPACITY_OVERFLOW_COLOR,
    CAPACITY_OVERFLOW_MARKER_COLOR,
    CAPACITY_TRACK_COLOR,
    CapacityMeterState,
    HideInputState,
    _capacity_meter_state,
    _display_filename,
    _format_bytes,
    _validate_hide_inputs,
)


class GuiHelperTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.cover = self.root / "cover.png"
        Image.new("RGB", (32, 32), (41, 98, 145)).save(self.cover)

    def tearDown(self) -> None:
        self.temp.cleanup()

    def make_secret(self, name: str = "secret.txt", payload: bytes = b"secret") -> Path:
        path = self.root / name
        path.write_bytes(payload)
        return path

    def test_format_bytes_uses_expected_unit_boundaries(self) -> None:
        cases = (
            (0, "0 bytes"),
            (1023, "1023 bytes"),
            (1024, "1.00 KiB"),
            (1536, "1.50 KiB"),
            (1024 * 1024 - 1, "1024.00 KiB"),
            (1024 * 1024, "1.00 MiB"),
            (5 * 1024 * 1024 + 512 * 1024, "5.50 MiB"),
        )
        for value, expected in cases:
            with self.subTest(value=value):
                self.assertEqual(_format_bytes(value), expected)

    def test_display_filename_respects_bounds_and_keeps_real_basename_parts(self) -> None:
        short_path = self.root / "short.png"
        long_name = "very_long_private_analysis_filename_with_results.png"
        long_path = self.root / "nested folder" / long_name

        self.assertEqual(_display_filename(short_path), "short.png")
        self.assertEqual(_display_filename(long_path, max_characters=80), long_name)
        default_display = _display_filename(long_path)
        self.assertEqual(len(default_display), 48)
        self.assertEqual(default_display.count("…"), 1)
        self.assertTrue(default_display.endswith(".png"))
        for limit in (0, 1, 4, 5, 12, 20):
            with self.subTest(limit=limit):
                displayed = _display_filename(long_path, max_characters=limit)
                self.assertLessEqual(len(displayed), limit)
                self.assertNotIn(str(long_path.parent), displayed)
                if limit < 5:
                    self.assertEqual(displayed, long_name[:limit])
                else:
                    self.assertEqual(len(displayed), limit)
                    self.assertEqual(displayed.count("…"), 1)
                    self.assertTrue(displayed.startswith(long_name[:2]))
                    self.assertTrue(displayed.endswith(long_name[-2:]))

    def test_capacity_meter_state_is_neutral_when_inactive(self) -> None:
        for used_percent, overflow in ((0.0, False), (73.25, False), (150.0, True)):
            with self.subTest(used_percent=used_percent, overflow=overflow):
                self.assertEqual(
                    _capacity_meter_state(
                        used_percent,
                        active=False,
                        overflow=overflow,
                    ),
                    CapacityMeterState(0.0, CAPACITY_TRACK_COLOR, "", False),
                )

    def test_capacity_meter_state_clamps_active_usage_without_overflow(self) -> None:
        cases = (
            (-10.0, 0.0),
            (0.0, 0.0),
            (37.5, 37.5),
            (100.0, 100.0),
            (125.0, 100.0),
        )
        for used_percent, expected_fill in cases:
            with self.subTest(used_percent=used_percent):
                state = _capacity_meter_state(
                    used_percent,
                    active=True,
                    overflow=False,
                )
                self.assertEqual(state.fill_percent, expected_fill)
                self.assertEqual(state.fill_color, CAPACITY_OK_COLOR)
                self.assertEqual(state.label, "")
                self.assertFalse(state.overflow)

    def test_capacity_meter_state_shows_finite_overflow_percentage_and_colors(self) -> None:
        state = _capacity_meter_state(
            125.678,
            active=True,
            overflow=True,
        )

        self.assertEqual(
            state,
            CapacityMeterState(
                100.0,
                CAPACITY_OVERFLOW_COLOR,
                "OVER CAPACITY (+25.68%)",
                True,
            ),
        )
        self.assertNotEqual(CAPACITY_OVERFLOW_COLOR, CAPACITY_OK_COLOR)
        self.assertNotEqual(CAPACITY_OVERFLOW_MARKER_COLOR, CAPACITY_OVERFLOW_COLOR)
        self.assertNotEqual(CAPACITY_TRACK_COLOR, CAPACITY_OK_COLOR)

    def test_capacity_meter_state_handles_infinite_overflow_without_fake_percentage(self) -> None:
        state = _capacity_meter_state(
            float("inf"),
            active=True,
            overflow=True,
        )

        self.assertEqual(state.fill_percent, 100.0)
        self.assertEqual(state.fill_color, CAPACITY_OVERFLOW_COLOR)
        self.assertEqual(state.label, "OVER CAPACITY")
        self.assertTrue(state.overflow)

    def test_validate_hide_inputs_reports_missing_paths_in_sequence(self) -> None:
        no_cover = _validate_hide_inputs("", "", "")
        self.assertEqual(
            no_cover,
            HideInputState(False, "neutral", "Select a cover image to begin."),
        )

        no_secret = _validate_hide_inputs(str(self.cover), "", "")
        self.assertFalse(no_secret.ready)
        self.assertEqual(no_secret.level, "neutral")
        self.assertIn("choose a secret file", no_secret.message.lower())

        missing_secret = _validate_hide_inputs(
            str(self.cover),
            str(self.root / "missing.txt"),
            str(self.root / "stego.png"),
        )
        self.assertFalse(missing_secret.ready)
        self.assertEqual(missing_secret.level, "error")
        self.assertIn("Secret file not found", missing_secret.message)

        secret = self.make_secret()
        no_output = _validate_hide_inputs(str(self.cover), str(secret), "")
        self.assertFalse(no_output.ready)
        self.assertEqual(no_output.level, "error")
        self.assertIn("where to save", no_output.message)
        self.assertEqual(no_output.secret_bytes, secret.stat().st_size)
        self.assertIsNotNone(no_output.capacity_bytes)

    def test_validate_hide_inputs_rejects_unsupported_secret(self) -> None:
        secret = self.make_secret("secret.exe", b"MZ")

        state = _validate_hide_inputs(
            str(self.cover),
            str(secret),
            str(self.root / "stego.png"),
        )

        self.assertFalse(state.ready)
        self.assertEqual(state.level, "error")
        self.assertIn("Unsupported secret type", state.message)
        self.assertIn(".txt", state.message)

    def test_validate_hide_inputs_accepts_exact_capacity(self) -> None:
        secret = self.root / "secret.txt"
        capacity = max_payload_bytes(self.cover, secret.name)
        secret.write_bytes(b"x" * capacity)

        state = _validate_hide_inputs(
            str(self.cover),
            str(secret),
            str(self.root / "stego.png"),
        )

        self.assertTrue(state.ready)
        self.assertEqual(state.level, "success")
        self.assertEqual(state.capacity_bytes, capacity)
        self.assertEqual(state.secret_bytes, capacity)
        self.assertEqual(state.used_percent, 100.0)

    def test_validate_hide_inputs_rejects_one_byte_over_capacity(self) -> None:
        secret = self.root / "secret.txt"
        capacity = max_payload_bytes(self.cover, secret.name)
        secret.write_bytes(b"x" * (capacity + 1))

        state = _validate_hide_inputs(
            str(self.cover),
            str(secret),
            str(self.root / "stego.png"),
        )

        self.assertFalse(state.ready)
        self.assertEqual(state.level, "error")
        self.assertEqual(state.capacity_bytes, capacity)
        self.assertEqual(state.secret_bytes, capacity + 1)
        self.assertGreater(state.used_percent, 100.0)
        self.assertIn("too large by", state.message)

    def test_validate_hide_inputs_requires_png_output(self) -> None:
        secret = self.make_secret()

        state = _validate_hide_inputs(
            str(self.cover),
            str(secret),
            str(self.root / "stego.jpg"),
        )

        self.assertFalse(state.ready)
        self.assertEqual(state.level, "error")
        self.assertIn("must end with .png", state.message)

    def test_validate_hide_inputs_rejects_output_collisions(self) -> None:
        text_secret = self.make_secret()
        cover_collision = _validate_hide_inputs(
            str(self.cover),
            str(text_secret),
            str(self.cover),
        )

        image_secret = self.make_secret("secret.png", b"image payload")
        secret_collision = _validate_hide_inputs(
            str(self.cover),
            str(image_secret),
            str(image_secret),
        )

        for state in (cover_collision, secret_collision):
            with self.subTest(message=state.message):
                self.assertFalse(state.ready)
                self.assertEqual(state.level, "error")
                self.assertIn("different from the cover and secret files", state.message)

    def test_validate_hide_inputs_accepts_uppercase_extensions(self) -> None:
        secret = self.make_secret("SECRET.JPG", b"image payload")

        state = _validate_hide_inputs(
            str(self.cover),
            str(secret),
            str(self.root / "STEGO.PNG"),
        )

        self.assertTrue(state.ready)
        self.assertEqual(state.level, "success")

    def test_validate_hide_inputs_rejects_invalid_cover_image(self) -> None:
        invalid_cover = self.root / "invalid.png"
        invalid_cover.write_text("not an image", encoding="utf-8")
        secret = self.make_secret()

        state = _validate_hide_inputs(
            str(invalid_cover),
            str(secret),
            str(self.root / "stego.png"),
        )

        self.assertFalse(state.ready)
        self.assertEqual(state.level, "error")
        self.assertIn("Cannot open image", state.message)


if __name__ == "__main__":
    unittest.main()
