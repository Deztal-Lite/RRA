# SPDX-License-Identifier: GPL-3.0-or-later
"""Run with python -B qa/diagnostics.py or in Blender with RRA installed."""
import io
from pathlib import Path
import sys
from unittest.mock import patch

if 'bpy' in sys.modules:
    from bl_ext.user_default.rra_render import diagnostics as diag
else:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'addon'))
    import diagnostics as diag


class Log:
    """Append-only, with every read measured, including polling at EOF."""
    available = True
    data = b''
    total = 0

    def open(self, mode):
        assert mode == 'rb'
        if not self.available:
            raise OSError('busy')

        class Reader(io.BytesIO):
            def read(reader, n=-1):
                assert 0 < n <= diag.RenderLog.block
                part = super().read(n)
                self.total += len(part)
                return part
        return Reader(self.data)


line = b'Error: Shadow buffer full, may result in missing shadows and lower performance. (2627 / 2048)\r\n'
marker = diag.RenderLog.marker
for split in range(1, len(marker) + 1):
    log = Log()
    scan = diag.RenderLog()
    log.data = b'\xff' * (scan.block - split) + line * 3
    status = {'state': 'rendering'}
    scan.inspect(log, status)
    assert log.total == scan.block and status['shadow_warnings'] == int(split == len(marker))
    scan.inspect(log, status, final=True)
    assert log.total == len(log.data) and status['shadow_warnings'] == 3
    assert len(scan.tail) < len(marker)

log = Log()
log.data = b"Saved: 'Shadow buffer full.png'\n" + line
scan = diag.RenderLog()
with patch.object(diag.time, 'monotonic', side_effect=[10, 10.1, 12, 13, 14, 14.1]):
    status = {}
    scan.inspect(log, status)
    assert status['shadow_warnings'] == 1
    log.data += line
    scan.inspect(log, status)
    assert status['shadow_warnings'] == 1
    log.available = False
    scan.inspect(log, status)
    assert 'log_unreadable' not in status
    log.available = True
    scan.inspect(log, status)
    assert status['shadow_warnings'] == 2
    scan.inspect(log, status)
    log.data += line * 2000
    status = {'state': 'complete'}
    scan.inspect(log, status, final=True)
    assert status['shadow_warnings'] == 2002 and log.total == len(log.data)
    assert diag.finish_status(status, 0, False) == 'complete' and 'error' not in status

log.available = False
status = {'state': 'complete'}
diag.RenderLog().inspect(log, status, final=True)
assert status['log_unreadable'] and diag.finish_status(status, 0, False) == 'complete'
for code, hint in [(0, '完成记录'), (2, '退出码 2'), (0xc0000005, '0xC0000005'),
                   (-1073741819, '0xC0000005'), (0xc0000409, '0xC0000409')]:
    status = {'error': ' '}
    assert diag.finish_status(status, code, False) == 'failed'
    assert hint in status['error'] and status['returncode'] == code
status = {'state': 'failed', 'error': 'worker detail'}
assert diag.finish_status(status, 1, True) == 'failed' and status['error'] == 'worker detail'
status = {'state': 'rendering'}
assert diag.finish_status(status, 1, True) == 'cancelled' and 'error' not in status
print('RRA_DIAGNOSTICS_PASS')
