# SPDX-License-Identifier: GPL-3.0-or-later
"""Run with Python, numpy, opencv-python: analyze_long.py <bench-root> <label> <case> <reference-dir>."""
from pathlib import Path
import json, csv, sys
import cv2 as cv
import numpy as np

cv.setNumThreads(1)
cv.ocl.setUseOpenCL(False)


def jobdir(path):
    folder, = path.glob('RRA_*')
    return folder


def avg8(y):
    return cv.resize(y,(y.shape[1]//8,y.shape[0]//8),interpolation=cv.INTER_AREA)


def quality(ref,cur,prev):
    # Nonoverlapping 8x8 luma SSIM using population variances.
    x=cv.cvtColor(ref,cv.COLOR_BGR2GRAY).astype(np.float32)
    y=cv.cvtColor(cur,cv.COLOR_BGR2GRAY).astype(np.float32)
    mx,my=avg8(x),avg8(y)
    xx,yy,xy=mx*mx,my*my,mx*my
    c1,c2=(.01*255)**2,(.03*255)**2
    ssim=((2*xy+c1)*(2*(avg8(x*y)-xy)+c2)/
          ((xx+yy+c1)*(avg8(x*x)+avg8(y*y)-xx-yy+c2)))
    diff=cv.absdiff(ref,cur)
    mask=(cv.morphologyEx(x,cv.MORPH_GRADIENT,np.ones((3,3),np.uint8))>=32).astype(np.uint8)
    residual=y-x
    temporal=None if prev is None else cv.norm(residual,prev,cv.NORM_L1)/x.size
    return dict(mse=cv.norm(diff,cv.NORM_L2SQR)/diff.size,mae=cv.norm(diff,cv.NORM_L1)/diff.size,
                ssim=float(ssim.mean(dtype=np.float64)),edge_mae=float(np.mean(cv.mean(diff,mask)[:3])),
                delta_mae=temporal,max_error=int(diff.max())),residual


def read(path):
    return json.loads(path.read_text(encoding='utf8'))


def load(path, target):
    image=cv.imdecode(np.fromfile(path,dtype=np.uint8),cv.IMREAD_COLOR)
    assert image is not None and image.shape==(*reversed(target),3),path
    return image


def analyze(path,reference):
    folder=jobdir(path)
    ref=jobdir(reference)
    result=read(folder/'result.json')
    params=read(folder/'job.json')
    n=result['completed']
    assert result['state']=='complete' and n==params['total'] and n>2
    target=params['target']
    assert target==read(ref/'job.json')['target'] and params['ee_samples']==16
    assert not any(dim%8 for dim in target)
    assert len(list(folder.glob('frame_*.png')))==n
    assert not (folder/'_temp').exists()
    assert params['range']==[1,n,1] and read(ref/'job.json')['range']==params['range']
    if params['mode']!='NATIVE':
        assert '7700 XT' in result['fsr_device']
        if not result.get('texture_evictions'):
            assert result['texture_hits']==(n-1 if result['texture_cache'] else 0)
    frames=list(csv.DictReader((folder/'frames.csv').open()))
    assert [int(r['frame']) for r in frames]==list(range(1,n+1))
    if (folder/'post.csv').exists():
        parts=list(csv.DictReader((folder/'post.csv').open()))
        assert len(parts)==len(frames)
        for row,part in zip(frames,parts):
            assert row['frame']==part['frame']
            row.update(part)
    vram=list(csv.DictReader((path/'vram.csv').open()))
    samples=np.array([(int(r['completed']),int(r['dedicated_bytes'])/2**20)
                      for r in vram if int(r['dedicated_bytes'])>0])
    assert len(samples)>10
    prev=None
    for i,row in enumerate(frames,1):
        name=f'frame_{i:06d}.png'
        cur=load(folder/name,target)
        if folder!=ref:
            score,prev=quality(load(ref/name,target),cur,prev)
            row.update(score)
        usage=samples[samples[:,0]==i-1,1]
        row['vram_mib']=float(usage.max()) if len(usage) else None
    def mean(key):
        return float(np.mean([float(r[key]) for r in frames if r.get(key)!=None]))
    metrics=dict(frames=n,wall=result['wall'],fps=n/result['wall'],frame_ms=1000*result['wall']/n,
                 peak_mib=float(samples[:,1].max()),vram_samples=len(samples),
                 first_mib=float(np.median(samples[(samples[:,0]>=min(5,n//8))&(samples[:,0]<max(1,n//4)),1])),
                 last_mib=float(np.median(samples[(samples[:,0]>=n*3//4)&(samples[:,0]<n-1),1])),
                 avg_bytes=mean('output_bytes'),intermediate=result.get('intermediate','PNG'))
    metrics.update({k.replace('_seconds','_ms'):1000*mean(k) for k in frames[0] if k.endswith('_seconds')})
    if folder!=ref:
        mse=mean('mse')
        metrics.update(psnr=float(10*np.log10(255**2/mse)) if mse else None,
                       **{k:mean(k) for k in ['mae','ssim','edge_mae','delta_mae']},
                       min_ssim=min(r['ssim'] for r in frames),max_error=max(r['max_error'] for r in frames),
                       identical=sum(r['max_error']==0 for r in frames))
    return frames,metrics


if __name__=='__main__':
    base,label,case,reference=sys.argv[1:]
    path=Path(base)/label/case
    frames,metrics=analyze(path,Path(base)/reference)
    prefix=path/('vs_'+reference.replace('/','_'))
    with prefix.with_suffix('.csv').open('w',newline='') as file:
        writer=csv.DictWriter(file,fieldnames=list(frames[0]))
        writer.writeheader()
        writer.writerows(frames)
    prefix.with_suffix('.json').write_text(json.dumps(metrics,indent=2,allow_nan=False))
    print(metrics)
