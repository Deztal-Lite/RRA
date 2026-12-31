# SPDX-License-Identifier: GPL-3.0-or-later
"""Verify automatic armature discovery, dithered alpha and disabled reuse."""
from pathlib import Path
import bpy, time, sys, csv, json
import bl_ext.user_default.rra_render as addon

s=bpy.context.scene
s.render.resolution_x=480
s.render.resolution_y=270
s.render.resolution_percentage=100
p=s.rra
if '--software' in sys.argv:
    p.hip=False
p.path=sys.argv[-1]
p.workflow='HYBRID'
p.ee_samples=p.cycles_samples=4
p.split_source='SELECTION'
p.mode='QUALITY'
main=bpy.context.object
bpy.ops.object.armature_add()
rig=bpy.context.object
modifier=main.modifiers.new('Skin','ARMATURE')
modifier.object=rig
bpy.ops.mesh.primitive_plane_add(size=15, location=(0,0,-1.05))
floor=bpy.context.object
bpy.ops.mesh.primitive_plane_add(size=1,location=(1.5,0,.5))
card=bpy.context.object
card.parent=rig
mat=bpy.data.materials.new("Cutout")
mat.use_nodes=True
mat.surface_render_method='BLENDED'
shader=mat.node_tree.nodes.get('Principled BSDF')
source=mat.node_tree.nodes.new('ShaderNodeTexChecker')
mat.node_tree.links.new(source.outputs['Fac'],shader.inputs['Alpha'])
card.data.materials.append(mat)
bpy.ops.object.select_all(action='DESELECT')
rig.select_set(True)
bpy.context.view_layer.objects.active=rig
s.frame_start=1
s.frame_end=2
plan=addon.plan(s,True,'HYBRID')
assert set(plan['layers']['subjects'])=={card.name,main.name}
assert plan['layers']['background']==[floor.name]
p.bind_rig=False
try:
    addon.plan(s,True,'HYBRID')
except ValueError:
    pass
else:
    raise AssertionError("armature without binding was treated as mesh")
p.bind_rig=True
assert bpy.ops.rra.render(action='HYBRID',animation=True)=={'FINISHED'}
task=addon._active
deadline=time.monotonic()+90
while addon._active and time.monotonic()<deadline:
    addon.poll_job()
    time.sleep(.03)
print(task.root,addon._status,flush=True)
assert addon._status['state']=='complete'
info=json.loads((task.root/'layers.json').read_text(encoding='utf8'))
assert any(m['material']=='Cutout' and m['dither'] for m in info['materials'])
assert info['subject_samples']==32
assert mat.surface_render_method=='BLENDED'
assert info['cache_policy']!='eligible' and addon._status['hits']==0
print('RRA_RIG_PASS')

