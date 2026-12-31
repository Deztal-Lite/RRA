# SPDX-License-Identifier: GPL-3.0-or-later
"""Exercise fixed-disk mapping, manual fallback and non-contiguous EEVEE repair."""
from pathlib import Path
import sys,time
import bpy
import bl_ext.user_default.rra_render as addon

base=Path(sys.argv[-1]).resolve()/'mapped'
base.mkdir()
s=bpy.context.scene
s.render.engine='BLENDER_EEVEE'
s.render.resolution_x,s.render.resolution_y,s.render.resolution_percentage=3840,2160,100
s.frame_start,s.frame_end,s.frame_step=1,7,2
s.render.use_compositing=False
p=s.rra
p.mode='BALANCED'
p.parallel=True
p.ee_samples=2
p.retain=True
p.budget=160
p.path=str(base)
for f,x in ((1,-1.),(7,1.)):
    bpy.context.object.location.x=x
    bpy.context.object.keyframe_insert('location',frame=f)
s.frame_set(1)
bpy.ops.wm.save_as_mainfile(filepath=str(base/'fixture.blend'))

def run(auto,recover=False):
    p.auto_budget=auto
    assert bpy.ops.rra.render(animation=True,resume=recover)=={'FINISHED'}
    t=addon._active
    deadline=time.monotonic()+180
    while addon._active:
        if time.monotonic()>deadline:
            bpy.ops.rra.cancel()
            raise TimeoutError
        addon.poll_job()
        time.sleep(.03)
    r=addon._status
    print(r,flush=True)
    assert r['state']=='complete' and r['completed']==4 and not t.scratch.exists()
    assert r['parallel_mode']==('scale_encode' if auto else 'publish')
    assert r['intermediate']=='TIFF_MAPPED'
    assert r['temporary_frames']==(2 if recover else 4)
    assert r['texture_hits']==((1 if recover else 3) if auto else 0)
    assert r['budget_bytes']==(192 if auto else 160)*2**20
    if recover:
        assert r['skipped']==2 and r['damaged_files']==1 and r['missing_files']==1
    return t.root

manual=run(False)
folder=run(True)
p.resume_path=str(folder)
paths=sorted(folder.glob('frame_*.png'))
assert len(paths)==4
def stamp(path):
    return path.stat().st_mtime_ns,addon.checkpoint.digest(path)
before=[stamp(f) for f in paths[::2]]
paths[1].write_bytes(b'invalid test image')
paths[3].unlink()
assert run(True,True)==folder
assert [stamp(f) for f in paths[::2]]==before
for dest in (manual,folder):
    stamps=[addon.checkpoint.png_digest(dest/f.name,(3840,2160),False) for f in paths]
    assert all(stamps) and len(set(stamps))==4
print('RRA_MAPPED_RESUME_PASS')
