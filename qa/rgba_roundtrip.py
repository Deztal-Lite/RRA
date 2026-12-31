# SPDX-License-Identifier: GPL-3.0-or-later
"""Real post-compositor output versus Blender's normal PNG on a fixed input."""
import ctypes as ct
import hashlib
from pathlib import Path
import struct
import tempfile
from types import SimpleNamespace
from concurrent.futures import ThreadPoolExecutor

import bpy
import numpy as np
from bl_ext.user_default.rra_render import advanced,checkpoint as cp,rgba_output as rgba,staging

dll=ct.CDLL(str(Path(cp.__file__).with_name('rra_fsr.dll')))
dll.decode.argtypes=[ct.c_wchar_p,ct.c_uint,ct.c_uint,ct.c_void_p]
dll.deflate_rgb.argtypes=[ct.c_void_p,ct.c_uint,ct.c_void_p,ct.c_uint,ct.c_int]
scene=bpy.context.scene
r=scene.render
r.engine='BLENDER_EEVEE'
r.use_compositing=r.film_transparent=True
r.resolution_percentage=100
im=r.image_settings
im.file_format='PNG'
im.color_depth='8'
im.color_mode='RGBA'
im.compression=10
tree=bpy.data.node_groups.new('Post test','CompositorNodeTree')
tree.interface.new_socket(name='Image',in_out='OUTPUT',socket_type='NodeSocketColor')
scene.compositing_node_group=tree
source=tree.nodes.new('CompositorNodeImage')
tree.links.new(source.outputs['Image'],tree.nodes.new('NodeGroupOutput').inputs[0])
rng=np.random.default_rng(570)


def read(path,w,h):
    buf=np.empty((h,w,4),np.uint8)
    assert cp.png_digest(path,(w,h),True)==hashlib.sha256(path.read_bytes()).hexdigest().encode()
    assert dll.decode(str(path),w,h,buf.ctypes.data)==0
    return buf


def tags(path):
    chunks={}
    data=path.read_bytes()
    i=8
    while i<len(data):
        n,key=struct.unpack_from('>I4s',data,i)
        content=data[i+8:i+8+n]
        i+=n+12
        if key==b'tEXt':
            k,v=content.split(b'\0',1)
            if k not in (b'Date',b'RenderTime'):
                chunks[k]=v
        elif key not in (b'IDAT',b'IEND'):
            chunks[key]=content
    return chunks


def corrupt(scene,path):
    advanced.render(scene,path)
    b=bytearray(path.read_bytes())
    directory,=struct.unpack_from('<I',b,4)
    count,=struct.unpack_from('<H',b,directory)
    for i in range(count):
        pos=directory+2+12*i
        tag,=struct.unpack_from('<H',b,pos)
        if tag==338:
            struct.pack_into('<H',b,pos+8,1)
            path.write_bytes(b)
            return
    raise AssertionError('no alpha tag')


with tempfile.TemporaryDirectory() as temp, ThreadPoolExecutor(3) as pool:
    root=Path(temp)
    ref,dest=root/'ref.png',root/'fast.png'
    checks=0
    for w,h in [(53,31),(641,359),(1920,1080)]:
        r.resolution_x,r.resolution_y=w,h
        img=bpy.data.images.new('RRA input',width=w,height=h,alpha=True,float_buffer=True)
        img.alpha_mode='PREMUL'
        source.image=img
        pixels=rng.uniform(-.05,3,(h,w,4)).astype('f')
        pixels[:,:,3]=rng.uniform(.01,.99,(h,w))
        pixels[:,::3,3]=0.
        pixels[:,1::3,3]=1.
        pixels[:,:,:3]*=pixels[:,:,3:]
        img.pixels.foreach_set(pixels.ravel())
        img.update()
        pipe=SimpleNamespace(post=scene,info={},scratch=root,job={'target':(w,h)},tools=advanced)
        for view in ('AgX','Standard','Filmic'):
            scene.view_settings.view_transform=view
            for dither in (0.,1.):
                r.dither_intensity=dither
                frame=17 if dither else -3
                scene.frame_set(frame)
                advanced.render(scene,ref)
                saver=rgba.Saver(pipe,staging,'auto')
                raw,meta=saver.render(dest,frame)
                assert meta and raw.suffix=='.tif'
                def encode(data):
                    assert not data.flags.writeable
                    return cp.encode_png(dest,data,True,True,deflate_rgb=dll.deflate_rgb,tags=meta,executor=pool)
                stamp=rgba.with_pixels(raw,(w,h),staging,encode)
                raw.unlink()
                assert stamp==cp.png_digest(dest,(w,h),True)
                x,y=read(ref,w,h),read(dest,w,h)
                assert np.array_equal(x,y),(view,dither,np.count_nonzero(x!=y))
                assert (y[:,:,3]==0).any() and (y[:,:,3]==255).any()
                assert ((y[:,:,3]>0)&(y[:,:,3]<255)).any()
                assert tags(ref)==tags(dest),(tags(ref),tags(dest))
                checks+=1
        if w==53:
            pipe.tools=SimpleNamespace(render=corrupt)
            saver=rgba.Saver(pipe,staging,'auto')
            dest.unlink()
            file,meta=saver.render(dest,17)
            assert file==dest and meta is None and pipe.info['rgba_fallbacks']==1
            assert np.array_equal(read(dest,w,h),read(ref,w,h)) and not dest.with_suffix('.tif').exists()
            pipe.tools=advanced
            r.use_stamp=True
            assert not rgba.Saver(pipe,staging,'auto').profile
            r.use_stamp=False
            for reason in ('disabled','nonlocal','color_config','compact'):
                assert not rgba.Saver(pipe,staging,reason).profile
            assert rgba.profile_tags(b'BAD') is None
        bpy.data.images.remove(img)
print('RRA_RGBA_ROUNDTRIP_PASS',checks)
