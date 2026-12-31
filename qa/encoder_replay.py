# SPDX-License-Identifier: GPL-3.0-or-later
"""Replay real RGB frames with Blender Python. Arguments: source root, output CSV.

Source layout: clean-WIDTHxHEIGHT/parallel/RRA_*/frame_*.png.
No GPU or Blender rendering is needed. Both paths encode to the same volume.
"""
import csv
import ctypes as ct
import hashlib
from pathlib import Path
import sys
import tempfile
import time
import zlib
import numpy as np

if 'bpy' in sys.modules:
    from bl_ext.user_default.rra_render import checkpoint as cp
else:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'addon'))
    import checkpoint as cp

dll = ct.CDLL(str(Path(cp.__file__).with_name('rra_fsr.dll')))
dll.sub_rgb.argtypes = [ct.c_void_p, ct.c_uint, ct.c_uint, ct.c_void_p]
dll.decode.argtypes = [ct.c_wchar_p, ct.c_uint, ct.c_uint, ct.c_void_p]
dll.deflate_rgb.argtypes = [ct.c_void_p, ct.c_uint, ct.c_void_p, ct.c_uint, ct.c_int]


def check(folder, pixels, use_dll, receipt):
    h, w = pixels.shape[:2]
    path = folder / ('native.png' if use_dll else 'fallback.png')
    calls = 0

    def encode(*args):
        nonlocal calls
        calls += 1
        return dll.deflate_rgb(*args)

    start = time.perf_counter()
    stamp = cp.encode_png(path, pixels, False, receipt, dll.sub_rgb, encode if use_dll else None)
    elapsed_ms = 1000 * (time.perf_counter() - start)
    verified = cp.png_digest(path, (w, h), False)
    assert verified and (verified == stamp if receipt else stamp is None)
    decoded = np.empty_like(pixels, order='C')
    assert dll.decode(str(path), w, h, decoded.ctypes.data) == 0
    assert np.array_equal(decoded[:, :, :3], pixels[:, :, :3])
    return elapsed_ms, path.stat().st_size, calls


def replay(base, csv_path):
    print('ZLIB', zlib.ZLIB_RUNTIME_VERSION)
    with tempfile.TemporaryDirectory(dir=csv_path.parent) as tmp, csv_path.open('x', newline='') as stream:
        folder = Path(tmp)
        writer = csv.writer(stream)
        writer.writerow(('size', 'frame', 'fallback_ms', 'native_ms', 'fallback_bytes',
                         'native_bytes', 'native_stripes', 'decoded_equal'))
        for w, h in ((1920,1080), (2560,1440), (3840,2160)):
            key = f'{w}x{h}'
            job, = (base / ('clean-' + key) / 'parallel').glob('RRA_*')
            files = sorted(job.glob('frame_*.png'))
            assert len(files) >= 2
            pixels = np.empty((h, w, 4), np.uint8)
            samples = []
            for i, src in enumerate(files):
                assert dll.decode(str(src), w, h, pixels.ctypes.data) == 0
                assert (pixels[:, :, 3] == 255).all()
                if not i:
                    for mode in (False, True):
                        check(folder, pixels, mode, True)
                pair = {mode: check(folder, pixels, mode, False) for mode in (i % 2, 1 - i % 2)}
                (old, a, _), (new, b, count) = pair[0], pair[1]
                writer.writerow((key, int(src.stem.split('_')[1]), round(old, 5), round(new, 5), a, b, count, 1))
                samples.append((old, new, b / a, count))
            print(key, len(samples), 'MEDIAN_MS_RATIO_STRIPES', np.median(samples, axis=0), flush=True)
        # Repeated flat stripes and very small images should stay on zlib.
        for w, h in ((1, 1), (213, 163), (1291, 941)):
            pixels = np.full((h, w, 4), 119, dtype=np.uint8)
            assert check(folder, pixels, True, True)[2] == 0
        # The worker must never publish partial data from a codec failure.
        # Uniform 8-bit noise normally selects zlib. A bounded random walk
        # produces Sub residuals with enough skew to select the native branch.
        steps = np.random.default_rng(79).integers(0, 16, (513, 721, 4), dtype=np.uint8)
        pixels = np.cumsum(steps, axis=1, dtype=np.uint8)
        for rgba in (False, True):
            target = folder / 'random.png'
            attempted = []
            def broken(*_):
                attempted.append(True)
                return -2
            try:
                stamp = cp.encode_png(target, pixels, rgba, True, dll.sub_rgb, broken)
            except RuntimeError:
                assert attempted and not cp.valid_png(target, (721, 513), rgba)
            else:
                raise AssertionError('native encoder failure went unnoticed')
    print('RRA_ENCODER_REPLAY_PASS')


if __name__ == '__main__':
    replay(*(Path(arg).resolve() for arg in sys.argv[-2:]))
