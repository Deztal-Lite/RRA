# SPDX-License-Identifier: GPL-3.0-or-later
"""Test the RGB encoder directly without creating any files or GPU context."""
from pathlib import Path
import ctypes as ct
from random import Random
import struct
import sys
import zlib

if 'bpy' in sys.modules:
    from bl_ext.user_default.rra_render import checkpoint
    lib = Path(checkpoint.__file__).parent / 'rra_fsr.dll'
else:
    lib = Path(__file__).resolve().parents[1] / 'addon' / 'rra_fsr.dll'
dll = ct.CDLL(str(lib))
encode = dll.deflate_rgb
encode.argtypes = [ct.c_void_p, ct.c_uint, ct.c_void_p, ct.c_uint, ct.c_int]

stripe = 256*1024
sentinel = b'\x53'*32
rng = Random(1504)
tested = 0


def test(*blocks):
    global tested
    stream = zlib.decompressobj()
    raw = zlib.decompressobj(-15)
    assert not stream.decompress(b'\x78\x01')
    adler = 1
    for i, data in enumerate(blocks):
        n = len(data)
        capacity = n + 16*((n+32767)//32768)
        full = sentinel + bytes(capacity) + sentinel
        dst = ct.create_string_buffer(full, len(full))
        start = len(sentinel)
        ptr = ct.addressof(dst) + start
        last = int(i == len(blocks)-1)
        assert encode(data, n, ptr, capacity-1, last) < 0
        assert dst.raw == full
        used = encode(data, n, ptr, capacity, last)
        assert 0 < used <= capacity
        assert dst[:start] == dst[-start:] == sentinel
        part = dst[start:start+used]
        assert raw.decompress(part) == stream.decompress(part) == data
        assert raw.eof == bool(last) and not raw.unused_data and not raw.unconsumed_tail
        adler = zlib.adler32(data, adler)
        tested += 1
    assert stream.decompress(struct.pack('>I', adler)) == b''
    assert stream.eof and not stream.unused_data and not stream.unconsumed_tail


out = ct.create_string_buffer(64)
for args in ((None, 1, out, 64, 1), (b'x', 1, None, 64, 1), (b'x', 0, out, 64, 1),
             (b'x', stripe+1, out, stripe+200, 1), (b'x', 1, out, 64, -1),
             (b'x', 1, out, 64, 2), (b'x', 1, out, 0, 1), (out, 1, out, 64, 1),
             (out, 3, ct.byref(out, 2), 62, 1), (ct.byref(out, 3), 1, out, 64, 1)):
    assert encode(*args) < 0
assert out.raw == bytes(len(out))
for n in (1, 2, 3, 4, 5, 15, 31, 64, 127, 128, 140, 159, 160, 161, 255, 256, 511,
          1023, 16383, 16384, 16385, 32767, 32768, 32769, 65535, 65536, 65537,
          stripe-1, stripe):
    test(bytes(n), rng.randbytes(n), b'\xff'*n, (bytes(range(256))*(n//256+1))[:n])
# A highly skewed distribution can trigger the length-limiting retry.
freq = [1, 1]
while sum(freq)+sum(freq[-2:]) < 32768:
    freq.append(sum(freq[-2:]))
test(b''.join(bytes([i])*weight for i, weight in enumerate(freq)), b'\0'*32768)
for i in range(200):
    n = rng.randrange(1, stripe+1)
    # Include 256-way, sparse, skewed, uniform and almost constant distributions.
    table = bytes(rng.randrange(1<<rng.randrange(0, 9)) for _ in range(256))
    test(rng.randbytes(n).translate(table), rng.randbytes(1)*rng.randrange(1, 5000))
print('RRA_DEFLATE_PASS', tested)
