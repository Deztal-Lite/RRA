# SPDX-License-Identifier: GPL-3.0-or-later
"""Check actual Blender node bypass, muted links and FSR output in an isolated profile."""
from pathlib import Path
import sys
import time

import bpy
import numpy as np
import bl_ext.user_default.rra_render as addon
from bl_ext.user_default.rra_render import composite

base = Path(sys.argv[-1]).resolve()
base.mkdir()
scene = bpy.context.scene
r, p = scene.render, scene.rra
r.engine, r.use_compositing = 'BLENDER_EEVEE', True
r.resolution_x, r.resolution_y, r.resolution_percentage = 256, 144, 100
p.path, p.mode, p.ee_samples = str(base), 'QUALITY', 4
tree = bpy.data.node_groups.new('Bypass test', 'CompositorNodeTree')
scene.compositing_node_group = tree
tree.interface.new_socket(name='Image', in_out='OUTPUT', socket_type='NodeSocketColor')
source = tree.nodes.new('CompositorNodeRLayers')
source.scene = scene
dest = tree.nodes.new('NodeGroupOutput').inputs[0]
color = source.outputs['Image']
tree.links.new(color, dest)


def render(label):
    assert bpy.ops.rra.render(action='RENDER', animation=False) == {'FINISHED'}
    task = addon._active
    deadline = time.monotonic()+120
    while addon._active:
        if time.monotonic() > deadline:
            bpy.ops.rra.cancel()
            raise TimeoutError(task.root)
        addon.poll_job()
        time.sleep(.02)
    assert addon._status['state'] == 'complete', (task.run, addon._status)
    assert not task.scratch.exists() and addon._status['passes'] == ['Image']
    path, = task.root.glob('frame_*.png')
    image = bpy.data.images.load(str(path), check_existing=False)
    try:
        pixels = np.array(image.pixels[:], dtype=np.float32)
        assert np.ptp(pixels[::4]) > .02
        print('ENCODED', label, path, flush=True)
        return pixels
    finally:
        bpy.data.images.remove(image)


reference = render('direct')
bypass = tree.nodes.new('CompositorNodeSetAlpha')
bypass.name = 'Bypass'
bypass.inputs['Alpha'].default_value = 0.
tree.links.new(color, bypass.inputs['Image'])
tree.links.new(bypass.outputs[0], dest)
bypass.mute = True
muted = render('only muted processing node')
assert np.array_equal(reference, muted), np.max(abs(reference-muted))

mix = tree.nodes.new('ShaderNodeMix')
mix.data_type = 'RGBA'
mix.name = 'Branch'
mix.inputs[0].default_value = .5
mix.inputs[7].default_value = (1., 0., 0., 1.)
tree.links.new(bypass.outputs[0], mix.inputs[6])
tree.links.new(mix.outputs[2], dest)
expected = render('two branches without second link')
edge = tree.links.new(color, mix.inputs[7])
edge.is_muted = True
assert edge.is_muted
actual = render('two branches with muted second link')
assert np.array_equal(expected, actual), np.max(abs(expected-actual))
assert not np.array_equal(reference, actual)
assert scene.compositing_node_group == tree and bypass.mute and edge.is_muted
# Exercise the copy directly in the disposable fixture as well.
post, _, _ = composite.prepare(scene, addon.plan(scene, False), base)
out = post.compositing_node_group
node = out.nodes['Bypass']
assert node.mute and node.inputs['Image'].links[0].from_node.type == 'IMAGE'
assert out.nodes['Branch'].inputs[7].links[0].is_muted
print('RRA_MUTED_COMPOSITE_PASS')
