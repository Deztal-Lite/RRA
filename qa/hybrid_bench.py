# SPDX-License-Identifier: GPL-3.0-or-later
"""Run from Motion.blend in a clean Blender test profile."""
import time, bpy, sys, json, csv, math
from pathlib import Path
import bl_ext.user_default.rra_render as addon
import numpy as np

root=Path(sys.argv[-1]).resolve()
s=bpy.context.scene
p=s.rra
if '--software' in sys.argv:
    p.hip=False
p.workflow='HYBRID'
s.frame_start=1
s.frame_end=8
s.frame_step=1
s.frame_set(1)
s.use_preview_range=False
p.path=str(root/'bench')
p.keep_layers=False
p.stability=False
p.contacts=False
p.reuse=True
if '--software' in sys.argv:
    s.render.resolution_percentage=25
    p.ee_samples=p.cycles_samples=2
records=[]
def run(tag,mode,cache=True):
    p.mode=mode
    p.cache_env=cache
    assert bpy.ops.rra.render(action='HYBRID',animation=True)=={'FINISHED'}
    task=addon._active
    deadline=time.monotonic()+240
    while addon._active:
        if time.monotonic()>deadline:
            bpy.ops.rra.cancel()
            raise RuntimeError('timeout')
        addon.poll_job()
        time.sleep(.05)
    status=addon._status
    print(tag,status,flush=True)
    assert status['state']=='complete' and status['completed']==8
    records.append(dict(case=tag,mode=mode,cache=cache,seconds=status['wall'],hits=status['hits'],
                        chunk=json.loads((task.root/'layers.json').read_text())['batch'],folder=str(task.root)))
    (root/'bench.json').write_text(json.dumps(records,indent=2),encoding='utf8')
    return task.root

a=run('moving_native','NATIVE')
b=run('moving_fsr','BALANCED')
assert not records[-1]['hits'] and not records[-2]['hits']
# Freeze the exact same frame, including the camera and all proxy transforms.
s.frame_set(1)
for obj in s.objects:
    obj.animation_data_clear()
c=run('still_full','BALANCED',False)
d=run('still_cached','BALANCED',True)
assert records[-1]['hits']==7
print('RRA_BENCH_PASS')

