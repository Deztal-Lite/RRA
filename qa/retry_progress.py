# SPDX-License-Identifier: GPL-3.0-or-later
"""Publication boundaries and real cancel/retry with an isolated factory scene."""
from pathlib import Path
import sys
import time
from unittest.mock import patch

import bpy
import numpy as np
import bl_ext.user_default.rra_render as addon

cp = addon.checkpoint
base = Path(sys.argv[-1]).resolve()
base.mkdir()
folder = base / 'hybrid'
retry = folder / 'retry'
scratch = retry / '_temp'
scratch.mkdir(parents=True)
(folder/'_temp').mkdir()
(folder/'layers').mkdir()
opts = dict(checkpoint=True, action='HYBRID', mode='NATIVE', keep_layers=True,
            target=[8,8], range=[-1,1,1], animation=True, total=3)
out = cp.Outputs(folder, retry, opts)


def source(path):
    temp = scratch/('test'+path.suffix)
    if path.suffix == '.png':
        cp.encode_png(temp, np.zeros((8,8,4),np.uint8), alpha=True)
    else:
        temp.write_bytes(path.name.encode())
    return temp


def check(count):
    status = dict(state='cancelled',completed=1,skipped=1)
    cp.reconcile(folder, retry, opts, status)
    assert status['completed'] == count and status['skipped'] == 1, status


# -1 already has a valid PNG. 0 is missing all files. 1 is intact.
seed = cp.Outputs(folder, folder, opts)
for frame in (-1,1):
    for path in cp.frame_paths(folder, frame, True):
        if frame == 1 or path.suffix == '.png':
            seed.publish(source(path), path)
assert out.scan([-1,0,1], lambda *_:None) == [-1,0]
for frame, before in ((-1,1),(0,2)):
    png, env, actors = cp.frame_paths(folder, frame, True)
    out.publish(source(env),env)
    check(before)
    out.publish(source(actors),actors)
    check(before+int(frame==-1))
    if frame == 0:
        pending = source(png)
        with patch.object(Path, 'rename', side_effect=OSError('stop after receipt')):
            try:
                out.publish(pending, png)
            except OSError as exc:
                assert 'stop after receipt' in str(exc)
            else:
                raise AssertionError('missed rename boundary')
        check(before)
        pending.rename(png)
    else:
        out.publish(source(png),png)
    check(before+1)
print('Hybrid EXR-only, partial frame, negative frame and PNG rename boundaries passed')

s = bpy.context.scene
p,r = s.rra,s.render
r.engine = 'BLENDER_EEVEE'
r.resolution_x,r.resolution_y,r.resolution_percentage = 640,360,100
r.film_transparent = r.use_compositing = False
s.frame_start,s.frame_end,s.frame_step = 1,20,1
p.path,p.retain,p.parallel,p.mode,p.ee_samples = str(base),True,True,'BALANCED',8
assert bpy.ops.wm.save_as_mainfile(filepath=str(base/'fixture.blend')) == {'FINISHED'}


def run(resume, cancel):
    assert bpy.ops.rra.render(animation=True, resume=resume) == {'FINISHED'}
    task = addon._active
    timeout = time.monotonic()+120
    while addon._active:
        if time.monotonic()>timeout:
            bpy.ops.rra.cancel()
            raise TimeoutError
        addon.poll_job()
        if cancel and addon._active:
            if resume:
                cursor = task.run/'publishing.json'
                if cursor.is_file():
                    attempt = cp.load(cursor)
                    path = task.root/f"frame_{attempt['frame']:06d}.png"
                    if path.is_file() and addon._status.get('completed',0) <= attempt['before']:
                        print('Cancel at publish boundary', attempt, addon._status.get('completed'))
                        bpy.ops.rra.cancel()
            elif addon._status.get('completed',0)>=2:
                bpy.ops.rra.cancel()
        time.sleep(.005)
    status = cp.load(task.run/'result.json')
    assert status['state'] == ('cancelled' if cancel else 'complete'),status
    files = list(task.root.glob('frame_*.png'))
    assert status['completed'] == len(files) and not status.get('count_uncertain'),status
    assert all(cp.png_digest(f,(640,360),False)==(task.root/'checksums'/(f.name+'.sha256')).read_bytes()
               for f in files)
    assert not task.scratch.exists()
    if cancel:
        assert 0<len(files)<20
    return task.root, status


first, a = run(False,True)
second, b = run(True,True)
third, c = run(True,False)
assert first==second==third
assert b['skipped']==a['completed'] and b['completed']>a['completed']
assert c['skipped']==b['completed'] and c['completed']==20
print('RRA_RETRY_PROGRESS_PASS', a['completed'], b['completed'], c['completed'])
