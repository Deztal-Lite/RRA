"""Verify remapped external textures, real alpha and preview range."""
import bpy, sys, time, importlib, tempfile
from pathlib import Path
import numpy as np

addon=importlib.import_module('bl_ext.user_default.rra_render')
root=Path(tempfile.mkdtemp(dir=sys.argv[-1]))
s=bpy.context.scene
r=s.render
r.engine='BLENDER_EEVEE'
s.rra.ee_samples=4
r.resolution_x=320
r.resolution_y=180
r.resolution_percentage=100
r.film_transparent=True
s.view_settings.view_transform='Standard'
r.image_settings.media_type='VIDEO'
bpy.ops.wm.save_as_mainfile(filepath=str(root/'test.blend'))
img=bpy.data.images.new("test",width=4,height=4)
img.pixels[:]=[0,1,0,1]*16
img.filepath_raw=str(root/'texture.png')
img.file_format='PNG'
img.save()
img=bpy.data.images.load(str(root/'texture.png'),check_existing=False)
img.filepath='//texture.png'
obj=bpy.data.objects["Cube"]
mat=bpy.data.materials.new("emissionTest")
mat.use_nodes=True
obj.data.materials.clear()
obj.data.materials.append(mat)
tree=mat.node_tree
tree.nodes.clear()
tex=tree.nodes.new('ShaderNodeTexImage')
tex.image=img
em=tree.nodes.new('ShaderNodeEmission')
dest=tree.nodes.new('ShaderNodeOutputMaterial')
tree.links.new(tex.outputs[0],em.inputs[0])
tree.links.new(em.outputs[0],dest.inputs[0])
s.use_preview_range=True
s.frame_preview_start=4
s.frame_preview_end=6
s.frame_step=2
s.rra.path="//out/"
s.rra.mode="NATIVE"
assert bpy.ops.rra.render(animation=True)=={'FINISHED'}
t=addon._active
stop=time.monotonic()+60
while addon._active and time.monotonic()<stop:
    addon.poll_job()
    time.sleep(.05)
print(t.root,addon._status)
assert addon._status['state']=='complete'
assert t.root.parent==root/'out'
assert img.filepath=='//texture.png' and r.image_settings.media_type=='VIDEO'
assert sorted(f.name for f in t.root.glob('frame_*.png'))==['frame_000004.png','frame_000006.png']
im=bpy.data.images.load(str(t.root/'frame_000004.png'))
pixels=np.array(im.pixels[:]).reshape(180,320,4)
print('VALUES',pixels[90,160],pixels[0,0])
assert pixels[0,0,3]==0 and pixels[90,160,3]==1 and pixels[90,160,1]>.3
assert pixels[90,160,1]>pixels[90,160,0]*2
print("RRA_ASSETS_PASS")


