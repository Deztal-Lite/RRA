# SPDX-License-Identifier: GPL-3.0-or-later
"""Private Blender scanline EXRs only. All other layouts use Blender's reader."""
import mmap
import struct

import numpy as np


def _channels(names, kind):
    return b''.join(bytes([letter, 0]) + struct.pack('<4I',kind,0,1,1)
                    for letter in names) + b'\0'


HALF_RGBA = _channels(b'ABGR', 1)
FLOAT_RGBA = _channels(b'ABGR', 2)
FLOAT_RGB = _channels(b'BGR', 2)
HEADER_LIMIT = 65536


def _layout(data, width, height, auxiliary, full=False):
    """Return the pixel start and stride only after checking every row."""
    if not (1 <= width <= 8192 and 1 <= height <= 8192):
        raise ValueError('EXR 尺寸超出范围')
    if data[:8] != b'v/1\x01\x02\x00\x00\x00':
        return None
    cap = min(len(data), HEADER_LIMIT)
    pos = 8
    attrs = {}
    while pos < cap and data[pos]:
        if len(attrs) >= 128:
            return None
        end = data.find(b'\0', pos, min(pos+32, cap))
        if end <= pos:
            return None
        key = data[pos:end]
        pos = end+1
        end = data.find(b'\0', pos, min(pos+32, cap))
        if end <= pos or end+5 > cap or key in attrs:
            return None
        kind = data[pos:end]
        size, = struct.unpack_from('<I', data, end+1)
        pos = end+5
        if pos+size > cap:
            return None
        attrs[key] = (kind, data[pos:pos+size])
        pos += size
    if pos >= cap:
        return None
    window = (b'box2i',struct.pack('<4i',0,0,width-1,height-1))
    expected = {
        b'channels': (b'chlist',FLOAT_RGB if auxiliary else FLOAT_RGBA if full else HALF_RGBA),
        b'type': (b'string',b'scanlineimage'),
        b'compression': (b'compression',b'\0'),
        b'lineOrder': (b'lineOrder',b'\0'),
        b'colorInteropID': (b'string',b'lin_rec709_scene'),
        b'dataWindow': window, b'displayWindow': window,
    }
    if any(attrs.get(key) != value for key,value in expected.items()):
        return None
    # Decline alternate colour metadata, views or unrecognised extensions.
    allowed = {b'Camera',b'Date',b'File',b'Frame',b'RenderTime',b'Scene',b'Software',
               b'Time',b'name',b'pixelAspectRatio',b'screenWindowCenter',
               b'screenWindowWidth',b'xDensity'}
    if attrs.keys() - expected.keys() - allowed:
        return None
    table = pos+1
    first = table+height*8
    row = width*(12 if auxiliary else 16 if full else 8)
    stride = row+8
    if len(data) != first+stride*height:
        return None
    offsets = np.ndarray((height,),'<u8',buffer=data,offset=table)
    headers = np.ndarray((height,2),'<u4',buffer=data,offset=first,strides=(stride,4))
    yy = np.arange(height,dtype=np.uint64)
    if not (np.array_equal(offsets,first+yy*stride) and
            np.array_equal(headers[:,0],yy) and np.all(headers[:,1]==row)):
        return None
    return first+8,stride


def unpack(data, dest, auxiliary, *, full=False, top_down=False):
    if (dest.dtype!=np.float32 or dest.ndim!=3 or dest.shape[2]!=4
            or not dest.flags.c_contiguous or not dest.flags.writeable):
        raise ValueError('EXR 目标缓冲格式错误')
    height,width,_ = dest.shape
    layout = _layout(data,width,height,auxiliary,full)
    if layout is None:
        return False
    start,stride = layout
    n,unit,dtype = (3,4,'<f4') if auxiliary else (4,4,'<f4') if full else (4,2,'<f2')
    planes = np.ndarray((height,n,width),dtype,buffer=data,offset=start,
                        strides=(stride,width*unit,unit))
    # File order is top-down and planar. The compositor expects bottom-up
    # interleaved RGBA. Cast directly into the existing FSR input allocation.
    rows=planes if top_down else planes[::-1]
    dest[:,:,:n] = rows[:,::-1,:].transpose(0,2,1)
    if auxiliary:
        dest[:,:,3] = 1.
    return True


def read(path, dest, auxiliary, *, full=False, top_down=False):
    try:
        with path.open('rb') as f:
            if f.seek(0,2)<9:
                return False
            with mmap.mmap(f.fileno(),0,access=mmap.ACCESS_READ) as data:
                return unpack(data,dest,auxiliary,full=full,top_down=top_down)
    except (OSError, MemoryError, OverflowError):
        return False


def expand(data, dest, xs, ys):
    """Nearest-neighbour upsampling with no full-size temporary and no blending."""
    sh,sw = data.shape[:2]
    h,w = dest.shape[:2]
    if sh>h or sw>w or len(xs)!=w or len(ys)!=h:
        raise ValueError('辅助通道目标尺寸不符')
    # First expand rows horizontally. In an enlargement ys[y] <= y, so a
    # backwards vertical walk never destroys a row needed by a later copy.
    np.take(data,xs,axis=1,out=dest[:sh],mode='clip')
    for y in range(h-1,-1,-1):
        source = int(ys[y])
        if y != source:
            dest[y] = dest[source]
