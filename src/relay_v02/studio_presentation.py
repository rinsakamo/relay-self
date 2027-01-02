"""Optional owner-supplied static artwork for the closed presentation view.

This is display configuration, not Soul, Understanding, Memory or a Body
capability. The browser never receives a filesystem path.
"""
import hashlib
import os
import re
import stat
import struct
import zlib
from dataclasses import dataclass, field
from pathlib import Path

from .state import require

_RENDERER_ORIGIN = re.compile(r"http://localhost:([1-9][0-9]{0,4})")

def _valid_renderer_origin(value):
    if value is None:
        return True
    match = _RENDERER_ORIGIN.fullmatch(value) if type(value) is str else None
    return match is not None and 1024 <= int(match[1]) <= 65535


_FILENAME = re.compile(r"[A-Za-z0-9_-]{1,64}\.png")
_MAX_BYTES = 4 * 1024 * 1024
_MAX_EDGE = 2048
_PNG = b"\x89PNG\r\n\x1a\n"


def _valid_name(value):
    return (type(value) is str and value == value.strip() and 1 <= len(value) <= 48
            and value.isprintable())


def _valid_png(raw):
    """Bounded, complete RGB/RGBA PNG, with no alternate trailing payload."""
    require(raw.startswith(_PNG) and 45 <= len(raw) <= _MAX_BYTES,
            "invalid Studio portrait PNG")
    offset, header, after_data = len(_PNG), False, False
    chunks = 0
    compressed = bytearray()
    extras = set()
    while offset + 12 <= len(raw):
        length = struct.unpack_from(">I", raw, offset)[0]
        kind = raw[offset + 4:offset + 8]
        chunks += 1
        require(chunks <= 1024 and kind.isalpha(),
                "unsupported Studio portrait PNG")
        end = offset + 12 + length
        require(end <= len(raw), "invalid Studio portrait PNG")
        contents = raw[offset + 8:end - 4]
        require(zlib.crc32(kind + contents) == struct.unpack_from(">I", raw, end - 4)[0],
                "invalid Studio portrait PNG")
        if not header:
            require(kind == b"IHDR" and length == 13, "invalid Studio portrait PNG")
            width, height, depth, color, compression, filtering, interlace = struct.unpack(
                ">IIBBBBB", contents,
            )
            require(1 <= width <= _MAX_EDGE and 1 <= height <= _MAX_EDGE
                    and depth == 8 and color in (2, 6)
                    and compression == filtering == interlace == 0,
                    "unsupported Studio portrait PNG")
            stride = width * (3 if color == 2 else 4) + 1
            header = True
        else:
            if kind not in (b"IDAT", b"IEND"):
                # A static view does not need arbitrary metadata, animation,
                # or secondary potentially compressed payloads (iCCP, zTXt,
                # iTXt). Accept only bounded image-display ancillary chunks.
                exact_lengths = {b"sRGB": 1, b"gAMA": 4, b"cHRM": 32, b"pHYs": 9,
                                 b"sBIT": 3 if color == 2 else 4, b"bKGD": 6}
                allowed = ((kind == b"PLTE" and 3 <= length <= 768 and length % 3 == 0)
                           or (kind == b"tRNS" and color == 2 and length == 6)
                           or kind in exact_lengths and length == exact_lengths[kind])
                require(allowed and not compressed and kind not in extras,
                        "unsupported Studio portrait PNG")
                extras.add(kind)
            if kind == b"IDAT":
                require(not after_data, "invalid Studio portrait PNG")
                compressed.extend(contents)
            elif compressed:
                after_data = True
            if kind == b"IEND":
                require(compressed and length == 0 and end == len(raw), "invalid Studio portrait PNG")
                try:
                    stream = zlib.decompressobj()
                    rows = stream.decompress(compressed, stride * height + 1)
                except zlib.error as error:
                    raise ValueError("invalid Studio portrait pixel data") from error
                require(len(rows) == stride * height and stream.eof and not stream.unused_data
                        and not stream.unconsumed_tail and all(value <= 4 for value in rows[::stride]),
                        "invalid Studio portrait pixel data")
                return
        offset = end
    raise ValueError("incomplete Studio portrait PNG")


@dataclass(frozen=True)
class StudioPresentation:
    """One explicit, generic owner-selected label and optional asset basename."""

    name: str = "Self"
    portrait: str | None = None
    renderer_origin: str | None = None

    def __post_init__(self):
        require(_valid_name(self.name), "invalid Studio presentation name")
        require(_valid_renderer_origin(self.renderer_origin), "invalid local renderer origin")
        require(self.portrait is None or (
            type(self.portrait) is str and _FILENAME.fullmatch(self.portrait) is not None
        ), "invalid Studio portrait basename")

    @classmethod
    def from_config(cls, data):
        require(type(data) is dict and data.keys() <= {"name", "portrait", "renderer_origin"},
                "invalid Studio presentation configuration")
        return cls(**data)

    def load(self, config: Path, root: Path):
        if self.portrait is None:
            return PresentationView(self.name, renderer_origin=self.renderer_origin)
        directory = config.resolve().parent / "studio-assets"
        root = root.resolve()
        require(not directory.is_symlink()
                and not (directory.is_relative_to(root) or root.is_relative_to(directory)),
                "Studio assets must be separate from the Self directory")
        # No arbitrary path parameter or filesystem route. Open only the
        # configured basename under the fixed sibling directory, without
        # following even a racing final symlink or blocking on a FIFO.
        dir_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            fd = os.open(self.portrait, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dir_fd)
            with os.fdopen(fd, "rb") as stream:
                info = os.fstat(stream.fileno())
                require(stat.S_ISREG(info.st_mode) and info.st_size <= _MAX_BYTES,
                        "invalid Studio portrait file")
                raw = stream.read(_MAX_BYTES + 1)
        finally:
            os.close(dir_fd)
        return PresentationView(self.name, raw, self.renderer_origin)


@dataclass(frozen=True)
class PresentationView:
    """Loaded once before Self startup; subsequent reads serve only these bytes."""

    name: str = "Self"
    portrait: bytes | None = None
    renderer_origin: str | None = None
    portrait_version: str | None = field(init=False, default=None)

    def __post_init__(self):
        require(_valid_name(self.name), "invalid Studio presentation name")
        require(_valid_renderer_origin(self.renderer_origin), "invalid local renderer origin")
        if self.portrait is not None:
            require(type(self.portrait) is bytes, "invalid Studio portrait bytes")
            _valid_png(self.portrait)
            object.__setattr__(self, "portrait_version", hashlib.sha256(self.portrait).hexdigest())
