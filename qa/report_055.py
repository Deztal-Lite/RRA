# SPDX-License-Identifier: GPL-3.0-or-later
"""Cross-check the Motion retry tests and build a self-contained local report."""
import base64
import csv
import hashlib
import json
from pathlib import Path
import sys

import cv2
import numpy as np


LABELS = {
    'hd': 'EEVEE · 1080p 均衡', 'upgrade': '0.5.4 任务 · 运动矢量',
    'light': 'EEVEE · 轻量稳定', 'alpha': '透明合成 · 轻量回退',
    'hybrid': '混合渲染 · 运动矢量', 'hybrid_light': '混合渲染 · 轻量稳定',
    'patch': '区域补渲 · 运动矢量', 'patch_light': '区域补渲 · 轻量稳定',
    'native': 'EEVEE · 原生', 'cycles': 'Cycles · HIP',
    'cancel': '预热中断后再续渲', 'camera': '首帧与相机切换标记', 'step': '步长 2 · 跳帧对照',
}


def build(root, legacy, output):
    images, index, cases, records = [], {}, [], []

    def embed(data):
        key = hashlib.sha256(data).digest()
        if key not in index:
            index[key] = len(images)
            images.append('data:image/png;base64,' + base64.b64encode(data).decode('ascii'))
        return index[key]

    def read(path):
        data = path.read_bytes()
        raw = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_UNCHANGED)
        assert raw.dtype == np.uint8 and raw.shape[2] in (3,4)
        return raw, embed(data)

    for case, label in LABELS.items():
        folder = legacy if case=='upgrade' else root/('history_'+case)
        original, = folder.glob('RRA_*')
        job = json.loads((original/'job.json').read_text('utf8'))
        rows = list(csv.DictReader((folder/'comparison.csv').read_text('utf8').splitlines()))
        assert all(r['case']==case for r in rows)
        frames = sorted(set(int(r['frame']) for r in rows))
        assert len(rows) == 2*len(frames)
        shots = []
        for f in frames:
            filename = f'frame_{f:06d}.png'
            ref, source = read(original/filename)
            h,w = ref.shape[:2]
            assert [w,h] == job['target']
            shot = dict(frame=f,reference=source,variants=[])
            for choice, kind in enumerate(('reset','restored')):
                row, = [r for r in rows if int(r['frame'])==f and int(r['restore'])==choice]
                actual, photo = read(folder/kind/filename)
                assert ref.shape == actual.shape
                delta = cv2.absdiff(ref,actual)
                rgb = delta[:,:,:3]
                peak = rgb.max(axis=2)
                alpha = int(delta[:,:,3].max()) if delta.shape[2] == 4 else 0
                assert int(row['peak'])==peak.max() and int(row['alpha_peak'])==alpha
                assert int(row['changed'])==np.count_nonzero(peak)
                assert abs(float(row['mae'])-float(rgb.mean())) < 0.0000001
                # False-colour chart of exact channel differences before browser
                # colour management or alpha premultiplication. Legend in HTML.
                palette = np.array([[13,21,31],[42,112,136],[53,202,186],[255,195,98],[255,111,73]],np.uint8)
                chart = palette[np.minimum(peak,4)]
                ok, encoded = cv2.imencode('.png',chart[:,:,::-1])
                assert ok
                shot['variants'].append(dict(photo=photo,chart=embed(encoded.tobytes()),**row))
                records.append(dict(width=w,height=h,**row))
            shots.append(shot)
        cases.append(dict(name=label,case=case,w=w,h=h,shots=shots))
    data = json.dumps(dict(cases=cases,images=images),ensure_ascii=False,separators=(',',':'))
    page = Path(__file__).with_name('report-0.5.5.html').read_text('utf8')
    assert page.count('/*REPORT_DATA*/') == 1
    output.mkdir()
    with (output/'history-0.5.5.csv').open('x',encoding='utf8',newline='') as stream:
        writer = csv.DictWriter(stream,fieldnames=list(records[0]))
        writer.writeheader()
        writer.writerows(records)
    (output/'RRA-0.5.5-RX7700XT.html').write_text(page.replace('/*REPORT_DATA*/',data),encoding='utf8')
    print('Verified cases, frame pairs, unique images and charts:',len(cases),len(records)//2,len(images))


if __name__=='__main__':
    build(*map(Path,sys.argv[1:]))
