# SPDX-License-Identifier: GPL-3.0-or-later
"""Standalone EEVEE RGBA animation, probe and controls in an isolated profile."""
from pathlib import Path
import sys
import time
import json
import numpy as np
import bpy
import bl_ext.user_default.rra_render as addon

s=bpy.context.scene
r=s.render
r.engine='BLENDER_EEVEE'
r.resolution_x=387
r.resolution_y=223
r.resolution_percentage=100
r.film_transparent=True
s.view_settings.view_transform='Standard'
s.frame_start=2
s.frame_end=4
s.rra.path=sys.argv[-1]
s.rra.mode='BALANCED'
s.rra.ee_samples=4
obj=bpy.context.object
mat=bpy.data.materials.new('Constant green')
tree=mat.node_tree
emit=tree.nodes.new('ShaderNodeEmission')
emit.inputs[0].default_value=(0,1,0,1)
tree.links.new(emit.outputs[0],next(n for n in tree.nodes if n.type=='OUTPUT_MATERIAL').inputs[0])
obj.data.materials.clear()
obj.data.materials.append(mat)
for frame,x in [(2,-1),(4,1)]:
    obj.location.x=x
    obj.keyframe_insert('location',frame=frame)
s.frame_set(2)

def test(action):
    assert bpy.ops.rra.render(action=action,animation=action=='RENDER')=={'FINISHED'}
    task=addon._active
    print(task.root,flush=True)
    end=time.monotonic()+120
    while addon._active and time.monotonic()<end:
        addon.poll_job()
        time.sleep(.05)
    print(addon._status,flush=True)
    assert addon._status['state']=='complete'
    assert not task.scratch.exists() and r.film_transparent and s.frame_current==2
    return task.root

folder=test('RENDER')
centers=[]
for frame in (2,3,4):
    img=bpy.data.images.load(str(folder/f'frame_{frame:06d}.png'))
    buf=np.array(img.pixels[:]).reshape(223,387,4)
    alpha=buf[:,:,3]
    edge=(alpha>.05)&(alpha<.95)
    assert alpha[0,0]==0 and alpha.max()==1 and edge.sum()>75
    centers.append(float(np.where(alpha>.5)[1].mean()))
    assert buf[:,:,1][edge].mean()>.96
    print('RGBA',frame,edge.sum(),centers[-1],buf[:,:,1][edge].mean(),flush=True)
assert centers[0]<centers[1]<centers[2]
report=json.loads((test('PROBE')/'quality.json').read_text())
assert {item['mode'] for item in report['results']}=={'NATIVE','QUALITY','BALANCED'}
print('RRA_ALPHA_PASS')
