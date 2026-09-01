from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from PIL import Image

from stegtool.analysis import compare_images
from stegtool.core import (
    HEADER,
    CapacityError,
    CorruptPayloadError,
    InvalidStegoImageError,
    SteganographyError,
    embed_file,
    extract_file,
    inspect_stego,
    max_payload_bytes,
)


class CoreSteganographyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self) -> None:
        self.temp.cleanup()

    def make_cover(self, *, mode: str = "RGB", size=(220, 180)) -> Path:
        path = self.root / f"cover_{mode}.png"
        color = (41, 98, 145, 173) if mode == "RGBA" else (41, 98, 145)
        Image.new(mode, size, color).save(path)
        return path

    def test_required_types_round_trip_exactly(self) -> None:
        cover = self.make_cover()
        payload = bytes(range(256)) * 2
        for suffix in (".txt", ".pdf", ".doc", ".png", ".jpg"):
            with self.subTest(suffix=suffix):
                secret = self.root / f"secret{suffix}"
                secret.write_bytes(payload)
                stego = self.root / f"stego_{suffix[1:]}.png"
                embed_file(cover, secret, stego)
                metadata = inspect_stego(stego)
                recovered = extract_file(stego, self.root / f"out_{suffix[1:]}")
                self.assertEqual(metadata.filename, secret.name)
                self.assertEqual(Path(recovered.output_path).read_bytes(), payload)

    def test_unicode_and_empty_secrets(self) -> None:
        cover = self.make_cover()
        for name, payload in (("rahsia_测试.JPG", b"unicode"), ("empty.txt", b"")):
            with self.subTest(name=name):
                secret = self.root / name
                secret.write_bytes(payload)
                stego = self.root / f"{name}.png"
                embed_file(cover, secret, stego)
                result = extract_file(stego, self.root / f"out_{len(payload)}")
                self.assertEqual(result.filename, name)
                self.assertEqual(Path(result.output_path).read_bytes(), payload)

    def test_capacity_and_output_validation(self) -> None:
        cover = self.make_cover(size=(32, 32))
        secret = self.root / "secret.txt"
        capacity = max_payload_bytes(cover, secret.name)
        secret.write_bytes(b"x" * capacity)
        embed_file(cover, secret, self.root / "exact.png")
        secret.write_bytes(b"x" * (capacity + 1))
        with self.assertRaises(CapacityError):
            embed_file(cover, secret, self.root / "too_large.png")
        with self.assertRaises(SteganographyError):
            embed_file(self.make_cover(), secret, self.root / "lossy.jpg")

    def test_capacity_accounts_for_utf8_filename_metadata(self) -> None:
        cover = self.make_cover(size=(32, 32))
        raw_capacity = (32 * 32 * 3) // 8
        ascii_name = "secret.txt"
        unicode_name = "rahsia_测试.txt"

        ascii_capacity = max_payload_bytes(cover, ascii_name)
        unicode_capacity = max_payload_bytes(cover, unicode_name)

        self.assertEqual(
            ascii_capacity,
            raw_capacity - HEADER.size - len(ascii_name.encode("utf-8")),
        )
        self.assertEqual(
            unicode_capacity,
            raw_capacity - HEADER.size - len(unicode_name.encode("utf-8")),
        )
        self.assertEqual(
            ascii_capacity - unicode_capacity,
            len(unicode_name.encode("utf-8")) - len(ascii_name.encode("utf-8")),
        )

    def test_rgba_alpha_and_pixel_invariants(self) -> None:
        cover = self.make_cover(mode="RGBA")
        secret = self.root / "secret.txt"
        secret.write_bytes(bytes(range(128)))
        stego = self.root / "rgba_stego.png"
        embed_file(cover, secret, stego)
        with Image.open(cover) as original, Image.open(stego) as encoded:
            self.assertEqual(original.getchannel("A").tobytes(), encoded.getchannel("A").tobytes())
            source = original.convert("RGB").tobytes()
            target = encoded.convert("RGB").tobytes()
        self.assertTrue(all(abs(a - b) <= 1 for a, b in zip(source, target)))
        metrics = compare_images(cover, stego)
        self.assertLessEqual(metrics.max_channel_difference, 1)

    def test_invalid_and_corrupted_stego_are_rejected(self) -> None:
        cover = self.make_cover()
        with self.assertRaises(InvalidStegoImageError):
            extract_file(cover, self.root / "ordinary")

        secret = self.root / "secret.txt"
        secret.write_bytes(b"integrity matters")
        stego = self.root / "valid.png"
        embed_file(cover, secret, stego)
        with Image.open(stego) as image:
            encoded = image.convert("RGB")
        raw = bytearray(encoded.tobytes())
        payload_bit = (HEADER.size + len(secret.name.encode("utf-8"))) * 8
        raw[payload_bit] ^= 1
        corrupt = self.root / "corrupt.png"
        Image.frombytes("RGB", encoded.size, bytes(raw)).save(corrupt)
        with self.assertRaises(CorruptPayloadError):
            extract_file(corrupt, self.root / "corrupt_output")


if __name__ == "__main__":
    unittest.main()
