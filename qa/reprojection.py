# SPDX-License-Identifier: GPL-3.0-or-later
"""Known offsets, disocclusion, highlights, thin lines, illumination and cut resets."""
import numpy as np
import tempfile,ctypes
from pathlib import Path
from bl_ext.user_default.rra_render import advanced as m
dll=ctypes.CDLL(str(Path(m.__file__).with_name('rra_fsr.dll')))
st=m.Reproject(dll,{'strength':.4},Path(tempfile.mkdtemp()))
h,w=72,256
g=np.ones((h,w,4),np.float32)
g[:,:,:3]=[-3,0,4]
rng=np.random.default_rng(7)
raw=[]
aligned=[]
for f in range(12):
    x=f*3
    color=np.full((h,w,4),255,np.uint8)
    color[:,:,:3]=rng.integers(94,107,size=(h,w,1),dtype=np.uint8)
    color[:,x+35:x+36,:3]=24
    color[:,x+155:x+176,:3]=232+(f%2)*6
    color[:4,:,3]=128
    guide=g.copy()
    guide[15:25,70:79,2]=1 if f%2 else 7
    guide[35:40,100:130,3]=0
    before=color.copy()
    out,event,_=st.process(color,f,'main',False,guide)
    assert event==('first' if f==0 else 'blend')
    for a,b in [(slice(None),slice(x+34,x+37)),(slice(0,4),slice(None)),
                (slice(15,25),slice(70,79)),(slice(35,40),slice(100,130))]:
        assert np.array_equal(out[a,b],before[a,b])
    if f:
        assert 0<abs(int(out[35,x+165,0])-int(before[35,x+165,0]))<=2
    raw.append(before[45:,x+50:x+145,0].astype(float))
    aligned.append(out[45:,x+50:x+145,0].astype(float))
def flicker(a):
    return np.abs(np.diff(a,axis=0)).mean()
print('moving_patch',flicker(raw),flicker(aligned))
assert flicker(aligned)<flicker(raw)*.8
flash=np.full_like(color,202)
flash[:,:,3]=255
assert st.process(flash,12,'main',False,g)[1]=='light'
assert flash[20,70,0]==202
def split(reverse):
    a=np.full_like(color,255)
    a[:,:w//2,:3]=60
    a[:,w//2:,:3]=172
    return np.ascontiguousarray(a[:,::-1]) if reverse else a
assert st.process(split(False),13,'main',True,g)[1]=='camera'
assert st.process(split(True),14,'main',False,g)[1]=='cut'
assert st.process(split(False),16,'main',False,g)[1]=='gap'
print('RRA_REPROJECT_PASS')
