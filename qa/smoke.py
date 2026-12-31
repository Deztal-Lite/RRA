"""Run using Blender with the extension installed in an isolated user_default repo."""
import bpy
import importlib
import os
import sys
import time
import struct
import json
from pathlib import Path

addon = importlib.import_module("bl_ext.user_default.rra_render")
out = Path(sys.argv[-1]).resolve()
out.mkdir(parents=True,exist_ok=True)
s = bpy.context.scene
r = s.render
s.rra.path = str(out)
if '--software' in sys.argv:
    s.rra.hip=False
s.frame_start = 1
s.frame_end = 5
s.frame_step = 2
s.frame_set(3)
r.resolution_x, r.resolution_y = 964, 548
r.resolution_percentage = 75
r.filepath = str(out / "NEVER_WRITE_")
s.rra.cycles_samples = 8
s.rra.ee_samples = 8
s.rra.tune = True
s.rra.rt = '4'
s.rra.gi = '2'
s.rra.reuse = True
s.rra.sharp = 0.35
if s.compositing_node_group is None:
    g=bpy.data.node_groups.new("test_compositor","CompositorNodeTree")
    s.compositing_node_group=g
    g.interface.new_socket(name="Image", in_out="OUTPUT", socket_type="NodeSocketColor")
    layers=g.nodes.new('CompositorNodeRLayers')
    dest=g.nodes.new('NodeGroupOutput')
    g.links.new(layers.outputs["Image"],dest.inputs["Image"])
    export=g.nodes.new('CompositorNodeOutputFile')
    export.directory=str(out/"FORBIDDEN")
    g.links.new(layers.outputs["Image"],export.inputs[0])
r.use_compositing=True

def snap():
    return (bpy.data.filepath,r.engine,r.resolution_x,r.resolution_y,r.resolution_percentage,
            r.filepath,r.image_settings.file_format,r.use_persistent_data,s.frame_current,
            s.eevee.use_raytracing,s.eevee.taa_render_samples,s.cycles.samples,s.cycles.device,
            bpy.context.preferences.addons['cycles'].preferences.compute_device_type,
            next(node.mute for node in s.compositing_node_group.nodes if node.type=='OUTPUT_FILE'))


def run(engine,mode,anim,cancel=False):
    s.rra.mode=mode
    r.engine=engine
    before=snap()
    print('START',before,mode,anim,flush=True)
    assert bpy.ops.rra.render(animation=anim)=={'FINISHED'}
    task=addon._active
    print(task.root,flush=True)
    t=time.monotonic()
    while addon._active:
        assert time.monotonic()-t<140
        addon.poll_job()
        if cancel and addon._active and addon._status.get('completed',0)>0:
            bpy.ops.rra.cancel()
        time.sleep(.05)
    assert before==snap(),(before,snap())
    print(addon._status,flush=True)
    assert not (task.root / '_temp').exists()
    assert not (out/'FORBIDDEN').exists()
    assert not list(out.glob("NEVER_WRITE*"))
    if cancel:
        assert addon._status['state']=='cancelled'
        assert task.process.poll() is not None
        assert len(list(task.root.glob('frame_*.png'))) >= 1
        return
    if addon._status['state']!='complete':
        print((task.root/'render.log').read_text(errors='replace')[-3000:])
        raise AssertionError('no completion')
    frames=[1,3,5] if anim else [3]
    assert len(list(task.root.glob('frame_*.png')))==len(frames)
    for frame in frames:
        pic=task.root/f'frame_{frame:06d}.png'
        h=pic.read_bytes()
        assert struct.unpack('>II',h[16:24])==(723,411)
        assert h[25]==(6 if mode=='NATIVE' or engine=='BLENDER_EEVEE' else 2)
        assert h[-8:-4]==b'IEND'
    if engine=='CYCLES':
        assert addon._status['persistent']==(anim and s.rra.reuse)
        if s.rra.hip:
            assert any('AMD' in name for name in addon._status['device'])
        else:
            assert addon._status['device']=='CPU'
    else:
        assert addon._status['rt']=='4' and addon._status['gi']=='2'
    assert addon._status['samples']==8

run('BLENDER_EEVEE','BALANCED',False)
run('CYCLES','QUALITY',True)
run('BLENDER_EEVEE','NATIVE',True)
run('CYCLES','NATIVE',False)
s.frame_end=55
run('BLENDER_EEVEE','FAST',True,True)
s.rra.mode='FAST'
r.film_transparent=True
assert addon.plan(s,False)['precompose']
run('BLENDER_EEVEE','FAST',False)
print('RRA_TEST_PASS',flush=True)
