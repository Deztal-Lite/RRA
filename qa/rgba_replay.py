# SPDX-License-Identifier: GPL-3.0-or-later
"""Compare legacy zlib and new stripe encoding using identical decoded inputs."""
from concurrent.futures import ThreadPoolExecutor
import csv
import ctypes as ct
from pathlib import Path
import statistics
import sys
import tempfile
import time

import numpy as np
from bl_ext.user_default.rra_render import checkpoint as cp

dll=ct.CDLL(str(Path(cp.__file__).with_name('rra_fsr.dll')))
dll.deflate_rgb.argtypes=[ct.c_void_p,ct.c_uint,ct.c_void_p,ct.c_uint,ct.c_int]
dll.decode.argtypes=[ct.c_wchar_p,ct.c_uint,ct.c_uint,ct.c_void_p]
base,out=map(Path,sys.argv[-2:])
records=[]
with tempfile.TemporaryDirectory() as td,ThreadPoolExecutor(3) as pool:
    for case,w,length in [('nodes',1920,12),('film',1920,12),('both',2560,10)]:
        h=w*9//16
        folder,=(base/f'cb-{case}-{w}-{length}-serial-r1').glob('RRA_*')
        original=np.empty((h,w,4),np.uint8)
        decoded=np.empty_like(original)
        target=Path(td)/'encoded.png'
        times=[[],[]]
        for i in range(9):
            frame=16+i
            assert dll.decode(str(folder/f'frame_{frame:06d}.png'),w,h,original.ctypes.data)==0
            row=dict(case=case,frame=frame,width=w,height=h)
            for mode in (i%2,1-i%2):
                start=time.perf_counter()
                cp.encode_png(target,original,True,False,deflate_rgb=dll.deflate_rgb if mode else None,
                              executor=pool if mode else None)
                elapsed=(time.perf_counter()-start)*1000
                assert cp.png_digest(target,(w,h),True)
                assert dll.decode(str(target),w,h,decoded.ctypes.data)==0 and np.array_equal(original,decoded)
                label='new' if mode else 'legacy'
                row[label+'_ms']=round(elapsed,4)
                row[label+'_bytes']=target.stat().st_size
                if i:
                    times[mode].append(elapsed)
            if i:
                records.append(row)
        print(case,[round(statistics.median(vals),3) for vals in times],flush=True)
with out.open('x',encoding='utf8',newline='') as f:
    writer=csv.DictWriter(f,fieldnames=list(records[0]))
    writer.writeheader()
    writer.writerows(records)
print('RRA_RGBA_REPLAY_PASS',len(records))
