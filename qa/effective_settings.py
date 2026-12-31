# SPDX-License-Identifier: GPL-3.0-or-later
"""Resume compatibility matrix in an isolated Blender factory scene."""
import tempfile
from pathlib import Path
import bpy
import bl_ext.user_default.rra_render as addon

s = bpy.context.scene
p, r, cp = s.rra, s.render, addon.checkpoint
r.engine = 'BLENDER_EEVEE'
r.film_transparent = r.use_motion_blur = r.use_compositing = False
p.mode = 'BALANCED'
base = dict(addon.plan(s, True), checkpoint=True)
count = 0


def exercise(original, accepted, rejected):
    global count
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        cp.save(folder/'job.json', original)
        snapshot = folder/'snapshot.blend'
        snapshot.write_bytes(b'fixture')
        cp.seal(folder, 'fixture', bpy.app.version_string)

        def verify(opts):
            cp.verify(folder, 'fixture', bpy.app.version_string, opts)

        def deny(opts):
            try:
                verify(opts)
            except ValueError:
                return
            raise AssertionError('unexpectedly accepted ' + str(opts))

        verify(original)
        for key, value in accepted.items():
            assert original.get(key) != value, key
            verify(dict(original, **{key:value}))
        reject = dict(rejected, target=[640,480], range=[7,8,1], future_control=True)
        for key, value in reject.items():
            assert original.get(key) != value, key
            deny(dict(original, **{key:value}))
        snapshot.write_bytes(b'new')
        deny(original)
        snapshot.write_bytes(b'fixture')
        cp.save(folder/'job.json', dict(original, tolerance=7.))
        deny(original)
        count += len(accepted)+len(reject)+3


exercise(base, dict(cycles_samples=64,hip=False,subject='Unused',strength=.6,keep_layers=True,
                    proxy=False,rt='4',tolerance=11,transfer='PNG'),
         dict(sharp=.1,patch=True,stability=True,ee_samples=6,guard=False,tune=True))
exercise(dict(base,mode='NATIVE',engine='CYCLES'),dict(ee_samples=10,tune=True,patch=True,sharp=.6),
         dict(cycles_samples=3,adaptive=False,threshold=.1,hip=False,mode='QUALITY'))
exercise(dict(base,patch=True,subject='main',stability=True,tune=True),
         dict(contacts=True,cycles_samples=10),
         dict(subject='other',rt='4',gi='4',temporal_mode='LIGHT',strength=.6))
hybrid = dict(base,action='HYBRID',subject='Group',layers={'subjects':['Cube']})
exercise(hybrid,dict(patch=True,parallel=True),
         dict(keep_layers=True,contacts=True,subject='Changed',layers={},ee_samples=3,cycles_samples=9))
p.upscaler = 'FSR41'
dx = dict(addon.plan(s,True),checkpoint=True)
exercise(dx,dict(budget=32,cycles_samples=3,tolerance=10,keep_layers=True,strength=.6,subject='Other',
                 auto_budget=False,fast_exr=False,fast_rgba=False),
         dict(ee_samples=3,sharp=.01,upscaler='FSR31',temporal_quality='AA'))
print('RRA_EFFECTIVE_SETTINGS_PASS',count)
