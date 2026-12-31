# SPDX-License-Identifier: GPL-3.0-or-later
"""Read-only audit of completed jobs and published frames in a QA directory."""
import json
from pathlib import Path
import sys
import collections

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'addon'))
import checkpoint as cp


def audit(root):
    counts = collections.Counter()
    for status in root.rglob('result.json'):
        folder = status.parent
        result = cp.load(status)
        job = cp.load(folder/'job.json')
        state = result['state']
        assert state in ('cancelled', 'complete'), status
        counts[state] += 1
        if 'budget_bytes' in result:
            assert sum(result['allocations'].values()) == result['reserved_bytes'] <= result['budget_bytes']
        if state == 'complete':
            assert result['completed'] == job['total'], status
        if folder.name.startswith('retry_') or job['action']=='PROBE':
            continue
        hybrid = job['action']=='HYBRID'
        rgba = hybrid or job['precompose'] or job['mode']=='NATIVE'
        frames = list(folder.glob('frame_*.png'))
        if hybrid and not job['animation']:
            frames = [folder/'hybrid.png']
        if state == 'complete':
            assert len(frames) == job['total'], status
        for path in frames:
            stamp = cp.png_digest(path, job['target'], rgba)
            assert stamp, path
            if job['checkpoint']:
                assert stamp == (folder/'checksums'/(path.name+'.sha256')).read_bytes(), path
                counts['receipts'] += 1
            counts['png'] += 1
        if hybrid and job['keep_layers'] and job['checkpoint']:
            for path in (folder/'layers').glob('*.exr'):
                assert cp.digest(path).encode() == (folder/'checksums'/(path.name+'.sha256')).read_bytes()
                counts['exr'] += 1
    assert counts['png'] > 0
    return counts


if __name__ == '__main__':
    for arg in sys.argv[1:]:
        target = Path(arg).resolve()
        print(target, json.dumps(audit(target)))
