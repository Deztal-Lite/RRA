# SPDX-License-Identifier: GPL-3.0-or-later
"""Run inside a private background Blender process, never in the editing session."""
import ctypes as ct
import csv
from concurrent.futures import ThreadPoolExecutor
import importlib.util
import json
import mmap
import os
from pathlib import Path
import sys
import time
import traceback

import bpy
import numpy as np

root = Path(sys.argv[sys.argv.index("--") + 1])
output = Path(sys.argv[sys.argv.index("--") + 2])
_spec = importlib.util.spec_from_file_location('rra_checkpoint', Path(__file__).with_name('checkpoint.py'))
checkpoint = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(checkpoint)
job = json.loads((root / "job.json").read_text(encoding="utf-8"))
scratch = root / "_temp"
start = time.perf_counter()
count = 0
info = {}
outputs = checkpoint.Outputs(output, root, job)
rgba_pool = None


def sibling(name):
    spec=importlib.util.spec_from_file_location('rra_'+name,Path(__file__).with_name(name+'.py'))
    module=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


Monitor=sibling('resources').Monitor



def update(state, **values):
    if state == 'complete':
        info['phase'] = '完成'
    info.update(values, state=state, completed=count, seconds=round(time.perf_counter()-start, 3))
    temp = root / "progress.tmp"
    temp.write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8")
    for retry in range(6):
        try:
            temp.replace(root / "progress.json")
            return
        except PermissionError:
            if retry == 5:
                raise
            time.sleep(0.02)


_spec = importlib.util.spec_from_file_location('rra_schedule', Path(__file__).with_name('schedule.py'))
schedule = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(schedule)

_spec = importlib.util.spec_from_file_location('rra_staging', Path(__file__).with_name('staging.py'))
staging = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(staging)

_spec = importlib.util.spec_from_file_location('rra_rgba_output',Path(__file__).with_name('rgba_output.py'))
rgba_output = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rgba_output)


_spec = importlib.util.spec_from_file_location('rra_tools', Path(__file__).with_name('advanced.py'))
tools = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(tools)
dll = ct.CDLL(str(Path(__file__).with_name("rra_fsr.dll")))
dll.decode.argtypes = [ct.c_wchar_p, ct.c_uint, ct.c_uint, ct.c_void_p]
dll.sub_rgb.argtypes = [ct.c_void_p, ct.c_uint, ct.c_uint, ct.c_void_p]
dll.deflate_rgb.argtypes = [ct.c_void_p, ct.c_uint, ct.c_void_p, ct.c_uint, ct.c_int]
dll.stabilize.argtypes = [ct.c_void_p]*3 + [ct.c_int, ct.c_int, ct.c_float]


def encode_png(path, pixels, alpha=False, receipt=False, tags=None):
    # Preserve the original post-filter writer for compatibility-mode composites.
    codec=None if alpha and tags is None and job['precompose'] else dll.deflate_rgb
    return checkpoint.encode_png(path, pixels, alpha, receipt, dll.sub_rgb, codec,
                                 tags,rgba_pool if tags is not None else None)


def decode(path):
    w, h = job["target"]
    buf = np.empty((h,w,4), np.uint8)
    rc = dll.decode(str(path),w,h,buf.ctypes.data)
    if rc:
        raise RuntimeError(f"读取渲染图失败 ({rc})")
    return buf


def make_pipeline(scene):
    spec=importlib.util.spec_from_file_location('rra_composite',Path(__file__).with_name('composite.py'))
    module=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    spec=importlib.util.spec_from_file_location('rra_exr_io',Path(__file__).with_name('exr_io.py'))
    exr_io=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(exr_io)
    # Blender exports its bundled colour configuration to child processes.
    # Leave alternate configurations to Blender's colour-aware decoder.
    config = os.environ.get('OCIO')
    bundled = Path(bpy.utils.resource_path('LOCAL'))/'datafiles'/'colormanagement'/'config.ocio'
    policy = ('disabled' if not job.get('fast_exr',True) else 'compact' if job['compact']
              else 'color_config' if config and Path(config) != bundled
              else 'nonlocal' if ct.windll.kernel32.GetDriveTypeW(str(scratch.resolve().anchor))!=3
              else 'auto')
    info.update(exr_policy=policy, exr_mapped=0, exr_blender=0, exr_fallbacks=0)
    pipe=module.Pipeline(scene,job,root,tools,dll,info['exr_cache'],exr_io,info)
    if job['action']=='RENDER':
        mode=('disabled' if not job.get('fast_rgba',True) else 'compact' if job['compact']
              else 'color_config' if config and Path(config)!=bundled
              else 'nonlocal' if ct.windll.kernel32.GetDriveTypeW(str(scratch.resolve().anchor))!=3
              else 'auto')
        pipe.saver=rgba_output.Saver(pipe,staging,mode)
    return pipe


def resources():
    budget,used,ram = ct.c_uint64(),ct.c_uint64(),ct.c_uint64()
    dll.memory_budget(ct.byref(budget),ct.byref(used),ct.byref(ram))
    return ram.value,budget.value,used.value


class Fsr:
    def __init__(self, remaining, vector):
        self.scale = dll.upscale
        self.scale.argtypes = [ct.c_wchar_p, ct.c_uint, ct.c_uint, ct.c_void_p,
                               ct.c_uint, ct.c_uint, ct.c_float, ct.c_int]
        dll.upscale_mapped.argtypes = [ct.c_void_p, ct.c_size_t, *self.scale.argtypes[1:]]
        dll.upscale_packed.argtypes = dll.upscale_mapped.argtypes
        dll.init.argtypes = [ct.c_wchar_p]
        adapter = ct.create_unicode_buffer(128)
        result = dll.init(adapter)
        if result:
            raise RuntimeError(f"FSR 显卡初始化失败 ({result})，可改用原生模式")
        info["fsr_device"] = adapter.value
        info.update(schedule.plan(job, remaining, vector, *resources()))
        w, h = job["target"]
        linear = job['action'] == 'HYBRID' or job['precompose']
        dll.texture_cache(int(info['texture_cache']))
        if not linear:
            self.buf = np.empty((h, w, 4), np.uint8)

    def release(self):
        info['texture_hits'] = dll.texture_hits()
        dll.release_gpu()

    def check_pressure(self):
        # Only at a join point, never concurrently with a D3D dispatch.
        if not info['texture_cache']:
            return
        _,budget,used = resources()
        if not budget:
            return
        info['gpu_max_sample_bytes'] = max(info.get('gpu_max_sample_bytes',0),used)
        if schedule.gpu_room(budget,used) >= info['allocations']['textures']:
            return
        self.evict()

    def evict(self):
        dll.evict_textures()
        info.update(texture_cache=False, texture_evictions=1, gpu_limited=True, async_scale=False)
        if info['parallel']:
            info['parallel_mode']='publish'

    def convert(self, source):
        args = (*job["internal"], self.buf.ctypes.data, *job["target"], job["sharp"], job["guard"])
        intermediate = info.get('intermediate')
        if intermediate in ('TGA_MAPPED', 'TIFF_MAPPED'):
            with source.open('rb') as file, mmap.mmap(file.fileno(),0,access=mmap.ACCESS_READ) as view:
                # The mapped file is immutable until the native call completes.
                address = np.frombuffer(view,np.uint8).ctypes.data
                if intermediate == 'TIFF_MAPPED':
                    w, h = job['internal']
                    offset = staging.rgba_offset(view, w, h)
                    rc = dll.upscale_packed(address + offset, w*h*4, *args)
                else:
                    rc = dll.upscale_mapped(address, len(view), *args)
        else:
            rc = self.scale(str(source), *args)
        if rc == -5:
            raise RuntimeError("检测到透明像素，请改用原生模式保留透明度")
        if rc == -3:
            raise RuntimeError("合成输出尺寸与渲染尺寸不一致，请使用原生模式")
        if rc == -6:
            raise RuntimeError("未压缩临时图格式异常或不完整，请检查磁盘空间或使用原生模式")
        if rc:
            raise RuntimeError(f"FSR 处理失败 ({rc})，检查显存和日志")
        return self.buf


def configure(scene):
    r = scene.render
    if job["action"]!="HYBRID" and r.engine != job["engine"]:
        raise RuntimeError("副本中的渲染引擎与请求不一致")
    r.resolution_percentage = 100
    r.resolution_x, r.resolution_y = job["internal"]
    r.use_file_extension = True
    r.use_placeholder = False
    r.use_overwrite = True
    r.use_render_cache = False
    r.use_sequencer = False
    im = r.image_settings
    im.media_type = 'IMAGE'
    im.file_format = 'PNG'
    im.color_mode = 'RGBA'
    im.color_depth = '8'
    im.compression = 10 if job["mode"] != 'NATIVE' else 15
    im.color_management = 'FOLLOW_SCENE'
    # Prevent auxiliary compositor writes into the user's original project.
    for group in [s.compositing_node_group for s in bpy.data.scenes] + list(bpy.data.node_groups):
        if group and group.type == 'COMPOSITING':
            for node in group.nodes:
                if node.type == 'OUTPUT_FILE' and not node.mute:
                    node.mute = True
                    if not node.mute:
                        raise RuntimeError("副本无法禁用合成器文件输出")
    if r.engine == 'CYCLES':
        prefs = bpy.context.preferences.addons["cycles"].preferences
        if job["hip"]:
            prefs.compute_device_type = 'HIP'
            prefs.refresh_devices()
            devices = [d.name for d in prefs.devices if d.type == 'HIP']
            if not devices:
                raise RuntimeError("未找到 HIP 显卡，请检查驱动或关闭 HIP 选项改用 CPU")
            for device in prefs.devices:
                device.use = device.type == 'HIP'
            scene.cycles.device = 'GPU'
            info["device"] = devices
        else:
            scene.cycles.device = 'CPU'
            info["device"] = 'CPU'
        c = scene.cycles
        c.samples = job["cycles_samples"]
        c.use_sample_subset = False
        c.time_limit = 0
        c.use_adaptive_sampling = job["adaptive"]
        if c.use_adaptive_sampling:
            c.adaptive_threshold = job["threshold"]
            c.adaptive_min_samples = min(4, c.samples)
        c.use_denoising = True
        c.denoiser = 'OPENIMAGEDENOISE'
        c.denoising_input_passes = 'RGB_ALBEDO_NORMAL'
        c.denoising_use_gpu = job["hip"] and not job["compact"]
        for layer in scene.view_layers:
            layer.cycles.use_denoising = True
            layer.samples = 0
        r.use_persistent_data = job["reuse"] and job["animation"] and not job["compact"]
        info.update(samples=c.samples, persistent=r.use_persistent_data,
                    gpu_denoise=c.denoising_use_gpu, denoiser=c.denoiser, adaptive=c.use_adaptive_sampling)
    else:
        e = scene.eevee
        e.taa_render_samples = job["ee_samples"]
        if job["tune"]:
            e.use_raytracing = True
            e.ray_tracing_method = 'SCREEN'
            e.ray_tracing_options.resolution_scale = job["rt"]
            e.ray_tracing_options.use_denoise = True
            e.use_fast_gi = True
            e.fast_gi_method = 'GLOBAL_ILLUMINATION'
            e.fast_gi_resolution = job["gi"]
        info.update(samples=e.taa_render_samples, raytracing=e.use_raytracing,
                    trace=e.ray_tracing_method, rt=e.ray_tracing_options.resolution_scale,
                    fast_gi=e.use_fast_gi, gi=e.fast_gi_resolution)


def main():
    global count
    scene = bpy.data.scenes[job["scene"]]
    bpy.context.window.scene = scene
    update("loading")
    if bpy.app.autoexec_fail:
        raise RuntimeError("工程依赖被禁用的脚本或驱动，请先将相关动画烘焙为关键帧")
    first, last, step = job["range"]
    sequence = range(first, last+1, step)
    skipped = 0
    if root != output:
        def scanning(checked, good, missing, damaged):
            global count
            count = good
            update("checking", phase=f"校验 {checked}/{job['total']}", skipped=good,
                   damaged_files=damaged, missing_files=missing)
        update("checking", phase="正在校验已完成帧")
        sequence = outputs.scan(sequence, scanning)
        skipped = count
        info.update(resume_history='reset' if job['stability'] else 'off',
                    scan_seconds=round(time.perf_counter()-start, 3))
        if not sequence:
            update("complete")
            return
        info['phase'] = '正在补帧'
    vector = tools.temporal_method(scene, job) == 'vector'
    remaining = len(sequence)
    if root != output and job.get('restore_history'):
        cuts = {m.frame for m in scene.timeline_markers if m.camera}
        sequence, strategy = outputs.plan_history(sequence, job, cuts, vector)
        info.update(resume_history=strategy, history_segments=0, warmup_frames=0)

    def prepare(enabled):
        if enabled:
            return Fsr(remaining,vector)
        info.update(schedule.plan(job,remaining,vector,*resources()))
        return None
    if job["action"] == "HYBRID":
        spec = importlib.util.spec_from_file_location("rra_hybrid",Path(__file__).with_name("hybrid.py"))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        def progress(phase, completed, **extra):
            global count
            count = skipped + completed
            if fsr:
                fsr.check_pressure()
            update("rendering",phase=phase,**extra)
        fsr = prepare(job["mode"] != "NATIVE")
        try:
            module.run(scene,job,root,configure,progress,tools,dll,decode,encode_png,sequence,outputs,info.copy())
        finally:
            if fsr:
                fsr.release()
        if count != job['total']:
            raise RuntimeError('混合动画帧数不符')
        update("complete",phase="完成")
        return
    configure(scene)
    if job.get('upscaler') in ('AUTO','FSR41','FSR31'):
        render_dx12(scene,sequence)
        if count!=job['total']:
            raise RuntimeError('时序动画帧数不符')
        update('complete')
        return
    if job["action"] == "PROBE":
        update("rendering", phase="正在试算")
        fsr = prepare(job["allow_fsr"])
        try:
            best = tools.probe(scene, job, root, fsr, decode, encode_png, update, make_pipeline)
        finally:
            if fsr:
                fsr.release()
        count = 1
        update("complete", recommendation=best)
        return
    fsr = prepare(job["mode"] != "NATIVE")
    # One pending PNG at most. GPU calls on the async path are serialized on
    # that one thread. All Blender data, handlers and progress stay on main.
    pool = ThreadPoolExecutor(max_workers=1) if info['parallel'] else None
    try:
        render_sequence(scene, sequence, fsr, pool)
    finally:
        if pool:
            pool.shutdown(wait=True)
        if rgba_pool:
            rgba_pool.shutdown(wait=True)
        if fsr:
            fsr.release()
    if count != job['total']:
        raise RuntimeError(f"渲染提前结束，已写入 {count} 帧")
    update("complete")


def dx12_frames(scene,sequence):
    """Only replay the prefix necessary to reconstruct each affected shot."""
    first,last,step=job['range']
    if step!=1 or not job['animation'] or job['action']!='RENDER':
        raise RuntimeError('DX12 时序超分需要连续动画')
    if root==output:
        for frame in sequence:
            yield frame,True
        return
    needed=set(sequence)
    cuts=sorted({first,last+1}|{m.frame for m in scene.timeline_markers
                               if m.camera and first<m.frame<=last})
    pos=0
    for left,right in zip(cuts,cuts[1:]):
        begin=pos
        while pos<len(sequence) and sequence[pos]<right:
            pos+=1
        if pos>begin:
            for frame in range(left,sequence[pos-1]+1):
                yield frame,frame in needed


def save_dx12(image,post,path,tags):
    """Apply Blender's view transform once to an opaque reconstructed image."""
    settings=post.render.image_settings
    if tags and rgba_output.supported(post):
        tmp=path.with_suffix('.tif')
        try:
            try:
                settings.file_format='TIFF'
                settings.color_mode='RGBA'
                settings.color_depth='8'
                settings.tiff_codec='NONE'
                os.close(os.open(tmp,os.O_CREAT|os.O_WRONLY|os.O_EXCL|os.O_SHORT_LIVED))
                image.save_render(str(tmp),scene=post)
            finally:
                settings.file_format='PNG'
                settings.color_mode='RGB'
                settings.color_depth='8'
            def encode(data):
                if not np.all(data[:,:,3]==255):
                    raise ValueError('合成结果不是不透明图像')
                return encode_png(path,data,False,bool(outputs.book),tags)
            try:
                stamp=rgba_output.with_pixels(tmp,job['target'],staging,encode)
                info['dx12_fast_png']+=1
                return stamp
            except (ValueError,OverflowError):
                info['dx12_png_fallbacks']+=1
        finally:
            tmp.unlink(missing_ok=True)
    image.save_render(str(path),scene=post)
    return None


def render_dx12(scene,sequence):
    global count
    api=sibling('dx12_client')
    capture=sibling('temporal_input')
    mode=job['upscaler']
    w,h=job['target']
    info.update(temporal_dx12=True,fsr_requested=mode,temporal='sdk',intermediate='EXR',
                dx12_replayed=0,dx12_dispatches=0,parallel=False,parallel_mode='temporal',
                resume_history='shot_replay' if root!=output else 'off')
    update('loading',phase='正在初始化 DX12 时序超分')
    monitor=Monitor(root,job,info,resources)
    monitor.preflight()
    iw,ih=job['internal']
    # Count shared pixels, upload/readback and floating-point image workspaces.
    required=iw*ih*80+w*h*48+256*1024**2
    mem=(ct.c_uint64*8)()
    mem[0]=ct.sizeof(mem)
    if ct.windll.kernel32.GlobalMemoryStatusEx(ct.byref(mem)):
        info.update(dx12_ram_estimate=required,ram_start_bytes=mem[2],commit_start_bytes=mem[4])
        if min(mem[2],mem[4])<required:
            raise RuntimeError('时序超分预计工作内存超过当前可用量，请释放内存或降低输出尺寸')
    provider=output/'provider.json'
    requested=mode
    if root!=output and mode=='AUTO' and provider.is_file():
        saved=checkpoint.load(provider)
        if str(saved.get('fsr_version','')).startswith('3.1.'):
            requested='FSR31'
    client,reason=api.open_client(job['internal'],job['target'],mode,resume_mode=requested)
    with client:
        identity=dict(fsr_version=client.version,fsr_provider_id=client.provider,fsr_device=client.device)
        info.update(**identity,fsr_available=client.options,shader_model=client.shader,
                    fsr_fallback=mode=='AUTO' and client.version.startswith('3.1.'),
                    fsr_fallback_reason=reason,jitter_phases=client.phases,
                    fsr_effect_bytes=client.effect_bytes,shared_bytes=client.size,sdk_target=client.sdk_target)
        if job['checkpoint']:
            if provider.exists():
                if checkpoint.load(provider)!=identity:
                    raise RuntimeError('DX12 适配器或 FSR 实际版本已变更，请使用原配置或新建任务')
            elif info.get('skipped',0)>0:
                raise RuntimeError('缺少原时序算法记录，无法安全混用历史帧')
            else:
                checkpoint.save(provider,identity)
        monitor.query=client.resources
        post=scene.copy()
        post.render.use_compositing=False
        post.render.resolution_x,post.render.resolution_y=w,h
        post.render.image_settings.color_mode='RGB'
        config=os.environ.get('OCIO')
        bundled=Path(bpy.utils.resource_path('LOCAL'))/'datafiles'/'colormanagement'/'config.ocio'
        local=(not config or Path(config)==bundled) and ct.windll.kernel32.GetDriveTypeW(str(scratch.resolve().anchor))==3
        mapped=job.get('fast_exr',True) and local
        tags=None
        info.update(dx12_fast_png=0,dx12_png_fallbacks=0)
        if job.get('fast_rgba',True) and local and rgba_output.supported(post):
            try:
                post.render.image_settings.color_mode='RGBA'
                tags=rgba_output.make_profile(post,scratch/'profile.png')
            except (RuntimeError,OSError):
                info['dx12_png_fallbacks']+=1
            finally:
                post.render.image_settings.color_mode='RGB'
        grab=capture.Capture(scene,job,scratch,tools,sibling('exr_io') if mapped else None)
        info['exr_policy']='auto' if mapped else 'blender'
        image=bpy.data.images.new('RRA Temporal',width=w,height=h,alpha=True,float_buffer=True)
        image.alpha_mode='PREMUL'
        raw=scratch/'ready.png'
        ms=1000.*scene.render.fps_base/scene.render.fps
        meters=scene.unit_settings.scale_length if scene.unit_settings.system!='NONE' else 1.
        with (root/'frames.csv').open('w',encoding='ascii',newline='') as f, \
             (root/'dx12.csv').open('w',encoding='ascii',newline='') as log:
            frames=csv.writer(f)
            frames.writerow(('frame','render_seconds','post_seconds','output_bytes'))
            records=csv.writer(log)
            records.writerow(('frame','publish','event','jitter_x','jitter_y','near','far','fov_y',
                              'capture_s','dx12_s','output_s','mean_motion_px'))
            for frame,publish in dx12_frames(scene,sequence):
                update('rendering',phase=('时序超分' if publish else '重建历史')+f' · 第 {frame} 帧')
                monitor.sample(frame)
                start_time=time.perf_counter()
                jitter=client.jitter(frame-job['range'][0])
                color,depth,motion=grab.capture(frame,*jitter)
                info.update(exr_mapped=grab.mapped,exr_blender=grab.loaded)
                speed=float(np.mean(np.hypot(motion[::8,::8,0],motion[::8,::8,1])))
                captured=time.perf_counter()
                pixels=client.run(color,depth,motion,reset=grab.reset,jitter=grab.jitter,
                                  near=grab.near,far=grab.far,fov_y=grab.fov_y,ms=ms,
                                  sharp=job['sharp'],meters=meters)
                del color,depth,motion
                ready=time.perf_counter()
                info['dx12_dispatches']+=1
                if publish:
                    post.frame_set(frame)
                    post.camera=scene.camera
                    image.pixels.foreach_set(pixels.ravel())
                    image.update()
                    stamp=save_dx12(image,post,raw,tags)
                    dest=output/f'frame_{frame:06d}.png'
                    outputs.publish(raw,dest,stamp)
                    count+=1
                    info['last']=dest.name
                else:
                    info['dx12_replayed']+=1
                del pixels
                end=time.perf_counter()
                if publish:
                    frames.writerow((frame,round(captured-start_time,6),round(end-captured,6),dest.stat().st_size))
                    f.flush()
                records.writerow((frame,int(publish),grab.event,*grab.jitter,grab.near,grab.far,grab.fov_y,
                                  captured-start_time,ready-captured,end-ready,speed))
                log.flush()
                update('rendering')
        bpy.data.images.remove(image)


def write_frame(raw, dest, fsr, pixels, alpha, tags=None):
    """Worker-only postprocess. Does not access RNA or the handler state."""
    t = time.perf_counter()
    if fsr:
        pixels = fsr.convert(raw)
    scaled = time.perf_counter()
    stamp = None
    if pixels is not None or tags is not None:
        encoded = scratch / 'encoded.png'
        def save(buf):
            return encode_png(encoded,buf,alpha=alpha,receipt=bool(outputs.book),tags=tags)
        if pixels is None:
            stamp = rgba_output.with_pixels(raw,job['target'],staging,save)
        else:
            stamp = save(pixels)
        raw.unlink()
        raw = encoded
    encoded_at = time.perf_counter()
    outputs.publish(raw, dest, stamp)
    return scaled-t, encoded_at-scaled, time.perf_counter()-encoded_at


def render_sequence(scene, sequence, fsr, pool):
    global rgba_pool
    anim = job['animation']
    first, last, step = job['range']
    scene.use_preview_range = False
    if anim:
        scene.frame_start, scene.frame_end, scene.frame_step = first, last, step
    else:
        scene.frame_set(first, subframe=job['subframe'])
    use_patch = bool(job['patch'] and fsr)
    method = tools.temporal_method(scene, job)
    pipeline = None
    if fsr and job['precompose']:
        pipeline = make_pipeline(scene)
        helpers=min(3,max(0,(os.cpu_count() or 1)-1))
        if helpers and pipeline.saver.profile and 'rgba_stripes' in info['allocations']:
            rgba_pool=ThreadPoolExecutor(max_workers=helpers)
        info.update(rgba_helpers=helpers if rgba_pool else 0,rgba_async=bool(pool and pipeline.saver.profile))
        info.update(passes=list(pipeline.nodes), pipeline="FSR before compositor")
        if method != 'off':
            method = 'light_compositor'
    info['temporal'] = method
    vectors = method == 'vector'
    if vectors:
        guide_file = tools.motion_pass(scene, scratch, 'Main')
        temporal = tools.Reproject(dll, job, root)
    else:
        temporal = tools.Stabilizer(dll, job['strength']) if method != 'off' else None
    manual = use_patch or vectors
    plain = bool(anim and fsr and not pipeline and not temporal and not use_patch)
    # Do not increase traffic to a network share for async jobs.
    fixed = plain and ct.windll.kernel32.GetDriveTypeW(str(scratch.resolve().anchor)) == 3
    kind = staging.intermediate(job, plain, fixed, info['async_scale'])
    mapped = kind in ('TIFF_MAPPED', 'TGA_MAPPED')
    if mapped or kind == 'TARGA_RAW':
        image = scene.render.image_settings
        image.file_format = 'TIFF' if kind == 'TIFF_MAPPED' else 'TARGA_RAW'
        if kind == 'TIFF_MAPPED':
            image.tiff_codec = 'NONE'
        image.color_mode = 'RGBA'
        image.color_depth = '8'
    info['intermediate'] = kind
    monitor=Monitor(root,job,info,resources)
    monitor.preflight()
    if mapped:
        info.update(temporary_frames=0, mapped_bytes=0)
    update("rendering")
    log = root / 'frames.csv'
    log.write_text("frame,render_seconds,post_seconds,output_bytes\n", encoding="ascii")
    details = root / 'post.csv'
    details.write_text("frame,read_scale_seconds,encode_seconds,publish_seconds,wait_seconds\n", encoding="ascii")
    metrics = root / "quality.csv"
    metrics.write_text("frame,history,modified_percent,protected_percent,patch_seconds\n", encoding="ascii")
    previous = time.perf_counter()
    pending = None
    issued = 0

    def drain():
        global count
        nonlocal pending
        if pending is None:
            return
        dest, render_time, post, values, future, parts, main_scale = pending
        wait = 0
        if future:
            before = time.perf_counter()
            parts = future.result()
            wait = time.perf_counter()-before
            post += sum(parts)
        frame, status, ratio, cover, extra, timing, staged = values
        scale_time, encode_time, publish_time = parts
        if timing is not None:
            pipeline.record(timing,encode_time if staged else 0.,staged)
            if staged:
                info['rgba_frames']+=1
                info['rgba_png_bytes']+=dest.stat().st_size
        with details.open('a', encoding='ascii') as f:
            f.write(f"{frame},{scale_time+main_scale:.6f},{encode_time:.6f},{publish_time:.6f},{wait:.6f}\n")
        with metrics.open('a', encoding='ascii') as f:
            f.write(f"{frame},{status},{ratio:.4f},{cover:.3f},{extra:.5f}\n")
        with log.open('a', encoding='ascii') as f:
            f.write(f"{frame},{render_time:.5f},{post:.5f},{dest.stat().st_size}\n")
        pending = None
        count += 1
        if frame-1 in outputs.sources:
            info['history_segments'] += 1
        update("rendering", last=dest.name)

    def warm_history(s, frame, raw):
        # Manual frames use the same temporary filename. Consume it before
        # rendering the next frame. Never enqueue, log or publish a warmup.
        camera = s.camera.name if s.camera else ''
        guide = tools.read_motion(guide_file, job['internal'], job['target']) if vectors else None
        if use_patch:
            pixels = fsr.convert(raw)
            marker = any(m.frame == frame and m.camera for m in s.timeline_markers)
            if vectors:
                temporal.process(pixels, frame, camera, marker, guide, record=False)
            else:
                temporal.process(pixels, frame, camera, marker)
        else:
            temporal.restore(outputs.history_image(frame, decode), frame, camera, guide)
        raw.unlink()
        info['warmup_frames'] += 1
        update('rendering', phase='正在补帧')

    def finish(s, *_):
        nonlocal previous, pending, issued, pool
        global rgba_pool
        try:
            now = time.perf_counter()
            frame = s.frame_current
            if issued >= len(sequence) or frame != sequence[issued]:
                raise RuntimeError(f"帧号与请求不符 ({frame})")
            render_time = now-previous
            if not pipeline:
                drain()
            t = time.perf_counter()
            tags=timing=None
            if pipeline:
                raw = scratch / 'ready.png'
                render_time = pipeline.capture(frame, 0 if anim else job['subframe'],
                                               job['internal'], job['ee_samples'], raw)
                raw,tags,timing=pipeline.ready,pipeline.tags,pipeline.timing
                drain()
            else:
                raw = Path(s.render.frame_path(frame=frame)) if anim and not manual else scratch / "still.png"
            # Both branches have joined the previous publish before releasing
            # its optional CPU/GPU resources. History belongs to the filter.
            pressure=monitor.sample(frame)
            if pressure.drop_textures and fsr:
                fsr.evict()
            if pressure.drop_cpu:
                if pool:
                    pool.shutdown(wait=True)
                    pool=None
                if rgba_pool:
                    rgba_pool.shutdown(wait=True)
                    rgba_pool=None
                if pipeline:
                    pipeline.cache=False
                    pipeline.input=pipeline.buffer=pipeline.xs=pipeline.ys=None
                info.update(exr_cache=False,parallel=False,async_scale=False,parallel_mode='ram',
                            rgba_helpers=0,rgba_async=False)
            if raw.parent != scratch or not raw.is_file():
                raise RuntimeError("未找到当前帧的临时图")
            if mapped:
                stat = raw.stat()
                info['temporary_frames'] += int(bool(stat.st_file_attributes & 0x100))
                info['mapped_bytes'] += stat.st_size
            expected = job['target'] if pipeline else job['internal']
            if tags is None and kind in ('PNG', 'EXR') and (fsr and not pipeline or temporal) and not checkpoint.png_header(raw, expected, True):
                raise RuntimeError("合成图尺寸、格式或完整性不符，已停止输出")
            if frame in outputs.warmup:
                warm_history(s, frame, raw)
                issued += 1
                previous = time.perf_counter()
                return
            status, ratio, cover, extra = 'off', 0, 0, 0
            scale = None if pipeline else fsr
            pixels = None
            main_scale = 0
            if temporal or use_patch or (pool and scale and not info['async_scale']):
                before = time.perf_counter()
                if tags is not None:
                    # Temporal processing mutates the frame. Never modify a mapping.
                    pixels = rgba_output.with_pixels(raw,job['target'],staging,np.copy)
                else:
                    pixels = scale.convert(raw) if scale else decode(raw)
                main_scale = time.perf_counter()-before
                scale = None
                if temporal:
                    cam = s.camera.name if s.camera else ''
                    marker = any(m.frame == frame and m.camera for m in s.timeline_markers)
                    if not vectors and not use_patch and frame-1 in outputs.sources and not marker:
                        temporal.restore(outputs.history_image(frame-1, decode), frame-1, cam)
                    guides = [tools.read_motion(guide_file, job['internal'], job['target'])] if vectors else []
                    pixels, status, ratio = temporal.process(pixels, frame, cam, marker, *guides)
                    if tags is None and not ratio and (not fsr or pipeline):
                        pixels = None  # Preserve the unmodified Blender PNG.
                if use_patch:
                    before = time.perf_counter()
                    if vectors:
                        s.render.use_compositing = False
                    try:
                        cover = tools.protect(s, job, scratch, pixels, decode)
                    finally:
                        if vectors:
                            s.render.use_compositing = True
                    extra = time.perf_counter()-before
            dest = output / f"frame_{frame:06d}.png"
            values = frame, status, ratio, cover, extra, timing, tags is not None
            parts = None
            if pool:
                # Animation file names are unique. Keep them in place until
                # publication. Manual and pipeline captures reuse one name.
                stage = raw
                if manual or pipeline or not anim:
                    stage = scratch / ('pending.tif' if tags is not None else 'pending.png')
                    raw.rename(stage)
                post = time.perf_counter()-t
                future = pool.submit(write_frame, stage, dest, scale, pixels, outputs.rgba, tags)
            else:
                parts = write_frame(raw, dest, scale, pixels, outputs.rgba, tags)
                post = time.perf_counter()-t
                future = None
            pending = (dest, render_time, max(0, post-(render_time if pipeline else 0)),
                       values, future, parts, main_scale)
            issued += 1
            if not pool:
                drain()
            previous = time.perf_counter()
        except Exception as exc:
            if manual or pipeline:
                raise
            # Blender swallows render_write handler exceptions.
            traceback.print_exc()
            update("failed", error=str(exc))
            sys.stdout.flush()
            sys.stderr.flush()
            os._exit(3)

    if pipeline:
        for frame in sequence:
            scene.frame_set(frame, subframe=0 if anim else job['subframe'])
            finish(scene)
    elif manual:
        scene.render.filepath = str(scratch / "still.png")
        for frame in sequence:
            if frame in outputs.warmup:
                drain()
                update('rendering', phase=f'恢复防闪烁历史 · 第 {frame} 帧')
            if anim:
                scene.frame_set(frame)
            if 'FINISHED' not in bpy.ops.render.render(write_still=True, scene=scene.name):
                raise RuntimeError("单帧渲染中止")
            finish(scene)
    else:
        scene.render.filepath = str(scratch / ("raw_######" if anim else "still.png"))
        def temporary(s,*_):
            try:
                path = Path(s.render.frame_path(frame=s.frame_current))
                if path.parent!=scratch:
                    raise RuntimeError('临时图路径异常')
                # No delete-on-close: Blender will re-open by name.
                os.close(os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_SHORT_LIVED))
            except Exception as exc:
                # Blender does not propagate handler exceptions.
                traceback.print_exc()
                update('failed',error=str(exc))
                sys.stderr.flush()
                os._exit(3)
        if mapped:
            bpy.app.handlers.render_pre.append(temporary)
        bpy.app.handlers.render_write.append(finish)
        try:
            for left, right in checkpoint.spans(sequence, step):
                if anim:
                    scene.frame_start, scene.frame_end = left, right
                result = bpy.ops.render.render(animation=anim, write_still=not anim, scene=scene.name)
                if 'FINISHED' not in result:
                    raise RuntimeError("动画渲染中止")
                if not anim and not issued:
                    finish(scene)
        finally:
            bpy.app.handlers.render_write.remove(finish)
            if mapped:
                bpy.app.handlers.render_pre.remove(temporary)
    drain()


try:
    main()
except Exception as exc:
    update("failed", error=str(exc))
    raise
