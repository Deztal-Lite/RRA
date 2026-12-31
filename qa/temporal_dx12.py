# SPDX-License-Identifier: GPL-3.0-or-later
"""Run isolated Blender with examples/Motion.blend and the installed extension.

After -- pass <new-directory> <AUTO|FSR41|FSR31|FSR1|NATIVE> <width> <frames>
and an optional EEVEE sample count (default 8). Use a fresh directory per run.
"""
import ctypes as ct
import json
import math
from pathlib import Path
import re
import sys
import time

import bpy
import numpy as np
import bl_ext.user_default.rra_render as addon


args = sys.argv[sys.argv.index('--') + 1:]
if len(args) not in (4, 5):
    raise ValueError('Expected <new-directory> <mode> <width> <frames> [samples]')
base = Path(args[0]).resolve()
mode = args[1].upper()
width, count = map(int, args[2:4])
height = round(width * 9 / 16)
samples = int(args[4]) if len(args) == 5 else 8
assert mode in ('AUTO', 'FSR41', 'FSR31', 'FSR1', 'NATIVE'), mode
assert 4 <= height <= width <= 8192 and count >= 1 and 1 <= samples <= 4096
dx12 = mode in ('AUTO', 'FSR41', 'FSR31')
source = Path(bpy.data.filepath).resolve()
assert source.name == 'Motion.blend' and source.is_file()
cp = addon.checkpoint
source_hash = cp.digest(source)
s = bpy.context.scene
p, r = s.rra, s.render
assert s.camera and s.camera.data.type == 'PERSP'
base.mkdir(parents=True, exist_ok=False)

# These changes are in memory only. Keep the example's light rig, sampling
# overrides for GI / ray tracing, camera animation and colour management.
s.use_preview_range = False
s.frame_start, s.frame_end, s.frame_step = 16, 15 + count, 1
s.frame_set(16)
r.engine = 'BLENDER_EEVEE'
r.resolution_x, r.resolution_y, r.resolution_percentage = width, height, 100
r.use_compositing = r.use_motion_blur = r.film_transparent = False
s.camera.data.dof.use_dof = False
p.path = str(base)
p.workflow = 'SINGLE'
p.mode = 'NATIVE' if mode == 'NATIVE' else 'BALANCED'
p.upscaler = mode if dx12 else 'FSR1'
p.temporal_quality = 'QUALITY'
p.ee_samples = samples
p.sharp, p.guard = .2, True
p.retain = p.parallel = p.compact = p.stability = p.patch = False
p.auto_budget = True


def snapshot():
    cam = s.camera.data
    return (bpy.data.filepath, s.frame_current, s.camera.name, cam.shift_x, cam.shift_y,
            cam.dof.use_dof, r.filepath, r.resolution_x, r.resolution_y, r.engine,
            r.use_compositing, s.compositing_node_group, p.tune, p.rt, p.gi)


before = snapshot()
start = time.monotonic()
assert bpy.ops.rra.render(animation=True) == {'FINISHED'}
task = addon._active
assert task and task.run == task.root and task.root.parent == base
print('JOB', mode, task.root, flush=True)
deadline = start + max(360, count * 60)
while addon._active:
    addon.poll_job()
    if not addon._active:
        break
    if time.monotonic() > deadline:
        bpy.ops.rra.cancel()
        raise TimeoutError(task.root)
    time.sleep(.035)
elapsed = time.monotonic() - start
result = cp.load(task.root / 'result.json')
print('RESULT', mode, json.dumps(result, ensure_ascii=False), flush=True)
assert snapshot() == before and cp.digest(source) == source_hash
assert not task.scratch.exists() and not result.get('cleanup')
assert not (task.root / 'snapshot.blend').exists() and not (task.root / 'checkpoint.json').exists()
assert result['state'] == 'complete' and result['returncode'] == 0, result
assert result['completed'] == count and math.isfinite(result['wall']) and result['wall'] > 0
assert not result.get('shadow_warnings') and not result.get('log_unreadable')
job = cp.load(task.root / 'job.json')
assert job['engine'] == 'BLENDER_EEVEE' and job['action'] == 'RENDER'
assert job['animation'] and not job['checkpoint'] and not job['precompose']
assert job['range'] == [16, 15 + count, 1] and job['total'] == count
assert job['target'] == [width, height] and job['ee_samples'] == samples
assert abs(job['sharp'] - .2) < 1e-6
if mode == 'NATIVE':
    assert job['mode'] == 'NATIVE' and job['internal'] == job['target']
else:
    # The SDK and Python can round half pixels differently.
    assert all(abs(a - b / 1.5) <= 1 for a, b in zip(job['internal'], job['target']))
assert bool(result.get('temporal_dx12')) == dx12
if dx12:
    assert job['upscaler'] == mode and job['temporal_quality'] == 'QUALITY'
    assert str(result.get('fsr_device') or '').strip()
    actual = re.search(r'(?<![\d.])([34]\.1)\.\d+(?![\d.])', str(result.get('fsr_version', '')))
    assert actual, result
    if mode != 'AUTO':
        assert actual.group(1) == {'FSR41':'4.1', 'FSR31':'3.1'}[mode], result
elif mode == 'FSR1':
    assert job['mode'] == 'BALANCED' and result.get('fsr_device')

# Check every PNG's structure, CRC, inflated size and rendered pixels. Do not
# mistake file metadata differences for motion in this animated fixture.
files = sorted(task.root.glob('frame_*.png'))
assert [p.name for p in files] == [f'frame_{f:06d}.png' for f in range(16, 16 + count)]
dll = ct.CDLL(str(Path(addon.__file__).with_name('rra_fsr.dll')))
dll.decode.argtypes = [ct.c_wchar_p, ct.c_uint, ct.c_uint, ct.c_void_p]
buf = np.empty((height, width, 4), np.uint8)
first = None
moving = False
for file in files:
    with file.open('rb') as stream:
        header = stream.read(26)
    assert len(header) == 26 and header[25] in (2, 6)
    assert cp.png_digest(file, job['target'], header[25] == 6), file
    assert dll.decode(str(file), width, height, buf.ctypes.data) == 0, file
    assert np.all(buf[:, :, 3] == 255), file
    pixels = buf[::max(1, height // 128), ::max(1, width // 192), :3]
    assert np.ptp(pixels) > 0, file
    if first is None:
        first = pixels.copy()
    else:
        moving |= not np.array_equal(first, pixels)
assert count == 1 or moving
summary = dict(request=mode, fsr_version=result.get('fsr_version'), fsr_device=result.get('fsr_device'),
               target=job['target'], internal=job['internal'], frames=count, samples=samples,
               wall=result['wall'], measured_seconds=round(elapsed, 4),
               output_bytes=sum(f.stat().st_size for f in files))
print('RRA_TEMPORAL_DX12_PASS', json.dumps(summary, ensure_ascii=False), flush=True)
