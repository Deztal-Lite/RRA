# SPDX-License-Identifier: GPL-3.0-or-later
"""Check Blender EXR transfers, malformed layouts and auxiliary nearest copies."""
from pathlib import Path
import struct
import tempfile
import time
import statistics
import numpy as np
import bpy
from bl_ext.user_default.rra_render import advanced, exr_io


def parity(path,w,h,aux):
    actual=np.empty((h,w,4),np.float32)
    expected=advanced.read_linear(path,w,h)
    assert exr_io.read(path,actual,aux)
    assert np.array_equal(actual.view('u4'),expected.view('u4')),(
        path.name,np.max(np.abs(actual-expected),axis=(0,1)))
    if w<1000:
        return
    samples=[[],[]]
    for i in range(8):
        for mode in ([0,1] if i%2==0 else [1,0]):
            start=time.perf_counter()
            if mode:
                assert exr_io.read(path,actual,aux)
            else:
                advanced.read_linear(path,w,h,actual)
            samples[mode].append((time.perf_counter()-start)*1000)
            assert np.array_equal(actual.view('u4'),expected.view('u4'))
    print('FIXED_INPUT_MEDIAN_MS',path.name,[round(statistics.median(x),3) for x in samples],flush=True)


def damaged(path,w,h,aux):
    data=path.read_bytes()
    dest=np.empty((h,w,4),np.float32)
    start,stride=exr_io._layout(data,w,h,aux)
    table=start-8-8*h
    cases=[data[:n] for n in (0,4,8,9,13,table-1,start-1,len(data)-1)]
    cases.extend([data+b'\0',data.replace(b'lin_rec709_scene',b'other_colorspace'),
                  data.replace(b'scanlineimage',b'othermetadata')])
    for pos in [0,4,table,table+8*(h-1),start-8,start-4,start-8+stride*(h-1),
                start-4+stride*(h-1),data.index(b'channels\0chlist\0')+16]:
        changed=bytearray(data)
        struct.pack_into('<I',changed,pos,0xffffffff)
        cases.append(bytes(changed))
    for bad in cases:
        dest.fill(-43)
        assert not exr_io.unpack(bad,dest,aux)
        assert (dest==-43).all()
    assert not exr_io.unpack(data,dest,not aux)
    assert not exr_io.unpack(data,np.empty((h,w+1,4),np.float32),aux)
    return len(cases)+2


rng=np.random.default_rng(556)
scene=bpy.context.scene
scene.render.engine='BLENDER_EEVEE'
scene.render.use_compositing=True
scene.render.resolution_percentage=100
tree=bpy.data.node_groups.new('EXR input','CompositorNodeTree')
tree.interface.new_socket(name='Image',in_out='OUTPUT',socket_type='NodeSocketColor')
scene.compositing_node_group=tree
node=tree.nodes.new('CompositorNodeImage')
tree.links.new(node.outputs['Image'],tree.nodes.new('NodeGroupOutput').inputs[0])
cfg=scene.render.image_settings
cfg.file_format='OPEN_EXR'
checks=0
with tempfile.TemporaryDirectory() as folder:
    for w,h in ((13,7),(319,181),(1280,720)):
        image=bpy.data.images.new('Linear test',width=w,height=h,float_buffer=True,alpha=True)
        image.alpha_mode='PREMUL'
        node.image=image
        scene.render.resolution_x,scene.render.resolution_y=w,h
        try:
            values=rng.uniform(-.2,17,size=(h,w,4)).astype('f')
            values[:,:,3]=rng.uniform(.01,1,size=(h,w)).astype('f')
            values[:,::4,3]=0
            values[:,1::4,3]=1
            values[:,:,:3]*=values[:,:,3:4]
            image.pixels.foreach_set(values.ravel())
            image.update()
            for aux in (False,True):
                cfg.color_depth='32' if aux else '16'
                cfg.color_mode='RGB' if aux else 'RGBA'
                cfg.exr_codec='NONE'
                path=Path(folder)/(cfg.color_mode+'.exr')
                # Exercise the actual render output. Image.save_render can
                # omit the scanline type tag and is intentionally ineligible.
                advanced.render(scene,path)
                parity(path,w,h,aux)
                if w==13:
                    checks+=damaged(path,w,h,aux)
                    cfg.exr_codec='ZIP'
                    advanced.render(scene,path)
                    assert not exr_io.read(path,np.empty_like(values),aux)
                    assert np.isfinite(advanced.read_linear(path,w,h)).all()
        finally:
            bpy.data.images.remove(image)

sizes=[(1,1,1,1),(1,5,4,9),(23,18,23,59),(127,129,191,193),(1707,960,2560,1440)]
for _ in range(160):
    sw,sh=rng.integers(1,95,size=2)
    sizes.append((sw,sh,sw+rng.integers(0,130),sh+rng.integers(0,130)))
for sw,sh,w,h in sizes:
    source=rng.random((sh,sw,4),dtype=np.float32)
    xs=((np.arange(w)+.5)*sw/w).astype(np.int32)
    ys=((np.arange(h)+.5)*sh/h).astype(np.int32)
    expanded=np.empty((h,w,4),np.float32)
    exr_io.expand(source,expanded,xs,ys)
    for y in range(0,h,128):
        assert np.array_equal(expanded[y:y+128],source[ys[y:y+128,None],xs])
print('RRA_EXR_TRANSFER_PASS',6,checks,len(sizes),flush=True)
