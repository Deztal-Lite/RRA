# SPDX-License-Identifier: GPL-3.0-or-later
"""Optional render passes executed exclusively on the worker's private scene."""
import json
import math
import time
import bpy
from bpy_extras.object_utils import world_to_camera_view
from mathutils import Vector
import numpy as np


class Stabilizer:
    """Reject cuts before applying a conservative screen-space residual filter."""
    def __init__(self, dll, strength):
        self.dll = dll
        self.strength = strength
        self.history = None
        self.frame = self.camera = None

    def process(self, pixels, frame, camera, marker=False):
        last = self.history
        reason = 'blend'
        if last is None:
            reason = 'first'
        elif frame != self.frame + 1:
            reason = 'gap'
        elif marker or camera != self.camera:
            reason = 'camera'
        else:
            sample = pixels[::8, ::8, :3].astype(np.int16)
            change = np.abs(sample - last[::8, ::8, :3])
            if change.mean() > 24 or (change.max(axis=2) > 42).mean() > 0.32:
                reason = 'cut'
        changed = 0
        h,w = pixels.shape[:2]
        if reason == 'blend':
            out = np.empty_like(pixels)
            changed = self.dll.stabilize(pixels.ctypes.data, last.ctypes.data,
                                         out.ctypes.data, w, h, self.strength)
            if changed < 0:
                raise RuntimeError('时序处理失败')
            self.history = out
        else:
            self.history = pixels.copy()
        self.frame, self.camera = frame, camera
        # The native detail pass, if enabled, must not leak into next frame's history.
        pixels[:] = self.history
        return pixels, reason, 100*changed/(h*w)


def subject_objects(scene, job):
    group = bpy.data.collections.get(job["subject"])
    if not group:
        raise RuntimeError('未找到主体集合')
    objects = [ob for ob in group.all_objects if ob.type in
               {'MESH','CURVE','SURFACE','META','FONT','VOLUME','CURVES','POINTCLOUD','GREASEPENCIL'}
               and ob.name in scene.objects and not ob.hide_render]
    if not objects:
        raise RuntimeError('主体集合里没有可渲染的几何体')
    return objects


def bounds(scene,job):
    """Padded, camera-space bounds in upper-left PNG coordinates."""
    if scene.camera.data.type not in {'PERSP','ORTHO'}:
        raise RuntimeError("主体补渲仅支持透视或正交相机")
    graph = bpy.context.evaluated_depsgraph_get()
    cam = scene.camera.evaluated_get(graph)
    w,h = job['target']
    pts = []
    for obj in subject_objects(scene,job):
        ev = obj.evaluated_get(graph)
        corners = [world_to_camera_view(scene,cam,ev.matrix_world @ Vector(v)) for v in ev.bound_box]
        if max(v.z for v in corners) <= cam.data.clip_start:
            continue
        if min(v.z for v in corners) <= cam.data.clip_start:
            return (0,0,w,h)
        pts.extend(corners)
    if not pts:
        return None
    x = [v.x*w for v in pts]
    y = [(1-v.y)*h for v in pts]
    if min(x)>=w or max(x)<=0 or min(y)>=h or max(y)<=0:
        return None
    return (max(0, math.floor(min(x))-24), max(0, math.floor(min(y))-24),
            min(w, math.ceil(max(x))+24), min(h, math.ceil(max(y))+24))


def render(scene,path):
    scene.render.filepath = str(path)
    if 'FINISHED' not in bpy.ops.render.render(write_still=True,scene=scene.name) or not path.is_file():
        raise RuntimeError("未完成渲染 " + path.name)


def protect(scene,job,scratch,pixels,decode):
    r = scene.render
    w,h = job['target']
    saved = r.filepath, r.resolution_x, r.resolution_y
    r.resolution_x, r.resolution_y = w,h
    try:
        rect = bounds(scene,job)
        if not rect:
            return 0
        x0,y0,x1,y1 = rect
        r.use_border = True
        r.use_crop_to_border = False
        r.border_min_x, r.border_max_x = x0/w, x1/w
        r.border_min_y, r.border_max_y = 1-y1/h, 1-y0/h
        path = scratch / 'patch.png'
        render(scene, path)
        patch = decode(path)[y0:y1,x0:x1]
        path.unlink()
        # Feather inward over a padded band. Ignore transparent border padding.
        alpha = np.ones((y1-y0,x1-x0), np.float32)
        for axis,low,high in [(alpha,x0>0,x1<w),(alpha.T,y0>0,y1<h)]:
            n = min(18,axis.shape[1])
            fade = np.clip((np.arange(n)-2)/15,0,1)
            if low:
                axis[:,:n] *= fade
            if high:
                axis[:,-n:] *= fade[::-1]
        alpha[patch[:,:,3] != 255] = 0
        area = pixels[y0:y1,x0:x1,:3]
        for k in range(3):
            area[:,:,k] = np.rint(area[:,:,k]*(1-alpha)+patch[:,:,k]*alpha)
        return 100*float(alpha.mean())*(x1-x0)*(y1-y0)/(w*h)
    finally:
        r.use_border = False
        r.filepath,r.resolution_x,r.resolution_y = saved


def scores(ref, image, rect):
    """Mean absolute error and reference-edge error in 8-bit display values."""
    if rect:
        l,t,r,b = rect
        ref,image = ref[t:b,l:r], image[t:b,l:r]
    # Use narrow stripes to avoid full-size float copies on large renders.
    total = edges = err = hits = 0
    for y in range(0,len(ref),128):
        a = ref[y:y+128].astype(np.int16)
        b = image[y:y+128].astype(np.int16)
        change = np.abs(a-b)
        d = change[:,:,:3].mean(axis=2)
        if a.shape[2]==4:
            d = d*(a[:,:,3]/255.) + change[:,:,3]
        lum = (a[:,:,0]+2*a[:,:,1]+a[:,:,2])//4
        mask = np.zeros(lum.shape, bool)
        for axis in [0,1]:
            g = np.abs(np.diff(lum,axis=axis)) >= 16
            if axis:
                mask[:,1:] |= g
                mask[:,:-1] |= g
            else:
                mask[1:] |= g
                mask[:-1] |= g
        total += float(d.sum())
        hits += d.size
        err += float(d[mask].sum())
        edges += int(mask.sum())
    return round(total/max(1,hits),4),round(err/max(1,edges),4)


def probe(scene,job,root,fsr,decode,encode,update):
    """Compare one frame against a higher-sample native render. No temporal history."""
    scene.frame_set(job['range'][0],subframe=job['subframe'])
    r = scene.render
    c = r.engine=='CYCLES'
    opt, key = (scene.cycles,'samples') if c else (scene.eevee,'taa_render_samples')
    normal = getattr(opt,key)
    ref_samples = min(8192,max(32,normal*2))
    small = max(1,normal//2)
    w,h = job['target']
    candidates = [('NATIVE',normal,1)]
    if normal>1:
        candidates.append(('NATIVE',small,1))
    if fsr and min(w,h)>=8:
        candidates += [('QUALITY',normal,1.3),('BALANCED',normal,1.5)]
    r.resolution_x,r.resolution_y=w,h
    rect = bounds(scene,job) if job['subject'] else None
    if c:
        scene.cycles.use_adaptive_sampling=False
    setattr(opt,key,ref_samples)
    ref_path=root/'reference.png'
    update("rendering",phase="原生参考图")
    render(scene,ref_path)
    ref = decode(ref_path)
    if np.any(ref[:,:,3]!=255):
        candidates = [v for v in candidates if v[0]=='NATIVE']
    if c:
        scene.cycles.use_adaptive_sampling=job['adaptive']
    results=[]
    for i,(mode,n,factor) in enumerate(candidates):
        update("rendering",phase=f"试算 {i+1} / {len(candidates)}")
        setattr(opt,key,n)
        job['internal']=[round(w/factor),round(h/factor)]
        r.resolution_x,r.resolution_y=job['internal']
        r.image_settings.compression=15 if mode=='NATIVE' else 10
        dest=root/f"{mode}_{n}.png"
        t=time.perf_counter()
        if mode=='NATIVE':
            render(scene,dest)
            dt=time.perf_counter()-t
            image=decode(dest)
        else:
            raw=root/'_temp'/'still.png'
            render(scene,raw)
            image=fsr.convert(raw)
            if job['patch']:
                protect(scene,job,root/'_temp',image,decode)
            encode(dest,image)
            dt=time.perf_counter()-t
            raw.unlink()
        mean,edge=scores(ref,image,None)
        detail=scores(ref,image,rect) if rect else (mean,edge)
        limit=job['tolerance']
        ok=max(mean,detail[0])<=limit and max(edge,detail[1])<=limit*2
        results.append(dict(mode=mode,samples=n,file=dest.name,seconds=round(dt,4),
                            mean=mean,edge=edge,subject_mean=detail[0],subject_edge=detail[1],
                            passed=bool(ok)))
    passed = [x for x in results if x['passed']]
    best = min(passed,key=lambda x:x['seconds']) if passed else None
    report = dict(reference_samples=ref_samples,region=rect,tolerance=limit,
                  results=results,recommendation=best)
    (root/'quality.json').write_text(json.dumps(report,indent=2),encoding='utf-8')
    lines = ['文件,耗时秒,全图误差,轮廓误差,区域误差,区域轮廓误差,通过']
    for x in results:
        lines.append(','.join(str(x[k]) for k in ['file','seconds','mean','edge','subject_mean','subject_edge','passed']))
    (root/'quality.csv').write_text('\n'.join(lines),encoding='utf-8-sig')
    return best



def read_linear(path,w,h):
    image = bpy.data.images.load(str(path), check_existing=False)
    try:
        if tuple(image.size)!=(w,h) or image.channels!=4:
            raise RuntimeError('混合图层的尺寸或通道不匹配')
        image.alpha_mode='PREMUL'
        buf=np.empty((h,w,4),np.float32)
        image.pixels.foreach_get(buf.ravel())
        return buf
    finally:
        bpy.data.images.remove(image)


def hybrid(scene,job,root,configure,update):
    """Single-frame feasibility study. Layer files stay available for inspection."""
    scene.frame_set(job['range'][0],subframe=job['subframe'])
    subject=subject_objects(scene,job)
    names={x.name for x in subject}
    r=scene.render
    w,h=job['target']
    objects=[ob for ob in scene.objects if ob.type in {
        'MESH','CURVE','SURFACE','META','FONT','VOLUME','CURVES','POINTCLOUD','GREASEPENCIL'}
        and not ob.hide_render]
    if any(o.is_holdout for o in objects):
        raise RuntimeError("试验暂不支持已有的对象阻隔设置")
    if not any(o.name not in names for o in objects):
        raise RuntimeError("主体集合已包括全部物体，请把环境放在集合外")
    r.use_compositing=False
    r.use_freestyle=False
    def layer(engine,transparent,name):
        r.engine=engine
        configure(scene)
        r.film_transparent=transparent
        im=r.image_settings
        im.file_format='OPEN_EXR'
        im.color_mode='RGBA'
        im.color_depth='16'
        im.exr_codec='ZIP'
        path=root/name
        started=time.perf_counter()
        render(scene,path)
        duration=time.perf_counter()-started
        return read_linear(path,w,h),duration
    update("rendering",phase="Cycles 环境")
    visibility=[(ob,ob.visible_camera) for ob in subject]
    for ob,_ in visibility:
        ob.visible_camera=False
    env,t1=layer('CYCLES',False,'environment.exr')
    for ob,visible in visibility:
        ob.visible_camera=visible
    update("rendering",phase="EEVEE 主体")
    for ob in objects:
        if ob.name not in names:
            ob.is_holdout=True
    front,t2=layer('BLENDER_EEVEE',True,'subject.exr')
    alpha=np.clip(front[:,:,3:4],0,1)
    if alpha.max()<=0:
        raise RuntimeError("主体图层完全透明，请检查集合、遮挡和相机")
    # Blender float image buffers contain premultiplied scene-linear RGB.
    env *= 1-alpha
    env[:,:,:3]+=front[:,:,:3]
    env[:,:,3:4]+=alpha
    result=bpy.data.images.new("RRA Composite",width=w,height=h,alpha=True,float_buffer=True)
    try:
        result.alpha_mode='PREMUL'
        result.pixels.foreach_set(env.ravel())
        result.update()
        r.image_settings.file_format='PNG'
        r.image_settings.color_depth='8'
        r.image_settings.color_mode='RGBA'
        path=root/'_temp'/'ready.png'
        result.save_render(str(path),scene=scene)
        path.rename(root/'hybrid.png')
    finally:
        bpy.data.images.remove(result)
    update('rendering',phase="线性合成",environment_seconds=round(t1,3),
           subject_seconds=round(t2,3),coverage=round(float(alpha.mean()),5))
