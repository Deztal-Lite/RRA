# SPDX-License-Identifier: GPL-3.0-or-later
"""One readback fence per frame, one private shared section per worker."""
from pathlib import Path
import hashlib
import mmap
import os
import queue
import subprocess
import threading
import uuid

import numpy as np


BIN=Path(__file__).resolve().with_name('dx12')
AMD={'amd_fidelityfx_loader_dx12.dll':'e2191d3c0828be45eb8affd4e3ec0378f2293adc345b772a7170edcf3b021ecb',
     'amd_fidelityfx_upscaler_dx12.dll':'aad4fccccb29084a655f9a4f9f613bd22c8c03fb4a0f8840148cc6543b4ccace'}


def verify():
    for name,expected in AMD.items():
        with (BIN/name).open('rb') as f:
            if hashlib.file_digest(f,'sha256').hexdigest()!=expected:
                raise RuntimeError('AMD 组件校验失败，请从完整的 RRA 安装包重新安装')


def _receive(stream,answers):
    try:
        for line in stream:
            answers.put(line.rstrip().split('\t'))
    finally:
        answers.put(None)


class Client:
    def __init__(self,internal,target,mode,*,align=None):
        w,h=internal
        W,H=target
        if not (4<=w<=W<=8192 and 4<=h<=H<=8192 and mode in ('AUTO','FSR41','FSR31')):
            raise ValueError('无效的时序超分参数')
        self.target=(W,H)
        # The ML provider leaves the final column/row unwritten at odd output
        # sizes. Use the full field of view at the next even size, not a crop.
        if align is None:
            align=mode!='FSR31'
        if align:
            W+=W%2
            H+=H%2
        self.sdk_target=(W,H)
        self.options=[]
        self.answers=queue.Queue()
        self.proc=self.reader=None
        self.serial=0
        self.size=w*h*16+W*H*8
        name='RRA_'+uuid.uuid4().hex
        self.shared=mmap.mmap(-1,self.size,tagname=name)
        try:
            self.color=np.ndarray((h,w,4),'<f2',buffer=self.shared)
            self.depth=np.ndarray((h,w),'<f4',buffer=self.shared,offset=w*h*8)
            self.motion=np.ndarray((h,w,2),'<f2',buffer=self.shared,offset=w*h*12)
            self.output=np.ndarray((H,W,4),'<f2',buffer=self.shared,offset=w*h*16)
            cmd=[str(BIN/'rra_temporal.exe'),mode,str(w),str(h),str(W),str(H),name,str(os.getpid())]
            self.proc=subprocess.Popen(cmd,stdin=subprocess.PIPE,stdout=subprocess.PIPE,
                cwd=str(BIN),text=True,encoding='utf8',errors='replace',creationflags=subprocess.CREATE_NO_WINDOW)
            self.reader=threading.Thread(target=_receive,args=(self.proc.stdout,self.answers),daemon=True)
            self.reader.start()
            self.device,self.shader=self._read('GPU')
            while True:
                item=self._read(None)
                if item[0]=='OPTION':
                    self.options.append(item[1])
                elif item[0]=='BOUND':
                    self.version,self.provider=item[1:]
                    break
                else:
                    raise RuntimeError('无法验证 AMD 运行版本')
            prefix={'FSR41':('4.1.',),'FSR31':('3.1.',),'AUTO':('3.1.','4.1.')}[mode]
            if not self.version.startswith(prefix) or not int(self.provider):
                raise RuntimeError('SDK 返回了与所选算法不匹配的版本')
            self.phases,self.effect_bytes=map(int,self._read('READY'))
        except BaseException:
            self.close()
            raise

    def _read(self,expected):
        try:
            row=self.answers.get(timeout=90)
        except queue.Empty:
            raise RuntimeError('DX12 超分进程超时，请查看 render.log') from None
        if not row:
            raise RuntimeError('DX12 超分进程意外退出，退出码 '+str(self.proc.poll()))
        if row[0]=='ERROR':
            raise RuntimeError('DX12 · '+' '.join(row[1:]))
        if expected is None:
            return row
        if row[0]!=expected:
            raise RuntimeError('DX12 通信异常 '+str(row[:2]))
        return row[1:]

    def _request(self,tag,cmd,*values):
        self.proc.stdin.write(' '.join([cmd,*map(str,values)])+'\n')
        self.proc.stdin.flush()
        return self._read(tag)

    def resources(self):
        return tuple(map(int,self._request('MEM','M')))

    def jitter(self,index):
        return tuple(map(float,self._request('JITTER','J',index%self.phases)))

    def run(self,color,depth,motion,*,reset,jitter,near,far,fov_y,ms,sharp,meters):
        for dest,src in ((self.color,color),(self.depth,depth),(self.motion,motion)):
            if src.shape!=dest.shape or src.dtype!=np.float32 or not src.flags.c_contiguous:
                raise ValueError('时序输入通道不匹配')
        if not (np.isfinite(color).all() and np.isfinite(depth).all() and
                np.isfinite(motion).all() and depth.min()>=0 and depth.max()<=1):
            raise ValueError('时序输入超出有效范围')
        np.clip(color,-65504.,65504.,out=self.color)
        self.depth[:]=depth
        self.motion[:]=motion
        done,=self._request('DONE','F',int(reset),*jitter,near,far,fov_y,ms,sharp,meters)
        self.serial+=1
        if int(done)!=self.serial:
            raise RuntimeError('GPU 返回帧次序不符')
        # FSR4 does not provide an output alpha contract. This preview accepts
        # opaque inputs only. Never expose the unused channel to the compositor.
        pixels=self.output[::-1].astype(np.float32,order='C')
        pixels[:,:,3]=1
        if not np.isfinite(pixels).all():
            raise RuntimeError('时序超分产生无效颜色，已停止发布')
        if self.sdk_target!=self.target:
            pixels=resolve_size(pixels,*self.target)
        return pixels

    def close(self):
        if self.proc:
            try:
                self.proc.stdin.close()
            except OSError:
                pass
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
            if self.reader:
                self.reader.join(2)
            self.proc.stdout.close()
            self.proc=None
        self.color=self.depth=self.motion=self.output=None
        self.shared.close()

    def __enter__(self):
        return self

    def __exit__(self,*_):
        self.close()


def resolve_size(image,w,h):
    """Pixel-centred linear resolve, at most one extra sample per dimension."""
    H,W=image.shape[:2]
    if W-w not in (0,1) or H-h not in (0,1):
        raise ValueError('时序画幅不匹配')
    out=np.empty((h,w,4),np.float32)
    wx=((np.arange(w,dtype='f')+.5)/w)[None,:,None]
    for start in range(0,h,32):
        end=min(h,start+32)
        block=image[start:end+(H-h)]
        if W>w:
            block=block[:,:-1]+(block[:,1:]-block[:,:-1])*wx
        if H>h:
            wy=((np.arange(start,end,dtype='f')+.5)/h)[:,None,None]
            block=block[:-1]+(block[1:]-block[:-1])*wy
        out[start:end]=block
    return out


def open_client(internal,target,mode,*,resume_mode=None):
    verify()
    if mode=='AUTO' and resume_mode=='FSR31':
        return Client(internal,target,'FSR31',align=True),None
    try:
        return Client(internal,target,mode),None
    except RuntimeError as exc:
        if mode!='AUTO' or 'budget too low' in str(exc):
            raise
        return Client(internal,target,'FSR31',align=True),str(exc)
