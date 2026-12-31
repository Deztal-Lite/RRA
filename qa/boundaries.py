# SPDX-License-Identifier: GPL-3.0-or-later
"""Independent full-frame reference and resource pressure regression."""
import bpy
from pathlib import Path
import tempfile
import numpy as np
from bl_ext.user_default.rra_render import advanced, schedule, checkpoint as cp


def full(ref,image,rect):
    if rect:
        l,t,r,b=rect
        ref,image=ref[t:b,l:r],image[t:b,l:r]
    ref=ref.astype(np.int32)
    d=np.abs(ref-image)
    diff=d[:,:,:3].mean(axis=2)
    if ref.shape[2]==4:
        diff=diff*(ref[:,:,3]/255.)+d[:,:,3]
    lum=ref[:,:,:3]@np.array([1,2,1])//4
    padded=np.pad(lum,1,mode='edge')
    edge=np.maximum.reduce([np.abs(lum-side) for side in
        (padded[:-2,1:-1],padded[2:,1:-1],padded[1:-1,:-2],padded[1:-1,2:])])>=16
    return round(float(diff.mean()),4),round(float(diff[edge].mean()),4) if edge.any() else 0.


cases=0
rng=np.random.default_rng(530)
for channels in (3,4):
    for h in (1,127,128,129,130,255,256,257,385,1080,2160):
        for top in (0,7):
            rect=(1,top,14,h+top) if top else None
            a=np.zeros((h+top,15,channels),np.uint8)
            a[top:,:,:3]=((np.arange(h)//128)%2*110)[:,None,None]
            a[:,:,3:]=255
            b=a.copy()
            for y in range(128,h,128):
                b[top+y-1:top+y+1,:,:3]+=20
            for test in range(2):
                if test:
                    a,b=rng.integers(0,256,(2,*a.shape),dtype=np.uint8)
                got=advanced.scores(a,b,rect)
                assert got==full(a,b,rect),(h,top,channels,got,full(a,b,rect))
                if not test and h>128:
                    assert got[1]==20
                cases+=1

p=bpy.context.scene.rra
assert p.auto_budget
p.budget=72
assert not p.auto_budget
p.auto_budget=True
assert p.auto_budget
p.auto_budget=False
assert not p.auto_budget
M=schedule.MIB
job=dict(action='RENDER',mode='BALANCED',animation=True,parallel=True,
         target=[3840,2160],internal=[2560,1440],budget=160,auto_budget=True,
         compact=False,patch=False,stability=False,precompose=False)
def plan(ram=4096,gpu=12000,used=2500,**updates):
    return schedule.plan(dict(job,**updates),24,False,ram*M,gpu*M,used*M)

assert plan()['budget_bytes']==192*M and plan()['parallel_mode']=='scale_encode'
assert plan(auto_budget=False)['parallel_mode']=='publish'
assert plan(gpu=0)['parallel_mode']=='publish'
assert plan(used=11900)['gpu_limited'] and not plan(used=11900)['texture_cache']
assert plan(used=11900)['parallel_mode']=='publish'
assert plan(ram=128)['parallel_mode']=='budget'
assert plan(compact=True)['reserved_bytes']==0
for size in [1920,2560,3840,7680]:
    for ram in [0,128,1024,4096,65536]:
        for used in [0,10500,11888,13000]:
            r=plan(ram=ram,used=used,target=[size,size*9//16],internal=[round(size/1.5),size*3//8])
            assert sum(r['allocations'].values())==r['reserved_bytes']<=r['budget_bytes']<=1024*M
            assert not ram or r['budget_bytes']<=ram*M//8
            assert not r['async_scale'] or r['texture_cache'] and r['parallel']
            if used>=10500:
                assert not r['texture_cache']
with tempfile.TemporaryDirectory() as tmp:
    folder=Path(tmp)
    legacy=dict(job)
    del legacy['auto_budget']
    cp.save(folder/'job.json',legacy)
    (folder/'snapshot.blend').write_bytes(b'fixture')
    cp.seal(folder,'fixture','5.1.1')
    cp.verify(folder,'fixture','5.1.1',job)
    try:
        cp.verify(folder,'fixture','5.1.1',dict(job,budget=32))
    except ValueError:
        pass
    else:
        raise AssertionError('legacy mismatch')
print('RRA_BOUNDARIES_PASS',cases)
