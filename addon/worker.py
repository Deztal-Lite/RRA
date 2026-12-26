# SPDX-License-Identifier: GPL-3.0-or-later
"""Run inside a private background Blender process, never in the editing session."""
import ctypes as ct
import importlib.util
import json
import os
from pathlib import Path
import struct
import sys
import time
import traceback
import zlib

import bpy
import numpy as np

root = Path(sys.argv[sys.argv.index("--") + 1])
job = json.loads((root / "job.json").read_text(encoding="utf-8"))
scratch = root / "_temp"
start = time.perf_counter()
count = 0
info = {}


def update(state, **values):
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


def png_chunk(f, key, data):
    f.write(struct.pack(">I", len(data)))
    f.write(key)
    f.write(data)
    f.write(struct.pack(">I", zlib.crc32(data, zlib.crc32(key))))


def encode_png(file, pixels, alpha=False):
    # Already display-referred RGB. Sub filter keeps fast zlib compression practical.
    h, w = pixels.shape[:2]
    ch = 4 if alpha else 3
    rows = np.empty((h, w*ch+1), dtype=np.uint8)
    rows[:, 0] = 1
    rgb = rows[:, 1:].reshape(h, w, ch)
    rgb[:, 0] = pixels[:, 0, :ch]
    np.subtract(pixels[:, 1:, :ch], pixels[:, :-1, :ch], out=rgb[:, 1:])
    with file.open("wb") as f:
        f.write(b"\x89PNG\r\n\x1a\n")
        png_chunk(f, b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6 if alpha else 2, 0, 0, 0))
        png_chunk(f, b"sRGB", b"\x00")
        png_chunk(f, b"IDAT", zlib.compress(rows, 1))
        png_chunk(f, b"IEND", b"")


_spec = importlib.util.spec_from_file_location('rra_tools', Path(__file__).with_name('advanced.py'))
tools = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(tools)
dll = ct.CDLL(str(Path(__file__).with_name("rra_fsr.dll")))
dll.decode.argtypes = [ct.c_wchar_p, ct.c_uint, ct.c_uint, ct.c_void_p]
dll.stabilize.argtypes = [ct.c_void_p]*3 + [ct.c_int, ct.c_int, ct.c_float]


def decode(path):
    w, h = job["target"]
    buf = np.empty((h,w,4), np.uint8)
    rc = dll.decode(str(path),w,h,buf.ctypes.data)
    if rc:
        raise RuntimeError(f"读取渲染图失败 ({rc})")
    return buf


class Fsr:
    def __init__(self):
        self.release = dll.release_gpu
        self.scale = dll.upscale
        self.scale.argtypes = [ct.c_wchar_p, ct.c_uint, ct.c_uint, ct.c_void_p,
                               ct.c_uint, ct.c_uint, ct.c_float, ct.c_int]
        dll.init.argtypes = [ct.c_wchar_p]
        adapter = ct.create_unicode_buffer(128)
        result = dll.init(adapter)
        if result:
            raise RuntimeError(f"FSR 显卡初始化失败 ({result})，可改用原生模式")
        info["fsr_device"] = adapter.value
        w, h = job["target"]
        if job['action'] != 'HYBRID':
            self.buf = np.empty((h, w, 4), np.uint8)

    def convert(self, source):
        rc = self.scale(str(source), *job["internal"], self.buf.ctypes.data,
                        *job["target"], job["sharp"], job["guard"])
        if rc == -5:
            raise RuntimeError("检测到透明像素，请改用原生模式保留透明度")
        if rc == -3:
            raise RuntimeError("合成输出尺寸与渲染尺寸不一致，请使用原生模式")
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
        c.denoising_use_gpu = job["hip"]
        for layer in scene.view_layers:
            layer.cycles.use_denoising = True
            layer.samples = 0
        r.use_persistent_data = job["reuse"] and job["animation"]
        info.update(samples=c.samples, persistent=r.use_persistent_data,
                    denoiser=c.denoiser, adaptive=c.use_adaptive_sampling)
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
    if job["action"] == "HYBRID":
        spec = importlib.util.spec_from_file_location("rra_hybrid",Path(__file__).with_name("hybrid.py"))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        def progress(phase, completed, **extra):
            global count
            count = completed
            update("rendering",phase=phase,**extra)
        fsr = Fsr() if job["mode"] != "NATIVE" else None
        try:
            module.run(scene,job,root,configure,progress,tools,dll,decode,encode_png)
        finally:
            if fsr:
                fsr.release()
        if count != job['total']:
            raise RuntimeError('混合动画帧数不符')
        update("complete",phase="完成")
        return
    configure(scene)
    if job["action"] == "PROBE":
        update("rendering", phase="正在试算")
        fsr = Fsr() if job["allow_fsr"] else None
        try:
            best = tools.probe(scene, job, root, fsr, decode, encode_png, update)
        finally:
            if fsr:
                fsr.release()
        count = 1
        update("complete", recommendation=best)
        return
    fsr = Fsr() if job["mode"] != "NATIVE" else None
    anim = job["animation"]
    first, last, step = job["range"]
    scene.use_preview_range = False
    if anim:
        scene.frame_start = first
        scene.frame_end = last
        scene.frame_step = step
    else:
        scene.frame_set(first, subframe=job["subframe"])
    scene.render.filepath = str(scratch / ("raw_######" if anim else "still.png"))
    use_patch = bool(job["patch"] and fsr)
    temporal = tools.Stabilizer(dll,job["strength"]) if anim and job["stability"] else None
    errors = []
    update("rendering")
    log = root / "frames.csv"
    log.write_text("frame,render_seconds,post_seconds,output_bytes\n", encoding="ascii")
    metrics = root / "quality.csv"
    metrics.write_text("frame,history,modified_percent,protected_percent,patch_seconds\n",encoding="ascii")
    previous = time.perf_counter()

    def finish(s, *_):
        global count
        nonlocal previous
        if errors:
            return
        try:
            t = time.perf_counter()
            frame = s.frame_current
            if frame != first + step*count:
                raise RuntimeError(f"帧号与请求不符 ({frame})")
            raw = Path(s.render.frame_path(frame=frame)) if anim and not use_patch else scratch / "still.png"
            dest = root / f"frame_{frame:06d}.png"
            if raw.parent != scratch or not raw.is_file():
                raise RuntimeError("未找到当前帧的临时 PNG")
            with raw.open("rb") as f:
                header = f.read(24)
                if header[:8] != b"\x89PNG\r\n\x1a\n" or list(struct.unpack(">II",header[16:24])) != job["internal"]:
                    raise RuntimeError("合成图尺寸与目标不匹配，已停止输出")
            status, ratio, cover, extra = 'off', 0, 0, 0
            if fsr or temporal:
                pixels = fsr.convert(raw) if fsr else decode(raw)
                if temporal:
                    cam = s.camera.name if s.camera else ''
                    marker = any(m.frame == frame and m.camera for m in s.timeline_markers)
                    pixels, status, ratio = temporal.process(pixels,frame,cam,marker)
                if use_patch:
                    before = time.perf_counter()
                    cover = tools.protect(s,job,scratch,pixels,decode)
                    extra = time.perf_counter()-before
                tmp = scratch / "ready.png"
                encode_png(tmp, pixels, alpha=not fsr)
                tmp.rename(dest)
                raw.unlink()
            else:
                raw.rename(dest)
            with metrics.open('a',encoding='ascii') as f:
                f.write(f"{frame},{status},{ratio:.4f},{cover:.3f},{extra:.5f}\n")
            count += 1
            now = time.perf_counter()
            with log.open("a", encoding="ascii") as f:
                f.write(f"{frame},{t-previous:.5f},{now-t:.5f},{dest.stat().st_size}\n")
            previous = now
            update("rendering", last=dest.name)
        except Exception as exc:
            errors.append(str(exc))
            traceback.print_exc()
            update("failed", error=str(exc))
            # An exception in a Blender handler is normally swallowed. This is
            # the private render process. Stop it before it can render more frames.
            sys.stdout.flush()
            sys.stderr.flush()
            os._exit(3)

    if not use_patch:
        bpy.app.handlers.render_write.append(finish)
    try:
        if use_patch:
            # Never issue nested render calls from Blender's render_write handler.
            scene.render.filepath = str(scratch / "still.png")
            for frame in range(first, last+1, step):
                if anim:
                    scene.frame_set(frame)
                result = bpy.ops.render.render(write_still=True, scene=scene.name)
                if 'FINISHED' not in result:
                    break
                finish(scene)
        else:
            result = bpy.ops.render.render(animation=anim, write_still=not anim, scene=scene.name)
            if not anim and count == 0 and 'FINISHED' in result:
                finish(scene)
    finally:
        if not use_patch:
            bpy.app.handlers.render_write.remove(finish)
        if fsr:
            fsr.release()
    if 'FINISHED' not in result or count != job["total"]:
        raise RuntimeError(f"渲染提前结束，已写入 {count} 帧")
    update("complete")


try:
    main()
except Exception as exc:
    update("failed", error=str(exc))
    raise
