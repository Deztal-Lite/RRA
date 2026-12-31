# SPDX-License-Identifier: GPL-3.0-or-later
"""Sample resource counters on the worker thread at safe frame boundaries."""
from collections import namedtuple
import csv
import shutil


MIB = 1 << 20
DISK_FLOOR = 4 * MIB
RAM_FLOOR = 256 * MIB
Decision = namedtuple('Decision', 'drop_textures drop_cpu')
FIELDS = ('frame', 'ram_available_bytes', 'gpu_budget_bytes', 'gpu_used_bytes',
          'gpu_headroom_bytes', 'disk_free_bytes', 'pressure', 'action')


def _counter(value):
    # A zero DXGI budget or zero GlobalMemoryStatusEx result also denotes
    # unavailable telemetry in the native adapter. Never treat it as exhaustion.
    return value if type(value) is int and value > 0 else None


def _free(path):
    return shutil.disk_usage(path).free


class Monitor:
    """No background sampling. The owner must join optional work before acting.

    Counters describe discrete observations, not device capacity, hard limits
    or continuous peaks. The worker owns the caches and applies each request
    once. Never evict a temporal upscaler's required history.
    """
    def __init__(self, root, job, info, resources, *, disk_free=_free):
        self.root = root
        self.info = info
        self.query = resources
        self.disk_free = disk_free
        self.path = root / 'resources.csv'
        allocations = info.get('allocations', {})
        optional = sum(allocations.get(k, 0) for k in ('queue', 'decode', 'exr', 'rgba_stripes'))
        self.ram_guard = min(1024*MIB, max(512*MIB, 2*optional))
        self.low_streak = 0
        self.dropped_gpu = self.dropped_cpu = False
        width, height = job['target']
        self.total = job['total']
        self.frame_bytes = width*height*4
        frames = max(0, self.total - info.get('skipped', 0))
        # Raw RGBA payload is a reference for planning, never a hard gate.
        # Actual PNGs compress and intermediate files require additional space.
        self.stats = info['resources'] = dict(
            samples=0, ram_guard_bytes=self.ram_guard, ram_min_bytes=None,
            gpu_budget_min_bytes=None, gpu_used_max_bytes=None,
            gpu_headroom_min_bytes=None, disk_min_bytes=None,
            disk_rgba_estimate_bytes=frames*self.frame_bytes, disk_start_bytes=None,
            disk_warning=False, disk_stop=False, csv_failed=False,
            ram_pressure_samples=0, gpu_pressure_samples=0, disk_pressure_samples=0,
            last_pressure='none', drop_cpu_at=None, drop_textures_at=None)

    def _extreme(self, name, value, compare=min):
        if value is not None:
            old = self.stats[name]
            self.stats[name] = value if old is None else compare(old, value)

    def _disk(self):
        try:
            value = self.disk_free(self.root)
        except OSError:
            return None
        if type(value) is not int or value < 0:
            return None
        self._extreme('disk_min_bytes', value)
        # Use publication progress rather than the number of samples: a
        # warmup does not create another output and a retry can skip frames.
        completed = max(self.info.get('completed', 0), self.info.get('skipped', 0))
        estimate = max(0, self.total-completed)*self.frame_bytes
        if value < estimate + DISK_FLOOR:
            self.stats['disk_warning'] = True
        return value

    def _stop(self, free):
        self.stats.update(disk_warning=True, disk_stop=True)
        if 'disk' not in self.stats['last_pressure']:
            self.stats['last_pressure'] = 'disk'
        raise RuntimeError(f'输出盘只剩 {free/MIB:.2f} MiB，低于 4 MiB 安全余量，已停止。'
                           '已写完的帧保留，请释放空间后重试')

    def preflight(self):
        """Check the actual job volume before the first frame, without a GPU call."""
        free = self._disk()
        self.stats['disk_start_bytes'] = free
        if free is not None and free < DISK_FLOOR:
            self._stop(free)

    def sample(self, frame):
        """Observe once per scheduled frame, including warmups. Blank means unknown."""
        try:
            ram, budget, used = self.query()
        except (OSError, RuntimeError, TypeError, ValueError):
            if self.info.get('temporal_dx12'):
                # A failed command invalidates the sequential helper protocol.
                raise
            ram = budget = used = None
        ram, budget = _counter(ram), _counter(budget)
        used = used if budget and type(used) is int and used >= 0 else None
        headroom = budget - used if used is not None else None
        free = self._disk()
        info, stats = self.info, self.stats
        self._extreme('ram_min_bytes', ram)
        self._extreme('gpu_budget_min_bytes', budget)
        self._extreme('gpu_used_max_bytes', used, max)
        self._extreme('gpu_headroom_min_bytes', headroom)
        if used is not None:
            info['gpu_max_sample_bytes'] = max(used, info.get('gpu_max_sample_bytes', 0))
        low_ram = ram is not None and ram < self.ram_guard
        self.low_streak = self.low_streak + 1 if low_ram else 0
        # Match schedule.gpu_room(). A negative headroom is meaningful and
        # should be recorded, but does not imply that a render has failed.
        textures = (info.get('allocations', {}).get('textures', 0)
                    if info.get('texture_cache') and not self.dropped_gpu else 0)
        low_gpu = headroom is not None and headroom < max(512*MIB, budget//8) + textures
        low_disk = free is not None and free < DISK_FLOOR
        pressure = []
        for name, low in (('gpu', low_gpu), ('ram', low_ram), ('disk', low_disk)):
            if low:
                pressure.append(name)
                stats[name+'_pressure_samples'] += 1
        stats['last_pressure'] = '+'.join(pressure) or 'none'
        observe_only = info.get('temporal_dx12') or low_disk
        actions = []
        gpu = bool(not observe_only and not self.dropped_gpu and low_gpu and info.get('texture_cache'))
        cpu = bool(not observe_only and not self.dropped_cpu and low_ram and
                   (ram < RAM_FLOOR or self.low_streak >= 2) and
                   any(info.get(k) for k in ('parallel', 'exr_cache', 'rgba_helpers')))
        if gpu:
            self.dropped_gpu = True
            stats['drop_textures_at'] = frame
            actions.append('drop_textures')
        if cpu:
            self.dropped_cpu = True
            stats['drop_cpu_at'] = frame
            actions.append('drop_cpu')
        if low_disk:
            actions.append('stop')
            stats['disk_warning'] = True
        stats['samples'] += 1
        if not stats['csv_failed']:
            try:
                first = stats['samples'] == 1
                with self.path.open('x' if first else 'a', encoding='ascii', newline='') as out:
                    writer = csv.writer(out)
                    if first:
                        writer.writerow(FIELDS)
                    writer.writerow((frame, ram, budget, used, headroom, free,
                                     stats['last_pressure'], '+'.join(actions) or 'none'))
            except OSError:
                # A failed diagnostic must not block cache release, mask a
                # low-disk error, or cause appends to an earlier run's file.
                stats['csv_failed'] = True
        if low_disk:
            self._stop(free)
        return Decision(gpu, cpu)
