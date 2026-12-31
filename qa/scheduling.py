# SPDX-License-Identifier: GPL-3.0-or-later
"""Compare identical Cycles frames with three different scheduling decisions."""
import sys
import csv
import time
import bpy
import bl_ext.user_default.rra_render as addon

s = bpy.context.scene
p = s.rra
p.path = sys.argv[-1]
p.hip = '--hardware' in sys.argv
p.parallel = True
p.auto_budget = False
p.mode = 'FAST'
p.cycles_samples = 2
s.render.engine = 'CYCLES'
s.render.resolution_x, s.render.resolution_y, s.render.resolution_percentage = 1280, 720, 100
s.frame_start, s.frame_end, s.frame_step = 1, 3, 1
for f, x in enumerate((-1., 0., 1.), 1):
    ob = bpy.data.objects['Cube']
    ob.location.x = x
    ob.keyframe_insert('location', frame=f)
s.frame_set(1)
reference = None
for budget, compact, mode in [(16, False, 'publish'), (64, False, 'scale_encode'),
                               (64, True, 'compact')]:
    p.budget, p.compact = budget, compact
    assert bpy.ops.rra.render(animation=True) == {'FINISHED'}
    task = addon._active
    end = time.monotonic()+240
    while addon._active:
        if time.monotonic() > end:
            bpy.ops.rra.cancel()
            raise AssertionError('timeout')
        addon.poll_job()
        time.sleep(.04)
    status = addon._status
    print(task.root, status, flush=True)
    assert status['state']=='complete' and not task.scratch.exists()
    assert status['parallel_mode']==mode and status['parallel'] != compact
    assert status['intermediate']==('PNG' if mode=='scale_encode' else 'TARGA_RAW')
    with (task.root/'post.csv').open() as log:
        parts=list(csv.DictReader(log))
    assert [int(r['frame']) for r in parts]==[1,2,3]
    assert all(float(r['encode_seconds'])>0 and float(r['read_scale_seconds'])>0 for r in parts)
    assert all(float(r['wait_seconds'])>=0 for r in parts)
    if compact:
        assert all(float(r['wait_seconds'])==0 for r in parts)
    assert status['reserved_bytes'] <= budget * 2**20
    assert status['texture_hits'] == (2 if mode=='scale_encode' else 0)
    if p.hip:
        assert 'AMD' in status['fsr_device'] and any('AMD' in d for d in status['device'])
    else:
        assert status['device']=='CPU' and 'WARP' in status['fsr_device']
    frames = sorted(task.root.glob('frame_*.png'))
    assert len(frames)==3
    hashes = [addon.checkpoint.png_digest(path, (1280,720), False) for path in frames]
    assert all(hashes) and len(set(hashes)) == 3
    if reference is None:
        reference = hashes
    elif not (p.hip and compact):
        # Compact on HIP also changes the denoiser from GPU to CPU.
        assert hashes == reference
print('RRA_SCHEDULING_PASS')
