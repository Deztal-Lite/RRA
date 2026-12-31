# SPDX-License-Identifier: GPL-3.0-or-later
"""Use examples/Motion.blend, 6 moving frames in each mode."""
import bpy,sys,time,csv
from pathlib import Path
import bl_ext.user_default.rra_render as addon
s=bpy.context.scene
p=s.rra
if '--software' in sys.argv:
    p.hip=False
p.path=sys.argv[-1]
s.render.resolution_percentage=50
s.frame_start=16
s.frame_end=21
s.frame_set(16)
if '--software' in sys.argv:
    s.render.resolution_percentage=25
    p.ee_samples=p.cycles_samples=2
p.strength=.4
p.temporal_mode='VECTOR'
for engine,action,enabled in [('BLENDER_EEVEE','HYBRID',False),('BLENDER_EEVEE','HYBRID',True),
                              ('BLENDER_EEVEE','RENDER',True),('CYCLES','RENDER',True)]:
    s.render.engine=engine
    p.stability=enabled
    assert bpy.ops.rra.render(action=action,animation=True)=={'FINISHED'}
    t=addon._active
    print('JOB',action,engine,enabled,t.root,flush=True)
    deadline=time.monotonic()+120
    while addon._active:
        if time.monotonic()>deadline:
            bpy.ops.rra.cancel()
            raise RuntimeError('timeout')
        addon.poll_job()
        time.sleep(.05)
    print('RESULT',addon._status,flush=True)
    assert addon._status['state']=='complete' and not t.scratch.exists()
    if enabled:
        rows=list(csv.DictReader((t.root/'temporal.csv').open()))
        assert len(rows)==6 and rows[0]['event']=='first'
        assert max(float(row['mean_motion_px']) for row in rows)>1
        assert any(float(row['modified_pct'])>0 for row in rows)
print('RRA_MOTION_BENCH_PASS')
