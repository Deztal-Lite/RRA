# SPDX-License-Identifier: GPL-3.0-or-later
"""Run in isolated Blender with examples/Motion.blend -- <case> <fresh directory>.

Only 'upgrade' reuses a directory, from 'legacy' on 0.5.4. Missing frames
are simulated by omitting files from private copies of the reference job.
"""
import csv
import ctypes as ct
from pathlib import Path
import shutil
import sys
import time

import bpy
import numpy as np
import bl_ext.user_default.rra_render as addon

case, dest = sys.argv[-2:]
base = Path(dest).resolve()
assert case in ('legacy', 'upgrade', 'light', 'alpha', 'hybrid', 'hybrid_light',
                'patch', 'patch_light', 'camera', 'step', 'cancel', 'cycles', 'native', 'hd')
cp = addon.checkpoint
fixture = base/'fixture.blend'
source = Path(bpy.data.filepath)
assert source.name == 'Motion.blend'
source_hash = cp.digest(source)
hybrid = case.startswith('hybrid')
action = 'HYBRID' if hybrid else 'RENDER'
if case == 'upgrade':
    assert 'FINISHED' in bpy.ops.wm.open_mainfile(filepath=str(fixture), use_scripts=False)
else:
    base.mkdir()
s = bpy.context.scene
p = s.rra
r = s.render
if case != 'upgrade':
    r.engine = 'CYCLES' if case == 'cycles' else 'BLENDER_EEVEE'
    r.resolution_x, r.resolution_y = ((1920,1080) if case == 'hd' else
                                      (640,360) if case in ('legacy','cancel') else (320,180))
    r.resolution_percentage = 100
    r.use_motion_blur = r.use_compositing = s.use_preview_range = False
    r.film_transparent = case == 'alpha'
    s.frame_start, s.frame_end = 16, 23
    s.frame_step = 2 if case == 'step' else 1
    if case == 'camera':
        s.timeline_markers.new('Cut', frame=19).camera = s.camera
    s.frame_set(16)
    p.mode = 'NATIVE' if case == 'native' else 'BALANCED'
    p.path = str(base)
    p.ee_samples = 32 if case in ('legacy','cancel') else 8
    p.cycles_samples = 3
    p.hip = True
    p.retain = p.stability = True
    p.patch = case.startswith('patch')
    p.keep_layers = hybrid
    p.parallel = case not in ('legacy','native')
    p.temporal_mode = 'LIGHT' if case.endswith('light') else 'VECTOR'
    p.strength = .4
    assert 'FINISHED' in bpy.ops.wm.save_as_mainfile(filepath=str(fixture))
frames = list(range(s.frame_start, s.frame_end+1, s.frame_step))
target = (r.resolution_x, r.resolution_y)
rgba = hybrid or r.film_transparent or p.mode == 'NATIVE'
dll = ct.CDLL(str(Path(addon.__file__).with_name('rra_fsr.dll')))
dll.decode.argtypes = [ct.c_wchar_p,ct.c_uint,ct.c_uint,ct.c_void_p]


def decode(path):
    img = np.empty((target[1], target[0], 4), np.uint8)
    assert dll.decode(str(path), *target, img.ctypes.data) == 0
    return img


def stamp(path):
    return path.stat().st_mtime_ns, cp.digest(path)


def launch(folder=None, cancel=False):
    p.resume_path = str(folder) if folder else ''
    assert bpy.ops.rra.render(action=action, animation=True, resume=bool(folder)) == {'FINISHED'}
    task = addon._active
    assert task.root.parent == base and (not folder or task.root == folder)
    deadline = time.monotonic() + 240
    while addon._active:
        addon.poll_job()
        if cancel and addon._active and '恢复防闪烁历史' in addon._status.get('phase',''):
            bpy.ops.rra.cancel()
        if time.monotonic() > deadline:
            if addon._active:
                bpy.ops.rra.cancel()
            raise TimeoutError(task.run)
        time.sleep(.015)
    status = addon._status
    print('RESULT',task.run,status,flush=True)
    assert status['state'] == ('cancelled' if cancel else 'complete'),status
    assert not task.scratch.exists() and not status.get('shadow_warnings')
    if not cancel:
        assert status['completed'] == len(frames)
    return task, status


def image(frame):
    return f'frame_{frame:06d}.png'


if case == 'upgrade':
    reference, = base.glob('RRA_*')
else:
    reference = launch()[0].root
assert 'restore_history' not in cp.load(reference/'job.json')
if case == 'legacy':
    assert not hasattr(p, 'restore_history')
    assert cp.digest(source) == source_hash
    print('RRA_HISTORY_LEGACY_PASS')
else:
    assert not p.restore_history
    missing = {'step':[18,22], 'hybrid':[19,20,23], 'camera':[16,19,23]}.get(case,[19,23])
    layers = ['subject_000022.exr'] if case == 'hybrid' else []
    wanted = sorted(set(missing) | ({22} if layers else set()))
    original = {f:stamp(f) for f in reference.rglob('*') if f.is_file()}
    rows = []
    for enabled in (False, True):
        folder = base/('restored' if enabled else 'reset')
        folder.mkdir()
        for name in ('job.json','checkpoint.json','snapshot.blend'):
            shutil.copy2(reference/name,folder/name)
        shutil.copytree(reference/'checksums',folder/'checksums')
        if hybrid:
            shutil.copytree(reference/'layers',folder/'layers',ignore=shutil.ignore_patterns(*layers))
        for f in frames:
            if f not in missing:
                shutil.copy2(reference/image(f),folder/image(f))
        excluded = {image(f)+'.sha256' for f in missing} | {n+'.sha256' for n in layers}
        stable = {f:stamp(f) for f in folder.rglob('*') if f.is_file() and f.name not in excluded}
        # Include a corrupt frame in addition to a missing one.
        corrupt = folder/image(missing[-1])
        corrupt.write_bytes(b'broken test PNG')
        p.restore_history = enabled
        if enabled and case == 'cancel':
            stopped, state = launch(folder, cancel=True)
            assert state['completed'] == len(frames)-len(wanted)
            assert corrupt.read_bytes() == b'broken test PNG'
            assert not (folder/image(missing[0])).exists()
            assert all(stamp(f)==v for f,v in stable.items())
        task, status = launch(folder)
        assert status['skipped'] == len(frames)-len(wanted)
        assert status['missing_files'] == len(wanted)-1 and status['damaged_files'] == 1
        assert (task.run/'replaced'/corrupt.name).read_bytes() == b'broken test PNG'
        assert all(stamp(f)==v for f,v in stable.items())
        with (task.run/'frames.csv').open() as stream:
            data = list(csv.DictReader(stream))
        assert [int(d['frame']) for d in data] == wanted
        if not hybrid:
            with (task.run/'quality.csv').open() as stream:
                data = list(csv.DictReader(stream))
        if status['temporal'] == 'vector':
            with (task.run/'temporal.csv').open() as stream:
                assert [int(d['frame']) for d in csv.DictReader(stream)] == wanted
        events = {int(d['frame']):d['history'] for d in data}
        strategy = ('reset' if not enabled or case == 'step' else 'replay' if p.patch else
                    'png_guides' if status['temporal']=='vector' else 'png')
        assert status['resume_history'] == strategy
        segments = 0 if strategy=='reset' else 1 if case=='camera' else 2
        warm = (4 if strategy=='replay' else segments-len(layers) if strategy=='png_guides' else 0)
        assert status.get('warmup_frames',0) == warm
        assert status.get('history_segments',0) == segments
        if case=='camera':
            assert events[16]=='first' and events[19]!='blend'
        if case=='step':
            assert not any(e=='blend' for e in events.values())
        for f in frames:
            path = folder/image(f)
            sig = cp.png_digest(path,target,rgba)
            assert sig and sig == (folder/'checksums'/(path.name+'.sha256')).read_bytes()
            if f in missing:
                delta = np.abs(decode(path).astype('i2')-decode(reference/path.name))
                rgb = delta[:,:,:3]
                rows.append(dict(case=case,restore=int(enabled),frame=f,event=events[f],
                                 mae=round(float(rgb.mean()),7),peak=int(rgb.max()),
                                 changed=int(np.count_nonzero(rgb.max(axis=2))),
                                 alpha_peak=int(delta[:,:,3].max()),warmups=warm,wall=status['wall']))
        for name in layers:
            assert cp.digest(folder/'layers'/name).encode() == (folder/'checksums'/(name+'.sha256')).read_bytes()
        if enabled and case in ('upgrade','hybrid'):
            again, result = launch(folder)
            assert result['skipped']==len(frames) and not (again.run/'frames.csv').exists()
            p.ee_samples += 1
            try:
                bpy.ops.rra.render(action=action,animation=True,resume=True)
            except RuntimeError as exc:
                assert 'ee_samples' in str(exc)
            else:
                raise AssertionError('changed sample count accepted')
            assert not addon._active
    assert cp.digest(source) == source_hash and all(stamp(f)==v for f,v in original.items())
    with (base/'comparison.csv').open('x', newline='',encoding='utf8') as stream:
        writer = csv.DictWriter(stream,fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    if case in ('upgrade','hd','light','native'):
        direct, restored = (sum(row['mae'] for row in rows if row['restore']==i) for i in (0,1))
        assert restored < direct,rows
    print('RRA_HISTORY_PASS',case,rows,flush=True)
