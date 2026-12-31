# SPDX-License-Identifier: GPL-3.0-or-later
"""Factory scene, isolated profile. Pass a new output folder after --."""
import csv
import ctypes as ct
import sys
import time
from pathlib import Path

import bpy
import numpy as np
import bl_ext.user_default.rra_render as addon


def reject(anim=True):
    try:
        addon.plan(s, anim)
    except ValueError:
        return
    raise AssertionError('unsupported plan was accepted')


base=Path(sys.argv[-1]).resolve()
base.mkdir()
s=bpy.context.scene
r,p=s.render,s.rra
r.engine='BLENDER_EEVEE'
r.use_compositing=r.film_transparent=r.use_motion_blur=False
r.resolution_percentage=100
r.resolution_x,r.resolution_y=641,359
s.frame_start,s.frame_end,s.frame_step=1,3,1
p.path=str(base)
p.ee_samples=4
assert p.upscaler=='FSR1'
legacy=addon.plan(s,True)
assert 'upscaler' not in legacy and 'temporal_quality' not in legacy
p.upscaler='FSR41'
reject(False)
for owner,prop,value in ((r,'film_transparent',True),(r,'use_motion_blur',True),
                         (s,'frame_step',2),(s.camera.data,'type','ORTHO'),
                         (s.camera.data.dof,'use_dof',True)):
    saved=getattr(owner,prop)
    setattr(owner,prop,value)
    reject()
    setattr(owner,prop,saved)
old_tree=s.compositing_node_group
tree=bpy.data.node_groups.new('Test','CompositorNodeTree')
s.compositing_node_group=tree
r.use_compositing=True
reject()
s.compositing_node_group=old_tree
r.use_compositing=False
bpy.data.node_groups.remove(tree)
p.patch=p.parallel=p.stability=p.compact=True
p.mode='QUALITY'
p.sharp=.1
dll=ct.CDLL(str(Path(addon.__file__).with_name('rra_fsr.dll')))
dll.decode.argtypes=[ct.c_wchar_p,ct.c_uint,ct.c_uint,ct.c_void_p]
pixels=np.empty((359,641,4),np.uint8)
for name,factor in [('AA',1),('QUALITY',1.5),('BALANCED',1.7),('PERFORMANCE',2),('ULTRA',3)]:
    p.temporal_quality=name
    p.fast_exr=name!='BALANCED'
    cfg=addon.plan(s,True)
    assert cfg['mode']=='DX12' and cfg['internal']==[round(k/factor) for k in (641,359)]
    assert not any(cfg[key] for key in ('patch','stability','parallel','compact'))
    before=(s.frame_current,s.camera.data.shift_x,s.camera.data.shift_y,r.image_settings.file_format)
    assert bpy.ops.rra.render(animation=True)=={'FINISHED'}
    task=addon._active
    deadline=time.monotonic()+120
    while addon._active:
        if time.monotonic()>deadline:
            bpy.ops.rra.cancel()
            raise TimeoutError
        addon.poll_job()
        time.sleep(.04)
    result=addon._status
    assert result['state']=='complete' and result['dx12_dispatches']==3, result
    assert result['sdk_target']==[642,360]
    assert result['fsr_version'].startswith('4.1.') and not task.scratch.exists()
    assert before==(s.frame_current,s.camera.data.shift_x,s.camera.data.shift_y,r.image_settings.file_format)
    assert result['exr_mapped']==(6 if p.fast_exr else 0),result
    assert result['exr_mapped']+result['exr_blender']==6
    assert result['resources']['samples']==3
    with (task.root/'dx12.csv').open() as f:
        events=[row['event'] for row in csv.DictReader(f)]
    assert events==['first','continue','continue']
    for i in range(1,4):
        path=task.root/f'frame_{i:06d}.png'
        assert addon.checkpoint.valid_png(path,(641,359),False)
        assert dll.decode(str(path),641,359,pixels.ctypes.data)==0
        for edge in (pixels[0],pixels[-1],pixels[:,0],pixels[:,-1]):
            assert np.all(edge[:,:3].max(axis=1)>0),(name,i,'black border')
    print('MODE',name,cfg['internal'],result['fsr_version'],result['jitter_phases'],flush=True)
print('RRA_TEMPORAL_MODES_PASS')
