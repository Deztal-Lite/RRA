# SPDX-License-Identifier: GPL-3.0-or-later
"""Run 'start' in 0.5.3, then 'recover' in 0.5.4, on one fresh local folder."""
from pathlib import Path
import time
import sys
import bpy
import bl_ext.user_default.rra_render as addon

stage, path = sys.argv[-2:]
root = Path(path).resolve()
fixture = root / 'fixture.blend'
if stage == 'start':
    root.mkdir()
elif stage == 'recover':
    bpy.ops.wm.open_mainfile(filepath=str(fixture), use_scripts=False)
else:
    raise ValueError(stage)
s = bpy.context.scene
p = s.rra


def launch(resume, kind):
    assert bpy.ops.rra.render(animation=True, resume=resume) == {'FINISHED'}
    task = addon._active
    end = time.monotonic() + 240
    while addon._active:
        if time.monotonic() > end:
            bpy.ops.rra.cancel()
            raise TimeoutError(kind)
        addon.poll_job()
        time.sleep(.03)
    result = addon._status
    print('RESULT', kind, result, flush=True)
    assert result['state'] == 'complete' and result['completed'] == 4
    assert not task.scratch.exists()
    if kind:
        assert result['intermediate'] == kind
        if resume:
            assert result['skipped'] == 3 and result['missing_files'] == 1
    else:
        assert result['skipped'] == 4 and not (task.run / 'frames.csv').exists()
    return task.root


if stage == 'start':
    assert not hasattr(p, 'transfer')
    s.render.engine = 'BLENDER_EEVEE'
    s.render.resolution_x, s.render.resolution_y, s.render.resolution_percentage = 907, 529, 100
    s.render.use_compositing = s.render.film_transparent = False
    s.frame_start, s.frame_end, s.frame_step = 3, 9, 2
    p.mode, p.parallel, p.retain, p.auto_budget, p.ee_samples = 'BALANCED', True, True, True, 4
    p.path = str(root)
    for frame, x in ((3, -1.), (9, 1.)):
        bpy.context.object.location.x = x
        bpy.context.object.keyframe_insert('location', frame=frame)
    s.frame_set(3)
    bpy.ops.wm.save_as_mainfile(filepath=str(fixture))
    job = launch(False, 'TGA_MAPPED')
    assert 'transfer' not in addon.checkpoint.load(job / 'job.json')
else:
    assert p.transfer == 'AUTO'
    job, = root.glob('RRA_*')
    assert 'transfer' not in addon.checkpoint.load(job / 'job.json')
    p.resume_path = str(job)
    snapshot = addon.checkpoint.digest(job / 'snapshot.blend')
    for index, (setting, result) in enumerate((
            ('AUTO', 'TIFF_MAPPED'), ('TGA', 'TGA_MAPPED'), ('PNG', 'PNG'))):
        frames = sorted(job.glob('frame_*.png'))
        assert len(frames) == 4
        before = {f: (f.stat().st_mtime_ns, addon.checkpoint.digest(f)) for f in frames}
        target = frames[index]
        # Keep the original as an independent reference, outside the published set.
        reference = root / ('original-' + target.name)
        target.rename(reference)
        p.transfer = setting
        assert launch(True, result) == job
        assert addon.checkpoint.valid_png(target, (907, 529), False)
        for f in frames:
            if f != target:
                assert before[f] == (f.stat().st_mtime_ns, addon.checkpoint.digest(f))
        assert snapshot == addon.checkpoint.digest(job / 'snapshot.blend')
    assert launch(True, None) == job
    p.ee_samples += 1
    try:
        bpy.ops.rra.render(animation=True, resume=True)
    except RuntimeError as exc:
        assert 'ee_samples' in str(exc)
    else:
        raise AssertionError('image parameter changed')
    assert not addon._active
print('RRA_TRANSFER_RESUME_PASS', stage)
