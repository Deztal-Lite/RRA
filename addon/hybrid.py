# SPDX-License-Identifier: GPL-3.0-or-later
"""Hybrid renderer. Runs in a private process on an isolated copy of the scene."""
import csv
import ctypes as ct
import json
import math
import time
import bpy
import numpy as np
from bpy_extras.object_utils import world_to_camera_view
from mathutils import Vector


def walk(nodes, visited=None):
    if visited is None:
        visited = set()
    for node in nodes:
        if node in visited:
            continue
        visited.add(node)
        yield node
        for socket in node.inputs:
            for link in socket.links:
                yield from walk([link.from_node], visited)
        if node.type=='GROUP' and node.node_tree:
            yield from walk([n for n in node.node_tree.nodes if n.type=='GROUP_OUTPUT'],visited)


def material_strategy(mat):
    if not mat or not mat.node_tree:
        return 'original'
    outs=[n for n in mat.node_tree.nodes if n.type=='OUTPUT_MATERIAL' and n.inputs['Surface'].is_linked]
    if any(n.target=='CYCLES' for n in outs):
        return 'dedicated'
    generic=[n for n in outs if n.target=='ALL']
    if not generic and outs:
        return 'proxy'
    if any(n.type=='SHADERTORGB' for n in walk(generic)):
        return 'proxy'
    return 'original'


def proxy_output(m):
    """Add a Cycles-only shader without connecting the toon conversion to it."""
    tree=m.node_tree
    outputs=[n for n in tree.nodes if n.type=='OUTPUT_MATERIAL' and n.target!='CYCLES']
    sources=[n for n in walk(outputs) if n.id_data==tree]
    for node in outputs:
        if node.target=='ALL':
            node.target='EEVEE'
    out=tree.nodes.new('ShaderNodeOutputMaterial')
    out.target='CYCLES'
    out.location=(700,-650)
    surf=tree.nodes.new('ShaderNodeBsdfPrincipled')
    surf.location=(350,-650)
    tree.links.new(surf.outputs[0],out.inputs['Surface'])
    surf.inputs['Roughness'].default_value=m.roughness
    surf.inputs['Metallic'].default_value=m.metallic
    surf.inputs['Base Color'].default_value=m.diffuse_color
    surf.inputs['Alpha'].default_value=m.diffuse_color[3]
    def transfer(socket,name):
        dst=surf.inputs[name]
        if not socket.is_linked:
            dst.default_value=socket.default_value
            return True
        link=socket.links[0]
        if any(n.type in {'SHADERTORGB','GROUP'} for n in walk([link.from_node])):
            return False
        tree.links.new(link.from_socket,dst)
        return True
    base='viewport'
    for node in sources:
        if node.type in {'BSDF_PRINCIPLED','BSDF_DIFFUSE'}:
            source=node.inputs['Base Color' if node.type=='BSDF_PRINCIPLED' else 'Color']
            if transfer(source,'Base Color'):
                base='surface'
            for name in ('Roughness','Metallic','Alpha'):
                if name in node.inputs:
                    transfer(node.inputs[name],name)
            break
    for node in sources:
        if node.type!='MIX_SHADER' or not node.inputs[0].is_linked:
            continue
        for idx in (1,2):
            shader=node.inputs[idx]
            if not shader.is_linked or shader.links[0].from_node.type!='BSDF_TRANSPARENT':
                continue
            fac=node.inputs[0].links[0].from_socket
            if any(n.type in {'SHADERTORGB','GROUP'} for n in walk([fac.node])):
                continue
            if idx==2:
                inv=tree.nodes.new('ShaderNodeMath')
                inv.operation='SUBTRACT'
                inv.inputs[0].default_value=1
                tree.links.new(fac,inv.inputs[1])
                fac=inv.outputs[0]
            tree.links.new(fac,surf.inputs['Alpha'])
            break
    return base


def textured_coverage(mat):
    if not mat.node_tree:
        return False
    for n in mat.node_tree.nodes:
        if n.type=='BSDF_PRINCIPLED' and n.inputs['Alpha'].is_linked:
            return True
        if n.type=='MIX_SHADER' and n.inputs[0].is_linked:
            if any(x.is_linked and x.links[0].from_node.type=='BSDF_TRANSPARENT' for x in n.inputs[1:]):
                return True
    return False


def prepare(actors,job):
    report=[]
    copies={}
    foreground=set(job['layers']['foreground'])
    for ob in actors:
        if not ob.is_editable:
            raise RuntimeError(f"主体或前景对象不可编辑，请在副本中建立库覆盖：{ob.name}")
        for slot in ob.material_slots:
            mat=slot.material
            if not mat:
                continue
            # A blended veil needs smooth opacity. Stochastic depth coverage is
            # useful only on textured cutouts that may intersect other surfaces.
            cutout=job['alpha_fix'] and ob.name not in foreground and textured_coverage(mat)
            key=(mat,cutout)
            if key not in copies:
                strategy=material_strategy(mat)
                generate=strategy=='proxy' and job['proxy']
                alpha=cutout and mat.surface_render_method=='BLENDED'
                new=mat.copy() if alpha or generate else mat
                if generate:
                    strategy='proxy_'+proxy_output(new)
                elif strategy=='proxy':
                    strategy='disabled'
                if alpha:
                    new.surface_render_method='DITHERED'
                copies[key]=new
                report.append(dict(material=mat.name,cycles=strategy,dither=alpha,cutout=cutout))
            if copies[key]!=mat:
                slot.link='OBJECT'
                slot.material=copies[key]
    return report


def animated(block):
    data=getattr(block,'animation_data',None)
    return bool(data and (data.action or data.drivers or data.nla_tracks))


def ordinary_transform(ob):
    data=ob.animation_data
    if not data:
        return True
    if data.drivers or data.nla_tracks:
        return False
    if not data.action:
        return True
    allowed={'location','scale','rotation_euler','rotation_quaternion','rotation_axis_angle',
             'delta_location','delta_scale','delta_rotation_euler','delta_rotation_quaternion'}
    return all(fc.data_path in allowed for layer in data.action.layers for strip in layer.strips
               for bag in strip.channelbags for fc in bag.fcurves)


def cache_policy(scene,job):
    """Conservative allow-list. Cache only the previous processed lighting plate."""
    if not job['animation'] or not job['cache_env']:
        return 'off'
    if scene.render.use_motion_blur or scene.cycles.use_animated_seed:
        return 'motion_or_seed'
    if animated(scene) or animated(scene.world) or animated(getattr(scene.world,'node_tree',None)):
        return 'animated_scene'
    for ob in scene.objects:
        if ob.type not in {'MESH','CAMERA','LIGHT','EMPTY','CURVE','FONT'}:
            return 'rig_or_dynamic_type'
        if ob.instance_type!='NONE' or ob.constraints or ob.rigid_body or ob.particle_systems:
            return 'instances_or_simulation'
        if not ordinary_transform(ob) or animated(ob.data) or animated(getattr(ob.data,'node_tree',None)):
            return 'animated_data'
        if getattr(ob.data,'shape_keys',None) or any(m.type not in {'BEVEL','SUBSURF','WEIGHTED_NORMAL','TRIANGULATE','SOLIDIFY'} for m in ob.modifiers):
            return 'deformation'
    for mat in bpy.data.materials:
        if animated(mat) or animated(mat.node_tree):
            return 'animated_material'
    if any(animated(g) for g in bpy.data.node_groups) or any(animated(c) for c in bpy.data.collections):
        return 'animated_nodes'
    if any(im.source in {'SEQUENCE','MOVIE'} for im in bpy.data.images):
        return 'moving_texture'
    return 'eligible'


def lighting_key(scene):
    graph=bpy.context.evaluated_depsgraph_get()
    items=[scene.camera.name]
    for ob in scene.objects:
        ev=ob.evaluated_get(graph)
        items.append((ob.name,ev.hide_render,tuple(v for row in ev.matrix_world for v in row)))
    return tuple(items)


def contact_rect(scene, actors, w,h):
    """Project a lower band of the world-space bounds, assuming a Z-up stage."""
    if scene.camera.data.type not in {'ORTHO','PERSP'}:
        return None
    graph=bpy.context.evaluated_depsgraph_get()
    points=[]
    for ob in actors:
        if ob.hide_render:
            continue
        ev=ob.evaluated_get(graph)
        points.extend(ev.matrix_world @ Vector(v) for v in ev.bound_box)
    if not points:
        return None
    lo=np.min(points,axis=0)
    hi=np.max(points,axis=0)
    height=max(.001,hi[2]-lo[2])
    camera=scene.camera.evaluated_get(graph)
    corners=[world_to_camera_view(scene,camera,Vector((x,y,z)))
             for x in (lo[0],hi[0]) for y in (lo[1],hi[1])
             for z in (lo[2]-.06*height,lo[2]+.16*height)]
    if any(pt.z<=camera.data.clip_start for pt in corners):
        return None
    pad=max(24,int(.03*min(w,h)))
    left=max(0,math.floor(min(pt.x for pt in corners)*w)-pad)
    right=min(w,math.ceil(max(pt.x for pt in corners)*w)+pad)
    bottom=max(0,math.floor(min(pt.y for pt in corners)*h)-pad)
    top=min(h,math.ceil(max(pt.y for pt in corners)*h)+pad)
    if right-left<8 or top-bottom<8:
        return None
    return left,bottom,right,top


def layer(scene,path,size,tools):
    r=scene.render
    r.resolution_x,r.resolution_y=size
    im=r.image_settings
    im.file_format='OPEN_EXR'
    im.color_mode='RGBA'
    im.color_depth='16'
    im.exr_codec='ZIP'
    tools.render(scene,path)
    plate=tools.read_linear(path,*size)
    if not np.isfinite(plate).all():
        raise RuntimeError("渲染图含有无效亮度值，请检查材质或灯光")
    return plate


def refine(scene,subjects,base,root,job,tools):
    w,h=job['target']
    r=scene.render
    r.resolution_x,r.resolution_y=w,h
    rect=contact_rect(scene,subjects,w,h)
    if not rect:
        return 0
    l,b,x,t=rect
    c=scene.cycles
    old=c.samples,c.use_adaptive_sampling
    try:
        c.samples=min(c.samples*2,8192)
        c.use_adaptive_sampling=False
        r.use_border=True
        r.use_crop_to_border=False
        r.border_min_x,r.border_max_x=l/w,x/w
        r.border_min_y,r.border_max_y=b/h,t/h
        patch=layer(scene,root/'detail.exr',(w,h),tools)[b:t,l:x]
        mask=np.ones((t-b,x-l),np.float32)
        for axis,start,end in [(mask,l>0,x<w),(mask.T,b>0,t<h)]:
            n=min(20,axis.shape[1]//2)
            curve=np.linspace(0,1,n,dtype=np.float32)
            if start:
                axis[:,:n]*=curve
            if end:
                axis[:,-n:]*=curve[::-1]
        mask[patch[:,:,3]<.99]=0
        region=base[b:t,l:x]
        region+=(patch-region)*mask[:,:,None]
        return round(float(mask.sum())*100/(w*h),4)
    finally:
        r.use_border=False
        c.samples,c.use_adaptive_sampling=old


def scale(dll,plate,job):
    w,h=job['target']
    ih,iw=plate.shape[:2]
    if (iw,ih)==(w,h):
        return plate
    result=np.empty((h,w,4),np.float32)
    fn=dll.upscale_linear
    fn.argtypes=[ct.c_void_p,ct.c_uint,ct.c_uint]*2+[ct.c_float,ct.c_int]
    rc=fn(plate.ctypes.data,iw,ih,result.ctypes.data,w,h,job['sharp'],job['guard'])
    if rc or not np.isfinite(result).all():
        raise RuntimeError(f"环境超分失败 ({rc})，请尝试原生模式")
    return result


def write_image(result,buf,scene,path,exr=False):
    im=scene.render.image_settings
    im.file_format='OPEN_EXR' if exr else 'PNG'
    im.color_depth='16' if exr else '8'
    im.color_mode='RGBA'
    if not exr:
        im.compression=20
    result.pixels.foreach_set(buf.ravel())
    result.update()
    result.save_render(str(path),scene=scene)


def run(scene,job,root,configure,progress,tools,dll,decode,encode,sequence,outputs,allocation):
    scratch=root/'_temp'
    anim=job['animation']
    first,last,step=job['range']
    w,h=job['target']
    size=job['internal']
    layers=job['layers']
    subjects=[scene.objects[name] for name in layers['subjects']]
    actors=subjects+[scene.objects[name] for name in layers['foreground']]
    world=[scene.objects[name] for name in layers['background']]
    if not subjects or not world:
        raise RuntimeError("主体和环境均须包含几何体")
    scene.use_preview_range=False
    scene.frame_set(first,subframe=0 if anim else job['subframe'])
    progress('准备分层',0)
    materials=prepare(actors,job)
    proxies=sum(m['cycles'].startswith('proxy_') for m in materials)
    scene.render.engine='CYCLES'
    configure(scene)
    ee=scene.copy()
    ee.render.engine='BLENDER_EEVEE'
    configure(ee)
    if any(m['cutout'] for m in materials):
        ee.eevee.taa_render_samples=max(32,ee.eevee.taa_render_samples)
    for sc in (scene,ee):
        sc.render.film_transparent=sc==ee
        sc.render.use_compositing=False
        sc.render.use_freestyle=False
        sc.render.use_border=False
        sc.render.resolution_x,sc.render.resolution_y=job['target']
    method=tools.temporal_method(scene,job)
    vector=method=='vector'
    progress('准备时序通道',0,temporal=method)
    if vector:
        env_file=tools.motion_pass(scene,scratch,'Env')
        actor_file=tools.motion_pass(ee,scratch,'Actor')
    policy=cache_policy(scene,job)
    if policy == 'eligible' and not allocation['env_cache']:
        policy = 'compact' if job['compact'] else 'no_cache'
    batch = allocation['batch']
    report=dict(batch=batch,**layers,materials=materials,cache_policy=policy,environment_size=size,
                subject_size=job['target'],environment_samples=scene.cycles.samples,
                subject_samples=ee.eevee.taa_render_samples)
    (root/'layers.json').write_text(json.dumps(report,indent=2,ensure_ascii=False),encoding='utf8')
    keep=not anim or job['keep_layers']
    directory=outputs.folder/'layers' if anim else root
    if keep:
        directory.mkdir(exist_ok=True)
    result=bpy.data.images.new('RRA Linear',width=w,height=h,alpha=True,float_buffer=True)
    result.alpha_mode='PREMUL'
    temporal=tools.Stabilizer(dll,job['strength']) if anim and job['stability'] else None
    if vector:
        temporal=tools.Reproject(dll,job,root)
    hits=0
    cached=None
    old_key=None
    flow=None
    history='off'
    completed=warmups=segments=0
    with (root/'frames.csv').open('w',encoding='ascii',newline='') as log:
        writer=csv.writer(log)
        writer.writerow(['frame','cache','environment_seconds','contact_seconds','contact_percent',
                         'subject_seconds','post_seconds','subject_percent','fractional_alpha_percent',
                         'history','modified_percent','frame_seconds','output_bytes'])
        for offset in range(0,len(sequence),batch):
            bpy.context.window.scene=scene
            plates=[]
            for j,frame in enumerate(sequence[offset:offset+batch]):
                index=offset+j
                start=time.perf_counter()
                sub=0 if anim else job['subframe']
                scene.frame_set(frame,subframe=sub)
                if not scene.camera:
                    raise RuntimeError(f"第 {frame} 帧没有可用相机")
                cut=any(m.frame==frame and m.camera for m in scene.timeline_markers)
                key=lighting_key(scene) if policy=='eligible' else None
                gap=index>0 and sequence[index-1]+1 != frame
                hit=key is not None and cached is not None and old_key==key and not cut and not gap
                state=policy if key is None else ('hit' if hit else 'cold' if not index else
                                                 'cut' if cut else 'gap' if gap else 'changed')
                t0=time.perf_counter()
                if hit:
                    hits+=1
                    base=cached
                    if vector:
                        # A stationary plate following a move no longer has the old motion.
                        flow=flow.copy()
                        flow[:,:,:2]=0
                    t1=t2=t0
                    contact=0
                else:
                    phase='恢复历史' if frame in outputs.warmup else '环境'
                    progress(f"第 {frame} 帧 · {phase}",completed,hits=hits,proxies=proxies,samples=scene.cycles.samples)
                    cached=flow=None
                    # Only hide from camera rays. Preserve shadow, diffuse and glossy visibility.
                    visibility=[(o,o.visible_camera) for o in actors]
                    try:
                        for ob,_ in visibility:
                            ob.visible_camera=False
                        base=scale(dll,layer(scene,scratch/'sky.exr',size,tools),job)
                        if vector:
                            flow=tools.read_motion(env_file,size,job['target'])
                        t1=time.perf_counter()
                        contact=0
                        if job['contacts'] and frame not in outputs.warmup:
                            progress(f"第 {frame} 帧 · 接触区",completed)
                            scene.render.use_compositing=False
                            try:
                                contact=refine(scene,subjects,base,scratch,job,tools)
                            finally:
                                scene.render.use_compositing=vector
                        t2=time.perf_counter()
                    finally:
                        for ob,visible in visibility:
                            ob.visible_camera=visible
                    old_key=key
                    # A warmup skips contact refinement. Never reuse that partial
                    # plate for the next published image.
                    if key is not None and not (job['contacts'] and frame in outputs.warmup):
                        cached=base
                plates.append((frame,scene.camera,cut,base,flow,state,contact,t1-t0,t2-t1,t2-start))
                del base
            bpy.context.window.scene=ee
            for j,record in enumerate(plates):
                frame,camera,cut,base,bg_flow,state,contact,te,tc,prep=record
                plates[j]=None
                del record
                warm=frame in outputs.warmup
                t2=time.perf_counter()
                ee.camera=camera
                ee.frame_set(frame,subframe=sub)
                bpy.context.view_layer.update()
                phase='恢复历史' if warm else '主体'
                progress(f"第 {frame} 帧 · {phase}",completed,hits=hits)
                # EEVEE's per-sample depth test uses the actual environment surfaces
                # as holdouts. The foreground set remains in the same pass as actors.
                try:
                    for ob in world:
                        ob.is_holdout=True
                    front=layer(ee,scratch/'actors.exr',(w,h),tools)
                finally:
                    for ob in world:
                        ob.is_holdout=False
                t3=time.perf_counter()
                if not warm:
                    progress(f"第 {frame} 帧 · 合成",completed)
                suffix=f"_{frame:06d}" if anim else ""
                if keep and not warm:
                    write_image(result,base,ee,scratch/'pass.exr',True)
                    outputs.publish(scratch/'pass.exr',directory/f'environment{suffix}.exr')
                    outputs.publish(scratch/'actors.exr',directory/f'subject{suffix}.exr')
                alpha=front[:,:,3:4]
                np.clip(alpha,0,1,out=alpha)
                guides=[]
                if vector:
                    actor_flow=tools.read_motion(actor_file,(w,h),job['target'])
                    guides=[tools.merge_motion(bg_flow,actor_flow,alpha)]
                    del bg_flow,actor_flow
                if warm:
                    temporal.restore(outputs.history_image(frame,decode),frame,camera.name,*guides)
                    del alpha,front,base,guides
                    warmups+=1
                    progress('正在补帧',completed,warmup_frames=warmups)
                    continue
                coverage=float(alpha.mean())
                partial=100*float(np.mean((alpha>0.001)&(alpha<0.999)))
                # Compose premultiplied linear RGB, unmodified at subpixel boundaries.
                # Do not alter the cached environment or apply the view transform twice.
                for y in range(0,h,256):
                    block=front[y:y+256]
                    block+=base[y:y+256]*(1-block[:,:,3:4])
                del base
                path=scratch/'composite.png'
                write_image(result,front,ee,path)
                del alpha,front,block
                stamp=None
                changed=0
                if temporal:
                    if not vector and frame-1 in outputs.sources and not cut:
                        temporal.restore(outputs.history_image(frame-1,decode),frame-1,camera.name)
                    buf,history,changed=temporal.process(decode(path),frame,camera.name,cut,*guides)
                    if vector and frame in outputs.sources:
                        # An EXR-only repair already regenerated this guide.
                        # The verified PNG stays authoritative for the next frame.
                        temporal.restore(outputs.history_image(frame,decode),frame,camera.name,*guides)
                    if changed:
                        path=scratch/'ready.png'
                        stamp=encode(path,buf,alpha=True,receipt=bool(outputs.book))
                    del buf
                dest=outputs.folder/(f"frame_{frame:06d}.png" if anim else "hybrid.png")
                outputs.publish(path,dest,stamp)
                end=time.perf_counter()
                writer.writerow([frame,state,round(te,5),round(tc,5),contact,
                                 round(t3-t2,5),round(end-t3,5),round(100*coverage,4),round(partial,4),
                                 history,round(changed,4),round(prep+end-t2,5),dest.stat().st_size])
                log.flush()
                completed+=1
                segments+=int(frame-1 in outputs.sources)
                progress(f"完成第 {frame} 帧",completed,hits=hits,proxies=proxies,last=dest.name,
                         coverage=round(coverage,5),cache_policy=policy,history_segments=segments)
    bpy.data.images.remove(result)
