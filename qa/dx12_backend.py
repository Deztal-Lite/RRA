# SPDX-License-Identifier: GPL-3.0-or-later
"""System Python, Windows x64, NumPy. No Blender start or user scene required."""
import ctypes as ct
from ctypes import wintypes as wt
import mmap
import os
from pathlib import Path
import queue
import subprocess
import sys
import threading
import time
from unittest.mock import patch
import uuid

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'addon'))
import dx12_client as dx


def expect_error(error, fn):
    try:
        fn()
    except error:
        return
    raise AssertionError('expected rejection')


def exercise(client, size, target):
    w,h=size
    W,H=target
    samples=[client.jitter(i) for i in range(client.phases)]
    assert len(samples)>=2 and len(set(samples))==len(samples)
    assert samples[0]==client.jitter(client.phases)
    assert all(0<max(abs(a),abs(b))<=.5 for a,b in samples)
    assert int(client.provider)>0 and client.device and client.version in client.options
    ram,budget,used=client.resources()
    assert ram>0 and budget>=0 and used>=0
    rgb=np.ones((h,w,4),np.float32)
    depth=np.full((h,w),.93,np.float32)
    flow=np.zeros((h,w,2),np.float32)
    params=dict(reset=True,jitter=samples[0],near=.1,far=100,fov_y=1,ms=41.66,sharp=0,meters=1)
    def dispatch(c=rgb,d=depth,v=flow):
        return client.run(c,d,v,**params)
    for broken in (rgb[:-1],rgb.astype('f2'),rgb[::-1]):
        expect_error(ValueError,lambda: dispatch(c=broken))
    for data,value in ((rgb,np.nan),(depth,-.1),(depth,1.1),(flow,np.inf)):
        old=data.flat[0]
        data.flat[0]=value
        expect_error(ValueError,dispatch)
        data.flat[0]=old
    assert client.serial==0
    peak=0
    for i,colour in enumerate(((.2,.5,.85),(.2,.5,.85),(1.2,.5,2.1))):
        params.update(jitter=samples[i],reset=i!=1)
        rgb[:,:,:3]=colour
        result=dispatch()
        assert result.shape==(H,W,4) and result.dtype==np.float32 and result.flags.c_contiguous
        assert np.isfinite(result).all() and np.all(result[:,:,3]==1.)
        error=np.max(np.abs(result[:,:,:3]-colour),axis=2)
        edges=[float(line.max()) for line in (error[0,:],error[-1,:],error[:,0],error[:,-1])]
        assert max(edges)<.025 and error.max()<.025,(size,target,edges,error.max())
        peak=max(peak,*edges)
    params.update(jitter=samples[3],reset=True)
    rgb[:h//2,:,:3]=(.82,.18,.45)
    rgb[h//2:,:,:3]=(.1,.71,.26)
    result=dispatch()
    # The client returns Blender's bottom-up image convention.
    assert np.allclose(result[H//4,W//2,:3],(.1,.71,.26),atol=.025)
    assert np.allclose(result[3*H//4,W//2,:3],(.82,.18,.45),atol=.025)
    assert client.serial==4
    return peak


def owner():
    # Pass our own standard input straight through so the outer test still
    # owns the write end even if this intermediate Python process exits.
    name='RRA_'+uuid.uuid4().hex
    exe=dx.BIN/'rra_temporal.exe'
    with mmap.mmap(-1,320*180*16+480*270*8,tagname=name):
        helper=subprocess.Popen([str(exe),'AUTO','320','180','480','270',name,str(os.getpid())],
                                cwd=dx.BIN,stdin=sys.stdin,stdout=subprocess.PIPE,text=True,
                                encoding='utf8',creationflags=subprocess.CREATE_NO_WINDOW)
        for line in helper.stdout:
            if line.startswith('READY\t'):
                print(helper.pid,flush=True)
                helper.wait(90)
                return
        raise RuntimeError('helper did not start')


def watchdog():
    kernel=ct.WinDLL('kernel32',use_last_error=True)
    kernel.OpenProcess.argtypes=[wt.DWORD,wt.BOOL,wt.DWORD]
    kernel.OpenProcess.restype=wt.HANDLE
    kernel.WaitForSingleObject.argtypes=[wt.HANDLE,wt.DWORD]
    kernel.GetExitCodeProcess.argtypes=[wt.HANDLE,ct.POINTER(wt.DWORD)]
    kernel.CloseHandle.argtypes=[wt.HANDLE]
    worker=subprocess.Popen([sys.executable,'-B',str(Path(__file__).resolve()),'--owner'],
                            stdin=subprocess.PIPE,stdout=subprocess.PIPE,text=True,
                            creationflags=subprocess.CREATE_NO_WINDOW)
    ready=queue.Queue()
    handle=None
    def read():
        ready.put(worker.stdout.readline().strip())
    threading.Thread(target=read,daemon=True).start()
    try:
        pid=int(ready.get(timeout=90))
        # Observe only. The sole terminated process is our own QA worker.
        handle=kernel.OpenProcess(0x100000|0x1000,False,pid)
        assert handle and kernel.WaitForSingleObject(handle,0)==258
        start=time.monotonic()
        worker.kill()
        worker.wait(timeout=10)
        assert not worker.stdin.closed
        assert kernel.WaitForSingleObject(handle,10000)==0
        code=wt.DWORD()
        assert kernel.GetExitCodeProcess(handle,ct.byref(code)) and code.value==3
        print('PARENT_EXIT',code.value,round(time.monotonic()-start,4),flush=True)
    finally:
        worker.stdin.close()
        if worker.poll() is None:
            worker.kill()
            worker.wait(timeout=10)
        worker.stdout.close()
        if handle:
            kernel.CloseHandle(handle)


def main():
    dx.verify()
    for size,target,mode in [((3,4),(4,4),'AUTO'),((9,4),(8,8),'AUTO'),
                             ((4,4),(8193,4),'FSR41'),((4,4),(8,8),'invalid')]:
        expect_error(ValueError,lambda:dx.Client(size,target,mode))
    cases=[((321,183),(481,275)),((321,183),(481,274)),((321,183),(480,275)),
           ((321,183),(321,183)),((320,180),(480,270))]
    for mode in ('AUTO','FSR41','FSR31'):
        for size,target in cases:
            c,reason=dx.open_client(size,target,mode)
            with c:
                assert not reason
                if mode!='AUTO':
                    assert c.version.startswith('4.1.' if mode=='FSR41' else '3.1.')
                peak=exercise(c,size,target)
                print('HARDWARE',mode,c.version,c.provider,c.device,size,target,c.sdk_target,
                      'phases',c.phases,'peak_edge',round(peak,6),flush=True)
    # Force only the selection failure. The 3.1 provider still executes on GPU.
    real=dx.Client
    def fail_auto(size,target,mode,**options):
        if mode=='AUTO':
            raise RuntimeError('simulated automatic selection failure')
        return real(size,target,mode,**options)
    with patch.object(dx,'Client',side_effect=fail_auto):
        c,reason=dx.open_client(*cases[0],'AUTO')
        with c:
            assert 'simulated' in reason and c.version.startswith('3.1.')
            assert c.sdk_target==(482,276)
            print('SIMULATED_AUTO_FAILURE_REAL_FALLBACK',c.version,exercise(c,*cases[0]),flush=True)
    c,reason=dx.open_client(*cases[0],'AUTO',resume_mode='FSR31')
    with c:
        assert not reason and c.version.startswith('3.1.') and c.sdk_target==(482,276)
        print('RESUME_PROVIDER',c.version,exercise(c,*cases[0]),flush=True)
    for mode,error in [('FSR41','simulated unavailable'),('AUTO','DX12 GPU budget too low')]:
        with patch.object(dx,'Client',side_effect=RuntimeError(error)) as create:
            expect_error(RuntimeError,lambda:dx.open_client(*cases[0],mode))
            assert create.call_count==1
    watchdog()
    print('RRA_DX12_BACKEND_PASS',3*len(cases),flush=True)


if __name__=='__main__':
    if sys.argv[1:]==['--owner']:
        owner()
    else:
        main()
