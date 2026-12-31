# SPDX-License-Identifier: GPL-3.0-or-later
"""Run on a clean Blender 5.1 startup file with RRA installed in user_default."""
from pathlib import Path
import sys, time, json, csv
import bpy
import bl_ext.user_default.rra_render as x
from mathutils import Vector
import numpy as np

root=Path(sys.argv[-1])
s=bpy.context.scene
r=s.render
p=s.rra
if '--software' in sys.argv:
    p.hip=False
p.path=str(root)
r.resolution_x,r.resolution_y,r.resolution_percentage=640,360,100
p.mode='BALANCED'
p.ee_samples=8
p.cycles_samples=8
p.stability=True
p.guard=True
p.patch=False
p.tune=True
s.frame_start=1
s.frame_end=4
s.frame_set(1)
s.camera.location=(0,-10,3.1)
s.camera.rotation_euler=(Vector((0,0,.2))-s.camera.location).to_track_quat('-Z','Y').to_euler()
subject=bpy.data.collections.new("Hero")
s.collection.children.link(subject)
hero=bpy.data.objects['Cube']
subject.objects.link(hero)
hero.scale=(.82,.82,.92)
p.subject=subject

def material(obj,color,m,rgh):
    mat=bpy.data.materials.new("Surface")
    mat.use_nodes=True
    bs=mat.node_tree.nodes.get('Principled BSDF')
    bs.inputs['Base Color'].default_value=(*color,1)
    bs.inputs['Metallic'].default_value=m
    bs.inputs['Roughness'].default_value=rgh
    obj.data.materials.clear()
    obj.data.materials.append(mat)

material(hero,(.95,.09,.02),.15,.27)
bpy.ops.mesh.primitive_plane_add(size=100,location=(0,0,-.92))
floor=bpy.context.object
material(floor,(.18,.28,.45),.42,.14)
bpy.ops.mesh.primitive_cube_add(location=(.55,-1.1,.04))
post=bpy.context.object
post.scale=(.12,.15,.96)
material(post,(.02,.37,.65),.12,.25)
bpy.data.objects['Light'].location=(-2,-4,5)
bpy.data.objects['Light'].data.energy=1800
bpy.data.objects['Light'].data.shadow_soft_size=1
for frame,pos in [(1,-.05),(2,-.05),(3,.12),(4,.45)]:
    hero.location.x=pos
    hero.keyframe_insert(data_path="location",frame=frame)
s.frame_set(1)
marker=s.timeline_markers.new("cut",frame=3)
marker.camera=s.camera
def run(action='RENDER',anim=False):
    before=(s.render.engine,s.frame_current,s.render.filepath,s.render.resolution_x,
            s.render.use_border,hero.visible_camera,post.is_holdout,p.mode)
    assert bpy.ops.rra.render(action=action,animation=anim)=={'FINISHED'}
    task=x._active
    end=time.monotonic()+120
    print('START',action,task.root,flush=True)
    while x._active:
        if time.monotonic()>end:
            bpy.ops.rra.cancel()
            raise AssertionError('timeout')
        x.poll_job()
        time.sleep(.03)
    print('END',action,x._status,flush=True)
    if x._status['state']!='complete':
        print((task.root/'render.log').read_text(encoding='utf8',errors='replace')[-2200:])
    assert x._status['state']=='complete'
    assert before==(s.render.engine,s.frame_current,s.render.filepath,s.render.resolution_x,
                    s.render.use_border,hero.visible_camera,post.is_holdout,p.mode)
    assert not task.scratch.exists()
    return task.root

def load(path):
    im=bpy.data.images.load(str(path),check_existing=False)
    pixels=np.empty(640*360*4,np.float32)
    im.pixels.foreach_get(pixels)
    bpy.data.images.remove(im)
    return pixels.reshape(360,640,4)[::-1]

hy=run("HYBRID")
assert (hy/'hybrid.png').is_file()
front=load(hy/'subject.exr')
back=load(hy/'environment.exr')
print('CENTER',front[175,320],back[175,320],front[175,350:390:4,3],flush=True)
assert front[175,320,3]>.95 and front[175,320,0]>front[175,320,2]
assert front[175,370,3]<.1 and front[15,20,3]==0
assert back[175,320,0]<back[175,320,2]
p.patch=True
out=run(anim=True)
assert x._status['intermediate']=='PNG'
metrics=list(csv.DictReader((out/'quality.csv').open()))
print('TRACK',metrics)
assert [m['history'] for m in metrics]==['first','blend','camera','blend']
assert all(0<float(m['protected_percent'])<65 for m in metrics)
assert len(list(out.glob('frame_*.png')))==4
p.patch=False
p.tolerance=12
res=run("PROBE")
data=json.loads((res/'quality.json').read_text())
assert len(data['results'])==4 and data['region'] and data['recommendation']
assert bpy.ops.rra.apply_recommendation()=={'FINISHED'}
assert p.ee_samples==data['recommendation']['samples'] and p.mode==data['recommendation']['mode']
r.engine='CYCLES'
p.mode='NATIVE'
r.film_transparent=True
floor.hide_render=True
s.frame_step=2
out=run(anim=True)
assert list(csv.DictReader((out/'quality.csv').open()))[-1]['history']=='gap'
assert load(out/'frame_000001.png')[0,0,3]==0
print('RRA_P1_PASS',flush=True)

