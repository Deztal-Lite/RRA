# SPDX-License-Identifier: GPL-3.0-or-later
"""Deterministic resource-policy checks. No real GPU calls or memory pressure."""
import csv
import json
from pathlib import Path
import sys
import tempfile

if 'bpy' in sys.modules:
    from bl_ext.user_default.rra_render import resources as res, schedule
else:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'addon'))
    import resources as res
    import schedule


M = res.MIB
JOB = dict(target=(1920, 1080), total=10)
NONE = res.Decision(False, False)
HEALTHY = (4096*M, 8192*M, 0)


class Case:
    def __init__(self, path, **updates):
        self.root = path
        self.root.mkdir()
        self.counter = HEALTHY
        self.free = 10000*M
        self.calls = 0
        self.info = dict(texture_cache=True, parallel=True, allocations={'textures': 64*M})
        self.info.update(updates)
        self.monitor = res.Monitor(self.root, JOB, self.info, self.query, disk_free=self.disk)
        self.stats = self.info['resources']

    def disk(self, path):
        assert path == self.root
        if isinstance(self.free, Exception):
            raise self.free
        return self.free

    def query(self):
        self.calls += 1
        if isinstance(self.counter, Exception):
            raise self.counter
        return self.counter

    def sample(self, frame, values=HEALTHY):
        self.counter = values
        return self.monitor.sample(frame)

    def rows(self):
        with (self.root/'resources.csv').open(encoding='ascii', newline='') as f:
            reader = csv.DictReader(f)
            assert tuple(reader.fieldnames) == res.FIELDS
            rows = list(reader)
        assert len(rows) == self.stats['samples'] == self.calls
        assert not self.stats['csv_failed']
        json.dumps(self.stats, allow_nan=False)
        return rows


def expect_stop(func):
    try:
        func()
    except RuntimeError as exc:
        assert '输出盘' in str(exc)
    else:
        raise AssertionError('critical disk pressure was ignored')


with tempfile.TemporaryDirectory() as td:
    root = Path(td)
    c = Case(root/'healthy')
    c.monitor.preflight()
    assert c.calls == c.stats['samples'] == 0
    assert not c.monitor.path.exists() and not c.stats['disk_warning']
    assert c.sample(-2) == c.sample(0) == NONE
    assert [r['frame'] for r in c.rows()] == ['-2', '0']
    assert c.stats['gpu_used_max_bytes'] == 0
    assert c.stats['gpu_headroom_min_bytes'] == 8192*M

    c = Case(root/'missing')
    for frame, values in enumerate((None, OSError('offline'), (0,0,0), RuntimeError(),
                                    (-1,-1,-1), (None,), (True,True,True))):
        c.free = (None, OSError(), -1, 'unknown', True, 1.0, False)[frame]
        assert c.sample(frame, values) == NONE
    for row in c.rows():
        assert all(row[k] == '' for k in res.FIELDS[1:6])
        assert row['pressure'] == row['action'] == 'none'
    assert c.stats['disk_min_bytes'] is None and c.stats['ram_min_bytes'] is None
    assert not c.stats['disk_warning'] and 'gpu_max_sample_bytes' not in c.info

    c = Case(root/'ram')
    assert c.stats['ram_guard_bytes'] == 512*M
    for i,ram in enumerate((511, 2048, 511, 0, 511, 512, 511, 256, 255, 128)):
        assert c.sample(i, (ram*M,0,0)) == (False,i==7)
    assert c.stats['drop_cpu_at'] == 7 and c.stats['ram_min_bytes'] == 128*M
    assert c.stats['ram_pressure_samples'] == 7
    assert [r['action'] for r in c.rows()].count('drop_cpu') == 1

    for key in ('parallel', 'exr_cache', 'rgba_helpers'):
        c = Case(root/key, parallel=False, texture_cache=False)
        c.info[key] = True
        assert c.sample(1, (256*M-1,0,0)) == (False,True)
    c = Case(root/'none', parallel=False, texture_cache=False)
    assert c.sample(1, (1,1,2)) == NONE and c.rows()[0]['pressure'] == 'gpu+ram'
    c = Case(root/'scaled', allocations={'exr':300*M,'queue':50*M,'textures':2000*M})
    assert c.stats['ram_guard_bytes'] == 700*M
    c = Case(root/'cap', allocations={'exr':700*M,'rgba_stripes':6*M})
    assert c.stats['ram_guard_bytes'] == 1024*M

    boundaries = 0
    for budget in (1024*M, 4096*M, 12288*M):
        for delta in (-1,0,1):
            c = Case(root/f'gpu-{boundaries}')
            used = budget - max(512*M, budget//8) - 64*M + delta
            assert c.sample(1, (4096*M,budget,used)) == (schedule.gpu_room(budget,used)<64*M,False)
            assert c.stats['gpu_used_max_bytes'] == used
            boundaries += 1
    c = Case(root/'both')
    assert c.sample(2,(128*M,8000*M,8100*M)) == (True,True)
    assert c.sample(3,(128*M,7000*M,7100*M)) == NONE
    assert c.sample(4,(2048*M,9000*M,850*M)) == NONE
    assert c.stats['gpu_budget_min_bytes'] == 7000*M
    assert c.stats['gpu_headroom_min_bytes'] == -100*M
    assert c.info['gpu_max_sample_bytes'] == 8100*M
    assert c.rows()[0]['action'] == 'drop_textures+drop_cpu'
    c = Case(root/'temporal', temporal_dx12=True)
    assert c.sample(5,(32*M,100*M,500*M)) == NONE
    assert c.rows()[0]['pressure'] == 'gpu+ram'
    assert c.stats['drop_cpu_at'] is c.stats['drop_textures_at'] is None

    c = Case(root/'start', skipped=9)
    frame_size = 1920*1080*4
    assert c.stats['disk_rgba_estimate_bytes'] == frame_size
    c.free = res.DISK_FLOOR+frame_size
    c.monitor.preflight()
    assert not c.stats['disk_warning']
    c.free = res.DISK_FLOOR
    assert c.sample(10) == NONE and c.stats['disk_warning'] and not c.stats['disk_stop']
    c.free = res.DISK_FLOOR-1
    expect_stop(lambda: c.sample(11))
    assert c.rows()[1]['action']=='stop' and c.stats['disk_stop']
    assert c.stats['disk_min_bytes'] == res.DISK_FLOOR-1
    c = Case(root/'early')
    c.free=0
    expect_stop(c.monitor.preflight)
    assert c.stats['disk_min_bytes'] == c.stats['samples'] == c.calls == 0
    assert not c.monitor.path.exists() and c.stats['disk_stop']

    c = Case(root/'retry', skipped=4)
    c.info['completed']=9
    c.free=res.DISK_FLOOR+frame_size
    assert c.sample(10) == NONE and not c.stats['disk_warning']
    c = Case(root/'unwritable')
    c.monitor.path.write_bytes(b'previous test')
    assert c.sample(1, (128*M,100*M,500*M)) == (True,True)
    assert c.stats['csv_failed']
    c.free=0
    expect_stop(lambda: c.sample(2))
    assert c.monitor.path.read_bytes() == b'previous test'
    c = Case(root/'stop', temporal_dx12=True)
    c.free=1
    expect_stop(lambda: c.sample(2, (1,1,2)))
    assert c.rows()[0]['pressure']=='gpu+ram+disk'
    assert c.stats['last_pressure']=='gpu+ram+disk'
    print('RRA_RESOURCE_POLICY_PASS',len(list(root.iterdir())),'scenarios',boundaries,'DXGI boundaries')
