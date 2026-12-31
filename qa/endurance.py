# SPDX-License-Identifier: GPL-3.0-or-later
"""Render a looping EEVEE workload and check a real retained task.

Open examples/Motion.blend with an isolated Blender profile. Arguments after --
are a fresh local directory, number of frames and EEVEE samples. Put STOP in
the new directory to request cancellation of this test through the add-on.
"""
import bpy
import csv
import ctypes as ct
import json
from pathlib import Path
import shutil
import sys
import time
import bl_ext.user_default.rra_render as addon
from bl_ext.user_default.rra_render import checkpoint as cp

sys.path.insert(0, str(Path(__file__).resolve().parent))
from long_run import VRAM, details


class Counters(ct.Structure):
    _fields_ = [('size', ct.c_ulong), ('faults', ct.c_ulong)] + [
        (k, ct.c_size_t) for k in ('peak', 'rss', 'peak_paged', 'paged', 'peak_nonpaged',
                                   'nonpaged', 'pagefile', 'pagefile_peak', 'private')]


process_memory = ct.WinDLL('psapi').GetProcessMemoryInfo
process_memory.argtypes = [ct.c_void_p, ct.POINTER(Counters), ct.c_ulong]
process_memory.restype = ct.c_int


def monitor(run, recover):
    assert bpy.ops.rra.render(animation=True, resume=recover) == {'FINISHED'}
    task = addon._active
    print('START', run, task.root, task.process.pid, flush=True)
    meter = VRAM()
    last, previous, sampled, stop = -10., -1, 0, None
    memory = Counters()
    memory.size = ct.sizeof(memory)
    try:
        with (base / (run + '.csv')).open('x', newline='') as log:
            writer = csv.writer(log)
            writer.writerow(('elapsed', 'completed', 'state', 'dedicated_bytes', 'resident_bytes',
                             'private_bytes', 'free_disk_bytes', 'evicted', 'shadow_warnings'))
            while addon._active:
                addon.poll_job()
                if not addon._active:
                    break
                status = addon._status
                elapsed = time.monotonic() - task.started
                done = status.get('completed', 0)
                if elapsed - last >= 1 or previous != done:
                    free = shutil.disk_usage(base).free
                    if (base / 'STOP').exists() or free < 12 * 2**30 or elapsed > 4 * 3600:
                        stop = 'stop requested' if (base / 'STOP').exists() else 'disk or time guard'
                        bpy.ops.rra.cancel()
                        break
                    gpu = meter.sample(task.process.pid)
                    ok = process_memory(int(task.process._handle), ct.byref(memory), memory.size)
                    writer.writerow((round(elapsed, 3), done, status.get('state', 'start'), gpu,
                                     memory.rss if ok else '', memory.private if ok else '', free,
                                     status.get('texture_evictions', 0), status.get('shadow_warnings', 0)))
                    sampled += int(bool(ok and gpu))
                    if done != previous and done and done % 36 == 0:
                        print('PROGRESS', run, done, round(elapsed, 2), flush=True)
                    log.flush()
                    last, previous = elapsed, done
                time.sleep(.15)
    finally:
        if addon._active:
            bpy.ops.rra.cancel()
        meter.close()
    if stop:
        raise RuntimeError(stop)
    r = addon._status
    print('END', run, r, flush=True)
    assert r['state'] == 'complete' and r['completed'] == frames and not task.scratch.exists()
    assert r['shadow_warnings'] == 0 and not r.get('log_unreadable')
    if not recover:
        assert sampled > 0 and r['temporary_frames'] == frames and r['intermediate'] == 'TIFF_MAPPED'
        assert '7700 XT' in r['fsr_device']
        assert len(list(task.root.glob('frame_*.png'))) == frames
    else:
        assert r['skipped'] == frames - 1 and r['missing_files'] == 1 and not r['damaged_files']
    return task


folder, count, samples = sys.argv[-3:]
base, frames, samples = Path(folder).resolve(), int(count), int(samples)
assert 4 <= frames <= 10000 and 1 <= samples <= 4096
assert bpy.data.filepath and Path(bpy.data.filepath).name == 'Motion.blend'
base.mkdir(exist_ok=False)
assert shutil.disk_usage(base).free > (frames * 7 + 12288) * 2**20
scene = bpy.context.scene
scene.render.engine = 'BLENDER_EEVEE'
scene.render.resolution_x, scene.render.resolution_y, scene.render.resolution_percentage = 1920,1080,100
scene.render.use_compositing = scene.render.film_transparent = scene.use_preview_range = False
scene.eevee.shadow_pool_size = '1024'
scene.eevee.shadow_resolution_scale = .75
scene.frame_start, scene.frame_end, scene.frame_step = 1, frames, 1
p = scene.rra
p.workflow, p.mode, p.transfer = 'SINGLE', 'BALANCED', 'AUTO'
p.parallel = p.auto_budget = p.tune = p.guard = p.retain = True
p.stability = p.patch = p.compact = False
p.ee_samples, p.sharp = samples, .2
p.rt = p.gi = '2'
p.path = str(base)
details(scene)
# Repeat the additional light curves as well as the base camera and rig.
for action in bpy.data.actions:
    for layer in action.layers:
        for strip in layer.strips:
            for bag in strip.channelbags:
                for fc in bag.fcurves:
                    if not any(m.type == 'CYCLES' for m in fc.modifiers):
                        fc.modifiers.new('CYCLES')
scene.frame_set(1)
assert 'FINISHED' in bpy.ops.wm.save_as_mainfile(filepath=str(base/'fixture.blend'))
task = monitor('continuous', False)
job = task.root
assert job.parent == base and job.name.startswith('RRA_')
stamps = {f.name: f.stat().st_mtime_ns for f in job.glob('frame_*.png')}
target = job / f'frame_{frames//2:06d}.png'
reference = base / 'reference.png'
receipt = (job / 'checksums' / (target.name + '.sha256')).read_bytes()
assert receipt == cp.png_digest(target, [1920,1080], False)
target.rename(reference)
p.resume_path = str(job)
repair = monitor('repair', True)
assert repair.root == job and len(list(job.glob('frame_*.png'))) == frames
assert all((job / name).stat().st_mtime_ns == stamp for name, stamp in stamps.items() if name != target.name)
fresh = cp.png_digest(target, [1920,1080], False)
assert fresh and fresh == (job / 'checksums' / (target.name + '.sha256')).read_bytes()
record = dict(total=frames, restored=frames//2, untouched=frames-1, same_png_bytes=fresh == receipt,
              samples=samples, source_unchanged=cp.digest(job / 'snapshot.blend') == cp.load(job / 'checkpoint.json')['snapshot'])
assert record['source_unchanged']
(base / 'verification.json').write_text(json.dumps(record, indent=2), encoding='utf8')
print('RRA_ENDURANCE_PASS', record, flush=True)
