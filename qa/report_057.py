# SPDX-License-Identifier: GPL-3.0-or-later
"""Verify the original PNGs, aggregate timing/size data and embed lossless previews."""
from pathlib import Path
from statistics import mean,median
import base64
import csv
import json
import struct
import sys
import zlib
import cv2
import numpy as np

CASES=[('nodes',1920,12,'serial','多通道'),('film',1920,12,'serial','透明胶片'),
       ('both',2560,10,'serial','透明合成 · 串行'),('both',2560,10,'par','透明合成 · 并行')]
PARTS=['render_exr','read_exr','fsr','restore_passes','composite_png']
DETAIL=['composite_stage','rgba_encode','wait']


def metadata(data):
    pos=8
    tags={}
    while pos<len(data):
        n,key=struct.unpack_from('>I4s',data,pos)
        end=pos+n+12
        assert end<=len(data) and zlib.crc32(memoryview(data)[pos+4:end-4])==struct.unpack_from('>I',data,end-4)[0]
        if key!=b'IDAT':
            value=data[pos+8:end-4]
            if key==b'tEXt':
                key,value=value.split(b'\0',1)
                if key in (b'File',b'Date',b'RenderTime'):
                    value=b'variable'
            tags[key]=value
        pos=end
    assert tags[b'IEND']==b'' and b'sRGB' in tags
    return tags


def collect(folder,case,w,n,mode,k,version):
    path,=(folder/f'cb-{case}-{w}-{n}-{mode}-r{k}').glob('RRA_*')
    load=lambda file:json.loads((path/file).read_text('utf8'))
    read=lambda file:list(csv.DictReader((path/file).read_text('ascii').splitlines()))
    job,res=load('job.json'),load('result.json')
    assert job['target']==[w,w*9//16] and job['parallel']==(mode=='par')
    assert job['ee_samples']==8 and job['mode']=='BALANCED' and job['precompose']
    assert res['state']=='complete' and res['completed']==n and not res['shadow_warnings']
    assert not (path/'_temp').exists() and len(list(path.glob('frame_*.png')))==n
    size=sum(f.stat().st_size for f in path.glob('frame_*.png'))
    if version=='0.5.7':
        assert job.pop('fast_rgba') and res['rgba_frames']==n and res['rgba_png_bytes']==size
        assert res['rgba_async']==(mode=='par') and not res['rgba_fallbacks']
    rows=read('pipeline.csv')
    post=read('post.csv')
    assert len(rows)==len(post)==n
    for i,(r,t) in enumerate(zip(rows,post),16):
        assert i==int(r['frame'])==int(t['frame'])
        r['wait']=t['wait_seconds']
        if version=='0.5.7':
            assert int(r['staged_tiff'])==1
            assert abs(float(r['composite_png'])-float(r['composite_stage'])-float(r['rgba_encode']))<.000003
    summary=dict(case=case+'-'+mode,width=w,round=k,version=version,frames=n,
                 wall=res['wall'],png_bytes=size,temp_bytes=res.get('rgba_temp_bytes',0),
                 helpers=res.get('rgba_helpers',0))
    for key in PARTS+DETAIL:
        summary[key]=round(mean(float(r[key])*1000 for r in rows[1:]),5) if key in rows[0] else None
    return path,job,summary,rows


def as_csv(dest,rows):
    with dest.open('x',encoding='utf8',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def embed(a):
    ok,buf=cv2.imencode('.png',a,[cv2.IMWRITE_PNG_COMPRESSION,6])
    assert ok and np.array_equal(cv2.imdecode(buf,cv2.IMREAD_UNCHANGED),a)
    return 'data:image/png;base64,'+base64.b64encode(buf.tobytes()).decode('ascii')


def build(old,new,out):
    results,frames,diffs,groups=[],[],[],[]
    fixed=list(csv.DictReader((new.parent/'encoder-0.5.7.csv').read_text('utf8').splitlines()))
    assert len(fixed)==24
    for case,w,n,mode,label in CASES:
        a,b=[],[]
        name=case+'-'+mode
        example=(1,19)
        for k in range(1,5):
            pair=[]
            for base,version,bucket in ((old,'0.5.6',a),(new,'0.5.7',b)):
                path,job,summary,rows=collect(base,case,w,n,mode,k,version)
                pair.append((path,job))
                results.append(summary)
                bucket.append(summary)
                for r in rows:
                    frames.append(dict(case=name,round=k,version=version,frame=r['frame'],
                                       **{key:r.get(key,'') for key in PARTS+DETAIL}))
            assert pair[0][1]==pair[1][1]
            for frame in range(16,16+n):
                data=[(path/f'frame_{frame:06d}.png').read_bytes() for path,_ in pair]
                tags=[metadata(raw) for raw in data]
                assert tags[0]==tags[1],(name,k,frame,[key for key in tags[0] if tags[0].get(key)!=tags[1].get(key)])
                x,y=[cv2.imdecode(np.frombuffer(raw,np.uint8),cv2.IMREAD_UNCHANGED) for raw in data]
                assert x.shape==y.shape==(w*9//16,w,4)
                diff=cv2.absdiff(x,y)
                diffs.append(dict(case=name,round=k,frame=frame,changed=int(np.count_nonzero(diff.max(axis=2))),
                                  peak=int(diff.max()),alpha_peak=int(diff[:,:,3].max()),
                                  old_bytes=len(data[0]),new_bytes=len(data[1])))
                if (k,frame)==example:
                    images=[embed(x),embed(y)]
        pixels=[d for d in diffs if d['case']==name]
        stats=[{key:round(median(row[key] for row in data),5)
                for key in ['wall','png_bytes']+PARTS+DETAIL if data[0][key]!=None} for data in (a,b)]
        def savings(key):
            return round(100*(1-stats[1][key]/stats[0][key]),2)
        group=dict(name=label,case=name,w=w,h=w*9//16,n=n,results=[a,b],summary=stats,
                   savings=savings('wall'),smaller=savings('png_bytes'),stage=savings('composite_png'),
                   wins=sum(y['wall']<x['wall'] for x,y in zip(a,b)),total=len(pixels),
                   equal=sum(not p['changed'] for p in pixels),peak=max(p['peak'] for p in pixels),
                   changed=sum(p['changed'] for p in pixels),alpha=max(p['alpha_peak'] for p in pixels))
        print(name,stats, {key:group[key] for key in ['savings','smaller','stage','wins','equal','total','peak','changed','alpha']},flush=True)
        samples=[r for r in fixed if r['case']==case]
        assert len(samples)==8
        codec={k:dict(ms=median(float(r[k+'_ms']) for r in samples),
                      mib=sum(int(r[k+'_bytes']) for r in samples)/1048576)
               for k in ('legacy','new')}
        groups.append(dict(group,images=images,example=example,codec=codec))
    out.mkdir()
    for filename,rows in [('bench',results),('frames',frames),('cross',diffs)]:
        as_csv(out/f'{filename}-0.5.7.csv',rows)
    template=Path(__file__).with_name('report-0.5.7.html').read_text('utf8')
    assert template.count('/*DATA*/')==1
    html=template.replace('/*DATA*/',json.dumps(groups,ensure_ascii=False,separators=(',',':')))
    (out/'RRA-0.5.7-RX7700XT.html').write_text(html,encoding='utf8')
    print('Tasks',len(results),'frames',len(frames),'pairs',len(diffs))


if __name__=='__main__':
    build(*map(Path,sys.argv[1:]))
