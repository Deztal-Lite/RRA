# SPDX-License-Identifier: GPL-3.0-or-later
"""Run from the factory Cube in isolated Blender with -- <new directory>.

The original animation is kept intact. Only private copies in a newly created
test directory contain deliberately missing, damaged or incompatible records.
"""
import csv
import ctypes as ct
import json
from pathlib import Path
import shutil
import sys
import time

import bpy
import numpy as np
import bl_ext.user_default.rra_render as addon


base = Path(sys.argv[sys.argv.index('--') + 1]).resolve()
assert not bpy.data.filepath and addon._active is None
base.mkdir(parents=True, exist_ok=False)
cp = addon.checkpoint
s = bpy.context.scene
p, r = s.rra, s.render
cube = s.objects['Cube']
camera = s.camera
assert camera and cube.type == 'MESH'
camera.data.dof.use_dof = False
second = camera.copy()
second.data = camera.data.copy()
second.location.x += .7
s.collection.objects.link(second)
for frame, cam in ((1, camera), (7, second), (13, camera)):
    s.timeline_markers.new(f'Shot {frame}', frame=frame).camera = cam
frames = list(range(1, 19))
for frame, x in ((1, -.9), (9, .6), (18, -.3)):
    cube.location.x = x
    cube.rotation_euler.z = .07 * frame
    cube.keyframe_insert('location', frame=frame)
    cube.keyframe_insert('rotation_euler', frame=frame)
s.use_preview_range = False
s.frame_start, s.frame_end, s.frame_step = frames[0], frames[-1], 1
s.frame_set(1)
r.engine = 'BLENDER_EEVEE'
r.use_compositing = r.use_motion_blur = r.film_transparent = False
size = (480, 270)
r.resolution_x, r.resolution_y, r.resolution_percentage = *size, 100
p.workflow, p.upscaler, p.temporal_quality = 'SINGLE', 'FSR41', 'QUALITY'
p.mode, p.ee_samples, p.sharp = 'BALANCED', 4, .2
p.retain, p.path = True, str(base)
p.parallel = p.stability = p.patch = p.compact = False
fixture = base / 'cube.blend'
assert bpy.ops.wm.save_as_mainfile(filepath=str(fixture)) == {'FINISHED'}
dll = ct.CDLL(str(Path(addon.__file__).with_name('rra_fsr.dll')))
dll.decode.argtypes = [ct.c_wchar_p, ct.c_uint, ct.c_uint, ct.c_void_p]


def image(frame):
    return f'frame_{frame:06d}.png'


def stamp(path):
    return path.stat().st_mtime_ns, cp.digest(path)


def preserve(folder, omit=()):
    paths = [folder/n for n in ('job.json', 'snapshot.blend', 'checkpoint.json', 'provider.json')]
    for frame in frames:
        if frame not in omit and (folder/image(frame)).is_file():
            paths += [folder/image(frame), folder/'checksums'/(image(frame)+'.sha256')]
    return {path: stamp(path) for path in paths}


def unchanged(before):
    for path, signature in before.items():
        assert stamp(path) == signature, path


def validate(folder):
    found = sorted(folder.glob('frame_*.png'))
    for path in found:
        digest = cp.png_digest(path, size, False)
        assert digest and digest == (folder/'checksums'/(path.name+'.sha256')).read_bytes(), path
    return [int(path.stem[6:]) for path in found]


def launch(label, folder=None, expected='complete'):
    p.resume_path = str(folder) if folder else ''
    assert bpy.ops.rra.render(animation=True, resume=bool(folder)) == {'FINISHED'}
    task = addon._active
    assert task.root.parent == base and (folder is None or task.root == folder)
    deadline = time.monotonic() + 240
    while addon._active:
        addon.poll_job()
        if not addon._active:
            break
        if time.monotonic() > deadline:
            bpy.ops.rra.cancel()
            raise TimeoutError(task.run)
        if expected == 'cancelled' and addon._status.get('completed', 0) >= 2:
            bpy.ops.rra.cancel()
        time.sleep(.015)
    status = cp.load(task.run/'result.json')
    print(label, task.run, json.dumps(status, ensure_ascii=False), flush=True)
    assert status['state'] == expected, status
    assert not task.scratch.exists() and not status.get('cleanup')
    assert s.frame_current == 1 and s.camera == camera
    if expected == 'complete':
        assert status['completed'] == len(frames) and status['returncode'] == 0
        assert not status.get('shadow_warnings')
        assert validate(task.root) == frames
    return task, status


def trace(task, status, scheduled, published):
    assert status['temporal_dx12'] and status['fsr_version'].startswith('4.1.')
    assert int(status['fsr_provider_id']) and not status['fsr_fallback']
    identity = {k: status[k] for k in ('fsr_version', 'fsr_provider_id', 'fsr_device')}
    assert cp.load(task.root/'provider.json') == identity
    assert status['dx12_dispatches'] == len(scheduled)
    assert status['dx12_replayed'] == len(scheduled) - len(published)
    assert status['resources']['samples'] == len(scheduled)
    assert status.get('skipped', 0) == len(frames) - len(published)
    with (task.run/'dx12.csv').open() as f:
        rows = list(csv.DictReader(f))
    assert [int(row['frame']) for row in rows] == scheduled
    assert [int(row['frame']) for row in rows if int(row['publish'])] == published
    for name, order in [('frames.csv', published), ('resources.csv', scheduled)]:
        with (task.run/name).open() as f:
            assert [int(row['frame']) for row in csv.DictReader(f)] == order
    return {int(row['frame']): row for row in rows}


def clone(label, omit):
    folder = base/label
    folder.mkdir()
    for filename in ('snapshot.blend', 'job.json', 'checkpoint.json', 'provider.json'):
        shutil.copy2(reference/filename, folder/filename)
    shutil.copytree(reference/'checksums', folder/'checksums')
    for frame in frames:
        if frame not in omit:
            shutil.copy2(reference/image(frame), folder/image(frame))
    return folder


def decoded(path):
    buf = np.empty((size[1], size[0], 4), np.uint8)
    assert dll.decode(str(path), *size, buf.ctypes.data) == 0
    return buf


def compare(folder, selected, label):
    for frame in selected:
        left = decoded(reference/image(frame))
        right = decoded(folder/image(frame))
        delta = np.abs(left.astype(np.int16) - right)
        assert not delta[:, :, 3].any()
        rgb = delta[:, :, :3]
        results.append(dict(test=label, frame=frame, changed_pixels=int(np.count_nonzero(rgb.max(axis=2))),
                            max_channel=int(rgb.max()), mean_abs=round(float(rgb.mean()), 8)))


results = []
task, status = launch('continuous')
reference = task.root
original = preserve(reference)
timeline = trace(task, status, frames, frames)
for frame, row in timeline.items():
    event = 'first' if frame == 1 else 'camera' if frame in (7, 13) else 'continue'
    assert row['event'] == event, row
assert not np.array_equal(decoded(reference/image(6)), decoded(reference/image(7)))

# Two adjacent gaps in the first shot, one missing and one bad image in
# the third. The complete middle shot and both trailing spans must be skipped.
needed = [3, 4, 14, 16]
repair = clone('repair', needed)
damaged = b'damaged test PNG'
(repair/image(16)).write_bytes(damaged)
stable = preserve(repair, needed)
# Controls hidden in DX12 cannot affect this replay. The active mode and EEVEE
# settings below must still be checked against the original sealed job.
p.cycles_samples += 3
p.keep_layers, p.strength, p.tolerance = True, .6, 7.
p.budget = 256
task, result = launch('repair', repair)
assert result['resume_history'] == 'shot_replay'
assert result['missing_files'] == 3 and result['damaged_files'] == 1
assert (task.run/'replaced'/image(16)).read_bytes() == damaged
rows = trace(task, result, [1, 2, 3, 4, 13, 14, 15, 16], needed)
assert rows[13]['event'] in ('gap', 'camera') and rows[14]['event'] == 'continue'
for frame, row in rows.items():
    for axis in ('jitter_x', 'jitter_y'):
        assert abs(float(row[axis])-float(timeline[frame][axis])) < .0001
unchanged(stable)
compare(repair, needed, 'repair')

# A fully intact retry must exit after receipt verification, before rendering.
stable = preserve(repair)
task, result = launch('verify', repair)
assert result['skipped'] == len(frames) and not result.get('dx12_dispatches')
assert not any((task.run/name).exists() for name in ('dx12.csv','frames.csv','resources.csv'))
unchanged(stable)

# The sealed settings are validated before starting the process.
before_retries = set(repair.glob('retry_*'))
p.upscaler = 'FSR31'
try:
    bpy.ops.rra.render(animation=True, resume=True)
except RuntimeError as error:
    assert 'upscaler' in str(error)
else:
    raise AssertionError('changed request accepted')
finally:
    p.upscaler = 'FSR41'
assert not addon._active and set(repair.glob('retry_*')) == before_retries
unchanged(stable)

# Simulate another installed SDK while preserving the original task in full.
incompatible = clone('provider-mismatch', [2])
cp.save(incompatible/'provider.json', dict(cp.load(incompatible/'provider.json'), fsr_version='3.1.6'))
stable = preserve(incompatible)
task, result = launch('wrong-provider', incompatible, 'failed')
assert '版本已变更' in result['error'], result
assert not (incompatible/image(2)).exists() and not (task.run/'dx12.csv').exists()
unchanged(stable)

# A separate cancellation checks cleanup, output receipts, lock release and
# replay through the remainder of all shots, including both camera changes.
task, _ = launch('cancel', expected='cancelled')
interrupted = task.root
kept = validate(interrupted)
assert 2 <= len(kept) < len(frames) and kept == frames[:len(kept)]
stable = preserve(interrupted)
task, result = launch('recover', interrupted)
missing = frames[len(kept):]
left = max(cut for cut in (1, 7, 13) if cut <= missing[0])
trace(task, result, frames[left-1:], missing)
unchanged(stable)
compare(interrupted, missing, 'cancel')
unchanged(original)
with (base/'differences.csv').open('x', encoding='utf8', newline='') as f:
    writer = csv.DictWriter(f, fieldnames=list(results[0]))
    writer.writeheader()
    writer.writerows(results)
summary = dict(fsr_version=status['fsr_version'], frames=len(frames), repaired=needed,
               intact_after_cancel=len(kept), checks=len(results),
               equal=sum(row['changed_pixels']==0 for row in results),
               max_channel=max(row['max_channel'] for row in results),
               changed_pixels=sum(row['changed_pixels'] for row in results))
print('RRA_TEMPORAL_RESUME_PASS', json.dumps(summary), flush=True)
