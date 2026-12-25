# SPDX-License-Identifier: GPL-3.0-or-later
"""Synthetic residual, alpha, silhouettes and camera-cut tests in Blender."""
import ctypes as ct
from pathlib import Path
import numpy as np
from bl_ext.user_default.rra_render.advanced import Stabilizer
import bl_ext.user_default.rra_render as ext

dll=ct.CDLL(str(Path(ext.__file__).with_name('rra_fsr.dll')))
dll.stabilize.argtypes=[ct.c_void_p]*3+[ct.c_int,ct.c_int,ct.c_float]
st=Stabilizer(dll,0.4)
rng=np.random.default_rng(12)
raw=[]
stable=[]
for i in range(32):
    a=np.full((128,256,4),255,np.uint8)
    a[:,:,:3]=rng.integers(94,107,size=(128,256,1),dtype=np.uint8)
    pos=125+2*i
    a[:,pos:pos+4,:3]=241
    a[:4,:,3]=65
    original=a.copy()
    out,reason,pct=st.process(a,i,'A')
    assert np.array_equal(original[:4],out[:4])
    assert np.array_equal(original[:,pos:pos+4],out[:,pos:pos+4])
    assert np.array_equal(original[:,pos-2:pos],out[:,pos-2:pos])
    raw.append(original[8:,:90,0].astype(np.float32))
    stable.append(out[8:,:90,0].astype(np.float32))
for sample in (raw,stable):
    print(float(np.abs(np.diff(sample,axis=0)).mean()))
assert np.abs(np.diff(stable,axis=0)).mean()<np.abs(np.diff(raw,axis=0)).mean()
white=np.full_like(a,255)
assert st.process(white,32,'A')[1]=='cut'
assert white.min()==255
assert st.process(white,33,'B')[1]=='camera'
assert st.process(white,35,'B')[1]=='gap'
print("RRA_TEMPORAL_PASS")

