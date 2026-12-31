# SPDX-License-Identifier: GPL-3.0-or-later
"""Blender 5.1, isolated factory Cube, installed extension. Pass -- <new directory>."""
from itertools import product
from pathlib import Path
from types import SimpleNamespace
import sys
import time

import bpy
import bl_ext.user_default.rra_render as addon

base = Path(sys.argv[-1]).resolve()
base.mkdir()
s = bpy.context.scene
p, r = s.rra, s.render
r.engine = 'BLENDER_EEVEE'
r.resolution_x, r.resolution_y, r.resolution_percentage = 320, 180, 100
r.film_transparent = r.use_motion_blur = r.use_compositing = False
s.frame_start, s.frame_end, s.frame_step = 1, 5, 1
s.frame_set(1)
p.path = str(base)
p.advanced, p.tolerance, p.ee_samples, p.mode = True, 30, 4, 'BALANCED'
hero = bpy.data.objects['Cube']
group = bpy.data.collections.new('Pilot')
s.collection.children.link(group)
group.objects.link(hero)
p.subject = group
bpy.ops.mesh.primitive_plane_add(size=12, location=(0, 0, -1.1))
floor = bpy.context.object
bpy.context.view_layer.update()


class Layout:
    def __init__(self):
        self.ops = {}
        self.labels = []

    def branch(self, **kwargs):
        return self

    box = row = column = split = branch

    def prop(self, *args, **kwargs):
        pass

    def label(self, text, **kwargs):
        self.labels.append(text)

    def operator(self, name, **kwargs):
        op = SimpleNamespace()
        self.ops[kwargs.get('text', name)] = op
        return op


def draw():
    results = []
    for panel in (addon.RRA_PT_panel, addon.RRA_PT_sidebar):
        ui = Layout()
        panel.draw(SimpleNamespace(layout=ui), bpy.context)
        results.append(vars(ui))
    assert results[0] == results[1]
    return ui


def denied(callback):
    try:
        callback()
    except (RuntimeError, ValueError) as exc:
        print('Expected refusal:', exc)
    else:
        raise AssertionError('Expected refusal')
    assert addon._active is None


def launch(label):
    fields = vars(draw().ops[label])
    assert bpy.ops.rra.render(**fields) == {'FINISHED'}
    task = addon._active
    deadline = time.monotonic()+120
    while addon._active:
        if time.monotonic() > deadline:
            bpy.ops.rra.cancel()
            raise TimeoutError(task.root)
        addon.poll_job()
        time.sleep(.02)
    assert addon._status['state'] == 'complete', (task.run, addon._status)
    assert not task.scratch.exists()
    return task


props = bpy.ops.rra.render.get_rna_type().properties
for prop in ('action', 'animation', 'resume'):
    assert props[prop].is_skip_save, prop
cases = [('SINGLE','FSR1','当前帧','RENDER',False),
         ('SINGLE','FSR1','动画','RENDER',True),
         ('SINGLE','FSR1','试算并推荐','PROBE',False),
         ('HYBRID','FSR1','混合单帧','HYBRID',False),
         ('HYBRID','FSR1','混合动画','HYBRID',True),
         ('SINGLE','FSR41','渲染时序动画','RENDER',True)]
buttons = []
for workflow, upscaler, label, action, animation in cases:
    p.workflow, p.upscaler = workflow, upscaler
    fields = vars(draw().ops[label])
    assert fields == dict(action=action, animation=animation, resume=False)
    buttons.append(fields)
for previous, case in product(buttons, cases):
    p.workflow, p.upscaler, label, action, animation = case
    current = previous | vars(draw().ops[label])
    planned = addon.plan(s, current['animation'], current['action'])
    assert (planned['action'], planned['animation'], current['resume']) == (action, animation, False)
print('36 button pairs, both panels, SKIP_SAVE verified')

p.workflow, p.upscaler = 'HYBRID','FSR1'
groups = addon.split(s, p, [])
def check(anim=False):
    return addon.visibility(s, groups, anim)

assert not any(check().values())
hero.hide_render = True
denied(check)
denied(lambda: bpy.ops.rra.render(action='HYBRID', animation=True))
assert not list(base.glob('RRA_*'))
hero.keyframe_insert('hide_render', frame=1)
hero.hide_render = False
hero.keyframe_insert('hide_render', frame=3)
s.frame_set(1)
assert hero.name in check(True)['subjects']
denied(check)
hero.animation_data_clear()
hero.hide_render = False
group.hide_render = True
assert not check()['subjects']  # a second path to the object remains visible
for col in list(hero.users_collection):
    if col != group:
        col.objects.unlink(hero)
denied(check)
group.hide_render = False
branch = bpy.context.view_layer.layer_collection.children[group.name]
branch.exclude = True
denied(check)
branch.exclude = False
floor.hide_render = True
denied(check)
floor.hide_render = False
assert not any(check().values())
print('visibility: object, keyframes, collection, multiple paths, exclusion, environment')

p.workflow, p.retain, p.parallel = 'SINGLE', True, True
assert bpy.ops.wm.save_as_mainfile(filepath=str(base/'test.blend')) == {'FINISHED'}
animation = launch('动画')
resume_label = '校验并续渲 / 修复坏帧'
assert vars(draw().ops[resume_label]) == dict(action='RENDER', animation=True, resume=True)
p.workflow = 'HYBRID'
assert not draw().enabled
assert vars(draw().ops[resume_label]) == dict(action='HYBRID', animation=True, resume=True)
p.workflow, p.upscaler = 'SINGLE', 'FSR41'
assert not draw().enabled
p.upscaler = 'FSR1'
probe = launch('试算并推荐')
assert addon.recommendation_current(s)
assert 'rra.apply_recommendation' in draw().ops
saved = (p.mode, p.ee_samples)
camera = s.camera
other = camera.copy()
s.collection.objects.link(other)
s.camera = other
assert not addon.recommendation_current(s)
denied(bpy.ops.rra.apply_recommendation)
s.camera = camera
p.mode = 'FAST'
assert not addon.recommendation_current(s)
p.mode = saved[0]
p.workflow = 'HYBRID'
assert 'rra.apply_recommendation' not in draw().ops
denied(bpy.ops.rra.apply_recommendation)
p.workflow, p.upscaler = 'SINGLE', 'FSR41'
denied(bpy.ops.rra.apply_recommendation)
p.upscaler = 'FSR1'
assert (p.mode, p.ee_samples) == saved
assert addon.recommendation_current(s)
still = launch('当前帧')
assert still.options['action'] == 'RENDER' and not still.options['animation']
assert not p.resume_path and draw().enabled
assert '上次 · '+animation.root.name in draw().labels
p.cycles_samples += 1
p.keep_layers = True
p.tolerance -= 1
p.strength = .6
p.rt = '4'
p.ee_samples += 1
denied(lambda: bpy.ops.rra.render(animation=True, resume=True))
p.ee_samples -= 1
retry = launch(resume_label)
assert retry.root == animation.root and addon._status['skipped'] == 5
assert not (retry.run/'frames.csv').exists()
assert bpy.ops.wm.save_as_mainfile(filepath=str(base/'other.blend')) == {'FINISHED'}
assert not draw().enabled
denied(lambda: bpy.ops.rra.render(animation=True, resume=True))
print('RRA_OPERATION_FLOW_PASS')
