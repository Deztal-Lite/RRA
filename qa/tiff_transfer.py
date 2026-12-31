# SPDX-License-Identifier: GPL-3.0-or-later
"""Validate private TIFF staging. Add --timing with examples/Motion.blend for medians."""
import ctypes as ct
import itertools
import json
import mmap
import os
from pathlib import Path
import statistics
import struct
import sys
import tempfile
import time

import bpy
import numpy as np
import bl_ext.user_default.rra_render as addon
from bl_ext.user_default.rra_render import staging


dll = ct.CDLL(str(Path(addon.__file__).with_name('rra_fsr.dll')))
dll.decode.argtypes = [ct.c_wchar_p, ct.c_uint, ct.c_uint, ct.c_void_p]
dll.upscale.argtypes = [ct.c_wchar_p, ct.c_uint, ct.c_uint, ct.c_void_p,
                        ct.c_uint, ct.c_uint, ct.c_float, ct.c_int]
dll.upscale_packed.argtypes = dll.upscale_mapped.argtypes = [
    ct.c_void_p, ct.c_size_t, *dll.upscale.argtypes[1:]]
scene = bpy.context.scene
formats = {'PNG': ('PNG', '.png'), 'TGA': ('TARGA_RAW', '.tga'), 'TIFF': ('TIFF', '.tif')}


def transfer(root, img, kind, w, h, out):
    cfg = scene.render.image_settings
    cfg.file_format, suffix = formats[kind]
    cfg.color_mode = 'RGBA'
    cfg.color_depth = '8'
    cfg.compression = 10
    if kind == 'TIFF':
        cfg.tiff_codec = 'NONE'
    path = root / ('input' + suffix)
    args = (w, h, out.ctypes.data, out.shape[1], out.shape[0], .2, 1)
    start = time.perf_counter()
    if kind != 'PNG':
        os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_SHORT_LIVED))
    img.save_render(str(path), scene=scene)
    saved = time.perf_counter()
    if kind == 'PNG':
        rc = dll.upscale(str(path), *args)
    else:
        with path.open('rb') as file, mmap.mmap(file.fileno(), 0, access=mmap.ACCESS_READ) as data:
            base = np.frombuffer(data, np.uint8).ctypes.data
            if kind == 'TIFF':
                offset = staging.rgba_offset(data, w, h)
                rc = dll.upscale_packed(base + offset, w*h*4, *args)
            else:
                rc = dll.upscale_mapped(base, len(data), *args)
    end = time.perf_counter()
    assert rc == 0, (kind, w, h, rc)
    return path, (1000*(saved-start), 1000*(end-saved), path.stat().st_size)


def malformed(data, w, h, start):
    def reject(buf, width=w, height=h):
        try:
            staging.rgba_offset(buf, width, height)
        except ValueError:
            return
        raise AssertionError(('accepted invalid TIFF', w, h, len(buf)))

    reject(data, w+1)
    reject(data, w, h+1)
    for end in (0, 7, 11, start + w*h*4 - 1):
        reject(data[:end])
    reject(b'BAD!' + data[4:])
    reject(data[:4] + b'\xff'*4 + data[8:])
    # Change tags in the actual Blender file. Exercise inline single-strip
    # fields as well as arrays pointing at multiple strips.
    directory, = struct.unpack_from('<I', data, 4)
    count, = struct.unpack_from('<H', data, directory)
    for i in range(count):
        pos = directory + 2 + 12*i
        tag, fmt, n, value = struct.unpack_from('<HHII', data, pos)
        if tag not in (258, 259, 273, 274, 277, 279, 284):
            continue
        buf = bytearray(data)
        where = pos + 8 if n * (2 if fmt == 3 else 4) <= 4 else value
        # Invalidate one field without changing the file length.
        struct.pack_into('<H' if fmt == 3 else '<I', buf, where, 0)
        reject(bytes(buf))


def validate(root, w, h):
    img = bpy.data.images.new('Source', width=w, height=h, alpha=True, float_buffer=True)
    source = np.random.default_rng(w + h).uniform(0, 4, (h, w, 4)).astype('f')
    source[:, :, 3] = 1
    img.pixels.foreach_set(source.ravel())
    img.update()
    out = np.empty((h*2, w*2, 4), np.uint8)
    decoded = np.empty((h, w, 4), np.uint8)
    dll.texture_cache(1)
    try:
        for kind in ('PNG', 'TGA', 'TIFF', 'TIFF'):
            path, _ = transfer(root, img, kind, w, h, out)
            if kind == 'PNG':
                reference = out.copy()
                assert dll.decode(str(path), w, h, decoded.ctypes.data) == 0
            else:
                assert np.array_equal(out, reference), (kind, w, h)
            if kind == 'TIFF':
                data = path.read_bytes()
                offset = staging.rgba_offset(data, w, h)
                assert data[offset:offset+w*h*4] == decoded.tobytes()
            path.unlink()
        assert dll.texture_hits() >= 1
        malformed(data, w, h, offset)
        args = (w, h, out.ctypes.data, w*2, h*2, .2, 1)
        for size in (0, decoded.nbytes - 1, decoded.nbytes + 1):
            assert dll.upscale_packed(decoded.ctypes.data, size, *args) == -6
        decoded[-1, -1, 3] = 254
        assert dll.upscale_packed(decoded.ctypes.data, decoded.nbytes, *args) == -5
    finally:
        bpy.data.images.remove(img)
        dll.texture_cache(0)


def timing(root, w, h, ow, oh):
    scene.render.engine = 'BLENDER_EEVEE'
    scene.render.resolution_percentage = 100
    scene.render.resolution_x, scene.render.resolution_y = w, h
    scene.render.use_compositing = scene.render.film_transparent = False
    assert 'FINISHED' in bpy.ops.render.render(write_still=False)
    img = bpy.data.images['Render Result']
    out = np.empty((oh, ow, 4), np.uint8)
    reference = None
    samples = {kind: [] for kind in formats}
    for order in itertools.permutations(formats):
        for kind in order:
            path, values = transfer(root, img, kind, w, h, out)
            samples[kind].append(values)
            if reference is None:
                reference = out.copy()
            assert np.array_equal(reference, out), (kind, w, h)
            path.unlink()
    medians = {key: list(map(statistics.median, zip(*rows[1:]))) for key, rows in samples.items()}
    print('TIFF_WRITE_MS_SCALE_MS_BYTES', w, h, json.dumps(medians), flush=True)


job = dict(engine='BLENDER_EEVEE', mode='BALANCED', compact=False, precompose=False)
for choice, expected in (('AUTO', 'TIFF_MAPPED'), ('TGA', 'TGA_MAPPED'), ('PNG', 'PNG')):
    job['transfer'] = choice
    for parallel in (True, False):
        assert staging.intermediate(job, True, True, parallel) == expected
        fallback = 'PNG' if parallel else 'TARGA_RAW'
        assert staging.intermediate(job, True, False, parallel) == fallback
        assert staging.intermediate(dict(job, compact=True), True, True, parallel) == fallback
        assert staging.intermediate(dict(job, engine='CYCLES'), True, True, parallel) == fallback
        assert staging.intermediate(job, False, True, parallel) == 'PNG'
        assert staging.intermediate(dict(job, precompose=True), False, True, parallel) == 'EXR'

adapter = ct.create_unicode_buffer(128)
assert dll.init(adapter) == 0
print('D3D', adapter.value)
try:
    with tempfile.TemporaryDirectory() as td:
        for dims in ((4, 4), (5, 383), (1019, 7), (173, 91), (641, 360)):
            validate(Path(td), *dims)
        if '--timing' in sys.argv:
            for dims in ((1280, 720, 1920, 1080), (1707, 960, 2560, 1440),
                         (2560, 1440, 3840, 2160)):
                timing(Path(td), *dims)
finally:
    dll.release_gpu()
print('RRA_TIFF_TRANSFER_PASS')
