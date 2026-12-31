# SPDX-License-Identifier: GPL-3.0-or-later
"""Aggregate two isolated long_run trees. Usage: python -B compare_versions.py <root> <results>."""
import csv, json, sys
from pathlib import Path
from analyze_long import analyze, read, jobdir, quality, load
from audit import audit

SIZES=('1920x1080','2560x1440','3840x2160')
VERSIONS={'old':'0.5.2','final':'0.5.3'}

def save(out,tag,items):
    columns=list(dict.fromkeys(key for row in items for key in row))
    with (out/(tag+'-0.5.3.csv')).open('x',encoding='utf8',newline='') as f:
        w=csv.DictWriter(f,fieldnames=columns)
        w.writeheader()
        w.writerows(items)

def collect(base,out):
    out.mkdir(exist_ok=True,parents=True)
    report,all_frames,stress,checks=[],[],[],[]
    for size in SIZES:
        for series in ('main','clean'):
            if not (base/'old'/f'{series}-{size}').exists():
                continue
            for mode in ('native','parallel'):
                settings=None
                for label,version in VERSIONS.items():
                    folder=base/label/f'{series}-{size}'
                    path=folder/mode
                    job=jobdir(path)
                    params=read(job/'job.json')
                    result=read(job/'result.json')
                    warnings=(job/'render.log').read_text(errors='replace').count('Shadow buffer full')
                    assert params['target']==list(map(int,size.split('x')))
                    assert params['parallel']==(mode=='parallel')
                    assert params['mode']==('NATIVE' if mode=='native' else 'BALANCED')
                    assert result['state']=='complete' and result['completed']==params['total']
                    assert not (job/'_temp').exists()
                    if label=='final' and mode=='parallel':
                        assert params['auto_budget'] and result['async_scale']
                        assert result['temporary_frames']==params['total']
                        assert result['texture_hits']==params['total']-1
                    params.pop('auto_budget',None)
                    if settings is not None:
                        assert params==settings
                    settings=params
                    meta=dict(size=size,version=version,mode=mode)
                    with (path/'vram.csv').open() as f:
                        samples=[int(r['dedicated_bytes']) for r in csv.DictReader(f)]
                    meta.update(schedule=result['parallel_mode'],budget_mib=result['budget_bytes']/2**20,
                                reserved_mib=result['reserved_bytes']/2**20,hits=result.get('texture_hits',0),
                                mapped_bytes=result.get('mapped_bytes',0),shadow_warnings=warnings)
                    assert audit(path)['png']==result['completed']
                    if series=='main':
                        stress.append(dict(**meta,frames=result['completed'],wall=result['wall'],
                                           peak_mib=max(samples)/2**20))
                        continue
                    assert not warnings and b'SHADOW 1024 0.75' in folder.with_suffix('.log').read_bytes()
                    frames,metrics=analyze(path,folder/'native')
                    assert max(samples)/2**20==metrics['peak_mib']
                    report.append(dict(**meta,**metrics))
                    all_frames.extend(dict(**meta,**row) for row in frames)
                    print(size,version,mode,metrics['wall'],metrics['peak_mib'],metrics.get('ssim'),flush=True)
                    if label=='final':
                        prior=jobdir(base/'old'/folder.name/mode)
                        prev=None
                        for row in frames:
                            name='frame_%06d.png'%int(row['frame'])
                            a,b=(load(d/name,params['target']) for d in (prior,job))
                            values,prev=quality(a,b,prev)
                            checks.append(dict(size=size,mode=mode,frame=row['frame'],**values))
    for key,items in [('bench',report),('frames',all_frames),('stress',stress),('cross',checks)]:
        if items:
            save(out,key,items)
    print('Verified',len(all_frames),'clean and',sum(x['frames'] for x in stress),'stress frames')

if __name__=='__main__':
    collect(Path(sys.argv[1]).resolve(),Path(sys.argv[2]).resolve())
