# SPDX-License-Identifier: GPL-3.0-or-later
"""Run on the factory cube in an isolated Blender, with a new scratch directory."""
import math
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace

import bpy
import numpy as np

sys.dont_write_bytecode = True
if len(sys.argv) >= 3 and Path(sys.argv[-2]).is_dir() and (Path(sys.argv[-2])/'temporal_input.py').is_file():
    sys.path.insert(0, sys.argv[-2])
    import advanced
    import temporal_input as ti
else:
    from bl_ext.user_default.rra_render import advanced, temporal_input as ti


def centroid(color):
    red = color[:, :, 0]
    h, w = red.shape
    return np.array([np.dot(red.sum(axis=0), np.arange(w)+.5),
                     np.dot(red.sum(axis=1), np.arange(h)+.5)]) / float(red.sum())


def check_shape(data, shape):
    assert data.shape == shape and data.dtype == np.float32
    assert data.flags.c_contiguous and np.isfinite(data).all()


def rejected(fn):
    try:
        fn()
    except ValueError:
        return
    raise AssertionError('unsupported input was accepted')


s = bpy.context.scene
r = s.render
r.engine = 'BLENDER_EEVEE'
r.use_motion_blur = r.film_transparent = r.use_compositing = False
s.eevee.taa_render_samples = 8
s.world.node_tree.nodes.get('Background').inputs[0].default_value = (0,0,0,1)
obj = bpy.data.objects['Cube']
obj.scale = (.57,.41,1)
obj.rotation_euler.z = .157
for frame, x, y in [(1,-.09,-.045),(2,0,0),(3,.09,.045)]:
    obj.location = (x,y,0)
    obj.keyframe_insert('location',frame=frame)
mat = bpy.data.materials.new('RRA temporal test')
tree = mat.node_tree
emit = tree.nodes.new('ShaderNodeEmission')
emit.inputs[0].default_value = (1.75,.5,.2,1)
tree.links.new(emit.outputs[0], next(n for n in tree.nodes if n.type=='OUTPUT_MATERIAL').inputs[0])
obj.data.materials.clear()
obj.data.materials.append(mat)
cam = s.camera
cam.location = (0,0,6)
cam.rotation_euler = (0,0,0)
cam.data.lens = 50
cam.data.sensor_width = 36
cam.data.sensor_fit = 'HORIZONTAL'
cam.data.clip_start, cam.data.clip_end = .1,100
cam.data.shift_x, cam.data.shift_y = .017,-.009
cam2 = cam.copy()
cam2.data = cam.data.copy()
cam2.data.clip_start,cam2.data.clip_end = .3,55
s.collection.objects.link(cam2)
s.timeline_markers.new('A',frame=1).camera = cam
s.timeline_markers.new('B',frame=4).camera = cam2
s.timeline_markers.new('Cut',frame=5).camera = cam2
s.frame_set(1)

with tempfile.TemporaryDirectory() as tmp:
    scratch = Path(tmp)
    s.use_preview_range=True
    s.frame_preview_start,s.frame_preview_end=1,12
    job = dict(internal=[320,180], range=[1,12,1])
    r.film_transparent = True
    rejected(lambda: ti.Capture(s,job,scratch,advanced))
    r.film_transparent = False
    capture = ti.Capture(s,job,scratch,advanced)
    assert not s.use_preview_range and (s.frame_start,s.frame_end,s.frame_step)==(1,12,1)
    rejected(lambda: capture.capture(1,.6,.2))
    for frame, event, jx, jy in [(1,'first',.1,-.2),(2,'continue',-.3,.1),
                                 (3,'continue',.2,.25),(4,'camera',.2,-.3),
                                 (5,'camera',-.2,-.25),(8,'gap',.18,.1)]:
        original = [(o.data.shift_x,o.data.shift_y) for o in (cam,cam2)]
        color, depth, motion = capture.capture(frame,jx,jy)
        assert [(o.data.shift_x,o.data.shift_y) for o in (cam,cam2)] == original
        assert not list(scratch.iterdir())
        check_shape(color,(180,320,4))
        check_shape(depth,(180,320))
        check_shape(motion,(180,320,2))
        assert (0 <= depth).all() and (depth <= 1).all()
        assert abs(depth[0,0]-1) < 1e-6 and np.all(color[:,:,3]==1)
        assert abs(float(color[90,160,0])-1.75) < .01
        expected = (1-capture.near/5)*capture.far/(capture.far-capture.near)
        assert np.allclose((capture.near,capture.far),(.1,100) if frame<4 else (.3,55))
        assert abs(float(depth[90,160])-expected) < 2e-6
        fov = 2 * math.atan((36*180/320) / (2*50))
        assert abs(capture.fov_y-fov) < 1e-5
        assert np.allclose(capture.jitter,(jx,jy),atol=.00005)
        assert capture.event==event and capture.reset==(event!='continue')
        assert capture.camera == (cam if frame<4 else cam2).name
        center = centroid(color)
        print('CAPTURE',frame,event,capture.camera,capture.jitter,center.tolist(),
              motion[90,160].tolist(),float(depth[90,160]),flush=True)
        if frame in (2,3):
            assert np.allclose(motion[90,160],(-8,4),atol=.03)
            assert np.allclose(last-(center-capture.jitter),(-8,4),atol=.06)
        last = center-capture.jitter
    # A static surface must have no motion from camera jitter itself.
    x0 = centroid(capture.capture(9,-.3,.25)[0])
    color,depth,motion = capture.capture(10,.3,-.25)
    assert np.allclose(motion[90,160],0,atol=.002)
    assert np.allclose(centroid(color)-x0,(.6,-.5),atol=.06)
    # A camera moving right and up makes a stationary subject slide left
    # and down. Its back-vector must point right and up without jitter.
    for f, x, y in [(10,0,0),(11,.09,.045),(12,.18,.09)]:
        cam2.location=(x,y,6)
        cam2.keyframe_insert('location',frame=f)
    previous = centroid(capture.capture(10,-.21,.14)[0])-capture.jitter
    color,depth,motion = capture.capture(11,.33,-.12)
    measured = previous-(centroid(color)-capture.jitter)
    print('PAN',measured.tolist(),motion[90,160].tolist(),flush=True)
    assert np.allclose(motion[90,160],(8,-4),atol=.03)
    assert np.allclose(measured,(8,-4),atol=.06)
    cam2.animation_data_clear()
    cam2.location=(0,0,6)
    # Validate the projection conversion across aspect ratios and fit modes.
    for fit,aspect,w,h in [('VERTICAL',(1,1),211,307),('AUTO',(1,1.4),221,293),
                            ('HORIZONTAL',(1.1,1),331,177),('AUTO',(1,1),321,181)]:
        cam2.data.sensor_fit = fit
        r.pixel_aspect_x,r.pixel_aspect_y = aspect
        r.use_compositing = False
        c = ti.Capture(s,dict(internal=[w,h]),scratch,advanced)
        a = centroid(c.capture(10,.33,-.29)[0])
        b = centroid(c.capture(11,-.33,.29)[0])
        assert np.allclose(c.jitter,(-.33,.29),atol=.00005)
        print('ASPECT',fit,w,h,aspect,(b-a).tolist(),flush=True)
        assert np.allclose(b-a,(-.66,.58),atol=.1)
    cam2.data.type='ORTHO'
    rejected(lambda: c.capture(12,.1,.2))
    cam2.data.type='PERSP'
    cam2.data.dof.use_dof=True
    rejected(lambda: c.capture(12,.1,.2))
    cam2.data.dof.use_dof=False
    before=(cam2.data.shift_x,cam2.data.shift_y)
    def fail(scene,path):
        path.write_bytes(b'partial test output')
        raise RuntimeError('test error')
    c.tools=SimpleNamespace(render=fail)
    try:
        c.capture(12,.13,.14)
    except RuntimeError as exc:
        assert str(exc)=='test error'
    else:
        raise AssertionError('error was suppressed')
    assert not list(scratch.iterdir()) and before==(cam2.data.shift_x,cam2.data.shift_y)

print('RRA_TEMPORAL_INPUT_PASS')
