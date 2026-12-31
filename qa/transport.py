# SPDX-License-Identifier: GPL-3.0-or-later
"""Compare new TGA and PNG paths on exactly the same pixels, including odd sizes."""
import bpy, ctypes as ct, tempfile
from pathlib import Path
import numpy as np
import bl_ext.user_default.rra_render as addon
from bl_ext.user_default.rra_render import checkpoint as cp

dll=ct.CDLL(str(Path(addon.__file__).with_name('rra_fsr.dll')))
dll.decode_tga.argtypes=dll.decode.argtypes=[ct.c_wchar_p,ct.c_uint,ct.c_uint,ct.c_void_p]
dll.sub_rgb.argtypes=[ct.c_void_p,ct.c_uint,ct.c_uint,ct.c_void_p]
dll.upscale.argtypes=[ct.c_wchar_p,ct.c_uint,ct.c_uint,ct.c_void_p,ct.c_uint,ct.c_uint,ct.c_float,ct.c_int]
dll.upscale_mapped.argtypes=[ct.c_void_p,ct.c_size_t,*dll.upscale.argtypes[1:]]
adapter=ct.create_unicode_buffer(128)
assert dll.init(adapter)==0
print('D3D',adapter.value)
rng=np.random.default_rng(119)
scene=bpy.context.scene
settings=scene.render.image_settings


def check(root,w,h):
    raw=root/'test.tga'
    png=root/'test.png'
    image=bpy.data.images.new('Source',width=w,height=h,alpha=True,float_buffer=True)
    source=rng.uniform(0,4,(h,w,4)).astype('f')
    source[:,:,3]=1
    image.pixels.foreach_set(source.ravel())
    image.update()
    for target,kind in [(raw,'TARGA_RAW'),(png,'PNG')]:
        settings.file_format=kind
        settings.color_mode='RGBA'
        settings.color_depth='8'
        image.save_render(str(target),scene=scene)
    bpy.data.images.remove(image)
    a,b=np.empty((2,h,w,4),np.uint8)
    assert dll.decode_tga(str(raw),w,h,a.ctypes.data)==0
    assert dll.decode(str(png),w,h,b.ctypes.data)==0
    assert np.array_equal(a,b)
    ow,oh=w*2,h*2
    old,new=np.empty((2,oh,ow,4),np.uint8)
    for path,out in [(raw,new),(png,old)]:
        assert dll.upscale(str(path),w,h,out.ctypes.data,ow,oh,.2,1)==0
    assert np.array_equal(new,old)
    for pixels in (new,new[::-1],np.zeros_like(new)):
        stamp=cp.encode_png(png,pixels,receipt=True,sub_rgb=dll.sub_rgb)
        assert cp.png_digest(png,(ow,oh),False)==stamp
        assert dll.decode(str(png),ow,oh,old.ctypes.data)==0
        assert np.array_equal(old[:,:,:3],pixels[:,:,:3])
    payload=bytearray(raw.read_bytes()[:18+w*h*4])
    def mapped(data):
        return dll.upscale_mapped(bytes(data),len(data),w,h,new.ctypes.data,ow,oh,.2,1)
    dll.texture_cache(1)
    for i in range(2):
        assert mapped(payload)==0
        assert dll.upscale(str(png.parent/'test.tga'),w,h,old.ctypes.data,ow,oh,.2,1)==0
        assert np.array_equal(new,old)
    assert mapped(payload)==0 and mapped(payload)==0 and dll.texture_hits()==1
    dll.evict_textures()
    assert mapped(payload)==0 and dll.texture_hits()==1
    assert dll.decode_tga(str(raw),w-1,h,a.ctypes.data)==-3
    for bad in (payload[:14],payload[:-1],payload[:2]+b'\x0a'+payload[3:],
                payload[:16]+b'\x18'+payload[17:],payload[:17]+b'\x18'+payload[18:]):
        raw.write_bytes(bad)
        assert mapped(bad)==-6
        assert dll.decode_tga(str(raw),w,h,a.ctypes.data)==-6
    payload[17]=40
    payload[18:]=np.ascontiguousarray(b[:,:,[2,1,0,3]]).tobytes()
    raw.write_bytes(payload)
    assert mapped(payload)==0 and np.array_equal(old,new)
    assert dll.decode_tga(str(raw),w,h,a.ctypes.data)==0 and np.array_equal(a,b)
    payload[21]=100
    assert mapped(payload)==-5
    raw.write_bytes(payload)
    assert dll.upscale(str(raw),w,h,new.ctypes.data,ow,oh,.2,1)==-5


try:
    with tempfile.TemporaryDirectory() as td:
        for size in ((7,5),(173,91),(512,288),(641,360)):
            check(Path(td),*size)
finally:
    dll.release_gpu()
print('RRA_TRANSPORT_PASS')
