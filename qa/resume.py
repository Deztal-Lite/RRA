# SPDX-License-Identifier: GPL-3.0-or-later
"""Use an empty test directory. Run 'start', then 'recover' in a fresh Blender."""
import csv
import json
from pathlib import Path
import sys
import time
import bpy
import bl_ext.user_default.rra_render as addon

stage, base = sys.argv[-2:]
base = Path(base).resolve()
project = base / 'fixture.blend'
if stage == 'recover':
    bpy.ops.wm.open_mainfile(filepath=str(project), use_scripts=False)
s = bpy.context.scene
p = s.rra
r = s.render


def run(resume=False, cancel=False, action='RENDER'):
    assert bpy.ops.rra.render(action=action, animation=True, resume=resume) == {'FINISHED'}
    task = addon._active
    print('RUN', task.run, flush=True)
    if p.retain:
        try:
            lock = addon.checkpoint.acquire(task.root)
        except ValueError:
            pass
        else:
            addon.checkpoint.release(lock)
            raise AssertionError('concurrent writer')
    end = time.monotonic()+180
    while addon._active:
        addon.poll_job()
        if time.monotonic() > end:
            bpy.ops.rra.cancel()
            raise AssertionError('timeout')
        if cancel and addon._status.get('completed', 0) and addon._active:
            bpy.ops.rra.cancel()
        time.sleep(.02)
    print(addon._status, flush=True)
    if addon._status['state'] == 'failed':
        print((task.run/'render.log').read_text(errors='replace')[-2000:])
    assert addon._status['state'] == ('cancelled' if cancel else 'complete')
    assert not task.scratch.exists()
    return task


def reject():
    try:
        bpy.ops.rra.render(animation=True, resume=True)
    except RuntimeError as e:
        print('EXPECTED', e)
    assert not addon._active


def stamp(path):
    return path.stat().st_mtime_ns, addon.checkpoint.digest(path)


def setup():
    base.mkdir(parents=True, exist_ok=False)
    p.path = str(base)
    p.hip = False
    p.parallel = True
    p.retain = True
    p.cycles_samples = 2
    p.ee_samples = 2
    p.mode = 'BALANCED'
    r.engine = 'CYCLES'
    r.resolution_x, r.resolution_y, r.resolution_percentage = 191, 117, 100
    s.frame_start, s.frame_end, s.frame_step = 1, 17, 2
    s.frame_set(1)
    for f, x in ((1, -1), (17, 1)):
        bpy.data.objects['Cube'].location.x = x
        bpy.data.objects['Cube'].keyframe_insert('location', frame=f)
    s.frame_set(1)


if stage == 'start':
    setup()
    bpy.ops.wm.save_as_mainfile(filepath=str(project))
    task = run(cancel=True)
    (base/'folder.txt').write_text(str(task.root), encoding='utf8')
    assert (task.root/'snapshot.blend').exists()
elif stage == 'recover':
    folder = Path((base/'folder.txt').read_text(encoding='utf8'))
    p.resume_path = str(folder)
    before = {path:stamp(path) for path in folder.glob('frame*.png')}
    assert 0 < len(before) < 9
    p.cycles_samples += 1
    reject()
    p.cycles_samples -= 1
    s.frame_step = 1
    reject()
    s.frame_step = 2
    s.frame_end = 19
    reject()
    s.frame_end = 17
    task = run(True)
    assert addon._status['skipped'] == len(before)
    assert addon._status['parallel'] and addon._status['texture_hits'] == 8-len(before)
    assert all(stamp(k)==v for k,v in before.items())
    frames = sorted(folder.glob('frame*.png'))
    assert [int(f.stem[6:]) for f in frames] == list(range(1,18,2))
    before = {path:stamp(path) for path in frames}
    frames[1].write_bytes(frames[1].read_bytes()[:-9])
    frames[4].unlink()
    frames[6].write_bytes(frames[0].read_bytes())
    task = run(True)
    assert addon._status['skipped'] == 6 and addon._status['damaged_files'] == 2
    assert addon._status['missing_files'] == 1
    assert len(list((task.run/'replaced').glob('*.png'))) == 2
    with (task.run/'frames.csv').open() as f:
        assert [int(row['frame']) for row in csv.DictReader(f)] == [3,9,13]
    for i, path in enumerate(frames):
        if i not in (1,4,6):
            assert stamp(path) == before[path]
    task = run(True)
    assert addon._status['skipped']==9 and not (task.run/'frames.csv').exists()
    p.parallel = False
    p.retain = False
    serial = run()
    assert all(stamp(path)[1] == stamp(serial.root/path.name)[1] for path in frames)
    print("SERIAL_PARALLEL_IDENTICAL")
elif stage == 'alpha':
    setup()
    r.engine = 'BLENDER_EEVEE'
    r.film_transparent = True
    s.frame_end, s.frame_step = 4, 1
    p.stability = True
    tree = bpy.data.node_groups.new('Test', 'CompositorNodeTree')
    s.compositing_node_group = tree
    r.use_compositing = True
    tree.interface.new_socket(name='Image', in_out='OUTPUT', socket_type='NodeSocketColor')
    view = s.view_layers[0]
    view.use_pass_z = True
    aov = view.aovs.add()
    aov.name = 'ColorID'
    aov.type = 'COLOR'
    source = tree.nodes.new('CompositorNodeRLayers')
    view.update_render_passes()
    mix = tree.nodes.new('ShaderNodeMix')
    mix.data_type = 'RGBA'
    tree.links.new(source.outputs['Image'], mix.inputs[6])
    tree.links.new(source.outputs['ColorID'], mix.inputs[7])
    tree.links.new(source.outputs['Depth'], mix.inputs[0])
    tree.links.new(mix.outputs[2],tree.nodes.new('NodeGroupOutput').inputs[0])
    bpy.ops.wm.save_as_mainfile(filepath=str(project))
    task = run()
    assert addon._status['intermediate']=='EXR'
    assert set(addon._status['passes']) == {'Image','Depth','ColorID'}
    frames = sorted(task.root.glob('frame*.png'))
    frames[0].unlink()
    frames[2].unlink()
    result = run(True)
    with (result.run/'quality.csv').open() as f:
        assert [row['history'] for row in csv.DictReader(f)] == ['first','gap']
elif stage == 'hybrid':
    setup()
    s.frame_end, s.frame_step = 2, 1
    p.compact = True
    p.keep_layers = True
    p.split_source = 'SELECTION'
    bpy.ops.mesh.primitive_plane_add(size=10, location=(0,0,-1))
    bpy.ops.object.select_all(action='DESELECT')
    bpy.data.objects['Cube'].select_set(True)
    bpy.ops.wm.save_as_mainfile(filepath=str(project))
    task = run(action='HYBRID')
    assert not addon._status['persistent'] and not addon._status['texture_cache']
    image = task.root/'frame_000002.png'
    before = stamp(image)
    layer = task.root/'layers'/'subject_000002.exr'
    layer.unlink()
    result = run(True, action='HYBRID')
    assert stamp(image)==before and layer.is_file() and addon._status['skipped']==1
else:
    raise ValueError(stage)
print('RRA_RESUME_PASS', stage, flush=True)
