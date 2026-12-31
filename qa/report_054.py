# SPDX-License-Identifier: GPL-3.0-or-later
"""Make an entirely offline performance and image comparison from analyze_054.py."""
from pathlib import Path
from statistics import mean, median
import base64
import csv
import json
import math
import sys

SIZES = ('1920x1080', '2560x1440', '3840x2160')
VERSIONS = ('0.5.3', '0.5.4')


def number(value):
    if not value:
        return None
    try:
        return float(value)
    except ValueError:
        return value


def compute(stats):
    def load(tag):
        with (stats / (tag + '-0.5.4.csv')).open(encoding='utf8') as data:
            return [{k: number(v) for k, v in row.items()} for row in csv.DictReader(data)]

    def match(data, **values):
        return [row for row in data if all(row[k] == v for k, v in values.items())]

    def med(data, key):
        return median(row[key] for row in data)

    runs, frames, pairs, scores, coding, transfer = [load(n) for n in (
        'bench', 'frames', 'cross', 'quality', 'encoder', 'transfer')]
    results = {}
    for size in SIZES:
        old, new = ([r for r in match(runs, size=size, version=v) if r['tag'].startswith('r')]
                    for v in VERSIONS)
        native, = match(runs, size=size, mode='native')
        total = int(native['frames'])
        assert len(old) == len(new) == 4 and {r['frames'] for r in [*old, *new]} == {total}
        assert all(a['tag'] == b['tag'] for a, b in zip(old, new))
        cur = match(coding, size=size)
        diff = match(pairs, size=size)
        same = sum(x['max_error'] == 0 for x in diff)
        assert len(diff) == len(old) * total
        internal = 'x'.join(str(round(int(k) / 1.5)) for k in size.split('x'))
        item = results[size] = dict(native=native, groups=[old,new], n=total, matches=same,
            compared=len(diff), maximum=max(r['max_error'] for r in diff),
            all_channels=sum(x['changed_channels'] for x in diff),
            wins=sum(b['wall'] < a['wall'] for a, b in zip(old, new)),
            internal=internal, transfer=match(transfer, internal=internal),
            encoder=[med(cur, k) for k in ('fallback_ms', 'native_ms')],
            size_pct=100*(median(r['native_bytes']/r['fallback_bytes'] for r in cur)-1),
            paths=[r for r in match(runs, size=size) if r['tag'].startswith('path')],
            summary=[], metrics=[], frame_series=[])
        for group, version in zip([old,new], VERSIONS):
            item['summary'].append({k: med(group, k) for k in
                ('wall', 'peak_mib', 'encode_ms', 'render_ms', 'read_scale_ms', 'wait_ms', 'post_ms')})
            q = match(scores, version=version, size=size)
            assert len(q) == total
            mse = mean(r['mse'] for r in q)
            item['metrics'].append(dict(ssim=mean(r['ssim'] for r in q),
                psnr=10*math.log10(255**2 / mse) if mse else None,
                edge=mean(r['edge_mae'] for r in q),
                temporal=mean(r['delta_mae'] for r in q if r['delta_mae'] is not None)))
            measures = ('render_ms', 'encode_ms', 'read_scale_ms', 'wait_ms', 'post_ms')
            by_frame = match(frames, size=size, version=version)
            item['frame_series'].append({k:[round(med([r for r in by_frame if r['tag'].startswith('r')
                and r['frame'] == f], k), 4) for f in range(1,total+1)] for k in measures})
        a, b = item['summary']
        item['saving'] = 100*(1-b['wall']/a['wall'])
        print(size, a['wall'], b['wall'], round(item['saving'],2), 'wins', item['wins'],
              'equal', item['matches'], '/', item['compared'], 'max', item['maximum'])
    return results


def build(base, stats, dest, series='measure'):
    results = compute(stats)
    pictures = {}
    for size in SIZES:
        pictures[size] = {}
        for label, version, tag, mode in (('old','old','r1','parallel'),
                                          ('new','final','r1','parallel'),
                                          ('native','final','native','native')):
            fixture = base / version / f'{series}-{tag}-{size}' / mode
            img, = fixture.glob('RRA_*/frame_000012.png')
            pictures[size][label] = 'data:image/png;base64,' + base64.b64encode(img.read_bytes()).decode()
    template = Path(__file__).with_name('report-0.5.4.html').read_text(encoding='utf8')
    body = template.replace('__RRA_DATA__', json.dumps(results, allow_nan=False, separators=(',', ':')))
    body = body.replace('__RRA_MEDIA__', json.dumps(pictures, separators=(',', ':')))
    with dest.open('x', encoding='utf8', newline='\n') as out:
        out.write(body)
    print(dest.name, dest.stat().st_size)


if __name__ == '__main__':
    build(*(Path(a).resolve() for a in sys.argv[1:4]), *sys.argv[4:])
