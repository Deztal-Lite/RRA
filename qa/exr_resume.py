# SPDX-License-Identifier: GPL-3.0-or-later
"""Run start under 0.5.5 and recover under 0.5.6 in two isolated profiles."""
from pathlib import Path
import sys
import time
import bpy
import bl_ext.user_default.rra_render as addon

stage,dest=sys.argv[-2:]
base=Path(dest).resolve()
fixture=base/'test.blend'
cp=addon.checkpoint
if stage=='start':
    base.mkdir()
elif stage=='recover':
    assert bpy.ops.wm.open_mainfile(filepath=str(fixture),use_scripts=False)=={'FINISHED'}
else:
    raise ValueError(stage)
s=bpy.context.scene
p=s.rra


def launch(retry=False):
    assert bpy.ops.rra.render(animation=True,resume=retry)=={'FINISHED'}
    task=addon._active
    limit=time.monotonic()+180
    while addon._active:
        if time.monotonic()>limit:
            bpy.ops.rra.cancel()
            raise TimeoutError
        addon.poll_job()
        time.sleep(.03)
    status=addon._status
    print(task.run,status,flush=True)
    assert status['state']=='complete' and status['completed']==5 and not task.scratch.exists()
    assert task.root.parent==base
    return task,status


if stage=='start':
    assert not hasattr(p,'fast_exr')
    s.frame_start,s.frame_end,s.frame_step=1,5,1
    s.render.engine='BLENDER_EEVEE'
    s.render.resolution_x,s.render.resolution_y,s.render.resolution_percentage=641,359,100
    s.render.film_transparent=True
    s.render.use_compositing=False
    p.mode,p.ee_samples,p.path='BALANCED',4,str(base)
    p.retain=p.stability=p.parallel=True
    for f,x in [(1,-.1),(5,.1)]:
        bpy.context.object.location.x=x
        bpy.context.object.keyframe_insert('location',frame=f)
    s.frame_set(1)
    assert bpy.ops.wm.save_as_mainfile(filepath=str(fixture))=={'FINISHED'}
    task,status=launch()
    assert status['temporal']=='light_compositor'
else:
    folder,=base.glob('RRA_*')
    assert 'fast_exr' not in cp.load(folder/'job.json')
    p.resume_path=str(folder)
    p.restore_history=True
    def stamp(path):
        return cp.digest(path),path.stat().st_mtime_ns
    for enabled,frame in ((True,3),(False,4)):
        p.fast_exr=enabled
        target=folder/f'frame_{frame:06d}.png'
        reference=base/target.name
        before={path:stamp(path) for path in list(folder.glob('frame_*.png'))+
                list((folder/'checksums').glob('*.sha256'))+
                [folder/'job.json',folder/'checkpoint.json',folder/'snapshot.blend']
                if path.name not in (target.name,target.name+'.sha256')}
        target.rename(reference)
        task,result=launch(True)
        assert result['skipped']==4 and result['missing_files']==1
        assert result['exr_mapped']==int(enabled) and result['exr_blender']==int(not enabled)
        assert result['resume_history']=='png' and result['history_segments']==1
        assert all(stamp(k)==v for k,v in before.items())
        assert cp.png_digest(target,(641,359),True)==(folder/'checksums'/(target.name+'.sha256')).read_bytes()
    task,status=launch(True)
    assert status['skipped']==5 and not (task.run/'pipeline.csv').exists()
    p.sharp=.05
    try:
        bpy.ops.rra.render(animation=True,resume=True)
    except RuntimeError as error:
        assert 'sharp' in str(error)
    else:
        raise AssertionError('changed image settings accepted')
print('RRA_EXR_RESUME_PASS',stage)
