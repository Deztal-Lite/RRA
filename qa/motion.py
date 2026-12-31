# SPDX-License-Identifier: GPL-3.0-or-later
"""Load examples/Studio.blend and create a short looping shot for hybrid verification."""
import bpy, math, sys, time, json
from pathlib import Path
import bl_ext.user_default.rra_render as addon
from mathutils import Vector

s=bpy.context.scene
p=s.rra
if '--software' in sys.argv:
    p.hip=False
root=Path(sys.argv[-1]).resolve()
root.mkdir(exist_ok=True,parents=True)
hero=p.subject
assert hero and s.camera
cam=s.camera
cam.animation_data_clear()
s.frame_start=1
s.frame_end=72
s.render.fps=24
s.frame_step=1
s.use_preview_range=False
s.frame_set(1)
p.mode='BALANCED'
p.ee_samples=32
p.cycles_samples=12
p.keep_layers=False
p.workflow='HYBRID'
p.advanced=False
p.stability=False
p.cache_env=True
p.contacts=False
p.sharp=.2
p.guard=True
p.tune=True
p.path='//RRA/'
def pivot(name,loc,parent=None):
    obj=bpy.data.objects.new(name,None)
    hero.objects.link(obj)
    obj.location=loc
    obj.empty_display_type='PLAIN_AXES'
    obj.empty_display_size=.16
    if parent:
        obj.parent=parent
        obj.location=Vector(loc)-parent.location
    return obj

body=pivot("Torso",(0,0,.42))
head=pivot("Head",(0,0,1.32),body)
left=pivot("Left wrist",(-.605,0,1),body)
right=pivot("Right wrist",(.605,0,1),body)
bpy.context.view_layer.update()
for ob in hero.objects:
    if ob.type!='MESH' or ob.location.z<.4:
        continue
    anchor=head if ob.location.z>1.34 else body
    if ob.name.split('.')[0] in {'Arm','Glove'}:
        anchor=left if ob.location.x<0 else right
    world=ob.matrix_world.copy()
    ob.parent=anchor
    ob.matrix_world=world
def pose(obj,rot,f):
    obj.rotation_euler=rot
    obj.keyframe_insert(data_path='rotation_euler',frame=f)
for f in range(1,74):
    theta=(f-1)/72*math.tau
    # Ease into a short double wave. Elbow motion follows the pivot at the shoulder.
    a=max(0.,min(1.,(f-5)/15,(66-f)/15))
    a=a*a*(3-2*a)
    wave=a*(1.39+.22*math.sin(3*theta+.2))
    body.location.z=.42+.024*(1-math.cos(theta*2))
    body.keyframe_insert(data_path='location',frame=f)
    pose(body,(.027*math.sin(theta*2),-.05*a,.08*math.sin(theta)),f)
    pose(head,(.044*math.sin(theta*2),.115*a+.032*math.sin(theta),.25*math.cos(theta)-.08),f)
    right.location.x=.605+.09*a
    right.keyframe_insert(data_path="location",frame=f)
    pose(right,(-.3*a,-wave,-.22*a),f)
    pose(left,(.04*math.sin(theta*2),.15*a,0),f)
    x=3.25*math.cos(theta)
    cam.location=(x,-math.sqrt(12.1**2-x*x),3.65+.18*math.sin(theta))
    cam.rotation_euler=(Vector((.12,0,1.02))-cam.location).to_track_quat('-Z','Y').to_euler()
    cam.keyframe_insert(data_path='location',frame=f)
    cam.keyframe_insert(data_path='rotation_euler',frame=f)
if '--software' in sys.argv:
    s.render.resolution_percentage=25
    p.ee_samples=p.cycles_samples=2
s.frame_set(1)
bpy.ops.wm.save_as_mainfile(filepath=str(root/'Motion.blend'))
assert bpy.ops.rra.render(action='HYBRID',animation=True)=={'FINISHED'}
task=addon._active
(root/'run.txt').write_text(str(task.root),encoding='utf8')
print('JOB',task.root,flush=True)
deadline=time.monotonic()+(1800 if "--software" in sys.argv else 420)
while addon._active:
    if time.monotonic()>deadline:
        bpy.ops.rra.cancel()
        raise RuntimeError('timeout')
    addon.poll_job()
    time.sleep(.05)
print('RESULT',addon._status,flush=True)
assert addon._status['state']=='complete' and addon._status['completed']==72
assert len(list(task.root.glob('frame*.png')))==72
assert not task.scratch.exists()
print('RRA_MOTION_PASS')
