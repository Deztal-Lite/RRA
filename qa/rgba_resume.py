# SPDX-License-Identifier: GPL-3.0-or-later
"""Start on 0.5.6 or 0.5.7 and recover in a newer isolated installation."""
from pathlib import Path
import csv
import sys
import time
import bpy
import bl_ext.user_default.rra_render as addon

stage,dest=sys.argv[-2:]
base=Path(dest).resolve()
project=base/'colors.blend'
if stage=='recover':
    assert bpy.ops.wm.open_mainfile(filepath=str(project),use_scripts=False)=={'FINISHED'}
elif stage in ('start','cancel'):
    base.mkdir()
else:
    raise ValueError(stage)
s=bpy.context.scene
r=s.render
p=s.rra
cp=addon.checkpoint
count=20 if stage=='cancel' else 6
size=(1001,563)


def launch(retry=False,cancel=False):
    assert bpy.ops.rra.render(animation=True,resume=retry)=={'FINISHED'}
    task=addon._active
    assert task.root.parent==base
    deadline=time.monotonic()+240
    while addon._active:
        addon.poll_job()
        if cancel and addon._active and addon._status.get('completed',0)>=2:
            bpy.ops.rra.cancel()
        if time.monotonic()>deadline:
            if addon._active:
                bpy.ops.rra.cancel()
            raise TimeoutError
        time.sleep(.02)
    info=addon._status
    print(task.run,info,flush=True)
    assert info['state']==('cancelled' if cancel else 'complete')
    assert not task.scratch.exists()
    if not cancel:
        assert info['completed']==count
    return task,info


def stamp(path):
    return path.stat().st_mtime_ns,cp.digest(path)


def verify(folder):
    images=sorted(folder.glob('frame_*.png'))
    for path in images:
        actual=cp.png_digest(path,size,True)
        assert actual and actual==(folder/'checksums'/(path.name+'.sha256')).read_bytes()
    return images


if stage!='recover':
    s.frame_start,s.frame_end,s.frame_step=1,count,1
    r.resolution_x,r.resolution_y,r.resolution_percentage=*size,100
    r.engine='BLENDER_EEVEE'
    r.film_transparent=True
    r.use_compositing=False
    p.path=str(base)
    p.retain=p.stability=p.parallel=True
    p.ee_samples=4
    p.mode='BALANCED'
    for f,x in ((1,-.3),(count,.3)):
        bpy.context.object.location.x=x
        bpy.context.object.keyframe_insert('location',frame=f)
    s.frame_set(1)
    assert bpy.ops.wm.save_as_mainfile(filepath=str(project))=={'FINISHED'}
    task,status=launch(cancel=stage=='cancel')
    folder=task.root
else:
    folder,=base.glob('RRA_*')

if stage=='start':
    sealed=cp.load(folder/'job.json')
    assert 'upscaler' not in sealed and 'temporal_quality' not in sealed
    assert ('fast_rgba' in sealed)==hasattr(p,'fast_rgba')
    assert len(verify(folder))==count
else:
    p.resume_path=str(folder)
    p.restore_history=True
    if stage=='cancel':
        before={f:stamp(f) for f in verify(folder)}
        assert 2<=len(before)<count
        task,status=launch(retry=True)
        assert status['skipped']==len(before) and status['rgba_frames']==count-len(before)
        assert len(verify(folder))==count and all(stamp(f)==v for f,v in before.items())
    else:
        assert p.fast_rgba
        for enabled,frames in ((True,(2,4)),(False,(3,5))):
            p.fast_rgba=enabled
            names=[f'frame_{n:06d}.png' for n in frames]
            files=[*verify(folder),*(folder/'checksums').glob('*.sha256'),
                   folder/'checkpoint.json',folder/'job.json',folder/'snapshot.blend']
            preserved={f:stamp(f) for f in files if f.name.removesuffix('.sha256') not in names}
            for name in names:
                (folder/name).rename(base/name)
            (folder/names[-1]).write_bytes(b'invalid test image')
            task,info=launch(retry=True)
            assert info['rgba_frames']==(2 if enabled else 0)
            assert info['rgba_async']==enabled and info['history_segments']==2
            assert info['skipped']==4 and info['missing_files']==info['damaged_files']==1
            assert (task.run/'replaced'/names[-1]).read_bytes()==b'invalid test image'
            assert len(verify(folder))==6 and all(stamp(f)==v for f,v in preserved.items())
            with (task.run/'pipeline.csv').open() as f:
                rows=list(csv.DictReader(f))
            assert [int(row['frame']) for row in rows]==list(frames)
            assert all(int(row['staged_tiff'])==int(enabled) for row in rows)
        task,info=launch(retry=True)
        assert info['skipped']==6 and not (task.run/'pipeline.csv').exists()
        p.ee_samples+=1
        try:
            bpy.ops.rra.render(animation=True,resume=True)
        except RuntimeError as error:
            assert 'ee_samples' in str(error)
        else:
            raise AssertionError('changed image settings accepted')
print('RRA_RGBA_RESUME_PASS',stage)
