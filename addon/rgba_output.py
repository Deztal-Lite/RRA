# SPDX-License-Identifier: GPL-3.0-or-later
"""The main thread renders straight RGBA. A single publisher can encode it."""
import mmap
import os
import struct
import time
import zlib

import numpy as np


def with_pixels(path, size, staging, process):
    """Keep the mapped file alive only for the synchronous consumer."""
    w,h = size
    with path.open('rb') as file, mmap.mmap(file.fileno(),0,access=mmap.ACCESS_READ) as data:
        offset = staging.rgba_offset(data,w,h,straight=True)
        if process is not None:
            pixels = np.ndarray((h,w,4),np.uint8,buffer=data,offset=offset)
            try:
                return process(pixels)
            finally:
                del pixels


def profile_tags(data):
    """Take only measured colour and resolution tags from Blender's 4x4 PNG."""
    if len(data)>65536 or data[:8]!=b'\x89PNG\r\n\x1a\n':
        return None
    pos=8
    tags={}
    lengths={b'sRGB':1,b'gAMA':4,b'cHRM':32,b'pHYs':9,b'oFFs':9}
    while pos+12<=len(data):
        n,key=struct.unpack_from('>I4s',data,pos)
        end=pos+12+n
        if end>len(data) or zlib.crc32(data[pos+4:end-4])!=struct.unpack_from('>I',data,end-4)[0]:
            return None
        payload=data[pos+8:end-4]
        if pos==8:
            if key!=b'IHDR' or payload!=struct.pack('>IIBBBBB',4,4,8,6,0,0,0):
                return None
        elif key==b'IDAT':
            return tuple(tags.items()) if b'sRGB' in tags else None
        elif key in lengths or key==b'eXIf':
            if key in tags or n!=lengths.get(key,n) or (key==b'eXIf' and n>4096):
                return None
            tags[key]=payload
        elif key not in (b'tEXt',b'iTXt',b'zTXt'):
            return None
        pos=end
    return None


def make_profile(scene,path):
    import bpy
    image=bpy.data.images.new('RRA PNG profile',width=4,height=4,alpha=True,float_buffer=True)
    try:
        image.alpha_mode='PREMUL'
        image.save_render(str(path),scene=scene)
        return profile_tags(path.read_bytes())
    finally:
        bpy.data.images.remove(image)
        path.unlink(missing_ok=True)


def supported(scene):
    r=scene.render
    return (scene.display_settings.display_device=='sRGB' and
            scene.view_settings.view_transform in {'Standard','AgX','Filmic'} and
            not any((r.use_stamp,r.use_stamp_marker,r.use_stamp_frame_range,r.use_stamp_lens,
                     r.use_stamp_note,r.use_stamp_memory,r.use_stamp_hostname,r.use_stamp_sequencer_strip)))


def stamp_tags(scene,frame,seconds):
    """Mirror ordinary field switches. Use actual elapsed time for the post pass."""
    import bpy
    r=scene.render
    stamp=[]
    def text(name,value):
        try:
            stamp.append((b'tEXt',name+b'\0'+value.encode('ascii')))
        except UnicodeEncodeError:
            stamp.append((b'iTXt',name+b'\0'*5+value.encode('utf8')))
    if r.use_stamp_filename:
        text(b'File',bpy.data.filepath or '<untitled>')
    if r.use_stamp_date:
        text(b'Date',time.strftime('%Y/%m/%d %H:%M:%S'))
    if r.use_stamp_time:
        text(b'Time',bpy.utils.smpte_from_frame(frame,fps=r.fps,fps_base=r.fps_base))
    if r.use_stamp_frame:
        text(b'Frame',str(frame).zfill(len(str(scene.frame_end))))
    if r.use_stamp_camera and scene.camera:
        text(b'Camera',scene.camera.name)
    if r.use_stamp_scene:
        text(b'Scene',scene.name)
    if r.use_stamp_render_time:
        minutes,cs=divmod(round(seconds*100),6000)
        text(b'RenderTime',f'{minutes:02d}:{cs/100:05.2f}')
    return tuple(stamp)


class Saver:
    def __init__(self,pipe,staging,policy):
        self.pipe=pipe
        self.staging=staging
        self.profile=None
        if policy=='auto':
            if not supported(pipe.post):
                policy='scene'
            else:
                try:
                    self.profile=make_profile(pipe.post,pipe.scratch/'profile.png')
                except (RuntimeError,OSError):
                    self.profile=None
                if not self.profile:
                    policy='profile'
        pipe.info.update(rgba_policy=policy,rgba_frames=0,rgba_fallbacks=0,
                         rgba_temp_bytes=0,rgba_png_bytes=0)

    def render(self,dest,frame):
        pipe=self.pipe
        sc=pipe.post
        if not self.profile or not supported(sc):
            pipe.tools.render(sc,dest)
            return dest,None
        raw=dest.with_suffix('.tif')
        im=sc.render.image_settings
        start=time.perf_counter()
        try:
            im.file_format='TIFF'
            im.color_mode='RGBA'
            im.color_depth='8'
            im.tiff_codec='NONE'
            os.close(os.open(raw,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_SHORT_LIVED))
            pipe.tools.render(sc,raw)
        finally:
            im.file_format='PNG'
            im.color_mode='RGBA'
            im.color_depth='8'
        try:
            with_pixels(raw,pipe.job['target'],self.staging,None)
        except (ValueError,OSError,OverflowError):
            # Render Result is still current. Save the same compositor output
            # in the normal format without running the node graph a second time.
            import bpy
            raw.unlink(missing_ok=True)
            self.profile=None
            pipe.info.update(rgba_fallbacks=1,rgba_policy='fallback')
            bpy.data.images['Render Result'].save_render(str(dest),scene=sc)
            return dest,None
        pipe.info['rgba_temp_bytes']+=raw.stat().st_size
        return raw,self.profile+stamp_tags(sc,frame,time.perf_counter()-start)
