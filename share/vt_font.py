"""Render Chinese on the dedicated Linux framebuffer VT without resizing it.

A Linux console has only 256 or 512 glyphs. Keep ASCII and the panel's symbols
and use spare slots for the left and right halves of the current labels. Linux
maps U+F000 + slot directly, so the console Unicode map never needs changing.
"""
import ctypes as ct
import fcntl
import hashlib
import struct
from contextlib import ExitStack

KDFONTOP, GIO_UNIMAP = 0x4B72, 0x4B66
GET, SET = 1, 0
PITCH = 32  # KDFONTOP uses 32 scanlines of storage even for shorter cells.


def _font(fd, op, width=32, height=32, count=512, data=None):
    buf = bytearray(count * ((width + 7) // 8) * PITCH) if data is None else bytearray(data)
    request = bytearray(struct.pack("@IIIIIP", op, 0, width, height, count,
                                    ct.addressof(ct.c_char.from_buffer(buf))))
    fcntl.ioctl(fd, KDFONTOP, request, True)
    _, _, width, height, count, _ = struct.unpack("@IIIIIP", request)
    if count not in (256, 512) or not (8 <= width <= 16 and 16 <= height <= 32):
        raise ValueError("unsupported VT font")
    return width, height, count, bytes(buf[:count * ((width + 7) // 8) * PITCH])


def _slots(fd, count):
    pairs = (ct.c_ushort * (2 * 4096))()
    request = bytearray(struct.pack("@HP", len(pairs) // 2, ct.addressof(pairs)))
    fcntl.ioctl(fd, GIO_UNIMAP, request, True)
    length, _ = struct.unpack("@HP", request)
    keep = set(range(32, 127))
    symbols = set(map(ord, "─│█░•·"))
    for code, slot in struct.iter_unpack("@HH", bytes(pairs)[:length * 4]):
        if 32 <= code <= 126 or code in symbols:
            keep.add(slot)
    return [n for n in reversed(range(count)) if n not in keep]


def _rasterize(chars, width, height):
    """Use the system Pango/Cairo libraries and installed fonts in memory only."""
    lib = ct.CDLL("libpangocairo-1.0.so.0")
    ptr, integer, real = ct.c_void_p, ct.c_int, ct.c_double

    def bind(name, result, *args):
        fn = getattr(lib, name)
        fn.restype, fn.argtypes = result, args
        return fn

    # CAIRO_FORMAT_A8, with the stride rounded up to a multiple of four.
    stride = (2 * width + 3) & ~3
    pixels = (ct.c_ubyte * (stride * height))()
    with ExitStack() as cleanup:
        surface = bind("cairo_image_surface_create_for_data", ptr, ptr, integer, integer, integer, integer)(
            pixels, 2, width * 2, height, stride)
        cleanup.callback(bind("cairo_surface_destroy", None, ptr), surface)
        cr = bind("cairo_create", ptr, ptr)(surface)
        cleanup.callback(bind("cairo_destroy", None, ptr), cr)
        layout = bind("pango_cairo_create_layout", ptr, ptr)(cr)
        cleanup.callback(bind("g_object_unref", None, ptr), layout)
        size = min(2 * width, height) - 2
        desc = bind("pango_font_description_from_string", ptr, ct.c_char_p)(
            f"Noto Sans CJK SC Medium {size}px".encode())
        cleanup.callback(bind("pango_font_description_free", None, ptr), desc)
        bind("pango_layout_set_font_description", None, ptr, ptr)(layout, desc)
        text = bind("pango_layout_set_text", None, ptr, ct.c_char_p, integer)
        missing = bind("pango_layout_get_unknown_glyphs_count", integer, ptr)
        bounds = bind("pango_layout_get_pixel_extents", None, ptr, ptr, ptr)
        move = bind("cairo_move_to", None, ptr, real, real)
        draw = bind("pango_cairo_show_layout", None, ptr, ptr)
        flush = bind("cairo_surface_flush", None, ptr)
        dirty = bind("cairo_surface_mark_dirty", None, ptr)
        result = {}
        for ch in chars:
            text(layout, ch.encode(), -1)
            if missing(layout):
                raise ValueError("no Chinese font")
            ink = (integer * 4)()
            bounds(layout, ink, None)
            x, y, w, h = ink
            move(cr, (2 * width - w) // 2 - x, (height - h) // 2 - y)
            ct.memset(pixels, 0, len(pixels))
            dirty(surface)
            draw(cr, layout)
            flush(surface)
            row_bytes = (width + 7) // 8
            halves = [bytearray(row_bytes * PITCH) for _ in range(2)]
            for row in range(height):
                for col in range(width * 2):
                    if pixels[row * stride + col] >= 100:
                        side, bit = divmod(col, width)
                        halves[side][row * row_bytes + bit // 8] |= 128 >> (bit % 8)
            if not any(halves[0]) and not any(halves[1]):
                raise ValueError("empty glyph")
            result[ch] = halves
        return result


def recover_font(fd, snapshot):
    record = snapshot.data["font"]
    width, height, count, data = _font(fd, GET)
    if ([width, height, count] == record["size"]
            and hashlib.sha256(data).hexdigest() in record["applied"]):
        original = bytes.fromhex(record["original"])
        if len(original) != len(data):
            raise ValueError("invalid font snapshot")
        _font(fd, SET, width, height, count, original)
    snapshot.save(font=None)


class PanelFont:
    def __init__(self, fd, snapshot=None):
        self.snapshot = snapshot
        self.fd = fd
        self.original = self.current = _font(fd, GET)
        self.slots = _slots(fd, self.original[2])
        self.mapping = {}

    def prepare(self, cells):
        chars = {row[x - 1][0] for row in cells for x, (ch, _) in enumerate(row) if not ch and x}
        if chars <= self.mapping.keys():
            return self.mapping
        if len(chars) * 2 > len(self.slots):
            raise ValueError("too many glyphs")
        width, height, count, original = self.original
        data = bytearray(original)
        glyphs = _rasterize(sorted(chars), width, height)
        slots = iter(self.slots)
        mapping = {}
        for ch, halves in glyphs.items():
            code = ""
            for half in halves:
                n = next(slots)
                data[n * len(half):(n + 1) * len(half)] = half
                code += chr(0xF000 + n)
            mapping[ch] = code
        if _font(self.fd, GET) != self.current:
            raise ValueError("VT font changed externally")
        if self.snapshot:
            # A crash may precede or follow SET. Accept either exact font.
            hashes = [hashlib.sha256(raw).hexdigest() for raw in (self.current[3], data)]
            self.snapshot.save(font=dict(size=[width, height, count], applied=hashes,
                                         original=original.hex()))
        self.current = _font(self.fd, SET, width, height, count, data)
        self.mapping = mapping
        return mapping

    def restore(self):
        if self.current != self.original and _font(self.fd, GET) == self.current:
            self.current = _font(self.fd, SET, *self.original)
            self.mapping.clear()
        if self.snapshot:
            self.snapshot.save(font=None)
