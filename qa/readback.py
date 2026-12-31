# SPDX-License-Identifier: GPL-3.0-or-later
"""Check background pixel visibility and measure the transfer on one fixed EEVEE frame."""
import bpy, time, ctypes as ct, tempfile, os, mmap, statistics, json
from pathlib import Path
import numpy as np
import bl_ext.user_default.rra_render as addon
s=bpy.context.scene
s.render.engine='BLENDER_EEVEE'
s.eevee.taa_render_samples=4
s.render.resolution_x=1280
s.render.resolution_y=720
s.render.resolution_percentage=100
s.render.film_transparent=False
s.render.use_compositing=False
def inspect(stage):
    rr=bpy.data.images.get('Render Result')
    print(stage,tuple(rr.size),len(rr.pixels),flush=True)
def post(*_):
    inspect('post')
bpy.app.handlers.render_post.append(post)
try:
    assert 'FINISHED' in bpy.ops.render.render(write_still=False)
finally:
    bpy.app.handlers.render_post.remove(post)
inspect('done')
img=bpy.data.images['Render Result']
dll=ct.CDLL(str(Path(addon.__file__).with_name('rra_fsr.dll')))
dll.upscale.argtypes=[ct.c_wchar_p,ct.c_uint,ct.c_uint,ct.c_void_p,ct.c_uint,ct.c_uint,ct.c_float,ct.c_int]
dll.upscale_mapped.argtypes=[ct.c_void_p,ct.c_size_t,*dll.upscale.argtypes[1:]]
adapter=ct.create_unicode_buffer(128)
assert dll.init(adapter)==0
print(adapter.value)
out=np.empty((1080,1920,4),np.uint8)
args=(1280,720,out.ctypes.data,1920,1080,.2,1)
ref=None
timings={k:[] for k in ('PNG','TGA','MAPPED')}
try:
    with tempfile.TemporaryDirectory() as root:
        for i in range(12):
            for mode in (list(timings) if i%2==0 else list(reversed(timings))):
                cfg=s.render.image_settings
                cfg.file_format='PNG' if mode=='PNG' else 'TARGA_RAW'
                cfg.color_depth='8'
                cfg.color_mode='RGBA'
                cfg.compression=10
                path=Path(root)/('input.png' if mode=='PNG' else 'input.tga')
                start=time.perf_counter()
                if mode=='MAPPED':
                    os.close(os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_SHORT_LIVED))
                img.save_render(str(path),scene=s)
                saved=time.perf_counter()
                if mode=='MAPPED':
                    with path.open('rb') as f,mmap.mmap(f.fileno(),0,access=mmap.ACCESS_READ) as data:
                        addr=np.frombuffer(data,dtype=np.uint8).ctypes.data
                        assert dll.upscale_mapped(addr,len(data),*args)==0
                else:
                    assert dll.upscale(str(path),*args)==0
                done=time.perf_counter()
                timings[mode].append(((saved-start)*1000,(done-saved)*1000,path.stat().st_size))
                if ref is None:
                    ref=out.copy()
                assert np.array_equal(ref,out)
                path.unlink()
finally:
    dll.release_gpu()
print('WRITE_MS_SCALE_MS_BYTES',json.dumps({k:list(map(statistics.median,zip(*v[2:]))) for k,v in timings.items()}))
print('RRA_READBACK_PASS')
