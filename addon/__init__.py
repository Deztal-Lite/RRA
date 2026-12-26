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
from .layers import split

_active = None
_last = None
_status = {}
_ended = ""
_SCALES = [('1', "全分辨率", ""), ('2', "1/2", ""), ('4', "1/4", "")]
_modes = [('NATIVE', "原生", "保留目标分辨率和透明通道"),
          ('QUALITY', "FSR 1 · 质量", "以目标宽高的约 77% 渲染，再放大 1.3 倍"),
          ('BALANCED', "FSR 1 · 均衡", "以目标宽高的约 67% 渲染，再放大 1.5 倍"),
          ('FAST', "FSR 1 · 预览", "以目标宽高的 50% 渲染，再放大 2 倍")]
_factors = dict(zip([i[0] for i in _modes], [1, 1.3, 1.5, 2]))


class RRA_Settings(PropertyGroup):
    mode: EnumProperty(name="输出方式", items=_modes, default='NATIVE')
    sharp: FloatProperty(name="自适应锐化", min=0, max=1, default=0.35,
                         description="0 仅放大，1 使用完整 RCAS 锐化，细线较多建议从低值开始")
    guard: BoolProperty(name="轮廓保护", default=True,
                        description="遇到高反差轮廓限制锐化，减少细线周围的光晕")
    stability: BoolProperty(name="动画防闪烁", default=False,
                             description="只平滑低变化的连续帧。跳帧、切镜或画面突变时重置")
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
    path: StringProperty(name="输出目录", subtype='DIR_PATH', options={'PATH_SUPPORTS_BLEND_RELATIVE'}, default="//RRA/",
                         description="每次在此目录下新建单独文件夹。未保存的工程请使用绝对路径")


def sizes(s):
    r = s.render
    target = [max(1, v*r.resolution_percentage//100) for v in (r.resolution_x,r.resolution_y)]
    return target, [round(v / _factors[s.rra.mode]) for v in target]


def frames(s, anim):
    if not anim:
        return (s.frame_current, s.frame_current, 1)
    if s.use_preview_range:
        return (s.frame_preview_start, s.frame_preview_end, s.frame_step)
    return (s.frame_start, s.frame_end, s.frame_step)


def selection(context):
    return [o for o in context.view_layer.objects if o.select_get(view_layer=context.view_layer)]


def plan(s, anim, action='RENDER'):
    r, p = s.render, s.rra
    if r.engine not in {'CYCLES', 'BLENDER_EEVEE'}:
        raise ValueError("请先选择 EEVEE 或 Cycles")
    if not s.camera and not any(m.camera for m in s.timeline_markers):
        raise ValueError("请先设置场景相机")
    if r.use_border or r.use_multiview:
        raise ValueError("暂不支持渲染区域或多视图，请先关闭")
    if r.use_sequencer and s.sequence_editor and len(s.sequence_editor.strips):
        raise ValueError("请先关闭后期处理中的序列编辑器，避免遗漏剪辑")
    if action == 'PROBE' and anim:
        raise ValueError("画质试算只支持单帧")
    if action == 'HYBRID' and r.film_transparent:
        raise ValueError("混合试验需要不透明环境")
    if action != 'HYBRID' and (p.patch and (p.mode!='NATIVE' or action=='PROBE')):
        if r.use_compositing and s.compositing_node_group:
            raise ValueError("区域补渲与合成节点不兼容，请关闭补渲或合成")
    if action!='HYBRID' and p.patch and (p.mode!='NATIVE' or action=='PROBE') and not p.subject:
        raise ValueError("请指定主体集合")
    if (anim and p.stability or action=='PROBE') and s.display_settings.display_device!='sRGB':
        raise ValueError("画质试算与防闪烁需要 sRGB 显示设备")
    if action=='RENDER' and p.mode != 'NATIVE':
        if r.film_transparent:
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
    opts = {key:getattr(p,key) for key in RRA_Settings.__annotations__ if key not in {"path","subject","advanced","foreground","workflow","lighting"}}
    opts['subject'] = p.subject.name if p.subject else ""
    if action=='HYBRID':
        opts['layers'] = split(s,p,selection(bpy.context))
    opts['action'] = action
    opts['allow_fsr'] = not r.film_transparent
    if action=='PROBE':
        opts['mode']='NATIVE' 
    return dict(opts, scene=s.name, engine=r.engine, target=target, internal=internal,
                animation=anim, range=[first,last,step], subframe=s.frame_subframe,
                total=len(range(first,last+1,step)))


def read_status(folder):
    try:
        return json.loads((folder / 'progress.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}


def redraw():
    for wm in bpy.data.window_managers:
        for window in wm.windows:
            for area in window.screen.areas:
                if area.type in {'PROPERTIES','VIEW_3D'}:
                    area.tag_redraw()


class Task:
    def __init__(self, folder, options):
        self.root = folder
        self.options = options
        self.project = bpy.data.filepath
        self.scratch = folder / '_temp'
        self.scratch.mkdir()
        self.process = None
        self.started = time.monotonic()

    def start(self):
        (self.root / 'job.json').write_text(json.dumps(self.options, ensure_ascii=False, indent=2),
                                            encoding='utf-8')
        snap = self.scratch / 'scene.blend'
        result = bpy.ops.wm.save_as_mainfile(filepath=str(snap), copy=True, check_existing=False,
                                              relative_remap=True, compress=False)
        if 'FINISHED' not in result or not snap.is_file():
            raise RuntimeError("保存工程副本失败")
        cmd = [bpy.app.binary_path, '-b', '--factory-startup', '--disable-autoexec', str(snap),
               '--python-exit-code', '2', '-P', str(Path(__file__).with_name('worker.py')),
               '--', str(self.root)]
        with (self.root / 'render.log').open('wb') as log:
            self.process = subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT,
                                            stdin=subprocess.DEVNULL,
                                            creationflags=subprocess.CREATE_NO_WINDOW)

    def clean(self):
        # Only remove files generated inside this task's unique scratch folder.
        try:
            for f in self.scratch.iterdir():
                if f.name in {'scene.blend','still.png','ready.png','patch.png','sky.exr','detail.exr','actors.exr','composite.png','pass.exr'} or (
                        f.suffix == '.png' and f.stem.startswith('raw_') and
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
    _status = read_status(task.root)
    if proc.returncode == 0 and _status.get('state') == 'complete':
        _ended = 'complete'
    elif cancel and _status.get('state') != 'failed':
        _ended = 'cancelled'
    else:
        _ended = 'failed'
    _status.update(returncode=proc.returncode, state=_ended, wall=round(time.monotonic()-task.started,2))
    if _ended != 'complete':
        _status['completed'] = sum(1 for path in task.root.glob('frame_*.png')) + int((task.root/'hybrid.png').is_file())
    if not task.clean():
        _status['cleanup'] = True
    _active = None
    try:
        (task.root / "result.json").write_text(json.dumps(_status, ensure_ascii=False, indent=2),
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
    info = read_status(_active.root)
    if info.get('state') == 'failed':
        finish(True)
        return None
    if info:
        _status = info
    redraw()
    return 0.35


class RRA_OT_render(Operator):
    bl_idname = 'rra.render'
    bl_label = "RRA 后台渲染"
    bl_description = "渲染临时工程副本，另存为 8 位 PNG。需要先保存外部贴图并烘焙模拟"
    animation: BoolProperty(default=False)
    action: EnumProperty(items=[('RENDER','出图',''),('PROBE','画质试算',''),
                                ('HYBRID','混合渲染','')], default='RENDER')

    @classmethod
    def poll(cls, context):
        return _active is None and not bpy.app.is_job_running('RENDER')

    def execute(self, context):
        global _active, _last, _status, _ended
        task = None
        try:
            s = context.scene
            options = plan(s, self.animation, self.action)
            path = s.rra.path.strip()
            if not path or (path.startswith('//') and not bpy.data.filepath):
                raise ValueError("请指定绝对输出目录或先保存工程")
            base = Path(bpy.path.abspath(path))
            if not base.is_absolute():
                raise ValueError("输出目录必须是绝对路径或以 // 开头")
            base.mkdir(parents=True, exist_ok=True)
            folder = Path(tempfile.mkdtemp(prefix=time.strftime('RRA_%Y%m%d_%H%M%S_'), dir=base))
            task = Task(folder, options)
            task.start()
        except Exception as exc:
            if task:
                task.clean()
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        _active = _last = task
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
        if _active or not best or not _last:
            return {'CANCELLED'}
        try:
            if _last.project != bpy.data.filepath or plan(s,False,'PROBE') != _last.options:
                raise ValueError("场景、帧号或参数已变化，请重新试算")
        except ValueError as exc:
            self.report({'ERROR'},str(exc))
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
        except ValueError as exc:
            self.report({'ERROR'},str(exc))
            return {'CANCELLED'}
        def draw(menu,ctx):
            for key,title in (('subjects','主体'),('foreground','原生前景'),('background','环境')):
                names=groups[key]
                menu.layout.label(text=f"{title}  ·  {len(names)} 个对象")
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

    def execute(self, context):
        if not _last or not _last.root.is_dir():
            self.report({'ERROR'}, "输出目录不存在")
            return {'CANCELLED'}
        os.startfile(str(_last.root))
        return {'FINISHED'}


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
                    msg = _status.get('error','请查看输出目录中的 render.log')
                    for i in range(0,min(len(msg),140),20):
                        job.label(text=msg[i:i+20])
                if _status.get('state')=='complete' and _last.options['action']=='PROBE':
                    q = _status.get('recommendation')
                    if q:
                        label=dict((k,v) for k,v,_ in _modes)[q['mode']]
                        job.label(text=f"{label} · {q['samples']} 采样")
                        job.label(text=f"试算 {q['seconds']:.2f} 秒 · 误差 {q['mean']:.2f}")
                        job.operator("rra.apply_recommendation",icon='CHECKMARK')
                    else:
                        job.label(text="无达标方案，建议提高采样")
                if _last.options['action']=='HYBRID' and _status.get('state')=='complete':
                    job.label(text=f"缓存命中 {_status.get('hits',0)} 帧 · 代理 {_status.get('proxies',0)} 个")
                if _status.get('cleanup'):
                    job.label(text="临时目录未清空，请检查 _temp",icon='ERROR')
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
        box.prop(p,'mode', text="")
        if p.mode != 'NATIVE':
            box.prop(p,'sharp',slider=True)
            box.prop(p,'guard')
        target, inside = sizes(s)
        box.label(text=f"{inside[0]} × {inside[1]}   →   {target[0]} × {target[1]}")
        box.label(text="PNG · 8 位 · "+("RGBA" if p.mode=='NATIVE' else "RGB · 仅不透明画面"))
        options=layout.column(align=True)
        options.prop(p,'stability')
        if p.stability:
            options.prop(p,'strength',slider=True)
            if s.frame_step!=1:
                options.label(text="步长不为 1，不混合历史帧",icon='INFO')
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
        row.operator("rra.render",text="当前帧",icon='RENDER_STILL').animation=False
        row.operator("rra.render",text="动画",icon='RENDER_ANIMATION').animation=True
        layout.label(text="使用副本，模拟请先烘焙", icon='INFO')
        extras = layout.box()
        extras.prop(p,'advanced',icon='TRIA_DOWN' if p.advanced else 'TRIA_RIGHT',emboss=False)
        if p.advanced:
            extras.prop(p,'tolerance')
            extras.label(text="当前帧 · 最多渲染 5 组")
            extras.operator("rra.render",text="试算并推荐",icon='VIEWZOOM').action='PROBE'
        if not bpy.data.filepath and p.path.startswith('//'):
            layout.label(text="请先保存或选绝对路径", icon='ERROR')
        if p.mode != 'NATIVE' and s.render.film_transparent:
            layout.label(text="透明胶片请用原生模式", icon='ERROR')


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
    layout.prop(p,'stability')
    if p.stability:
        layout.prop(p,'strength',slider=True)
    first,last,step=frames(s,True)
    layout.label(text=("预览" if s.use_preview_range else "范围")+f"   {first} – {last}   ·   步长 {step}")
    row=layout.row(align=True)
    row.scale_y=1.4
    row.enabled=bool(p.subject) or p.split_source=='SELECTION'
    for label,anim in [('混合单帧',False),('混合动画',True)]:
        button=row.operator("rra.render",text=label)
        button.action='HYBRID'
        button.animation=anim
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
    del bpy.types.Scene.rra
    for cls in reversed(_classes):
        bpy.utils.unregister_class(cls)
