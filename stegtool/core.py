"""Core least-significant-bit (LSB) file steganography operations.

The tool stores an exact copy of a supported secret file in the least
significant bit of each RGB channel.  A compact header records the original
filename, byte length and CRC32 checksum so extraction can validate integrity.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from pathlib import Path
import struct
import zlib

from PIL import Image, UnidentifiedImageError


MAGIC = b"ISTG"
VERSION = 1
HEADER = struct.Struct(">4sBHQI")
MAX_FILENAME_BYTES = 4096
ALLOWED_EXTENSIONS = {
    ".txt",
    ".pdf",
    ".doc",
    ".docx",
    ".png",
    ".jpg",
    ".jpeg",
}


class SteganographyError(Exception):
    """Base class for expected steganography errors."""


class CapacityError(SteganographyError):
    """Raised when the cover image cannot hold the requested payload."""


class InvalidStegoImageError(SteganographyError):
    """Raised when an image does not contain a valid tool payload."""


class CorruptPayloadError(SteganographyError):
    """Raised when extracted data fails its CRC32 integrity check."""


@dataclass(frozen=True)
class EmbedResult:
    cover_path: str
    secret_path: str
    output_path: str
    width: int
    height: int
    mode: str
    capacity_bytes: int
    secret_bytes: int
    metadata_bytes: int
    embedded_bytes: int
    used_capacity_percent: float
    crc32: str

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


@dataclass(frozen=True)
class ExtractResult:
    stego_path: str
    output_path: str
    filename: str
    secret_bytes: int
    crc32: str
    integrity_verified: bool

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


@dataclass(frozen=True)
class StegoMetadata:
    filename: str
    secret_bytes: int
    embedded_bytes: int
    crc32: str
    version: int

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


def _open_carrier(path: str | Path) -> Image.Image:
    try:
        with Image.open(path) as source:
            source.load()
            if source.mode in {"RGB", "RGBA"}:
                return source.copy()
            if "A" in source.getbands() or "transparency" in source.info:
                return source.convert("RGBA")
            return source.convert("RGB")
    except (FileNotFoundError, PermissionError, UnidentifiedImageError, OSError) as exc:
        raise SteganographyError(f"Cannot open image '{path}': {exc}") from exc


def _validate_secret(secret_path: Path) -> None:
    if not secret_path.is_file():
        raise SteganographyError(f"Secret file does not exist: {secret_path}")
    if secret_path.suffix.lower() not in ALLOWED_EXTENSIONS:
        supported = ", ".join(sorted(ALLOWED_EXTENSIONS))
        raise SteganographyError(
            f"Unsupported secret file type '{secret_path.suffix or '[none]'}'. "
            f"Supported types: {supported}"
        )


def _filename_bytes(secret_path: Path) -> bytes:
    name_bytes = secret_path.name.encode("utf-8")
    if not name_bytes or len(name_bytes) > MAX_FILENAME_BYTES:
        raise SteganographyError(
            f"Filename must encode to between 1 and {MAX_FILENAME_BYTES} UTF-8 bytes."
        )
    return name_bytes


def raw_capacity_bytes(image_path: str | Path) -> int:
    """Return total byte capacity before subtracting the metadata header."""
    image = _open_carrier(image_path)
    return (image.width * image.height * 3) // 8


def max_payload_bytes(image_path: str | Path, filename: str = "secret.bin") -> int:
    """Return the maximum payload size for a particular filename."""
    name_size = len(Path(filename).name.encode("utf-8"))
    return max(0, raw_capacity_bytes(image_path) - HEADER.size - name_size)


def _encode_package(filename: bytes, payload: bytes) -> tuple[bytes, int]:
    checksum = zlib.crc32(payload) & 0xFFFFFFFF
    header = HEADER.pack(MAGIC, VERSION, len(filename), len(payload), checksum)
    return header + filename + payload, checksum


def _carrier_index(bit_index: int, channels_per_pixel: int) -> int:
    """Map an RGB bit position to bytes, skipping alpha when present."""
    pixel_index, rgb_channel = divmod(bit_index, 3)
    return pixel_index * channels_per_pixel + rgb_channel


def _write_lsb(carrier: bytearray, package: bytes, channels_per_pixel: int) -> None:
    bit_index = 0
    for value in package:
        for shift in range(7, -1, -1):
            index = _carrier_index(bit_index, channels_per_pixel)
            carrier[index] = (carrier[index] & 0xFE) | ((value >> shift) & 1)
            bit_index += 1


def _read_lsb(
    carrier: bytes,
    byte_count: int,
    *,
    usable_bits: int,
    channels_per_pixel: int,
    start_bit: int = 0,
) -> bytes:
    end_bit = start_bit + byte_count * 8
    if byte_count < 0 or start_bit < 0 or end_bit > usable_bits:
        raise InvalidStegoImageError("The embedded length exceeds the image capacity.")

    result = bytearray(byte_count)
    cursor = start_bit
    for output_index in range(byte_count):
        value = 0
        for _ in range(8):
            index = _carrier_index(cursor, channels_per_pixel)
            value = (value << 1) | (carrier[index] & 1)
            cursor += 1
        result[output_index] = value
    return bytes(result)


def embed_file(
    cover_path: str | Path,
    secret_path: str | Path,
    output_path: str | Path,
) -> EmbedResult:
    """Hide one supported secret file in a cover image and save a PNG."""
    cover_path = Path(cover_path)
    secret_path = Path(secret_path)
    output_path = Path(output_path)

    _validate_secret(secret_path)
    if output_path.suffix.lower() != ".png":
        raise SteganographyError(
            "Stego output must use .png because lossy formats can destroy LSB data."
        )
    resolved_output = output_path.resolve()
    if resolved_output in {cover_path.resolve(), secret_path.resolve()}:
        raise SteganographyError("Output path must be different from the cover and secret files.")

    filename = _filename_bytes(secret_path)
    try:
        payload = secret_path.read_bytes()
    except (PermissionError, OSError) as exc:
        raise SteganographyError(f"Cannot read secret file '{secret_path}': {exc}") from exc

    package, checksum = _encode_package(filename, payload)
    cover = _open_carrier(cover_path)
    carrier = bytearray(cover.tobytes())
    channels_per_pixel = len(cover.getbands())
    usable_bits = cover.width * cover.height * 3
    required_bits = len(package) * 8
    if required_bits > usable_bits:
        available = usable_bits // 8 - HEADER.size - len(filename)
        raise CapacityError(
            f"Secret needs {len(payload):,} bytes, but this cover can hold only "
            f"{max(0, available):,} bytes for '{secret_path.name}'."
        )

    _write_lsb(carrier, package, channels_per_pixel)
    stego = Image.frombytes(cover.mode, cover.size, bytes(carrier))
    try:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        stego.save(output_path, format="PNG", optimize=False, compress_level=6)
    except (PermissionError, OSError) as exc:
        raise SteganographyError(f"Cannot save stego image '{output_path}': {exc}") from exc

    capacity = usable_bits // 8
    return EmbedResult(
        cover_path=str(cover_path.resolve()),
        secret_path=str(secret_path.resolve()),
        output_path=str(output_path.resolve()),
        width=cover.width,
        height=cover.height,
        mode=cover.mode,
        capacity_bytes=capacity,
        secret_bytes=len(payload),
        metadata_bytes=HEADER.size + len(filename),
        embedded_bytes=len(package),
        used_capacity_percent=(len(package) / capacity * 100) if capacity else 0.0,
        crc32=f"{checksum:08X}",
    )


def _decode_metadata(
    carrier: bytes,
    *,
    usable_bits: int,
    channels_per_pixel: int,
) -> tuple[StegoMetadata, int, int]:
    if usable_bits < HEADER.size * 8:
        raise InvalidStegoImageError("Image is too small to contain a valid header.")

    raw_header = _read_lsb(
        carrier,
        HEADER.size,
        usable_bits=usable_bits,
        channels_per_pixel=channels_per_pixel,
    )
    magic, version, name_length, payload_length, expected_crc = HEADER.unpack(raw_header)
    if magic != MAGIC:
        raise InvalidStegoImageError(
            "No Image Steganography Tool payload was found in this image."
        )
    if version != VERSION:
        raise InvalidStegoImageError(
            f"Unsupported payload version {version}; expected version {VERSION}."
        )
    if not 1 <= name_length <= MAX_FILENAME_BYTES:
        raise InvalidStegoImageError("The embedded filename length is invalid.")

    embedded_size = HEADER.size + name_length + payload_length
    if embedded_size * 8 > usable_bits:
        raise InvalidStegoImageError("The embedded payload length exceeds the image capacity.")

    raw_name = _read_lsb(
        carrier,
        name_length,
        usable_bits=usable_bits,
        channels_per_pixel=channels_per_pixel,
        start_bit=HEADER.size * 8,
    )
    try:
        decoded_name = raw_name.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise InvalidStegoImageError("The embedded filename is not valid UTF-8.") from exc

    safe_name = Path(decoded_name).name
    if (
        not safe_name
        or safe_name in {".", ".."}
        or safe_name != decoded_name
        or "/" in decoded_name
        or "\\" in decoded_name
        or any(ord(character) < 32 for character in decoded_name)
    ):
        raise InvalidStegoImageError("The embedded filename is unsafe.")
    if Path(safe_name).suffix.lower() not in ALLOWED_EXTENSIONS:
        raise InvalidStegoImageError("The embedded filename has an unsupported extension.")

    metadata = StegoMetadata(
        filename=safe_name,
        secret_bytes=payload_length,
        embedded_bytes=embedded_size,
        crc32=f"{expected_crc:08X}",
        version=version,
    )
    payload_start = (HEADER.size + name_length) * 8
    return metadata, payload_start, expected_crc


def inspect_stego(stego_path: str | Path) -> StegoMetadata:
    """Read embedded metadata without writing the hidden file."""
    stego = _open_carrier(stego_path)
    metadata, _, _ = _decode_metadata(
        stego.tobytes(),
        usable_bits=stego.width * stego.height * 3,
        channels_per_pixel=len(stego.getbands()),
    )
    return metadata


def extract_file(
    stego_path: str | Path,
    output_directory: str | Path,
    *,
    overwrite: bool = False,
) -> ExtractResult:
    """Recover and CRC-verify a hidden file from a stego image."""
    stego_path = Path(stego_path)
    output_directory = Path(output_directory)
    stego = _open_carrier(stego_path)
    carrier = stego.tobytes()
    usable_bits = stego.width * stego.height * 3
    channels_per_pixel = len(stego.getbands())
    metadata, payload_start, expected_crc = _decode_metadata(
        carrier,
        usable_bits=usable_bits,
        channels_per_pixel=channels_per_pixel,
    )
    payload = _read_lsb(
        carrier,
        metadata.secret_bytes,
        usable_bits=usable_bits,
        channels_per_pixel=channels_per_pixel,
        start_bit=payload_start,
    )
    actual_crc = zlib.crc32(payload) & 0xFFFFFFFF
    if actual_crc != expected_crc:
        raise CorruptPayloadError(
            f"CRC32 mismatch: expected {expected_crc:08X}, got {actual_crc:08X}."
        )

    output_path = output_directory / metadata.filename
    if output_path.exists() and not overwrite:
        raise FileExistsError(
            f"Output file already exists: {output_path}. Enable overwrite to replace it."
        )
    try:
        output_directory.mkdir(parents=True, exist_ok=True)
        output_path.write_bytes(payload)
    except (PermissionError, OSError) as exc:
        raise SteganographyError(f"Cannot write extracted file '{output_path}': {exc}") from exc

    return ExtractResult(
        stego_path=str(stego_path.resolve()),
        output_path=str(output_path.resolve()),
        filename=metadata.filename,
        secret_bytes=len(payload),
        crc32=f"{actual_crc:08X}",
        integrity_verified=True,
    )
