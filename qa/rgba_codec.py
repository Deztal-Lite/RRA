# SPDX-License-Identifier: GPL-3.0-or-later
"""Bit-exact RGBA tests in Blender or with system Python and NumPy."""
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
import ctypes as ct
import hashlib
import struct
import sys
import tempfile
import zlib

import numpy as np

if 'bpy' in sys.modules:
    from bl_ext.user_default.rra_render import checkpoint as cp
else:
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'addon'))
    import checkpoint as cp

dll=ct.CDLL(str(Path(cp.__file__).with_name('rra_fsr.dll')))
dll.deflate_rgb.argtypes=[ct.c_void_p,ct.c_uint,ct.c_void_p,ct.c_uint,ct.c_int]
dll.decode.argtypes=[ct.c_wchar_p,ct.c_uint,ct.c_uint,ct.c_void_p]
rng=np.random.default_rng(570)


def check(path,src,executor):
    h,w=src.shape[:2]
    sig=cp.encode_png(path,src,True,True,deflate_rgb=dll.deflate_rgb,executor=executor)
    data=path.read_bytes()
    assert cp.png_digest(path,(w,h),True)==sig==hashlib.sha256(data).hexdigest().encode()
    decoded=np.empty((h,w,4),np.uint8)
    assert dll.decode(str(path),w,h,decoded.ctypes.data)==0
    assert np.array_equal(src,decoded)
    # Verify each Sub row and require a single complete zlib stream.
    stream=zlib.decompressobj()
    pos=8
    raw=bytearray()
    while pos<len(data):
        size,tag=struct.unpack_from('>I4s',data,pos)
        if tag==b'IDAT':
            raw.extend(stream.decompress(data[pos+8:pos+8+size]))
        pos+=12+size
    assert stream.eof and not stream.unused_data and not stream.unconsumed_tail
    scan=np.frombuffer(raw,'u1').reshape(h,1+4*w)
    assert (scan[:,0]==1).all()
    assert np.array_equal(np.cumsum(scan[:,1:].reshape(h,w,4),axis=1,dtype='u1'),src)
    return sig


with tempfile.TemporaryDirectory() as temp,ThreadPoolExecutor(3) as pool:
    path=Path(temp)/'test.png'
    count=0
    for width,height in [(1,1),(1,8192),(8192,17),(37,1872),(511,128),(512,128),
                         (513,129),(641,359),(1111,778),(1920,1080),(2560,1440),(3840,2160)]:
        stripe=cp.STRIPE//(4*width+1)
        src=rng.integers(0,256,(height,width,4),dtype='u1')
        # Alternate sparse and dense blocks, including RGB under zero alpha.
        src[::4,:,3]=0
        for f in range(stripe,height,2*stripe):
            src[f:f+stripe]=[7,13,19,0]
        for pixels in (src,src[::-1,::-1]):
            serial=check(path,pixels,None)
            assert check(path,pixels,pool)==serial
            count+=1
    for i in range(32):
        w,h=rng.integers(250,710,size=2)
        src=rng.integers(0,256,(h,w,4),dtype='u1')
        src[:i*h//32]=0
        if i%3==0:
            src[:,:,3]=255
        assert check(path,src,None)==check(path,src,pool)
        count+=1
    def broken(*args):
        return -2
    src=rng.integers(0,256,(512,1024,4),dtype='u1')
    for bad in (None,pool):
        try:
            cp.encode_png(path,src,True,True,deflate_rgb=broken,executor=bad)
        except RuntimeError:
            assert not cp.valid_png(path,(1024,512),True)
        else:
            raise AssertionError('failed RGBA block was published')
    # The same executor remains usable after a failed group.
    check(path,src,pool)
print('RRA_RGBA_CODEC_PASS',count)
