# SPDX-License-Identifier: GPL-3.0-or-later
"""Private intermediate formats. Only accept Blender's packed RGBA TIFF layout."""
from struct import unpack_from


def intermediate(job, plain, fixed, async_scale):
    if not plain:
        return 'EXR' if job['precompose'] and job['mode'] != 'NATIVE' else 'PNG'
    if fixed and job['engine'] == 'BLENDER_EEVEE' and not job['compact']:
        return {'AUTO': 'TIFF_MAPPED', 'TGA': 'TGA_MAPPED', 'PNG': 'PNG'}[
            job.get('transfer', 'AUTO')]
    return 'PNG' if async_scale else 'TARGA_RAW'


def rgba_offset(data, w, h, *, straight=False):
    """Locate one contiguous, uncompressed, top-down 8-bit RGBA raster.

    Parse just the private little-endian classic TIFF produced by Blender.
    Check each strip before passing any pointer to Direct3D. Other layouts
    need an ordinary decoder and must never be treated as packed pixels.
    """
    def require(ok):
        if not ok:
            if straight:
                raise ValueError('合成 TIFF 不完整或透明度格式不匹配')
            raise ValueError('临时 TIFF 不完整或格式不兼容，可将中间图改为 TGA 后重试')

    size = len(data)
    require(1 <= w <= 8192 and 1 <= h <= 8192 and size >= 10 and data[:4] == b'II*\x00')
    start = unpack_from('<I', data, 4)[0]
    require(8 <= start <= size - 2)
    entries = unpack_from('<H', data, start)[0]
    end = start + 2 + 12 * entries
    require(entries <= 256 and end + 4 <= size and unpack_from('<I', data, end)[0] == 0)
    tags = {}
    for pos in range(start + 2, end, 12):
        tag, kind, count, value = unpack_from('<HHII', data, pos)
        require(tag not in tags)
        tags[tag] = kind, count, value, pos + 8

    def values(tag, count=1):
        require(tag in tags)
        kind, length, offset, inline = tags[tag]
        require(length == count and kind in (3, 4))
        width = 2 if kind == 3 else 4
        if count * width <= 4:
            offset = inline
        require(8 <= offset <= size - count * width)
        return unpack_from(f'<{count}{"H" if kind == 3 else "I"}', data, offset)

    for tag, expected in ((256, w), (257, h), (259, 1), (262, 2), (277, 4)):
        require(values(tag) == (expected,))
    for tag in (274, 284, 317):
        if tag in tags:
            require(values(tag) == (1,))
    require(values(258, 4) == (8,) * 4 and values(338) in ((1,), (2,)))
    if straight:
        require(values(338) == (2,))
    if 339 in tags:
        require(values(339, 4) == (1,) * 4)
    rows = values(278)[0]
    require(rows > 0)
    count = (h + rows - 1) // rows
    offsets, sizes = values(273, count), values(279, count)
    first = offsets[0]
    require(first >= 8 and first + 4 * w * h <= size)
    require(first >= end + 4 or first + 4 * w * h <= start)
    for i, (offset, length) in enumerate(zip(offsets, sizes)):
        require(offset == first + 4 * w * i * rows)
        require(length == 4 * w * min(rows, h - i * rows))
    return first
