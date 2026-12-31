# SPDX-License-Identifier: GPL-3.0-or-later
"""In isolated Blender, open examples/Motion.blend -- <case> <width> <frames> <new directory>."""
from pathlib import Path
import csv
import statistics
import sys
import time

import bpy
import bl_ext.user_default.rra_render as addon

case, width, length, root = sys.argv[-4:]
root = Path(root).resolve()
root.mkdir(parents=True)
width, length = int(width), int(length)
s = bpy.context.scene
p, r = s.rra, s.render
assert Path(bpy.data.filepath).name == 'Motion.blend' and p.subject
assert case in ('film','nodes','both','compact','stable','standard','compat')
assert 2 <= length <= 40
s.use_preview_range = False
s.frame_start, s.frame_end, s.frame_step = 16, 15+length, 1
s.frame_set(16)
p.path, p.mode, p.ee_samples = str(root), 'BALANCED', 8
p.parallel, p.auto_budget, p.retain = False, True, False
if '--parallel' in sys.argv:
    p.parallel=True
if '--blender-output' in sys.argv:
    p.fast_rgba=False
p.stability, p.compact, p.patch = case=='stable', case=='compact', False
p.tune, p.rt, p.gi, p.sharp, p.guard = True, '2', '2', .2, True
r.engine='BLENDER_EEVEE'
r.resolution_x, r.resolution_y, r.resolution_percentage = width, round(width*9/16), 100
r.film_transparent = case not in ('nodes','compact','compat')
r.use_compositing = case in ('nodes','both','compact','stable','compat')
if case=='compat':
    p.fast_exr=False
if case == 'standard':
    s.view_settings.view_transform = 'Standard'
if r.film_transparent:
    keep = set(p.subject.all_objects)
    for ob in s.objects:
        if ob.type=='MESH' and ob not in keep:
            ob.hide_render=True
if r.use_compositing:
    tree=bpy.data.node_groups.new('Guided grade','CompositorNodeTree')
    s.compositing_node_group=tree
    tree.interface.new_socket(name='Image',in_out='OUTPUT',socket_type='NodeSocketColor')
    layer=s.view_layers[0]
    layer.use_pass_z=True
    aov=layer.aovs.add()
    aov.name, aov.type = 'TintID','COLOR'
    for i, material in enumerate(bpy.data.materials):
        if not material.node_tree or material.library:
            continue
        node=material.node_tree.nodes.new('ShaderNodeOutputAOV')
        node.aov_name=aov.name
        node.inputs['Color'].default_value=(.1*(i%4),.25,.15+.1*(i%5),1)
    source=tree.nodes.new('CompositorNodeRLayers')
    layer.update_render_passes()
    depth=tree.nodes.new('ShaderNodeMath')
    depth.operation='MULTIPLY'
    depth.inputs[1].default_value=.013
    tree.links.new(source.outputs['Depth'],depth.inputs[0])
    mix=tree.nodes.new('ShaderNodeMix')
    mix.data_type='RGBA'
    tree.links.new(source.outputs['Image'],mix.inputs[6])
    tree.links.new(source.outputs[aov.name],mix.inputs[7])
    tree.links.new(depth.outputs[0],mix.inputs[0])
    alpha=tree.nodes.new('CompositorNodeSetAlpha')
    tree.links.new(mix.outputs[2],alpha.inputs['Image'])
    tree.links.new(source.outputs['Alpha'],alpha.inputs['Alpha'])
    tree.links.new(alpha.outputs[0],tree.nodes.new('NodeGroupOutput').inputs[0])

if '--replay' in sys.argv:
    # Same scene setup as the full benchmark. Replay precisely one set of
    # private EXRs, including the original auxiliary indexing algorithm.
    import ctypes as ct
    import shutil
    import numpy as np
    from types import SimpleNamespace
    from bl_ext.user_default.rra_render import advanced,composite,exr_io
    compare_png='--save-replay' in sys.argv
    assert case in (('nodes','both','film') if compare_png else ('nodes','both')) and hasattr(p,'fast_exr')
    frame=(21 if case=='nodes' else 25) if compare_png else (24 if case=='nodes' else 20)
    s.frame_set(frame)
    r.image_settings.file_format='PNG'
    r.image_settings.color_mode='RGBA'
    r.image_settings.color_depth='8'
    r.image_settings.compression=10
    s.eevee.use_raytracing=True
    s.eevee.ray_tracing_method='SCREEN'
    s.eevee.ray_tracing_options.resolution_scale=p.rt
    s.eevee.use_fast_gi=True
    s.eevee.fast_gi_resolution=p.gi
    job=addon.plan(s,True)
    scratch=root/'_temp'
    scratch.mkdir()
    dll=ct.CDLL(str(Path(addon.__file__).with_name('rra_fsr.dll')))
    dll.decode.argtypes=[ct.c_wchar_p,ct.c_uint,ct.c_uint,ct.c_void_p]
    assert dll.init(ct.create_unicode_buffer(128))==0
    info=dict(exr_policy='disabled',exr_blender=0,exr_mapped=0,exr_fallbacks=0)
    replay=False
    def render(scene,path):
        if scene!=s:
            advanced.render(scene,path)
            return
        if replay:
            for original in root.glob('*.exr'):
                shutil.copy2(original,scratch/original.name)
        else:
            advanced.render(scene,path)
            for original in scratch.glob('*.exr'):
                shutil.copy2(original,root/original.name)
    def expand(src,dst,xs,ys):
        for y in range(0,len(ys),128):
            dst[y:y+128]=src[ys[y:y+128,None],xs]
    io=SimpleNamespace(read=exr_io.read,expand=expand)
    tools=SimpleNamespace(read_linear=advanced.read_linear,render=render)
    pipe=composite.Pipeline(s,job,root,tools,dll,True,io,info)
    w,h=job['target']
    pixels=[]
    for replay in (False,True):
        if replay:
            info['exr_policy']='auto'
            io.expand=exr_io.expand
        dest=root/('mapped.png' if replay else 'reference.png')
        pipe.capture(frame,0,job['internal'],p.ee_samples,dest)
        image=np.empty((h,w,4),np.uint8)
        assert dll.decode(str(dest),w,h,image.ctypes.data)==0
        pixels.append(image)
    if compare_png:
        from bl_ext.user_default.rra_render import checkpoint,rgba_output,staging
        from concurrent.futures import ThreadPoolExecutor
        dll.deflate_rgb.argtypes=[ct.c_void_p,ct.c_uint,ct.c_void_p,ct.c_uint,ct.c_int]
        saver=rgba_output.Saver(pipe,staging,'auto')
        direct=root/'fast.png'
        raw,meta=saver.render(direct,frame)
        assert raw.suffix=='.tif' and meta
        with ThreadPoolExecutor(3) as pool:
            def save(data):
                return checkpoint.encode_png(direct,data,True,True,deflate_rgb=dll.deflate_rgb,
                                             tags=meta,executor=pool)
            stamp=rgba_output.with_pixels(raw,(w,h),staging,save)
        raw.unlink()
        assert stamp==checkpoint.png_digest(direct,(w,h),True)
        actual=np.empty_like(pixels[0])
        assert dll.decode(str(direct),w,h,actual.ctypes.data)==0
        assert np.array_equal(actual,pixels[1]),np.count_nonzero(actual!=pixels[1])
        print('RRA_SAVE_REPLAY_PASS',case,frame,flush=True)
    dll.release_gpu()
    assert info['exr_mapped']==info['exr_blender']==(1 if case=='film' else 3)
    assert np.array_equal(*pixels)
    sw,sh=job['internal']
    for source in root.glob('*.exr'):
        original=advanced.read_linear(source,sw,sh)
        mapped=np.empty_like(original)
        assert exr_io.read(source,mapped,source.name!='source.exr')
        assert np.array_equal(original.view('u4'),mapped.view('u4')),source
        if source.name!='source.exr':
            exr_io.expand(mapped,pipe.buffer,pipe.xs,pipe.ys)
            for y in range(0,h,128):
                assert np.array_equal(pipe.buffer[y:y+128],original[pipe.ys[y:y+128,None],pipe.xs])
    print('RRA_EXR_REPLAY_PASS',case,frame,info,flush=True)
    sys.exit(0)

before=(s.frame_current, r.filepath, r.resolution_x, s.compositing_node_group, bpy.data.filepath)
assert bpy.ops.rra.render(animation=True)=={'FINISHED'}
task=addon._active
deadline=time.monotonic()+360
while addon._active:
    if time.monotonic()>deadline:
        bpy.ops.rra.cancel()
        raise TimeoutError
    addon.poll_job()
    time.sleep(.04)
status=addon._status
print('RESULT',task.root,status,flush=True)
assert status['state']=='complete' and status['completed']==length
assert not status['shadow_warnings'] and not task.scratch.exists()
assert before==(s.frame_current, r.filepath, r.resolution_x, s.compositing_node_group, bpy.data.filepath)
assert set(status['passes'])==({'Image','Depth','TintID'} if r.use_compositing else {'Image'})
if hasattr(p,'fast_exr'):
    policy = 'disabled' if case=='compat' else 'compact' if case=='compact' else 'auto'
    count = len(status['passes'])*length
    assert status['exr_policy']==policy
    assert status['exr_mapped']==(count if policy=='auto' else 0)
    assert status['exr_blender']==count-status['exr_mapped']
if hasattr(p,'fast_rgba'):
    fast=p.fast_rgba and not p.compact
    assert status['rgba_frames']==(length if fast else 0),status
    assert status['rgba_png_bytes']==(sum(f.stat().st_size for f in task.root.glob('frame_*.png')) if fast else 0)
with (task.root/'pipeline.csv').open() as stream:
    rows=list(csv.DictReader(stream))
assert [int(row['frame']) for row in rows]==list(range(16,16+length))
print('MEAN_MS_AFTER_FIRST', {k:round(statistics.mean(float(row[k]) for row in rows[1:])*1000,3)
                              for k in rows[0] if k not in ('frame','exr_mapped','exr_blender','staged_tiff')})
print('RRA_COMPOSE_BENCH_PASS',case,width,length,flush=True)
