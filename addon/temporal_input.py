# SPDX-License-Identifier: GPL-3.0-or-later
"""Capture full-resolution EEVEE temporal inputs in the private worker scene."""
import math
from pathlib import Path

import bpy
import numpy as np


def _camera(scene):
    obj = scene.camera
    if not obj or obj.type != 'CAMERA' or obj.data.type != 'PERSP':
        raise ValueError('时序超分需要有效的透视相机')
    cam = obj.data
    if cam.dof.use_dof:
        raise ValueError('时序超分预览请关闭相机景深')
    if not cam.is_editable or any(cam.is_property_readonly(p) for p in ('shift_x', 'shift_y')):
        raise ValueError('时序超分需要可在副本中调整偏移的本地相机')
    anim = cam.animation_data
    if anim and (anim.action or anim.drivers or anim.nla_tracks):
        raise ValueError('时序超分预览仅支持固定镜头参数，可对相机物体的位置和旋转做动画')
    if not (0 < cam.clip_start < cam.clip_end < math.inf):
        raise ValueError('相机裁剪范围无效')
    return obj


def _guides(guide, near, far):
    """Convert positive view Z to finite, forward Direct3D depth and pack RG flow."""
    h, w = guide.shape[:2]
    depth = guide[:, :, 2].copy()
    # EEVEE's world background can be a large sentinel or slightly past far.
    depth[~np.isfinite(depth) | (depth <= 0)] = far
    np.clip(depth, near, far, out=depth)
    np.divide(near, depth, out=depth)
    np.subtract(1., depth, out=depth)
    depth *= far / (far - near)
    np.clip(depth, 0., 1., out=depth)
    # advanced.read_motion has already changed the origin to top-left and
    # inverted the vertical component. Keep units in *render* pixels.
    motion = np.ascontiguousarray(guide[:, :, :2])
    np.nan_to_num(motion, copy=False, nan=0., posinf=0., neginf=0.)
    np.clip(motion[:, :, 0], -w, w, out=motion[:, :, 0])
    np.clip(motion[:, :, 1], -h, h, out=motion[:, :, 1])
    return depth, motion


class Capture:
    """One temporary render graph per animation. All calls run on Blender's main thread."""
    def __init__(self, scene, job, scratch, tools, exr_io=None):
        self.scene, self.tools = scene, tools
        self.exr_io = exr_io
        self.mapped = self.loaded = 0
        self.size = tuple(job['internal'])
        r = scene.render
        if r.engine != 'BLENDER_EEVEE' or r.film_transparent or r.use_motion_blur:
            raise ValueError('时序超分预览仅支持不透明、关闭运动模糊的 EEVEE 动画')
        if r.use_compositing and scene.compositing_node_group:
            raise ValueError('时序超分预览暂不支持自定义合成器')
        if r.use_border or r.use_multiview or sum(layer.use for layer in scene.view_layers) != 1:
            raise ValueError('时序超分预览需要单视图层、完整画幅与普通单视图')
        if len(self.size) != 2 or min(self.size) < 4 or max(self.size) > 8192:
            raise ValueError('时序超分输入尺寸无效')
        # The UI has already resolved an enabled preview range into the job.
        # Use that saved interval for Blender's animation evaluation too.
        scene.use_preview_range = False
        if 'range' in job:
            scene.frame_start, scene.frame_end, scene.frame_step = job['range']
        r.resolution_percentage = 100
        r.resolution_x, r.resolution_y = self.size
        self.frame = self.camera = None
        self.reset = True
        self.event = 'first'
        self.raw = Path(scratch) / 'source.exr'
        self.guide = tools.motion_pass(scene, Path(scratch), 'Main')
        for node in scene.compositing_node_group.nodes:
            if node.type == 'OUTPUT_FILE':
                node.format.exr_codec = 'NONE'
        cfg = r.image_settings
        cfg.media_type = 'IMAGE'
        cfg.file_format = 'OPEN_EXR'
        cfg.color_depth = '32'
        cfg.color_mode = 'RGBA'
        cfg.exr_codec = 'NONE'

    def _projection(self, obj):
        bpy.context.view_layer.update()
        graph = bpy.context.evaluated_depsgraph_get()
        r = self.scene.render
        w, h = self.size
        return obj.evaluated_get(graph).calc_matrix_camera(
            graph, x=w, y=h, scale_x=r.pixel_aspect_x, scale_y=r.pixel_aspect_y)

    def read(self, path, auxiliary):
        w,h=self.size
        if self.exr_io:
            buf=np.empty((h,w,4),np.float32)
            if self.exr_io.read(path,buf,auxiliary,full=True,top_down=True):
                self.mapped+=1
                if auxiliary:
                    buf[:,:,1]*=-1
                return buf
            del buf
        self.loaded+=1
        if auxiliary:
            return self.tools.read_motion(path,self.size,self.size)
        return np.ascontiguousarray(self.tools.read_linear(path,w,h)[::-1])

    def capture(self, frame, jitter_x, jitter_y):
        scene, r = self.scene, self.scene.render
        w, h = self.size
        if not all(math.isfinite(v) and abs(v) <= .5 for v in (jitter_x, jitter_y)):
            raise ValueError('时序超分采样偏移超出半个像素')
        if self.raw.exists() or self.guide.exists():
            raise RuntimeError('时序输入目录中有未处理的临时文件')
        scene.frame_set(frame)
        obj = _camera(scene)
        marker = any(m.frame == frame and m.camera for m in scene.timeline_markers)
        self.event = ('first' if self.frame is None else 'gap' if frame != self.frame + 1
                      else 'camera' if marker or obj.name != self.camera else 'continue')
        self.reset = self.event != 'continue'
        cam = obj.data
        sx, sy = cam.shift_x, cam.shift_y
        self.near, self.far = cam.clip_start, cam.clip_end
        before = self._projection(obj)
        self.fov_y = 2 * math.atan(1 / before[1][1])
        # Blender measures lens shifts against the fitted sensor axis.
        # Convert into the SDK's pixel coordinates, positive right and down.
        aspect = r.pixel_aspect_y / r.pixel_aspect_x
        vertical = cam.sensor_fit == 'VERTICAL' or (cam.sensor_fit == 'AUTO' and h*aspect > w)
        span = h * aspect if vertical else w
        try:
            try:
                cam.shift_x = sx - jitter_x / span
                cam.shift_y = sy + jitter_y * aspect / span
                after = self._projection(obj)
                self.jitter = ((before[0][2]-after[0][2])*w*.5,
                               (after[1][2]-before[1][2])*h*.5)
                if not all(math.isfinite(v) and abs(v-want) < .005
                           for v, want in zip(self.jitter, (jitter_x, jitter_y))):
                    raise RuntimeError('相机偏移与实际投影不匹配，请检查相机驱动或约束')
                self.tools.render(scene, self.raw)
            finally:
                cam.shift_x, cam.shift_y = sx, sy
                bpy.context.view_layer.update()
            color = self.read(self.raw,False)
            if not np.isfinite(color).all() or not np.all(color[:, :, 3] >= .9999):
                raise RuntimeError('时序超分需要有效的不透明线性图像，请检查材质或遮罩')
            guide = self.read(self.guide,True)
            depth, motion = _guides(guide, self.near, self.far)
        finally:
            self.raw.unlink(missing_ok=True)
            self.guide.unlink(missing_ok=True)
        self.frame, self.camera = frame, obj.name
        return color, depth, motion
