# SPDX-License-Identifier: GPL-3.0-or-later
"""Profile both 720p staging formats and both output encoders on fixed data."""
import bpy, ctypes as ct, json, sys, time, statistics, tempfile
from pathlib import Path
import bl_ext.user_default.rra_render as addon
from bl_ext.user_default.rra_render import checkpoint as cp
import numpy as np

dll=ct.CDLL(str(Path(addon.__file__).with_name('rra_fsr.dll')))
dll.decode_tga.argtypes=dll.decode.argtypes=[ct.c_wchar_p,ct.c_uint,ct.c_uint,ct.c_void_p]
dll.sub_rgb.argtypes=[ct.c_void_p,ct.c_uint,ct.c_uint,ct.c_void_p]
scene=bpy.context.scene
settings=scene.render.image_settings
source,final=sys.argv[-2:]
image=bpy.data.images.load(str(Path(source).resolve()))
w,h=image.size
assert (w,h)==(1280,720)
pixels=np.empty((1080,1920,4),np.uint8)
assert dll.decode(str(Path(final).resolve()),1920,1080,pixels.ctypes.data)==0
pixels[:,:,3]=255
reference=np.empty((h,w,4),np.uint8)
tmp=np.empty_like(reference)
check=np.empty_like(pixels)
results={name:[] for name in ('write_png','write_tga','read_png','read_tga','encode_old','encode_new')}
sizes={}
def measure(key,fn,*args):
    t=time.perf_counter()
    ret=fn(*args)
    results[key].append(1000*(time.perf_counter()-t))
    return ret

with tempfile.TemporaryDirectory() as test:
    root=Path(test)
    for i in range(12):
        for new in ((False,True) if i%2==0 else (True,False)):
            name='tga' if new else 'png'
            stage=root/('stage.'+name)
            settings.file_format='TARGA_RAW' if new else 'PNG'
            settings.color_mode='RGBA'
            settings.color_depth='8'
            settings.compression=10
            measure('write_'+name,lambda: image.save_render(str(stage),scene=scene))
            sizes[name]=stage.stat().st_size
            assert measure('read_'+name,dll.decode_tga if new else dll.decode,
                           str(stage),w,h,tmp.ctypes.data)==0
            if not i and not new:
                reference[:]=tmp
            assert np.array_equal(tmp,reference)
            key='encode_new' if new else 'encode_old'
            output=root/(key+'.png')
            measure(key,cp.encode_png,output,pixels,False,False,dll.sub_rgb if new else None)
            sizes[key]=output.stat().st_size
            assert dll.decode(str(output),1920,1080,check.ctypes.data)==0
            assert np.array_equal(check,pixels)
print('MEDIAN_MS',json.dumps({key:statistics.median(v[2:]) for key,v in results.items()}))
print('BYTES',json.dumps(sizes))
print('RRA_PROFILE_PASS')

