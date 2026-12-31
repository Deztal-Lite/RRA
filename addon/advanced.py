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

    def restore(self, pixels, frame, camera):
        self.history, self.frame, self.camera = pixels, frame, camera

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
        # Include both neighbours across a stripe boundary, but score each
        # row exactly once. The crop above defines the true image boundary.
        top = max(0,y-1)
        stripe = ref[top:y+129].astype(np.int16)
        rows = slice(y-top,y-top+min(128,len(ref)-y))
        a = stripe[rows]
        b = image[y:y+128].astype(np.int16)
        change = np.abs(a-b)
        d = change[:,:,:3].mean(axis=2)
        if a.shape[2]==4:
            d = d*(a[:,:,3]/255.) + change[:,:,3]
        lum = (stripe[:,:,0]+2*stripe[:,:,1]+stripe[:,:,2])//4
        mask = np.zeros(lum.shape, bool)
        for axis in [0,1]:
            g = np.abs(np.diff(lum,axis=axis)) >= 16
            if axis:
                mask[:,1:] |= g
                mask[:,:-1] |= g
            else:
                mask[1:] |= g
                mask[:-1] |= g
        mask = mask[rows]
        total += float(d.sum())
        hits += d.size
        err += float(d[mask].sum())
        edges += int(mask.sum())
    return round(total/max(1,hits),4),round(err/max(1,edges),4)


def probe(scene,job,root,fsr,decode,encode,update,make_pipeline):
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
    if not job["precompose"] and np.any(ref[:,:,3]!=255):
        candidates = [v for v in candidates if v[0]=='NATIVE']
    if c:
        scene.cycles.use_adaptive_sampling=job['adaptive']
    results=[]
    pipeline=None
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
        elif job['precompose']:
            if pipeline is None:
                pipeline=make_pipeline(scene)
            t=time.perf_counter()
            pipeline.capture(job['range'][0],job['subframe'],job['internal'],n,dest)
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



def read_linear(path,w,h,buf=None):
    image = bpy.data.images.load(str(path), check_existing=False)
    try:
        if tuple(image.size)!=(w,h) or image.channels!=4:
            raise RuntimeError('混合图层的尺寸或通道不匹配')
        image.alpha_mode='PREMUL'
        if buf is None:
            buf=np.empty((h,w,4),np.float32)
        elif buf.shape != (h,w,4) or buf.dtype != np.float32 or not buf.flags.c_contiguous:
            raise ValueError("EXR 缓冲尺寸或格式错误")
        image.pixels.foreach_get(buf.ravel())
        return buf
    finally:
        bpy.data.images.remove(image)

# Vector passes are stored as a transient 32-bit RGB EXR, never display transformed.
def motion_pass(scene, scratch, name):
    enabled=[v for v in scene.view_layers if v.use]
    if len(enabled)!=1:
        raise RuntimeError("运动通道需要一个启用的视图层")
    view=enabled[0]
    view.use_pass_z=True
    view.use_pass_vector=True
    g=bpy.data.node_groups.new('RRA Motion '+name,'CompositorNodeTree')
    scene.compositing_node_group=g
    scene.render.use_compositing=True
    g.interface.new_socket(name='Image',in_out='OUTPUT',socket_type='NodeSocketColor')
    dst=g.nodes.new('NodeGroupOutput')
    layers=g.nodes.new('CompositorNodeRLayers')
    layers.scene=scene
    layers.layer=view.name
    g.links.new(layers.outputs['Image'],dst.inputs[0])
    node=g.nodes.new('CompositorNodeOutputFile')
    node.directory=str(scratch)
    node.file_name='guide'+name
    node.format.media_type='IMAGE'
    node.format.file_format='OPEN_EXR'
    node.format.color_mode='RGB'
    node.format.color_depth='32'
    node.format.exr_codec='ZIP'
    node.save_as_render=False
    node.file_output_items.new('RGBA','data')
    sep=g.nodes.new('CompositorNodeSeparateColor')
    pack=g.nodes.new('CompositorNodeCombineColor')
    g.links.new(layers.outputs['Vector'],sep.inputs[0])
    for i in (0,1):
        g.links.new(sep.outputs[i],pack.inputs[i])
    g.links.new(layers.outputs['Depth'],pack.inputs[2])
    g.links.new(pack.outputs[0],node.inputs[0])
    if not layers.outputs['Vector'].enabled or not all(link.is_valid for link in g.links):
        raise RuntimeError('无法启用运动通道，请改用轻量模式')
    return scratch/('guide'+name+'data.exr')


def read_motion(path,source,target):
    if not path.is_file():
        raise RuntimeError('运动通道写入失败，请改用轻量模式')
    sw,sh=source
    w,h=target
    data=read_linear(path,sw,sh)
    path.unlink()
    if (w,h)==(sw,sh):
        g=data[::-1].copy()
    else:
        # Nearest sample avoids blending depth/motion from different surfaces.
        xs=np.minimum(sw-1,((np.arange(w)+.5)*sw/w).astype(np.int32))
        ys=sh-1-np.minimum(sh-1,((np.arange(h)+.5)*sh/h).astype(np.int32))
        g=data[ys[:,None],xs[None,:]]
    g[:,:,0]*=w/sw
    g[:,:,1]*=-h/sh
    g[:,:,3]=1
    return g


def merge_motion(bg,actor,alpha):
    # EXR alpha has a bottom-left origin. The packed guides already use PNG order.
    a=alpha[::-1,:,0]
    np.copyto(actor,bg,where=(a<=.001)[:,:,None])
    actor[:,:,3]=np.where(a>=.999,2,np.where(a<=.001,1,0))
    return actor


def temporal_method(scene,job):
    if not job['animation'] or not job['stability']:
        return 'off'
    if job['temporal_mode']!='VECTOR':
        return 'light'
    if scene.render.use_motion_blur:
        return 'light_blur'
    if job['action']!='HYBRID' and ((scene.render.use_compositing and scene.compositing_node_group)
            or (job.get('precompose') and job['mode']!='NATIVE')):
        return 'light_compositor'
    if sum(v.use for v in scene.view_layers)!=1:
        return 'light_layers'
    return 'vector'


class Reproject:
    """Blend verified samples from the preceding frame, always keeping raw current depth."""
    def __init__(self,dll,job,root):
        import ctypes as ct
        self.fn=dll.reproject
        self.fn.argtypes=[ct.c_void_p]*5+[ct.c_int,ct.c_int,ct.c_float,ct.c_void_p]
        self.history=self.previous=self.frame=self.camera=None
        self.strength=job['strength']
        self.log=root/'temporal.csv'
        self.log.write_text('frame,event,mean_motion_px,invalid_pct,depth_pct,light_pct,detail_pct,accepted_pct,modified_pct,highlight_pct\n',encoding='ascii')

    def event(self,now,guide,frame,camera,marker):
        if self.history is None:
            return 'first'
        if frame!=self.frame+1:
            return 'gap'
        if marker or self.camera!=camera:
            return 'camera'
        h,w=now.shape[:2]
        y,x=np.mgrid[1:h:max(1,h//56),1:w:max(1,w//96)]
        v=guide[y,x]
        px=x+v[:,:,0]
        py=y+v[:,:,1]
        valid=(px>=0)&(px<w)&(py>=0)&(py<h)&(v[:,:,3]>0)
        if valid.mean()<.28:
            return 'cut'
        px=np.minimum(w-1,np.rint(px[valid]).astype(np.int32))
        py=np.minimum(h-1,np.rint(py[valid]).astype(np.int32))
        a=now[y[valid],x[valid],:3].astype(np.float32)
        b=self.history[py,px,:3].astype(np.float32)
        rgb=a-b
        delta=rgb.mean(axis=1)
        # A coherent global change in illumination must never leave an exposure tail.
        if (abs(delta.mean())>6 and max((delta>4).mean(),(delta< -4).mean())>.64
                or np.abs(rgb.mean(axis=0)).max()>11 and (np.abs(rgb).max(axis=1)>8).mean()>.66):
            return 'light'
        if np.abs(rgb).mean()>23 or (np.abs(rgb).max(axis=1)>38).mean()>.31:
            return 'cut'
        if np.abs(rgb).mean()>7:
            denom=a.std()*b.std()
            if denom>20 and ((a-a.mean())*(b-b.mean())).mean()/denom<.42:
                return 'cut'
        return 'blend'

    @staticmethod
    def validate(pixels, guide):
        if (guide.shape!=pixels.shape or guide.dtype!=np.float32 or pixels.dtype!=np.uint8
                or pixels.shape[2]!=4 or not pixels.flags.c_contiguous or not guide.flags.c_contiguous):
            raise RuntimeError('运动通道尺寸或布局有误')

    def restore(self, pixels, frame, camera, guide):
        self.validate(pixels, guide)
        self.history, self.previous = pixels, guide
        self.frame, self.camera = frame, camera

    def process(self,pixels,frame,camera,marker,guide,*,record=True):
        self.validate(pixels, guide)
        h,w=pixels.shape[:2]
        reason=self.event(pixels,guide,frame,camera,marker)
        stats=np.zeros(7,np.uint32)
        if reason=='blend':
            out=np.empty_like(pixels)
            ret=self.fn(pixels.ctypes.data,self.history.ctypes.data,guide.ctypes.data,
                        self.previous.ctypes.data,out.ctypes.data,w,h,self.strength,stats.ctypes.data)
            if ret:
                raise RuntimeError('运动重投影失败')
            pixels[:]=out
            self.history=out
        else:
            self.history=pixels.copy()
        self.previous=guide
        self.camera=camera
        self.frame=frame
        if not record:
            return pixels, reason, 0
        small=guide[::8,::8]
        speed=np.hypot(small[:,:,0],small[:,:,1])
        avg=float(np.mean(speed[np.isfinite(speed)])) if np.isfinite(speed).any() else 0
        ratios=stats*(100./((w-2)*(h-2)))
        with self.log.open('a',encoding='ascii') as f:
            f.write(f'{frame},{reason},{avg:.4f},'+','.join(f'{q:.4f}' for q in ratios)+'\n')
        return pixels,reason,float(ratios[5])
