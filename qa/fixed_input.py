# SPDX-License-Identifier: GPL-3.0-or-later
"""Replay identical input through D3D11 with and without a worker and texture reuse."""
from concurrent.futures import ThreadPoolExecutor
import ctypes as ct
from pathlib import Path
import sys
import tempfile
import numpy as np
import bl_ext.user_default.rra_render as addon
from bl_ext.user_default.rra_render import checkpoint as cp

dll = ct.CDLL(str(Path(addon.__file__).with_name("rra_fsr.dll")))
dll.upscale.argtypes = [ct.c_wchar_p, ct.c_uint, ct.c_uint, ct.c_void_p,
                       ct.c_uint, ct.c_uint, ct.c_float, ct.c_int]
device = ct.create_unicode_buffer(128)
assert dll.init(device) == 0
print('D3D', device.value)
if '--software' in sys.argv:
    assert 'WARP' in device.value
else:
    assert 'AMD' in device.value


def process(path, target):
    pixels = np.empty((720, 1280, 4), np.uint8)
    assert dll.upscale(str(path), 853, 480, pixels.ctypes.data, 1280, 720, .35, 1) == 0
    stamp = cp.encode_png(target, pixels, receipt=True)
    assert cp.png_digest(target, (1280, 720), False) == stamp
    return stamp


try:
    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        target = base/'output.png'
        inputs = []
        rng = np.random.default_rng(83)
        for i in range(8):
            path = base/f'{i}.png'
            pixels = rng.integers(0, 256, (480, 853, 3), dtype=np.uint8)
            cp.encode_png(path, pixels)
            inputs.append(path)
        dll.texture_cache(0)
        reference = [process(p, target) for p in inputs]
        assert len(set(reference)) == 8 and dll.texture_hits() == 0
        dll.texture_cache(1)
        with ThreadPoolExecutor(max_workers=1) as pool:
            for order in (range(8), reversed(range(8))):
                for i in order:
                    assert pool.submit(process, inputs[i], target).result() == reference[i]
        assert dll.texture_hits() == 15
finally:
    dll.release_gpu()
print('RRA_FIXED_INPUT_PASS')
