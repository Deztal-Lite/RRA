# SPDX-License-Identifier: GPL-3.0-or-later
"""Create an original dual-material studio and exercise the experimental split."""
import bpy as b
from pathlib import Path
from mathutils import Vector
import math, sys, time
import bl_ext.user_default.rra_render as addon

root = Path(sys.argv[-1]).resolve()
s=b.context.scene
b.ops.object.select_all(action='SELECT')
b.ops.object.delete()
s.render.engine='BLENDER_EEVEE'
s.render.resolution_x=1280
s.render.resolution_y=720
s.render.resolution_percentage=100
s.frame_start=1
s.frame_end=48
s.render.fps=24
s.world.color=(.035,.055,.08)
s.world.node_tree.nodes.get('Background').inputs[0].default_value=(.06,.10,.18,1)
s.world.node_tree.nodes.get('Background').inputs[1].default_value=.32
hero=b.data.collections.new('01 · Pilot')
s.collection.children.link(hero)
place=False
def mat(name,color,metal=0.,rough=.3,emit=0,cel=False):
    m=b.data.materials.new(name)
    m.use_nodes=True
    tree=m.node_tree
    m.diffuse_color=(*color,1)
    nodes=tree.nodes
    bs=nodes.get('Principled BSDF')
    bs.inputs['Base Color'].default_value=(*color,1)
    bs.inputs['Metallic'].default_value=metal
    bs.inputs['Roughness'].default_value=rough
    if emit:
        bs.inputs['Emission Color'].default_value=(*color,1)
        bs.inputs['Emission Strength'].default_value=emit
    if cel:
        # Two independent outputs allow a physical reflection and a stepped body.
        nodes.get('Material Output').target='CYCLES'
        def new(t,x):
            n=nodes.new('ShaderNode'+t)
            n.location=(x,520)
            return n
        light=new('BsdfDiffuse',-820)
        conv=new('ShaderToRGB',-600)
        ramp=new('ValToRGB',-380)
        ramp.color_ramp.interpolation='CONSTANT'
        elems=ramp.color_ramp.elements
        elems.remove(elems[1])
        for pos,factor in [(0,.18),(.19,.43),(.43,.85),(.75,1.45)]:
            el=elems.new(pos) if pos else elems[0]
            el.color=tuple(c*factor for c in color)+(1,)
        em=new('Emission',-60)
        out=new('OutputMaterial',160)
        out.target='EEVEE'
        for a,d in [(light,conv),(conv,ramp),(ramp,em),(em,out)]:
            tree.links.new(a.outputs[0],d.inputs[0])
    return m

def bind(name,m):
    o=b.context.object
    o.name=name
    o.data.materials.append(m)
    if place:
        for owner in list(o.users_collection):
            owner.objects.unlink(o)
        hero.objects.link(o)
    return o
def box(name,loc,size,m,radius=.02):
    b.ops.mesh.primitive_cube_add(size=1,location=loc)
    o=bind(name,m)
    o.dimensions=size
    b.ops.object.transform_apply(location=False,rotation=False,scale=True)
    if radius:
        mod=o.modifiers.new('Radius','BEVEL')
        mod.width=radius
        mod.segments=5
        o.modifiers.new('Normals','WEIGHTED_NORMAL')
    return o
def ball(name,loc,size,m):
    b.ops.mesh.primitive_uv_sphere_add(segments=48,ring_count=32,location=loc)
    o=bind(name,m)
    o.scale=size
    for poly in o.data.polygons:
        poly.use_smooth=True
    return o
def disc(name,loc,rad,d,m,axis='Z'):
    rot={'Y':(math.pi/2,0,0),'X':(0,math.pi/2,0),'Z':(0,0,0)}
    b.ops.mesh.primitive_cylinder_add(vertices=80,radius=rad,depth=d,rotation=rot[axis],location=loc)
    o=bind(name,m)
    mod=o.modifiers.new('Edge','BEVEL')
    mod.width=min(.025,d*.18)
    mod.segments=3
    o.modifiers.new('Normals','WEIGHTED_NORMAL')
    return o
def aim(o,target):
    o.rotation_euler=(Vector(target)-o.location).to_track_quat('-Z','Y').to_euler()
teal=mat('Teal lacquer',(.025,.55,.47),.35,.3,cel=True)
white=mat('Ivory shell',(.98,.87,.63),.12,.38,cel=True)
red=mat('Vermilion',(.97,.11,.035),.32,.24,cel=True)
ink=mat('Graphite',(.008,.014,.032),.32,.23)
steel=mat('Steel',(.23,.32,.39),.87,.21)
glass=mat('Night glass',(.008,.019,.042),.49,.22)
floor=mat('Stage',(.088,.111,.152),.71,.085)
rim=mat('Copper line',(1,.27,.045),.1,.26,3)
led=mat('Cyan signal',(.05,.94,1),0,.27,4)
walls=mat('Acoustic lining',(.035,.062,.107),.32,.48)
box('Mirror deck',(0,0,-.10),(36,36,.2),floor)
box('Wall',(0,4,3),(32,.2,8),walls)
for i in range(-15,16):
    x=i*.55
    box('Fin',(x,3.8,2.8),(.10,.22,5.6),ink,.025)
    if i%7==1:
        box('Light strip',(x,3.66,2.5),(.046,.02,4.8),rim,.005)
for z in (.1,.19,3.2):
    box('Track',(0,3.55,z),(25,.05,.035),led if z==.19 else steel,.005)
for j in range(3):
    disc('Platform',(-2.6,2,.19+j*.28),.87,.26,ink)
    disc('Band',(-2.6,2,.33+j*.28),.84,.015,steel if j<2 else rim)
for r in (2.05,2.13):
    b.ops.mesh.primitive_torus_add(major_radius=r,minor_radius=.009,major_segments=160,minor_segments=8,location=(0,0,.004))
    bind('Floor guide',steel if r<2.1 else rim)
place=True
for j in [-1,1]:
    x=j*.31
    ball('Boot',(x,-.075,.177),(.282,.398,.177),ink)
    disc('Ankle',(x,0,.33),.145,.26,steel)
    disc('Sock',(x,0,.39),.162,.074,red)
    ball('Joint',(j*.605,0,1),(.225,.215,.23),ink)
    ball('Arm',(j*.75,-.05,.83),(.185,.236,.336),white).rotation_euler.y=-j*.33
    ball('Glove',(j*.84,-.09,.59),(.192,.218,.185),ink)
ball('Body',(0,0,.85),(.58,.471,.62),teal)
disc('Collar',(0,0,1.295),.46,.148,ink)
disc('Gasket',(0,0,1.32),.475,.046,red)
box('Console',(0,-.456,.885),(.39,.115,.278),ink,.05)
for j in range(4):
    box('Meter',(-.113+j*.075,-.517,.89),(.039,.01,.133),rim if j==3 else led,.003)
ball('Helmet',(0,0,1.955),(.956,.79,.756),white)
ball('Seal',(0,-.364,1.94),(.868,.59,.578),ink)
ball('Visor',(0,-.451,1.943),(.824,.537,.516),glass)
for j in [-1,1]:
    ball('Signal',(j*.254,-.954,1.982),(.052,.029,.13),led).rotation_euler.z=j*.21
    disc('Headphone',(j*.925,0,1.941),.314,.14,ink,'X')
    disc('Headphone',(j*1.008,0,1.941),.238,.063,red,'X')
    disc('Receiver',(j*1.048,0,1.941),.101,.026,steel,'X')
    for k in range(3):
        box('Grille',(j*1.067,-.043+.043*k,1.94),(.01,.015,.104),ink,.003)
disc('Antenna',(.49,.071,2.75),.024,.55,steel)
ball('Beacon',(.49,.071,3.04),(.117,.117,.117),red)
ball('Beacon light',(.49,-.026,3.04),(.051,.047,.049),rim)
place=False
for pos,en,sz,color in [((-3.1,-4.2,6.5),690,3.5,(1,.79,.56)),((3.2,2.1,4.8),1050,2.4,(.28,.7,1)),((4,-3.1,3.4),150,2,(.67,.87,1))]:
    b.ops.object.light_add(type='AREA',location=pos)
    o=b.context.object
    o.data.energy=en
    o.data.size=sz
    o.data.color=color
    aim(o,(0,0,1.4))
b.ops.object.camera_add(location=(3,-10,3.6))
cam=b.context.object
s.camera=cam
cam.data.lens=49
for f,x in [(1,3.2),(24,0),(48,-3.2)]:
    cam.location=(x,-11.8,3.7)
    aim(cam,(0,0,1.00))
    cam.keyframe_insert(data_path='location',frame=f)
    cam.keyframe_insert(data_path='rotation_euler',frame=f)
s.frame_set(1)
p=s.rra
if '--software' in sys.argv:
    p.hip=False
p.tune=True
p.advanced=True
p.ee_samples=48
p.cycles_samples=24
p.subject=hero
p.mode='QUALITY'
p.path='//RRA/'
s.eevee.use_raytracing=True
s.eevee.taa_render_samples=24
s.cycles.samples=24
s.render.filepath='//standard/'
b.ops.object.select_all(action='DESELECT')
for area in b.context.screen.areas:
    if area.type=='VIEW_3D':
        area.spaces.active.region_3d.view_perspective='CAMERA'
        area.spaces.active.overlay.show_overlays=False
if '--software' in sys.argv:
    s.render.resolution_percentage=25
    p.ee_samples=p.cycles_samples=2
b.ops.wm.save_as_mainfile(filepath=str(root/'Studio.blend'))
for mode in ('HYBRID','RENDER'):
    p.mode='NATIVE'
    assert b.ops.rra.render(action=mode)=={'FINISHED'}
    task=addon._active
    limit=time.monotonic()+120
    while addon._active and time.monotonic()<limit:
        addon.poll_job()
        time.sleep(.05)
    print(task.root,addon._status)
    assert addon._status['state']=='complete'
    (root/(mode+'.txt')).write_text(str(task.root),encoding='utf8')
