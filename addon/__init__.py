# SPDX-License-Identifier: GPL-3.0-or-later
import bpy
from bpy.props import BoolProperty, EnumProperty, FloatProperty, IntProperty, PointerProperty, StringProperty
from bpy.types import Operator, Panel, PropertyGroup
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
import traceback
from .layers import split, visibility
from . import checkpoint, diagnostics

_active = None
_last = None
_checkpoints = {}
_status = {}
_ended = ""
_SCALES = [('1', "全分辨率", ""), ('2', "1/2", ""), ('4', "1/4", "")]
_modes = [('NATIVE', "原生", "保留目标分辨率和透明通道"),
          ('QUALITY', "FSR 1 · 质量", "以目标宽高的约 77% 渲染，再放大 1.3 倍"),
          ('BALANCED', "FSR 1 · 均衡", "以目标宽高的约 67% 渲染，再放大 1.5 倍"),
          ('FAST', "FSR 1 · 预览", "以目标宽高的 50% 渲染，再放大 2 倍")]
_factors = dict(zip([i[0] for i in _modes], [1, 1.3, 1.5, 2]))
_temporal_factors = dict(AA=1.,QUALITY=1.5,BALANCED=1.7,PERFORMANCE=2.,ULTRA=3.)


def automatic_budget(settings):
    # Respect an explicit manual limit saved before this switch existed.
    return settings.get('auto_budget', settings.budget == 160)


def set_automatic_budget(settings, value):
    settings['auto_budget'] = value


class RRA_Settings(PropertyGroup):
    upscaler: EnumProperty(name="超分引擎",items=[
        ('FSR1','原生 / FSR 1','保留原有单帧、动画、透明与合成流程'),
        ('AUTO','AMD 时序 · 自动','DX12，优先使用 SDK 实际选择的版本，允许回退 FSR 3.1'),
        ('FSR41','FSR 4.1 · 机器学习','仅接受实际绑定的 4.1，无法运行时停止'),
        ('FSR31','FSR 3.1 · 时序','仅接受实际绑定的 3.1，用于兼容与对照')],default='FSR1')
    temporal_quality: EnumProperty(name="时序质量",items=[
        ('AA','Native AA · 原生抗锯齿','1.0 倍'),('QUALITY','质量 · 1.5×','约 67% 宽高'),
        ('BALANCED','均衡 · 1.7×','约 59% 宽高'),('PERFORMANCE','性能 · 2×','50% 宽高'),
        ('ULTRA','超高性能 · 3×','约 33% 宽高')],default='QUALITY')
    mode: EnumProperty(name="输出方式", items=_modes, default='NATIVE')
    sharp: FloatProperty(name="自适应锐化", min=0, max=1, default=0.35,
                         description="0 仅放大，1 使用完整 RCAS 锐化，细线较多建议从低值开始")
    guard: BoolProperty(name="轮廓保护", default=True,
                        description="遇到高反差轮廓限制锐化，减少细线周围的光晕")
    stability: BoolProperty(name="动画防闪烁", default=False,
                             description="只平滑低变化的连续帧。跳帧、切镜或画面突变时重置")
    temporal_mode: EnumProperty(name="时序模式",items=[
        ('VECTOR','运动矢量重投影','使用运动与深度通道对齐历史，额外占用内存和渲染时间'),
        ('LIGHT','轻量稳定','仅混合相同位置的小变化，不生成辅助通道')])
    strength: FloatProperty(name="稳定强度", default=0.4, min=0.05,max=0.65)
    subject: PointerProperty(type=bpy.types.Collection, name="主体集合",
                             description="用于区域误差检查、原生补渲和混合试验，请选择当前场景中的可见集合")
    patch: BoolProperty(name="主体区域原生补渲", default=False,
                        description="按集合的相机投影外框另渲一次并羽化叠加，耗时会增加")
    tolerance: FloatProperty(name="误差上限", min=0.1, max=30, default=4, precision=1,
                             description="每通道平均绝对误差，量程 0 到 255，轮廓误差上限为此值的两倍")
    advanced: BoolProperty(name="画质试算",default=False)
    workflow: EnumProperty(name="工作模式",items=[('SINGLE','单引擎','沿用场景引擎'),
                          ('HYBRID','混合渲染','EEVEE 主体与 Cycles 环境')])
    lighting: BoolProperty(name="采样与光照", default=False)
    split_source: EnumProperty(name="主体来源", items=[
        ('GROUP',"主体集合","使用集合与子集合"),('SELECTION',"当前选择 / 骨架","点击渲染时读取选择")])
    foreground: PointerProperty(type=bpy.types.Collection,name="原生前景",
                         description="需要与主体一起处理的半透明遮挡物，如薄纱、发片。留空时环境按不透明遮挡处理")
    bind_rig: BoolProperty(name="跟随骨架与子物体",default=True,
                          description="包含同一骨架的绑定网格和子物体。只需指定集合时可关闭")
    proxy: BoolProperty(name="自动反射材质",default=True,
                        description="为只有 EEVEE 输出或使用 Shader to RGB 的材质添加简化 Cycles 输出")
    alpha_fix: BoolProperty(name="透明边缘优化",default=True,
                            description="主体的贴图透明边缘使用抖动深度覆盖，至少 32 采样。原生前景保留原透明设置")
    contacts: BoolProperty(name="接触区加强",default=False,
                           description="以更高采样原生补渲主体下沿的环境阴影和反射。会额外渲染一次")
    cache_env: BoolProperty(name="复用静止环境",default=True,
                           description="只在确认相机、光照、几何及间接贡献不变时复用上一帧")
    keep_layers: BoolProperty(name="动画另存 EXR 分层",default=False,
                           description="另存原生尺寸的环境和主体线性图层，需要较多磁盘空间")
    ee_samples: IntProperty(name="渲染采样", min=1, max=4096, default=16)
    tune: BoolProperty(name="调整光追与快速全局光照", default=False,
                       description="开启屏幕空间光追、光追降噪和快速全局光照。关闭时沿用工程设置")
    rt: EnumProperty(name="光追分辨率", items=_SCALES, default='2')
    gi: EnumProperty(name="快速 GI 分辨率", items=_SCALES, default='2')
    cycles_samples: IntProperty(name="最大采样", default=16, min=1, max=4096)
    adaptive: BoolProperty(name="自适应采样", default=True)
    threshold: FloatProperty(name="噪声阈值", default=0.04, min=0.001, max=1, precision=3)
    hip: BoolProperty(name="AMD HIP 渲染", default=True,
                      description="在副本中启用 HIP 设备，关闭则使用 CPU")
    reuse: BoolProperty(name="动画复用渲染数据", default=True,
                        description="复用场景数据以减少逐帧准备时间，可能占用更多内存")
    retain: BoolProperty(name="保留动画副本以便续渲", default=False,
                         description="须先保存工程。保留一份开工时的 .blend 和逐帧校验值，完成后也可修复坏帧")
    resume_path: StringProperty(name="原任务目录", subtype='DIR_PATH', options={'SKIP_SAVE'},
                                description="选择包含 checkpoint.json 的可信任务目录，留空使用上次动画任务")
    restore_history: BoolProperty(name="补帧时恢复防闪烁历史", default=False,
                                  description="沿用校验通过的上一帧。运动模式另算一帧辅助通道，区域补渲最多预热两帧。完好帧保持不变")
    resources: BoolProperty(name="性能与内存", default=False)
    compact: BoolProperty(name="节省显存", default=False,
                          description="关闭 Cycles 数据复用、GPU 降噪和 FSR 跨帧纹理复用，混合模式逐帧处理")
    auto_budget: BoolProperty(name="自动缓存预算", default=True,
                              get=automatic_budget, set=set_automatic_budget,
                              description="根据分辨率、可用内存与显存预算安排缓存。关闭后按手动上限分配")
    budget: IntProperty(name="额外缓存预算 (MiB)", min=16, max=4096, default=160,
                        description="FSR 纹理、EXR 缓冲、混合批次和并行后处理共用。单帧必需内存、时序历史和引擎开销另计")
    parallel: BoolProperty(name="并行后处理（试验）", default=False,
                           description="单引擎动画最多有一帧在后台处理。节省显存或预算不足时自动串行")
    fast_exr: BoolProperty(name="快速读取合成 EXR", default=True,
                           description="只读映射本地固定盘上格式匹配的临时 EXR。关闭后由 Blender 读取。最终合成和色彩管理保持不变")
    fast_rgba: BoolProperty(name="快速保存合成 PNG", default=True,
                           description="Blender 完成合成和色彩转换，再由 RRA 无损编码 RGBA。额外占用临时磁盘空间，元数据可能不同，关闭后使用原保存流程")
    transfer: EnumProperty(name="中间图", items=[
        ('AUTO', "自动", "本地固定盘使用无压缩 TIFF，最终仍为 PNG"),
        ('TGA', "TGA 兼容", "本地固定盘沿用 0.5.3 的短期 TGA"),
        ('PNG', "PNG 兼容", "本地固定盘使用 PNG，中间图可能更小，但解码更慢")],
        default='AUTO', description="仅影响本地固定盘上的普通不透明 EEVEE 超分动画")
    path: StringProperty(name="输出目录", subtype='DIR_PATH', options={'PATH_SUPPORTS_BLEND_RELATIVE'}, default="//RRA/",
                         description="每次在此目录下新建单独文件夹。未保存的工程请使用绝对路径")


def use_dx12(s):
    return (s.render.engine=='BLENDER_EEVEE' and s.rra.workflow=='SINGLE'
            and s.rra.upscaler!='FSR1')


def dx12_issue(s):
    r=s.render
    if r.film_transparent or (r.use_compositing and s.compositing_node_group):
        return '透明或自定义合成请切回原生 / FSR 1'
    if r.use_motion_blur or sum(v.use for v in s.view_layers)!=1:
        return '请使用单个视图层并关闭运动模糊'
    if s.frame_step!=1:
        return '请将帧步长设为 1'
    if s.camera and (s.camera.data.type!='PERSP' or s.camera.data.dof.use_dof):
        return '请使用透视相机并关闭景深'
    if s.display_settings.display_device!='sRGB':
        return '时序预览需要 sRGB 显示设备'
    return ''


def sizes(s):
    r = s.render
    target = [max(1, v*r.resolution_percentage//100) for v in (r.resolution_x,r.resolution_y)]
    factor=_temporal_factors[s.rra.temporal_quality] if use_dx12(s) else _factors[s.rra.mode]
    return target, [round(v / factor) for v in target]


def frames(s, anim):
    if not anim:
        return (s.frame_current, s.frame_current, 1)
    if s.use_preview_range:
        return (s.frame_preview_start, s.frame_preview_end, s.frame_step)
    return (s.frame_start, s.frame_end, s.frame_step)


def selection(context):
    return [o for o in context.view_layer.objects if o.select_get(view_layer=context.view_layer)]


def checkpoint_key(scene, action):
    return (os.path.normcase(bpy.data.filepath), scene.name, scene.render.engine,
            action, use_dx12(scene))


def probe_context(scene):
    # Session IDs distinguish even unsaved files and same-name camera replacements.
    cam = scene.camera
    view = scene.view_settings
    return (scene.session_uid, scene.rra.workflow, scene.rra.mode,
            scene.rra.subject.session_uid if scene.rra.subject else None,
            (cam.session_uid, cam.data.session_uid, tuple(map(tuple, cam.matrix_world)),
             cam.data.type, cam.data.lens, cam.data.ortho_scale, cam.data.shift_x,
             cam.data.shift_y) if cam else None,
            view.view_transform, view.look, view.exposure, view.gamma)


def recommendation_current(scene):
    if (_active or not _last or _status.get('state') != 'complete'
            or _last.options['action'] != 'PROBE' or not _status.get('recommendation')
            or scene.rra.workflow != 'SINGLE' or use_dx12(scene)
            or _last.project != bpy.data.filepath or _last.probe != probe_context(scene)):
        return False
    try:
        return plan(scene, False, 'PROBE') == _last.options
    except ValueError:
        return False


def plan(s, anim, action='RENDER'):
    r, p = s.render, s.rra
    dx12=use_dx12(s)
    if dx12:
        if action!='RENDER' or not anim:
            raise ValueError('时序超分仅用于 EEVEE 动画，单帧与试算请使用原生 / FSR 1')
        issue=dx12_issue(s)
        if issue:
            raise ValueError(issue)
    if r.engine not in {'CYCLES', 'BLENDER_EEVEE'}:
        raise ValueError("请先选择 EEVEE 或 Cycles")
    if not s.camera and not any(m.camera for m in s.timeline_markers):
        raise ValueError("请先设置场景相机")
    if r.use_border or r.use_multiview:
        raise ValueError("暂不支持渲染区域或多视图，请先关闭")
    if r.use_sequencer and s.sequence_editor and any(strip.type!='SOUND' for strip in s.sequence_editor.strips):
        raise ValueError("请先关闭后期处理中的序列编辑器，避免遗漏剪辑")
    if action == 'PROBE' and anim:
        raise ValueError("画质试算只支持单帧")
    if action == 'PROBE' and p.workflow != 'SINGLE':
        raise ValueError("画质试算只支持单引擎")
    if action == 'HYBRID' and r.film_transparent:
        raise ValueError("混合试验需要不透明环境")
    if not dx12 and action != 'HYBRID' and (p.patch and (p.mode!='NATIVE' or action=='PROBE')):
        if r.use_compositing and s.compositing_node_group:
            raise ValueError("区域补渲与合成节点不兼容，请关闭补渲或合成")
    if not dx12 and action!='HYBRID' and p.patch and (p.mode!='NATIVE' or action=='PROBE') and not p.subject:
        raise ValueError("请指定主体集合")
    if (anim and p.stability or action=='PROBE') and s.display_settings.display_device!='sRGB':
        raise ValueError("画质试算与防闪烁需要 sRGB 显示设备")
    precompose = r.engine == 'BLENDER_EEVEE' and bool(r.film_transparent or (
        r.use_compositing and s.compositing_node_group))
    if precompose and p.patch and action!='HYBRID' and (p.mode!='NATIVE' or action=='PROBE'):
        raise ValueError("合成前超分请关闭区域补渲")
    if action=='RENDER' and p.mode != 'NATIVE':
        if r.film_transparent and not precompose:
            raise ValueError("透明胶片请使用原生模式")
        if s.display_settings.display_device != 'sRGB':
            raise ValueError("FSR 1 仅支持 sRGB 显示设备，请使用原生模式")
    target, internal = sizes(s)
    if action=='PROBE':
        internal = target.copy()
    if min(internal) < 4 or max(target) > 8192:
        raise ValueError("内部宽高至少 4 像素，输出宽高最多 8192 像素")
    first, last, step = frames(s, anim)
    if first > last:
        raise ValueError("帧范围无效")
    opts = {key:getattr(p,key) for key in RRA_Settings.__annotations__ if key not in {"path","subject","advanced","foreground","workflow","lighting","retain","resources","resume_path","restore_history"}}
    if dx12:
        opts.update(mode='DX12',stability=False,patch=False,parallel=False,guard=False,compact=False)
    else:
        # Do not add keys to legacy jobs. Existing checkpoints remain valid.
        opts.pop('upscaler')
        opts.pop('temporal_quality')
    opts['checkpoint'] = bool(anim and p.retain)
    if opts['checkpoint'] and not bpy.data.filepath:
        raise ValueError("保留续渲副本前请先保存工程")
    opts['subject'] = p.subject.name if p.subject else ""
    if action=='HYBRID':
        opts['layers'] = split(s,p,selection(bpy.context))
    opts['action'] = action
    opts['allow_fsr'] = precompose or not r.film_transparent
    opts['precompose'] = precompose and action!='HYBRID'
    if not dx12 and (not opts['precompose'] or (action != 'PROBE' and p.mode == 'NATIVE')):
        opts.pop('fast_exr')
    if not dx12 and (not opts['precompose'] or p.mode=='NATIVE' or action!='RENDER'):
        opts.pop('fast_rgba')
    if action=='PROBE':
        opts['mode']='NATIVE' 
    return dict(opts, scene=s.name, engine=r.engine, target=target, internal=internal,
                animation=anim, range=[first,last,step], subframe=0 if anim else s.frame_subframe,
                total=len(range(first,last+1,step)))


def read_status(folder):
    try:
        data = json.loads((folder / 'progress.json').read_text(encoding='utf-8'))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def redraw():
    for wm in bpy.data.window_managers:
        for window in wm.windows:
            for area in window.screen.areas:
                if area.type in {'PROPERTIES','VIEW_3D'}:
                    area.tag_redraw()


class Task:
    def __init__(self, folder, options, resume=False):
        self.root = folder
        self.run = folder
        self.resume = resume
        self.options = options
        self.project = bpy.data.filepath
        self.probe = None
        self.scratch = self.lock = self.process = None
        self.started = time.monotonic()
        self.log = diagnostics.RenderLog()

    def start(self, restore_history=False):
        keep = self.options['checkpoint']
        if keep:
            self.lock = checkpoint.acquire(self.root)
        if self.resume:
            checkpoint.verify(self.root, self.project, bpy.app.version_string, self.options)
            # A retry-only option, never part of the sealed snapshot settings.
            if restore_history and self.options['stability'] and self.options['range'][2] == 1:
                self.options['restore_history'] = True
            self.run = Path(tempfile.mkdtemp(prefix=time.strftime('retry_%Y%m%d_%H%M%S_'), dir=self.root))
        scratch = self.run / '_temp'
        scratch.mkdir()
        self.scratch = scratch
        checkpoint.save(self.run / 'job.json', self.options)
        snap = self.root / 'snapshot.blend' if keep else scratch / 'scene.blend'
        if not self.resume:
            result = bpy.ops.wm.save_as_mainfile(filepath=str(snap), copy=True, check_existing=False,
                                                  relative_remap=True, compress=False)
            if 'FINISHED' not in result or not snap.is_file():
                raise RuntimeError("保存工程副本失败")
            if keep:
                checkpoint.seal(self.root, self.project, bpy.app.version_string)
        cmd = [bpy.app.binary_path, '-b', '--factory-startup', '--disable-autoexec', str(snap),
               '--python-exit-code', '2', '-P', str(Path(__file__).with_name('worker.py')),
               '--', str(self.run), str(self.root)]
        startup = subprocess.STARTUPINFO()
        with (self.run / 'render.log').open('wb') as log:
            if self.lock:
                startup.lpAttributeList = {'handle_list': [self.lock]}
                os.set_handle_inheritable(self.lock, True)
            try:
                self.process = subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT,
                                                stdin=subprocess.DEVNULL, startupinfo=startup,
                                                creationflags=subprocess.CREATE_NO_WINDOW)
            finally:
                if self.lock:
                    os.set_handle_inheritable(self.lock, False)

    def clean(self):
        if self.lock:
            checkpoint.release(self.lock)
            self.lock = None
        if not self.scratch:
            return True
        # Only remove files generated inside this task's unique scratch folder.
        try:
            for f in self.scratch.iterdir():
                if (f.suffix=='.exr' and f.stem.startswith('aux') and f.stem[3:].isdigit()) or f.name in {'receipt.tmp','pending.png','pending.tga','encoded.png','source.exr','scene.blend','still.png','ready.png','patch.png','sky.exr','detail.exr','actors.exr','composite.png','pass.exr','guideMainData.exr','guideEnvData.exr','guideActorData.exr','guideMaindata.exr','guideEnvdata.exr','guideActordata.exr'} or (
                        f.name in {'history.png','ready.tif','pending.tif','profile.png'} or
                        f.suffix in {'.png','.tga','.tif','.tiff'} and f.stem.startswith('raw_') and
                        f.stem[4:].lstrip('-').isdigit()):
                    f.unlink(missing_ok=True)
            self.scratch.rmdir()
        except OSError:
            return False
        return True


def finish(cancel=False):
    global _active, _status, _ended
    task = _active
    if not task:
        return
    proc = task.process
    if proc.poll() is None:
        if not cancel:
            return
        try:
            proc.terminate()
        except PermissionError:
            if proc.poll() is None:
                raise
        proc.wait(timeout=10)
    _status = read_status(task.run)
    _ended = diagnostics.finish_status(_status, proc.returncode, cancel)
    _status['wall'] = round(time.monotonic()-task.started,2)
    task.log.inspect(task.run / 'render.log', _status, final=True)
    if _ended != 'complete' and task.resume:
        try:
            checkpoint.reconcile(task.root, task.run, task.options, _status)
        except (OSError, ValueError, KeyError, TypeError):
            _status['count_uncertain'] = True
    elif _ended != 'complete':
        _status['completed'] = sum(1 for path in task.root.glob('frame_*.png')) + int((task.root/'hybrid.png').is_file())
    if not task.clean():
        _status['cleanup'] = True
    _active = None
    try:
        (task.run / "result.json").write_text(json.dumps(_status, ensure_ascii=False, indent=2),
                                               encoding='utf-8')
    except OSError:
        traceback.print_exc()
    redraw()


def poll_job():
    global _status
    if _active is None:
        return None
    if _active.process.poll() is not None:
        finish()
        return None
    info = read_status(_active.run)
    if info.get('state') == 'failed':
        finish(True)
        return None
    if info:
        _status = info
    _active.log.inspect(_active.run / 'render.log', _status)
    redraw()
    return 0.35


class RRA_OT_render(Operator):
    bl_idname = 'rra.render'
    bl_label = "RRA 后台渲染"
    bl_description = "渲染临时工程副本，另存为 8 位 PNG。需要先保存外部贴图并烘焙模拟"
    animation: BoolProperty(default=False, options={'SKIP_SAVE'})
    resume: BoolProperty(default=False, options={'SKIP_SAVE'})
    action: EnumProperty(items=[('RENDER','出图',''),('PROBE','画质试算',''),
                                ('HYBRID','混合渲染','')], default='RENDER', options={'SKIP_SAVE'})

    @classmethod
    def poll(cls, context):
        return _active is None and not bpy.app.is_job_running('RENDER')

    def execute(self, context):
        global _active, _last, _status, _ended
        task = None
        try:
            s = context.scene
            if self.options.is_invoke and (self.action == 'HYBRID') != (s.rra.workflow == 'HYBRID'):
                raise ValueError("操作与当前工作模式不符，请重新选择渲染按钮")
            options = plan(s, self.animation, self.action)
            key = checkpoint_key(s, self.action)
            if self.resume:
                if not options['checkpoint']:
                    raise ValueError("请启用保留动画副本并选择原任务")
                path = s.rra.resume_path.strip()
                if path:
                    folder = Path(bpy.path.abspath(path)).resolve()
                elif key in _checkpoints:
                    folder = _checkpoints[key]
                else:
                    raise ValueError("请选择原任务目录")
                if not (folder / 'checkpoint.json').is_file():
                    raise ValueError("未找到 checkpoint.json，请选具体的 RRA 动画任务目录")
            else:
                if self.action == 'HYBRID':
                    hidden = visibility(s, options['layers'], self.animation)
                    if hidden['subjects'] or hidden['foreground']:
                        self.report({'WARNING'}, "当前帧有主体或前景不可渲染，详情见检查分层")
                path = s.rra.path.strip()
                if not path or (path.startswith('//') and not bpy.data.filepath):
                    raise ValueError("请指定绝对输出目录或先保存工程")
                base = Path(bpy.path.abspath(path))
                if not base.is_absolute():
                    raise ValueError("输出目录必须是绝对路径或以 // 开头")
                base.mkdir(parents=True, exist_ok=True)
                folder = Path(tempfile.mkdtemp(prefix=time.strftime('RRA_%Y%m%d_%H%M%S_'), dir=base))
            task = Task(folder, options, self.resume)
            if self.action == 'PROBE':
                task.probe = probe_context(s)
            task.start(restore_history=context.scene.rra.restore_history)
        except Exception as exc:
            if task:
                task.clean()
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        _active = _last = task
        if options['checkpoint']:
            _checkpoints[key] = task.root
        _status, _ended = {}, ""
        if not bpy.app.timers.is_registered(poll_job):
            bpy.app.timers.register(poll_job, first_interval=0.3, persistent=True)
        redraw()
        self.report({'INFO'}, "后台任务已启动，进度见渲染属性中的 RRA 面板")
        return {'FINISHED'}


class RRA_OT_apply(Operator):
    bl_idname = 'rra.apply_recommendation'
    bl_label = "采用建议参数"
    bl_description = "只修改 RRA 的采样与输出方式，保留工程本身的渲染设置"
    bl_options = {'UNDO'}

    def execute(self,context):
        s = context.scene
        best = _status.get('recommendation')
        if not recommendation_current(s):
            self.report({'ERROR'}, "试算已失效，请在原单引擎场景重新试算")
            return {'CANCELLED'}
        p = s.rra
        p.mode = best['mode']
        if s.render.engine == 'CYCLES':
            p.cycles_samples = best['samples']
        else:
            p.ee_samples = best['samples']
        self.report({'INFO'}, "已更新 RRA 参数")
        return {'FINISHED'}


class RRA_OT_inspect(Operator):
    bl_idname='rra.inspect_layers'
    bl_label='检查分层'
    bl_description='列出按当前选项划分的主体、原生前景和环境，不修改场景'

    def execute(self,context):
        try:
            groups=split(context.scene,context.scene.rra,selection(context))
            hidden=visibility(context.scene, groups, animation=True)
        except ValueError as exc:
            self.report({'ERROR'},str(exc))
            return {'CANCELLED'}
        def draw(menu,ctx):
            for key,title in (('subjects','主体'),('foreground','原生前景'),('background','环境')):
                names=groups[key]
                menu.layout.label(text=f"{title}  ·  {len(names)} 个对象")
                if hidden[key]:
                    menu.layout.label(text=f"当前帧不可渲染 {len(hidden[key])} 个", icon='ERROR')
                    for name, reason in list(hidden[key].items())[:4]:
                        menu.layout.label(text=f"    {name[:26]} · {reason}")
                for name in names[:6]:
                    menu.layout.label(text="    "+name[:40])
                if len(names)>6:
                    menu.layout.label(text=f"    另有 {len(names)-6} 个")
        context.window_manager.popup_menu(draw,title="RRA · 分层预览",icon='RENDERLAYERS')
        return {'FINISHED'}


class RRA_OT_cancel(Operator):
    bl_idname = 'rra.cancel'
    bl_label = "停止任务"
    bl_description = "仅停止当前 RRA 后台渲染，保留已完成的 PNG"

    def execute(self, context):
        finish(True)
        return {'FINISHED'}


class RRA_OT_open(Operator):
    bl_idname = 'rra.open_folder'
    bl_label = "打开本次输出目录"
    logs: BoolProperty(default=False, options={'SKIP_SAVE'})

    def execute(self, context):
        folder = (_last.run if self.logs else _last.root) if _last else None
        if not folder or not folder.is_dir():
            self.report({'ERROR'}, "任务目录不存在")
            return {'CANCELLED'}
        os.startfile(str(folder))
        return {'FINISHED'}


def render_button(layout, text, action='RENDER', *, animation=False, resume=False, icon='NONE'):
    op = layout.operator('rra.render', text=text, icon=icon)
    op.action, op.animation, op.resume = action, animation, resume


class RRA_PT_panel(Panel):
    bl_label = "RRA  ·  渲染加速"
    bl_space_type = 'PROPERTIES'
    bl_region_type = 'WINDOW'
    bl_context = 'render'
    bl_order = -100

    def draw(self, context):
        layout = self.layout
        s = context.scene
        p = s.rra
        if _last:
            job = layout.box()
            done = _status.get("completed", 0)
            total = _last.options["total"]
            if _active:
                title = "正在加载副本" if not _status.get('samples') else "正在渲染"
                title = _status.get('phase', title)
                job.progress(factor=min(1.0, done / total), text=f"{title}   {done} / {total}")
                job.operator("rra.cancel",icon='CANCEL')
            else:
                title = {'cancelled':'已停止','complete':'完成','failed':'失败'}.get(_status.get('state'),'已结束')
                job.label(text=f"{title}   {done} / {total} 帧   {_status.get('wall',0):.1f} 秒",
                          icon='ERROR' if _status.get('state')=='failed' else 'CHECKMARK')
                if _status.get('state')=='failed':
                    msg = str(_status.get('error') or '后台任务失败')
                    for i in range(0,min(len(msg),140),20):
                        job.label(text=msg[i:i+20])
                    job.label(text="详情请查看本次 render.log", icon='INFO')
                if _status.get('state')=='complete' and _last.options['action']=='PROBE':
                    q = _status.get('recommendation')
                    if q:
                        label=dict((k,v) for k,v,_ in _modes)[q['mode']]
                        job.label(text=f"{label} · {q['samples']} 采样")
                        job.label(text=f"试算 {q['seconds']:.2f} 秒 · 误差 {q['mean']:.2f}")
                        if recommendation_current(s):
                            job.operator("rra.apply_recommendation",icon='CHECKMARK')
                        else:
                            job.label(text="试算条件已变化，请重新试算",icon='INFO')
                    else:
                        job.label(text="无达标方案，建议提高采样")
                if _last.options['action']=='HYBRID' and _status.get('state')=='complete':
                    job.label(text=f"缓存命中 {_status.get('hits',0)} 帧 · 代理 {_status.get('proxies',0)} 个")
                if _status.get('budget_bytes'):
                    used = _status['reserved_bytes'] / 1048576
                    limit = _status['budget_bytes'] / 1048576
                    job.label(text=f"计划缓存 {used:.1f} / {limit:.0f} MiB")
                    mode = _status.get('parallel_mode')
                    if mode in ('publish','scale_encode','budget'):
                        job.label(text={'publish':'后台保存','scale_encode':'后台超分与保存','budget':'缓存不足 · 串行'}[mode])
                    if _status.get('texture_evictions'):
                        job.label(text="显存余量偏低，已释放复用纹理")
                if 'skipped' in _status:
                    job.label(text=f"沿用 {_status['skipped']} 帧 · 本次完成 {done-_status['skipped']} 帧")
                if _status.get('count_uncertain'):
                    job.label(text="统计未完成，请重新校验帧数",icon='INFO')
                if _status.get('history_segments'):
                    job.label(text=f"恢复历史 {_status['history_segments']} 段 · 额外渲染 {_status['warmup_frames']} 帧")
                if _status.get('rgba_frames'):
                    job.label(text=f"快速保存 RGBA · {_status['rgba_frames']} 帧")
                if _status.get('rgba_fallbacks'):
                    job.label(text='中间图不兼容，已切回 Blender 保存',icon='INFO')
                method=_status.get('temporal','off')
                if method not in ('off','sdk'):
                    job.label(text='时序  ·  '+('运动矢量重投影' if method=='vector' else '轻量稳定'))
                if 'Microsoft Basic' in _status.get('fsr_device', ''):
                    job.label(text="FSR 使用软件设备",icon='INFO')
                if _status.get('cleanup'):
                    job.label(text="临时目录未清空，请检查 _temp",icon='ERROR')
            if _status.get('temporal_dx12'):
                if _status.get('fsr_version'):
                    job.label(text='DX12 · 实际 FSR '+_status['fsr_version'])
                    job.label(text=_status['fsr_device'])
                    if _status.get('fsr_available'):
                        job.label(text='SDK 可用版本  '+' / '.join(_status['fsr_available']))
                    if _status.get('fsr_fallback'):
                        job.label(text='自动模式已使用 FSR 3.1',icon='INFO')
                if _status.get('dx12_replayed'):
                    job.label(text=f"重建历史 {_status['dx12_replayed']} 帧")
            stats=_status.get('resources',{})
            if stats.get('gpu_used_max_bytes'):
                label='超分进程' if _status.get('temporal_dx12') else '渲染进程'
                job.label(text=f"{label}显存采样峰值 {stats['gpu_used_max_bytes']/1048576:.0f} MiB")
            if stats.get('drop_cpu_at') is not None:
                job.label(text='可用内存偏低，已缩减缓存和并行',icon='INFO')
            if stats.get('disk_warning'):
                job.label(text='输出盘空间可能不足，请检查余量',icon='ERROR')
            warnings = _status.get('shadow_warnings', 0)
            if warnings:
                notice = job.column(align=True)
                notice.alert = True
                notice.label(text=f"阴影缓冲不足 · {warnings} 次警告", icon='ERROR')
                notice.label(text="可能缺失阴影，请检查画面")
                job.label(text="显存允许时可增大 EEVEE 阴影池")
            if _status.get('log_unreadable'):
                job.label(text="日志读取不全，无法核实全部警告", icon='INFO')
            if _last.resume and (warnings or _status.get('state') == 'failed'):
                job.operator("rra.open_folder", text="打开本次日志目录", icon='FILE_FOLDER').logs = True
            job.operator("rra.open_folder",icon='FILE_FOLDER')
        if _active:
            return
        eng = s.render.engine
        if eng not in {'BLENDER_EEVEE', 'CYCLES'}:
            layout.label(text="请先选择 EEVEE 或 Cycles")
            return
        mode=layout.row(align=True)
        mode.scale_y=1.2
        mode.prop(p,'workflow',expand=True)
        if p.workflow=='SINGLE' and eng=='BLENDER_EEVEE':
            layout.prop(p,'upscaler',text='')
        perf = layout.box()
        perf.prop(p, 'resources', icon='TRIA_DOWN' if p.resources else 'TRIA_RIGHT', emboss=False)
        if p.resources and use_dx12(s):
            perf.prop(p,'fast_exr',text='快速读取时序 EXR')
            perf.prop(p,'fast_rgba',text='快速保存时序 PNG')
            perf.label(text='串行处理 · 显存按帧监测')
            perf.label(text='时序历史由 SDK 管理')
        elif p.resources:
            perf.prop(p, 'compact')
            if not p.compact:
                perf.prop(p, 'auto_budget')
                if not p.auto_budget:
                    perf.prop(p, 'budget')
                else:
                    perf.label(text="按分辨率和可用资源分配")
            if p.workflow != 'HYBRID':
                perf.prop(p, 'parallel')
                if (not p.compact and eng == 'BLENDER_EEVEE' and p.mode != 'NATIVE'
                        and (s.render.film_transparent or (s.render.use_compositing and s.compositing_node_group))):
                    perf.prop(p, 'fast_exr')
                    perf.prop(p, 'fast_rgba')
                if (not p.compact and eng == 'BLENDER_EEVEE' and p.mode != 'NATIVE'
                        and not (p.stability or p.patch or s.render.film_transparent
                                 or (s.render.use_compositing and s.compositing_node_group))):
                    perf.prop(p, 'transfer')
            if p.compact:
                perf.label(text="逐帧释放 FSR 纹理 · 串行处理")
                perf.label(text="Cycles 关闭复用和 GPU 降噪")
        if p.workflow=='HYBRID':
            draw_hybrid(layout,s,p)
            return
        layout.label(text=('Cycles  ·  低采样与降噪' if eng == 'CYCLES' else 'EEVEE  ·  采样与光照'), icon='SCENE')
        col = layout.column(align=True)
        col.use_property_split = False
        col.use_property_decorate = False
        if eng == 'CYCLES':
            col.prop(p,'hip')
            col.prop(p,'cycles_samples')
            col.prop(p,'adaptive')
            if p.adaptive:
                col.prop(p,'threshold')
            col.prop(p,'reuse')
            layout.label(text="降噪  ·  OpenImageDenoise",icon='CHECKMARK')
        else:
            col.prop(p,'ee_samples')
            col.prop(p,'tune')
            if p.tune:
                for key, caption in (('rt', '光追分辨率'), ('gi', '快速 GI 分辨率')):
                    row = col.split(factor=0.5, align=True)
                    row.label(text=caption)
                    row.prop(p, key, text="")
            else:
                layout.label(text="光追与全局光照沿用工程设置",icon='INFO')
        box = layout.box()
        if use_dx12(s):
            box.label(text='DX12 时序超分 · 动画预览')
            box.prop(p,'temporal_quality',text='')
            box.prop(p,'sharp',text='锐化',slider=True)
            target,inside=sizes(s)
            box.label(text=f"{inside[0]} × {inside[1]}   →   {target[0]} × {target[1]}")
            box.label(text='已使用时序重建，不叠加旧防闪烁')
            if p.upscaler!='FSR31' and any(v%2 for v in target):
                box.label(text='奇数画幅先按偶数重建，再还原尺寸',icon='INFO')
            issue=dx12_issue(s)
            if issue:
                box.label(text=issue,icon='ERROR')
            layout.prop(p,'path',text='输出目录')
            start,end,step=frames(s,True)
            layout.label(text=f"动画范围   {start} – {end}   ·   步长 {step}")
            row=layout.row()
            row.enabled=not issue
            render_button(row, '渲染时序动画', animation=True, icon='RENDER_ANIMATION')
            draw_resume(layout,s,'RENDER')
            return
        box.prop(p,'mode', text="")
        if p.mode != 'NATIVE':
            box.prop(p,'sharp',slider=True)
            box.prop(p,'guard')
        target, inside = sizes(s)
        box.label(text=f"{inside[0]} × {inside[1]}   →   {target[0]} × {target[1]}")
        precompose = eng=='BLENDER_EEVEE' and (s.render.film_transparent or
                     (s.render.use_compositing and s.compositing_node_group))
        if precompose and p.mode!='NATIVE':
            box.label(text='RGBA · 目标尺寸合成',icon='RENDERLAYERS')
        else:
            box.label(text="PNG · 8 位 · "+("RGBA" if p.mode=='NATIVE' else "RGB · 仅不透明画面"))
        options=layout.column(align=True)
        draw_temporal(options,s,p)
        if p.mode!='NATIVE' or p.advanced:
            options.prop(p,'patch',text='单引擎 · 主体原生补渲')
            if p.patch or p.advanced:
                options.prop(p,'subject',text='主体')
        layout.label(text='输出目录',icon='FILE_FOLDER')
        layout.prop(p,'path',text="")
        start, end, step = frames(s, True)
        layout.label(text=("预览范围" if s.use_preview_range else "动画范围")+f"   {start} – {end}   ·   步长 {step}")
        layout.label(text="单引擎出图")
        row=layout.row(align=True)
        row.scale_y=1.25
        render_button(row, "当前帧", icon='RENDER_STILL')
        render_button(row, "动画", animation=True, icon='RENDER_ANIMATION')
        draw_resume(layout,s,"RENDER")
        layout.label(text="使用副本，模拟请先烘焙", icon='INFO')
        extras = layout.box()
        extras.prop(p,'advanced',icon='TRIA_DOWN' if p.advanced else 'TRIA_RIGHT',emboss=False)
        if p.advanced:
            extras.prop(p,'tolerance')
            extras.label(text="当前帧 · 最多渲染 5 组")
            render_button(extras, "试算并推荐", 'PROBE', icon='VIEWZOOM')
        if not bpy.data.filepath and p.path.startswith('//'):
            layout.label(text="请先保存或选绝对路径", icon='ERROR')
        if p.mode != 'NATIVE' and s.render.film_transparent and eng!='BLENDER_EEVEE':
            layout.label(text="透明胶片请用原生模式", icon='ERROR')


def draw_resume(layout, s, action):
    p = s.rra
    box = layout.box()
    box.prop(p, 'retain')
    if not p.retain:
        return
    box.label(text="新动画会保留整份工程副本", icon='INFO')
    box.prop(p, 'resume_path', text='原任务')
    previous = _checkpoints.get(checkpoint_key(s, action))
    if previous and not p.resume_path.strip():
        box.label(text='上次 · ' + previous.name)
    row = box.row()
    row.enabled = bool(p.resume_path.strip() or previous) and not (use_dx12(s) and dx12_issue(s))
    render_button(row, "校验并续渲 / 修复坏帧", action, animation=True, resume=True, icon='FILE_REFRESH')
    box.label(text="按开工副本恢复，忽略后续编辑")
    if use_dx12(s):
        box.label(text='补帧将从镜头起点重建历史')
    elif p.stability:
        if s.frame_step != 1:
            box.label(text="帧步长为 1 时可恢复历史", icon='INFO')
        else:
            box.prop(p, 'restore_history')
            if not p.restore_history:
                box.label(text="每段补帧重新开始防闪烁")
            elif action != 'HYBRID' and p.patch and p.mode != 'NATIVE':
                box.label(text="每段最多预热两帧，不写回原图")
            elif p.temporal_mode == 'VECTOR' and vector_available(s, p):
                box.label(text="运动模式每段最多多算一帧")
            else:
                box.label(text="从已校验的前一帧恢复")


def vector_available(s, p):
    r = s.render
    return not (r.use_motion_blur or sum(v.use for v in s.view_layers) != 1 or (
        p.workflow != 'HYBRID' and ((r.use_compositing and s.compositing_node_group) or
        (r.engine == 'BLENDER_EEVEE' and r.film_transparent and p.mode != 'NATIVE'))))


def draw_temporal(col,s,p):
    col.prop(p,'stability')
    if not p.stability:
        return
    col.prop(p,'temporal_mode',text='')
    col.prop(p,'strength',slider=True)
    if s.frame_step!=1:
        col.label(text="跳帧时不复用历史",icon='INFO')
    elif p.temporal_mode=='VECTOR':
        if not vector_available(s,p):
            col.label(text="当前配置改用轻量稳定",icon='INFO')
        else:
            col.label(text="启用运动与深度通道",icon='INFO')


def draw_hybrid(layout,s,p):
    target,inside=sizes(s)
    panel=layout.box()
    panel.label(text="01   主体与前景  ·  EEVEE")
    panel.prop(p,'split_source',text="")
    if p.split_source=='GROUP':
        panel.prop(p,'subject',text='主体')
    panel.prop(p,'foreground',text='前景')
    panel.prop(p,'bind_rig')
    panel.prop(p,'alpha_fix')
    panel.operator("rra.inspect_layers",icon='RENDERLAYERS')
    env=layout.box()
    env.label(text="02   环境  ·  Cycles")
    env.prop(p,'mode',text='')
    env.label(text=f"{inside[0]} × {inside[1]}  →  {target[0]} × {target[1]}")
    if p.mode!='NATIVE':
        env.prop(p,'sharp',slider=True)
        env.prop(p,'guard')
    env.prop(p,'proxy')
    env.prop(p,'contacts')
    env.prop(p,'cache_env')
    lamps=layout.box()
    lamps.prop(p,'lighting',text=f"采样与光照   {p.ee_samples} / {p.cycles_samples}",
               icon='TRIA_DOWN' if p.lighting else 'TRIA_RIGHT',emboss=False)
    if p.lighting:
        lamps.prop(p,'ee_samples',text='EEVEE 采样')
        lamps.prop(p,'tune',text='调整主体光追与 GI')
        if p.tune:
            lamps.prop(p,'rt',text='光追')
            lamps.prop(p,'gi',text='GI')
        lamps.prop(p,'cycles_samples',text='Cycles 采样')
        lamps.prop(p,'hip')
        lamps.prop(p,'adaptive')
        if p.adaptive:
            lamps.prop(p,'threshold')
        lamps.prop(p,'reuse')
    layout.label(text='03   输出  ·  原生主体')
    layout.prop(p,'path',text="")
    layout.prop(p,'keep_layers')
    draw_temporal(layout,s,p)
    first,last,step=frames(s,True)
    layout.label(text=("预览" if s.use_preview_range else "范围")+f"   {first} – {last}   ·   步长 {step}")
    row=layout.row(align=True)
    row.scale_y=1.4
    row.enabled=bool(p.subject) or p.split_source=='SELECTION'
    for label,anim in [('混合单帧',False),('混合动画',True)]:
        render_button(row, label, 'HYBRID', animation=anim)
    draw_resume(layout,s,"HYBRID")
    if not row.enabled:
        layout.label(text="请先指定主体",icon='INFO')
    if not bpy.data.filepath and p.path.startswith('//'):
        layout.label(text="请先保存或选绝对路径",icon='ERROR')
    if s.render.film_transparent:
        layout.label(text="混合模式需关闭透明胶片",icon='ERROR')
    layout.label(text="跳过合成器及 Freestyle",icon='INFO')
    layout.label(text="先保存贴图并烘焙模拟",icon='INFO')


class RRA_PT_sidebar(Panel):
    bl_label = "RRA  ·  渲染加速"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "RRA"

    def draw(self, context):
        RRA_PT_panel.draw(self, context)


_classes = (RRA_Settings, RRA_OT_render, RRA_OT_apply, RRA_OT_inspect, RRA_OT_cancel, RRA_OT_open, RRA_PT_panel, RRA_PT_sidebar)


def register():
    for cls in _classes:
        bpy.utils.register_class(cls)
    bpy.types.Scene.rra = PointerProperty(type=RRA_Settings)


def unregister():
    if bpy.app.timers.is_registered(poll_job):
        bpy.app.timers.unregister(poll_job)
    finish(True)
    _checkpoints.clear()
    del bpy.types.Scene.rra
    for cls in reversed(_classes):
        bpy.utils.unregister_class(cls)
