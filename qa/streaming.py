# SPDX-License-Identifier: GPL-3.0-or-later
"""Run with Blender's Python (NumPy) or with the installed extension in Blender."""
import hashlib
import io
import itertools
from pathlib import Path
import struct
import sys
import tempfile
from unittest.mock import patch
import zlib
import numpy as np

if 'bpy' in sys.modules:
    from bl_ext.user_default.rra_render import checkpoint as cp, schedule
else:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'addon'))
    import checkpoint as cp
    import schedule


def chunk(key, data):
    return struct.pack('>I', len(data)) + key + data + struct.pack('>I', zlib.crc32(key+data))


class Once(io.BytesIO):
    def seek(self, *args):
        raise AssertionError("rescan")

    def read(self, n=-1):
        assert 0 < n <= 65536
        return super().read(n)


def verify_png(base):
    path = base/'frame_000001.png'
    rng = np.random.default_rng(777)
    for w, h in [(1, 1), (8192, 19), (1001, 533), (63, 8192)]:
        for alpha in (False, True):
            pixels = rng.integers(0, 256, (h, w, 4), dtype=np.uint8)[::-1]
            stamp = cp.encode_png(path, pixels, alpha, True)
            data = path.read_bytes()
            assert stamp == hashlib.sha256(data).hexdigest().encode()
            with patch.object(Path, 'open', return_value=Once(data)) as opened:
                assert cp.png_digest(path, (w, h), alpha) == stamp
                opened.assert_called_once_with('rb')
            assert not cp.valid_png(path, (w+1, h), alpha)
            assert not cp.valid_png(path, (w, h), not alpha)
            pos, parts = 8, []
            while pos < len(data):
                n, key = struct.unpack_from('>I4s', data, pos)
                if key == b'IDAT':
                    parts.append(data[pos+8:pos+8+n])
                pos += n+12
            if w*h > 200000:
                assert len(parts) > 1 and max(map(len, parts)) < 2*cp.STRIPE
            ch = 4 if alpha else 3
            raw = np.frombuffer(zlib.decompress(b''.join(parts)), np.uint8).reshape(h, -1)
            assert (raw[:, 0] == 1).all()
            actual = np.cumsum(raw[:, 1:].reshape(h, w, ch), axis=1, dtype=np.uint8)
            assert np.array_equal(actual, pixels[:, :, :ch])

    header = cp.SIGNATURE + chunk(b'IHDR', cp.ihdr((1, 1), True))
    stream = zlib.compress(b'\0'*5)
    valid = header + chunk(b'IDAT', stream) + cp.END
    for bad in [valid[:n] for n in range(len(valid))] + [
            valid+b'x', valid[:31]+b'xx'+valid[33:], valid[:-13]+b'x'+cp.END,
            header+chunk(b'IDAT', stream[:2])+chunk(b'tEXt', b't')+chunk(b'IDAT', stream[2:])+cp.END,
            header+chunk(b'IHDR', cp.ihdr((1, 1), True))+chunk(b'IDAT', stream)+cp.END,
            header+chunk(b'IDAT', stream)+chunk(b'IEND', b'x'),
            *[header+chunk(b'IDAT', part)+cp.END for part in (
                b'invalid', stream[:-1], stream+stream, zlib.compress(b'\0'*4),
                zlib.compress(b'\5'+b'\0'*4), zlib.compress(b'\0'*1000000))]]:
        path.write_bytes(bad)
        assert not cp.valid_png(path, (1, 1), True)
    path.write_bytes(valid)
    job = dict(checkpoint=True, target=(1, 1), mode='NATIVE', action='RENDER')
    out = cp.Outputs(base, base, job)
    receipt = base/'checksums'/(path.name+'.sha256')
    receipt.write_bytes(cp.digest(path).encode())
    saved = Path.open
    calls = []
    def counted(p, *args, **kwargs):
        if p == path:
            calls.append(p)
        return saved(p, *args, **kwargs)
    with patch.object(Path, 'open', counted):
        assert out.scan([1], lambda *args: None) == []
    assert len(calls) == 1
    out = cp.Outputs(base, base, job)
    path.write_bytes(valid+b'x')
    receipt.write_bytes(cp.digest(path).encode())
    assert out.scan([1], lambda *args: None) == [1]
    path.write_bytes(valid)
    replacement = base/'replacement.png'
    replacement.write_bytes(valid)
    try:
        out.publish(replacement, path)
    except RuntimeError as exc:
        assert '扫描后文件已变化' in str(exc)
        assert replacement.exists() and path.read_bytes() == valid
    else:
        raise AssertionError('changed after scan')


def verify_budget():
    cases = 0
    for size, budget, remaining, hybrid, fsr, compact, pre, vector, parallel in itertools.product(
            [(192, 108), (1280, 720), (1920, 1080), (3840, 2160), (8192, 8192)],
            [16, 64, 160, 4096], [1, 2, 9], *([(False, True)]*6)):
        job = dict(target=size, internal=[v//2 for v in size], budget=budget, animation=True,
                   action='HYBRID' if hybrid else 'RENDER', reuse=True, cache_env=True,
                   stability=vector, mode='FAST' if fsr else 'NATIVE', patch=False,
                   compact=compact, precompose=pre and not hybrid, parallel=parallel)
        p = schedule.plan(job, remaining, vector)
        assert sum(p['allocations'].values()) == p['reserved_bytes'] <= budget*2**20
        assert 1 <= p['batch'] <= min(remaining, 8)
        if compact or remaining == 1:
            assert not p['allocations'] and p['batch']==1
        if hybrid:
            assert not p['parallel']
            if p['env_cache']:
                assert p['allocations']['plates'] == p['batch']*size[0]*size[1]*(32 if vector else 16)
        if p['async_scale']:
            assert p['texture_cache'] and p['parallel'] and not pre and not vector
        if p['parallel']:
            assert parallel and p['queue_mib'] > 0
        cases += 1
    print('BUDGET_CASES', cases)


with tempfile.TemporaryDirectory() as folder:
    verify_png(Path(folder))
verify_budget()
print('RRA_STREAMING_PASS')
