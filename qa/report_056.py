# SPDX-License-Identifier: GPL-3.0-or-later
"""Read archived benchmark jobs. Verify and compare every RGBA frame."""
from pathlib import Path
from statistics import mean,median
import base64
import csv
import json
import sys
import cv2
import numpy as np

SCENES=[('nodes',1920,10,'深度与彩色 AOV'),('both',2560,8,'透明与多通道'),('film',1920,10,'仅透明胶片')]
PARTS=['render_exr','read_exr','fsr','restore_passes','composite_png']
DETAIL=['image_upload','aux_read','aux_expand','aux_upload']


def embed(pixels):
    # Lossless RGBA only. Do not include Blender's File/Scene text metadata.
    ok,buf=cv2.imencode('.png',pixels,[cv2.IMWRITE_PNG_COMPRESSION,6])
    assert ok and np.array_equal(cv2.imdecode(buf,cv2.IMREAD_UNCHANGED),pixels)
    return 'data:image/png;base64,'+base64.b64encode(buf.tobytes()).decode('ascii')


def collect(base,case,round_no,width,n,version):
    path,=(base/f'cb-{case}-{width}-{n}-r{round_no}').glob('RRA_*')
    result=json.loads((path/'result.json').read_text('utf8'))
    job=json.loads((path/'job.json').read_text('utf8'))
    assert result['state']=='complete' and result['completed']==n and not result['shadow_warnings']
    assert job['target']==[width,width*9//16] and job['ee_samples']==8
    assert job['precompose'] and job['mode']=='BALANCED' and not job['parallel']
    assert not (path/'_temp').exists() and len(list(path.glob('frame_*.png')))==n
    rows=list(csv.DictReader((path/'pipeline.csv').read_text('ascii').splitlines()))
    assert [int(row['frame']) for row in rows]==list(range(16,16+n))
    if version=='0.5.6':
        assert result['exr_policy']=='auto' and result['exr_mapped']==n*(1 if case=='film' else 3)
        assert not result['exr_blender'] and not result['exr_fallbacks']
        assert sum(int(row['exr_mapped']) for row in rows)==result['exr_mapped']
    summary=dict(case=case,width=width,round=round_no,version=version,frames=n,wall=result['wall'],
                 mapped=result.get('exr_mapped',0),cache=int(result['exr_cache']))
    for key in PARTS+DETAIL:
        summary[key]=round(1000*mean(float(r[key]) for r in rows[1:]),4) if key in rows[0] else None
    return path,job,summary,rows


def write_csv(path,rows):
    with path.open('x',encoding='utf8',newline='') as file:
        writer=csv.DictWriter(file,fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def build(old,new,out):
    results,frames,diffs,groups=[],[],[],[]
    for case,w,n,title in SCENES:
        a,b=[],[]
        images=[]
        example={'nodes':(2,24),'both':(2,20),'film':(1,19)}[case]
        for k in range(1,5):
            pair=[]
            for folder,version,bucket in [(old,'0.5.5',a),(new,'0.5.6',b)]:
                path,job,summary,rows=collect(folder,case,k,w,n,version)
                job.pop('fast_exr',None)
                pair.append((path,job))
                results.append(summary)
                bucket.append(summary)
                for row in rows:
                    frames.append(dict(case=case,round=k,version=version,frame=row['frame'],
                                       **{key:row.get(key,'') for key in PARTS+DETAIL+['exr_mapped','exr_blender']}))
            assert pair[0][1]==pair[1][1],(case,k)
            for frame in range(16,16+n):
                raws=[(p/f'frame_{frame:06d}.png').read_bytes() for p,_ in pair]
                left,right=(cv2.imdecode(np.frombuffer(raw,np.uint8),cv2.IMREAD_UNCHANGED) for raw in raws)
                assert left.shape==right.shape==(w*9//16,w,4) and left.dtype==right.dtype==np.uint8
                delta=cv2.absdiff(left,right)
                diffs.append(dict(case=case,round=k,frame=frame,changed=int(np.count_nonzero(delta.max(axis=2))),
                                  peak=int(delta.max()),alpha_peak=int(delta[:,:,3].max()),
                                  mean_abs=round(float(delta.mean()),9)))
                if (k,frame)==example:
                    images=[embed(left),embed(right)]
        pixels=[d for d in diffs if d['case']==case]
        stats=[{key:round(median(item[key] for item in data),5) for key in ['wall']+PARTS}
               for data in (a,b)]
        savings=round(100*(1-stats[1]['wall']/stats[0]['wall']),2)
        wins=sum(y['wall']<x['wall'] for x,y in zip(a,b))
        group=dict(name=title,case=case,w=w,h=w*9//16,n=n,results=[a,b],summary=stats,savings=savings,
                   wins=wins,total=len(pixels),equal=sum(not p['changed'] for p in pixels),
                   peak=max(p['peak'] for p in pixels),alpha=max(p['alpha_peak'] for p in pixels))
        print(case,stats,'savings',savings,'wins',wins,'identical',group['equal'],group['total'],
              'max',group['peak'],'alpha',group['alpha'],flush=True)
        groups.append(dict(group,images=images,example=example,
                           changed=sum(item['changed'] for item in pixels)))
    out.mkdir()
    write_csv(out/'bench-0.5.6.csv',results)
    write_csv(out/'frames-0.5.6.csv',frames)
    write_csv(out/'cross-0.5.6.csv',diffs)
    template=Path(__file__).with_name('report-0.5.6.html').read_text('utf8')
    assert template.count('/*DATA*/')==1
    html=template.replace('/*DATA*/',json.dumps(groups,ensure_ascii=False,separators=(',',':')))
    (out/'RRA-0.5.6-RX7700XT.html').write_text(html,encoding='utf8')
    print('Jobs',len(results),'frames',len(frames),'mapped',sum(item['mapped'] for item in results))


if __name__=='__main__':
    build(*map(Path,sys.argv[1:]))
