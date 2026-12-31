# SPDX-License-Identifier: GPL-3.0-or-later
"""Inspect a single worker's append-only log without loading it into memory."""
import time


class RenderLog:
    # Blender can report this for every sample, not just once per frame.
    marker = b'Error: Shadow buffer full'
    block = 64 * 1024

    def __init__(self):
        self.offset = 0
        self.tail = b''
        self.warnings = 0
        self.next_poll = 0

    def inspect(self, path, status, final=False):
        """One block per live poll. Drain unread bytes once the worker exits."""
        now = time.monotonic()
        if final or now >= self.next_poll:
            self.next_poll = now + 1
            try:
                with path.open('rb') as log:
                    log.seek(self.offset)
                    while True:
                        part = log.read(self.block)
                        if not part:
                            break
                        data = self.tail + part
                        self.warnings += data.count(self.marker)
                        # Keep only a possible incomplete marker.
                        self.tail = data[1-len(self.marker):]
                        self.offset += len(part)
                        if not final:
                            break
            except OSError:
                # The worker may still hold the file. Diagnostics must never
                # turn a valid render into a failed job or block cleanup.
                if final:
                    status['log_unreadable'] = True
        status['shadow_warnings'] = self.warnings


def finish_status(status, returncode, cancel):
    """Keep the worker's own error when available, including on early exit."""
    if returncode == 0 and status.get('state') == 'complete':
        state = 'complete'
    elif cancel and status.get('state') != 'failed':
        state = 'cancelled'
    else:
        state = 'failed'
        if not str(status.get('error') or '').strip():
            code = returncode & 0xffffffff
            if not code:
                status['error'] = '后台退出，未收到完整的完成记录'
            elif code == 0xc0000005:
                status['error'] = '后台进程访问内存异常 (0xC0000005)'
            elif code >= 0x80000000:
                status['error'] = f'后台进程异常退出 (0x{code:08X})'
            else:
                status['error'] = f'后台进程异常退出，退出码 {code}'
    status.update(returncode=returncode, state=state)
    return state
