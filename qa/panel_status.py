# SPDX-License-Identifier: GPL-3.0-or-later
"""Exercise both panel surfaces with real Blender settings and a recording layout."""
from pathlib import Path
from types import SimpleNamespace
import bpy
import bl_ext.user_default.rra_render as addon


class Recording:
    def __init__(self):
        self.props, self.labels, self.ops = [], [], []

    def branch(self, **kwargs):
        return self

    column = row = box = branch

    def prop(self, data, field, **kwargs):
        assert hasattr(data, field), field
        self.props.append(field)

    def operator(self, name, **kwargs):
        obj = SimpleNamespace(name=name, **kwargs)
        self.ops.append(obj)
        return obj

    def label(self, text, **kwargs):
        self.labels.append(text)

    def progress(self, factor, text):
        assert 0 <= factor <= 1
        self.labels.append(text)


def draw():
    panel = SimpleNamespace(layout=Recording())
    addon.RRA_PT_panel.draw(panel, bpy.context)
    side = SimpleNamespace(layout=Recording())
    addon.RRA_PT_sidebar.draw(side, bpy.context)
    assert vars(panel.layout) == vars(side.layout)
    return panel.layout


s = bpy.context.scene
p = s.rra
s.render.engine = 'BLENDER_EEVEE'
s.render.use_compositing = s.render.film_transparent = False
p.resources = True
p.mode = 'BALANCED'
assert p.transfer == 'AUTO' and 'transfer' in draw().props
assert p.upscaler=='FSR1' and 'upscaler' in draw().props
for engine in ('AUTO','FSR31','FSR41'):
    p.upscaler=engine
    fields=draw().props
    assert 'temporal_quality' in fields and 'fast_exr' in fields
    assert not any(x in fields for x in ('mode','guard','transfer','patch','parallel','stability'))
p.upscaler='FSR1'
assert p.fast_exr and 'fast_exr' not in draw().props
assert p.fast_rgba and 'fast_rgba' not in draw().props
s.render.film_transparent = True
assert 'fast_exr' in draw().props and 'transfer' not in draw().props
assert 'fast_rgba' in draw().props
p.compact = True
assert 'fast_exr' not in draw().props and 'fast_rgba' not in draw().props
p.compact = s.render.film_transparent = False
for key in ('compact', 'stability', 'patch'):
    setattr(p, key, True)
    assert 'transfer' not in draw().props
    setattr(p, key, False)
for engine, workflow, transparent, mode in (
        ('CYCLES', 'SINGLE', False, 'BALANCED'),
        ('BLENDER_EEVEE', 'HYBRID', False, 'BALANCED'),
        ('BLENDER_EEVEE', 'SINGLE', True, 'BALANCED'),
        ('BLENDER_EEVEE', 'SINGLE', False, 'NATIVE')):
    s.render.engine, p.workflow, s.render.film_transparent, p.mode = engine, workflow, transparent, mode
    assert 'transfer' not in draw().props
p.mode = 'BALANCED'
assert not p.restore_history and 'restore_history' not in draw().props
p.stability = p.retain = True
for workflow in ('SINGLE','HYBRID'):
    p.workflow = workflow
    assert 'restore_history' in draw().props
    s.frame_step = 2
    assert 'restore_history' not in draw().props
    s.frame_step = 1
p.workflow = 'SINGLE'
p.restore_history = True
assert any('运动模式' in x for x in draw().labels)
s.render.film_transparent = True
assert not any('运动模式' in x for x in draw().labels)
assert any('已校验的前一帧' in x for x in draw().labels)
s.render.film_transparent = False
p.patch = True
assert any('预热两帧' in x for x in draw().labels)
p.patch = p.stability = p.retain = False
task = SimpleNamespace(root=Path('example'), resume=True, options={'total': 8, 'action': 'RENDER', 'checkpoint': True})
addon._last = task
try:
    addon._status = dict(state='complete', shadow_warnings=17, completed=8, wall=23,
                         skipped=6, history_segments=2, warmup_frames=1,rgba_frames=2)
    status = draw()
    assert any('恢复历史 2 段' in x and '额外渲染 1 帧' in x for x in status.labels)
    assert any('快速保存 RGBA' in x for x in status.labels)
    assert any('阴影缓冲不足' in x and '17' in x for x in status.labels)
    assert any(getattr(x, 'logs', False) for x in status.ops)
    addon._status=dict(state='complete',temporal='sdk',temporal_dx12=True,fsr_device='QA',
                       fsr_version='3.1.6',fsr_fallback=True,completed=8)
    status=draw()
    assert any('3.1.6' in x for x in status.labels) and not any('轻量稳定' in x for x in status.labels)
    addon._status = dict(state='failed', error='测试异常', log_unreadable=True)
    status = draw()
    assert any('测试异常' in x for x in status.labels)
    assert any('日志读取不全' in x for x in status.labels)
    assert not any('阴影缓冲不足' in x for x in status.labels)
    addon._active = task
    addon._status = dict(state='rendering', completed=4, samples=16, shadow_warnings=1)
    status = draw()
    assert any('4 / 8' in x for x in status.labels)
    assert any(op.name == 'rra.cancel' for op in status.ops)
    assert 'transfer' not in status.props
finally:
    addon._last = addon._active = None
    addon._status = {}
print('RRA_PANEL_STATUS_PASS')
