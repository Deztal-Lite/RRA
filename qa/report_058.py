# SPDX-License-Identifier: GPL-3.0-or-later
"""Build an offline report from the five isolated Motion runs in temporal_dx12.py.

Usage: python -B qa/report_058.py <input-directory> <new-output-directory>
Input directories are NATIVE, FSR1, FSR31, FSR41 and AUTO, one RRA job each.
"""
import base64
import csv
import hashlib
import json
import math
from pathlib import Path
import re
from statistics import mean
import sys

import cv2
import numpy as np


MODES = ('NATIVE', 'FSR1', 'FSR31', 'FSR41', 'AUTO')
BASELINES = MODES[:2]
DX12 = MODES[2:]


def require(ok, message):
    if not ok:
        raise ValueError(message)


def counter(value):
    return value if type(value) is int and value >= 0 else None


def load_run(root, mode):
    dirs = [p for p in (root / mode).glob('RRA_*') if p.is_dir()]
    require(len(dirs) == 1, f'{mode} needs exactly one job')
    job, result = [json.loads((dirs[0] / f'{name}.json').read_text('utf-8-sig'))
                   for name in ('job', 'result')]
    width, height = job['target']
    iw, ih = job['internal']
    require(all(type(x) is int and 0 < x <= 8192 for x in (width, height, iw, ih)),
            f'{mode} invalid resolution')
    first, last, step = job['range']
    require(all(type(x) is int for x in (first, last, step)) and first <= last and step > 0,
            f'{mode} invalid frame range')
    sequence = range(first, last+1, step)
    n = len(sequence)
    require(result['state'] == 'complete' and result.get('returncode', 0) == 0
            and result['completed'] == n == job['total'], f'{mode} incomplete render')
    require(not result.get('shadow_warnings') and not result.get('log_unreadable'),
            f'{mode} has shadow warnings or incomplete logs')
    require(job['engine'] == 'BLENDER_EEVEE' and job['animation'] and not job['precompose'],
            f'{mode} requires an opaque EEVEE animation')
    require((mode == 'NATIVE') == (job['mode'] == 'NATIVE'), f'{mode} preset mismatch')
    require(bool(result.get('temporal_dx12')) == (mode in DX12), f'{mode} backend mismatch')
    if mode in DX12:
        require(job.get('upscaler') == mode, f'{mode} request mismatch')
        require(job.get('temporal_quality') == 'QUALITY', f'{mode} expected Quality')
    elif mode == 'FSR1':
        require(job['mode'] == 'BALANCED', 'FSR1 expected Balanced')
    if mode == 'NATIVE':
        require((width, height) == (iw, ih), 'Native dimensions differ')
    else:
        require(abs(iw-width/1.5) <= 1 and abs(ih-height/1.5) <= 1,
                f'{mode} unexpected input dimensions')
    require(len(list(dirs[0].glob('frame_*.png'))) == n, f'{mode} frame count mismatch')
    wall = result['wall']
    require(type(wall) in (float, int) and math.isfinite(wall) and wall > 0,
            f'{mode} invalid wall time')
    # Whitelist fields and formats only. Do not embed file paths, logs,
    # job names, scene text or an arbitrary string returned by a driver.
    version = re.fullmatch(r'([34]\.1\.\d{1,5})(?:\s*\*)?', str(result.get('fsr_version', '')).strip())
    if mode in DX12:
        require(version, f'{mode} missing actual FSR version')
    provider = str(result.get('fsr_provider_id', ''))
    device = re.search(r'\b(?:AMD )?Radeon RX \d{4}(?: XTX| XT| GRE|M|S)?\b',
                       str(result.get('fsr_device', '')), re.I)
    stats = result.get('resources') or {}
    samples = job.get('ee_samples')
    require(type(samples) is int and samples > 0, f'{mode} invalid sample count')
    return dirs[0], sequence, dict(
        request=mode, fsr_version=version[1] if version and mode in DX12 else '',
        fsr_provider_id=provider if re.fullmatch(r'\d{1,20}', provider) else '',
        fsr_device=device[0] if device else '', samples=samples,
        width=width, height=height, internal_width=iw, internal_height=ih,
        first=first, last=sequence[-1], step=step, frames=n, wall=wall,
        jitter_phases=counter(result.get('jitter_phases')),
        fsr_effect_bytes=counter(result.get('fsr_effect_bytes')),
        gpu_scope='dx12_helper' if mode in DX12 else 'blender_worker',
        gpu_used_max_bytes=counter(stats.get('gpu_used_max_bytes')),
        gpu_budget_min_bytes=counter(stats.get('gpu_budget_min_bytes')))


def decode(folder, frame, width, height):
    raw = (folder / f'frame_{frame:06d}.png').read_bytes()
    img = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_UNCHANGED)
    require(img is not None and img.dtype == np.uint8 and img.shape in
            ((height, width, 3), (height, width, 4)), f'Bad PNG at frame {frame}')
    if img.shape[2] == 4:
        require((img[:, :, 3] == 255).all(), f'Unexpected transparency at frame {frame}')
    # MAE and absolute peaks over all channels are invariant to RGB/BGR order.
    return np.ascontiguousarray(img[:, :, :3]), len(raw)


def embed(image, media, seen):
    key = hashlib.sha256(image).digest()
    if key not in seen:
        ok, encoded = cv2.imencode('.png', image, [cv2.IMWRITE_PNG_COMPRESSION, 6])
        require(ok and np.array_equal(cv2.imdecode(encoded, cv2.IMREAD_UNCHANGED), image),
                'Lossless preview check failed')
        seen[key] = len(media)
        media.append('data:image/png;base64,'+base64.b64encode(encoded).decode('ascii'))
    return seen[key]


def compare(a, b, prior):
    # A difference of differences lies in [-510,510]. Cast before subtracting.
    # Keep only one prior signed error image per reference and use short rows.
    residual = np.subtract(a, b, dtype=np.int16)
    total = peak = changed = delta = 0
    for row in range(0, a.shape[0], 128):
        strip = residual[row:row+128]
        if prior is not None:
            delta += int(np.abs(strip-prior[row:row+128]).sum(dtype=np.int64))
        error = np.abs(strip)
        total += int(error.sum(dtype=np.int64))
        maximum = error.max(axis=2)
        peak = max(peak, int(maximum.max()))
        changed += int(np.count_nonzero(maximum))
    return residual, dict(rgb_mae=total/a.size, peak=peak, changed_pixels=changed,
                          temporal_mae=delta/a.size if prior is not None else None)


def write_csv(path, records):
    with path.open('x', encoding='utf8', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=list(records[0]))
        writer.writeheader()
        writer.writerows(records)


def build(root, output):
    require(not output.exists(), 'Choose a new output directory')
    jobs = {mode: load_run(root, mode) for mode in MODES}
    _, frames, native = jobs['NATIVE']
    w, h = native['width'], native['height']
    for mode, (_, sequence, data) in jobs.items():
        require(sequence == frames and (data['width'], data['height']) == (w, h)
                and data['samples'] == native['samples'], f'{mode} mismatched scene settings')
    samples = list(dict.fromkeys((frames[0], frames[len(frames)//2], frames[-1])))
    bench, quality, groups, media, seen = [], [], {}, [], {}
    for mode, (path, seq, info) in jobs.items():
        preview, prior = {}, {}
        measurements = {ref: [] for ref in BASELINES if ref != mode}
        info['output_bytes'] = 0
        for frame in seq:
            image, size = decode(path, frame, w, h)
            info['output_bytes'] += size
            if frame in samples:
                preview[frame] = embed(image, media, seen)
            for ref in measurements:
                reference, _ = decode(jobs[ref][0], frame, w, h)
                prior[ref], values = compare(image, reference, prior.get(ref))
                del reference
                record = dict(request=mode, fsr_version=info['fsr_version'],
                              reference=ref, frame=frame, **values)
                measurements[ref].append(record)
                quality.append(record)
        prior.clear()
        summary = {}
        for ref in BASELINES:
            records = measurements.get(ref)
            rgb = mean(r['rgb_mae'] for r in records) if records else None
            temporal = mean(r['temporal_mae'] for r in records[1:]) if records and len(records)>1 else None
            info['rgb_mae_vs_'+ref.lower()] = rgb
            info['temporal_mae_vs_'+ref.lower()] = temporal
            if records:
                summary[ref] = dict(rgb=rgb, temporal=temporal, peak=max(r['peak'] for r in records))
        bench.append(info)
        groups[mode] = dict(stats=info, summary=summary, preview=preview, quality=measurements)
        print(mode, info['fsr_version'], info['wall'], summary, flush=True)
    data = dict(groups=groups, samples=samples, media=media)
    template = Path(__file__).with_name('report-0.5.8.html').read_text('utf8')
    require(template.count('/*DATA*/') == 1, 'Missing report marker')
    page = template.replace('/*DATA*/', json.dumps(data, ensure_ascii=False, allow_nan=False,
                                                    separators=(',', ':')))
    output.mkdir(parents=True)
    write_csv(output/'bench-0.5.8.csv', bench)
    write_csv(output/'quality-0.5.8.csv', quality)
    (output/'RRA-0.5.8-RX7700XT.html').write_text(page, encoding='utf8')
    print('RRA_REPORT_058_PASS', len(bench), len(quality), len(media))


if __name__ == '__main__':
    if len(sys.argv) != 3:
        raise SystemExit('Usage: report_058.py <runs> <new-output-directory>')
    build(*map(Path, sys.argv[1:]))
