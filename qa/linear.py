# SPDX-License-Identifier: GPL-3.0-or-later
"""Check HDR transfer, non-aligned sizes and the shader's non-finite handling."""
from pathlib import Path
import ctypes as ct
import numpy as np
from bl_ext.user_default.rra_render import hybrid
dll=ct.CDLL(str(Path(hybrid.__file__).with_name("rra_fsr.dll")))
adapter=ct.create_unicode_buffer(128)
assert dll.init(adapter)==0
print(adapter.value)
try:
    for color in ((0.,0.,0.),(.015,.18,1.),(1.5,4.,32.),(128.,.11,6.)):
        src=np.empty((39,80,4),np.float32)
        src[:]=(*color,1.)
        dst=hybrid.scale(dll,src,dict(target=(121,59),sharp=.2,guard=True))
        assert np.isfinite(dst).all()
        print(color,dst[19,19],np.abs(dst[:,:,:3]-color).max())
        assert np.allclose(dst[:,:,:3],color,atol=.002,rtol=.012)
        assert np.all(dst[:,:,3]==1)
finally:
    dll.release_gpu()
print("RRA_LINEAR_PASS")

