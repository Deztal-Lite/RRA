# SPDX-License-Identifier: GPL-3.0-or-later
"""Audit the interleaved RX 7700 XT trial and export portable, path-free tables."""
import csv
import json
from pathlib import Path
from statistics import mean, median
import sys
from analyze_long import jobdir, read, load, quality
from audit import audit
import cv2 as cv
import numpy as np


def rows(file):
    with file.open(encoding='utf-8-sig', newline='') as inp:
        return list(csv.DictReader(inp))


def write(out, name, records):
    keys = list(dict.fromkeys(k for row in records for k in row))
    with (out / (name + '-0.5.4.csv')).open('x', encoding='utf-8', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=keys)
        writer.writeheader()
        writer.writerows(records)


def inspect(base, series, row):
    label, tag, size, mode = (row[k] for k in ('label', 'tag', 'size', 'mode'))
    n = int(row['frames'])
    target = list(map(int, size.split('x')))
    folder = base / label / f'{series}-{tag}-{size}'
    path = folder / mode
    job = jobdir(path)
    p, r = (read(job / (n + '.json')) for n in ('job', 'result'))
    assert p['range'] == [1, n, 1] and p['target'] == target and p['total'] == n
    assert p['ee_samples'] == 16 and p['rt'] == p['gi'] == '2' and p['tune'] and p['guard']
    assert p['parallel'] == (mode == 'parallel') and p['mode'] == ('NATIVE' if mode == 'native' else 'BALANCED')
    assert not any(p[x] for x in ('patch', 'stability', 'precompose', 'compact', 'checkpoint'))
    assert p.get('transfer', 'AUTO') == row['transfer']
    assert r['state'] == 'complete' and r['completed'] == n and r['returncode'] == 0
    assert b'SHADOW 1024 0.75' in folder.with_suffix('.log').read_bytes()
    assert b'Shadow buffer full' not in (job / 'render.log').read_bytes() and not r.get('shadow_warnings')
    assert not (job / '_temp').exists() and not r.get('cleanup')
    if mode == 'parallel':
        assert '7700 XT' in r['fsr_device']
        kind = 'TGA_MAPPED' if label == 'old' else dict(AUTO='TIFF_MAPPED', PNG='PNG', TGA='TGA_MAPPED')[row['transfer']]
        assert r['intermediate'] == kind
        if kind.endswith('_MAPPED'):
            assert r['temporary_frames'] == n and r['mapped_bytes'] > n * 4 * np.prod(p['internal'])
        if r['texture_cache']:
            assert r['texture_hits'] == n - 1
    assert audit(path)['png'] == n
    timings = rows(job / 'frames.csv')
    post = rows(job / 'post.csv')
    samples = rows(path / 'vram.csv')
    assert len(timings) == len(post) == n and samples
    version = '0.5.3' if label == 'old' else '0.5.4'
    meta = dict(order=int(row['order']), tag=tag, size=size, version=version, mode=mode,
                intermediate=r['intermediate'], schedule=r['parallel_mode'])
    frames = []
    for i, (item, parts) in enumerate(zip(timings, post), 1):
        assert str(i) == item['frame'] == parts['frame']
        frame = {**meta, 'frame': i}
        times = {**item, **parts}
        for k, v in times.items():
            if k.endswith('_seconds'):
                frame[k[:-8] + '_ms'] = round(1000 * float(v), 4)
        frame['output_bytes'] = int(item['output_bytes'])
        assert frame['output_bytes'] == (job / f'frame_{i:06d}.png').stat().st_size
        frames.append(frame)
    peaks = [int(t['dedicated_bytes']) for t in samples if int(t['dedicated_bytes'])]
    assert peaks
    group = dict(**meta, frames=n, wall=r['wall'], peak_mib=round(max(peaks)/2**20, 3),
                 budget_mib=r['budget_bytes']/2**20, reserved_mib=round(r['reserved_bytes']/2**20, 3),
                 texture_hits=r.get('texture_hits', 0), evictions=r.get('texture_evictions', 0),
                 ram_before_mib=row['available_mib'], gpu_before_mib=row['dedicated_mib'],
                 output_mib=round(sum(f['output_bytes'] for f in frames)/2**20, 3),
                 mapped_bytes=r.get('mapped_bytes', 0), vram_samples=len(peaks))
    for key in frames[0]:
        if key.endswith('_ms'):
            group[key] = round(mean(f[key] for f in frames), 4)
    group['render_after_first_ms'] = round(median(f['render_ms'] for f in frames[1:]), 4)
    p.pop('transfer', None)
    return group, frames, job, p


def run(base, out, series='measure'):
    out.mkdir(exist_ok=False)
    data, frames, diffs, qualities = [], [], [], []
    settings, jobs = {}, {}
    for row in rows(base / (series + '.csv')):
        record, detail, job, p = inspect(base, series, row)
        key = row['size'], row['mode']
        assert settings.setdefault(key, p) == p, job
        assert record['order'] == len(data) + 1
        jobs[row['size'], row['tag'], record['version']] = job
        data.append(record)
        frames.extend(detail)
        print('AUDIT', record['order'], row['tag'], row['size'], record['wall'], flush=True)
    for size in dict.fromkeys(r['size'] for r in data):
        standard = jobs[size, 'native', '0.5.4']
        target = list(map(int, size.split('x')))
        tags = sorted(set(r['tag'] for r in data if r['size'] == size and r['tag'].startswith('r')))
        n = settings[size, 'parallel']['total']
        for tag in tags:
            old, new = (jobs[size, tag, v] for v in ('0.5.3', '0.5.4'))
            prev = {}
            for index in range(1, n + 1):
                file = f'frame_{index:06d}.png'
                a, b = (load(j / file, target) for j in (old, new))
                diff = cv.absdiff(a, b)
                diffs.append(dict(size=size, tag=tag, frame=index, max_error=int(diff.max()),
                                  changed_channels=int(np.count_nonzero(diff)), mae=float(diff.mean())))
                # Use the first paired run for the expensive spatial metrics.
                if tag == 'r1':
                    ref = load(standard / file, target)
                    for version, pixels in (('0.5.3', a), ('0.5.4', b)):
                        score, prev[version] = quality(ref, pixels, prev.get(version))
                        qualities.append(dict(size=size, version=version, frame=index, **score))
        print('COMPARE', size, len(tags) * n, flush=True)
    for name, records in (('bench', data), ('frames', frames), ('cross', diffs), ('quality', qualities)):
        write(out, name, records)
    transfer = []
    for row in (base / 'checks/tiff_timing.log').read_text(encoding='utf8').splitlines():
        if not row.startswith('TIFF_WRITE_MS_SCALE_MS_BYTES '):
            continue
        _, w, h, values = row.split(' ', 3)
        for k, (ms, read_scale, length) in json.loads(values).items():
            transfer.append(dict(internal=f'{w}x{h}', format=k, save_ms=round(ms, 5),
                                 read_scale_ms=round(read_scale, 5), bytes=length))
    assert len(transfer) == 9
    write(out, 'transfer', transfer)
    replay = rows(base / 'checks/encoder-0.5.4.csv')
    assert len(replay) == 48 and all(int(r['decoded_equal']) and int(r['native_stripes']) for r in replay)
    write(out, 'encoder', replay)
    print('TOTAL', len(data), len(frames), len(diffs), len(qualities))


if __name__ == '__main__':
    run(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve(), *sys.argv[3:])
