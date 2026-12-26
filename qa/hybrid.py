# SPDX-License-Identifier: GPL-3.0-or-later
"""Exercise actual screen coverage, shader fallback, cache and interrupted jobs."""
from pathlib import Path

fixture=Path(__file__).with_name('p1.py')
exec(compile(fixture.read_text(encoding='utf8').split('hy=run("HYBRID")')[0],str(fixture),'exec'))

p.keep_layers=True
p.contacts=True
p.cache_env=True
p.stability=True
p.tune=True
p.ee_samples=16
p.bind_rig=True
p.mode='BALANCED'
p.proxy=True

# Provide only a toon output. Its diffuse input should be used for the Cycles proxy.
m=hero.active_material
tree=m.node_tree
tree.nodes.clear()
d=tree.nodes.new('ShaderNodeBsdfDiffuse')
d.inputs['Color'].default_value=(.9,.06,.015,1)
convert=tree.nodes.new('ShaderNodeShaderToRGB')
emission=tree.nodes.new('ShaderNodeEmission')
out=tree.nodes.new('ShaderNodeOutputMaterial')
for a,b in [(d,convert),(convert,emission),(emission,out)]:
    tree.links.new(a.outputs[0],b.inputs[0])
# Add an alpha-blended foreground strip spanning subject and background.
veil=bpy.data.collections.new("Sheer")
s.collection.children.link(veil)
bpy.ops.mesh.primitive_plane_add(size=1,location=(-.86,-1.25,.12),rotation=(1.57079633,0,0))
strip=bpy.context.object
strip.scale=(.54,1.20,1)
veil.objects.link(strip)
material(strip,(.03,.55,.95),0,.4)
strip.active_material.node_tree.nodes.get("Principled BSDF").inputs['Alpha'].default_value=.5
strip.active_material.surface_render_method='BLENDED'
p.foreground=veil
# Select by parent, without touching collection links.
rig=bpy.data.objects.new("Driver",None)
s.collection.objects.link(rig)
hero.parent=rig
p.split_source='SELECTION'
bpy.ops.object.select_all(action='DESELECT')
rig.select_set(True)
bpy.context.view_layer.objects.active=rig
s.frame_end=6
for f,y in [(1,-10),(4,-10),(5,-9),(6,-9)]:
    s.camera.location.y=y
    s.camera.keyframe_insert(data_path="location",frame=f)
s.frame_set(1)
nodes_before=len(tree.nodes)
folders={}
def take(key):
    path=run('HYBRID',True)
    folders[key]=path
    rows=list(csv.DictReader((path/'frames.csv').open()))
    print(key,[(m['frame'],m['cache'],m['contact_percent'],m['fractional_alpha_percent']) for m in rows])
    return path,rows

folder,rows=take('cached')
assert len(rows)==6
assert len(list(folder.glob('frame*.png')))==6
assert [q['cache'] for q in rows]==['cold','hit','cut','changed','changed','hit']
assert rows[2]['history']=='camera'
assert all(float(row['contact_percent'])>0 for row in rows if row['cache']!='hit')
report=json.loads((folder/'layers.json').read_text(encoding='utf8'))
assert report['subjects']==[hero.name] and report['foreground']==[strip.name]
assert any(item['cycles']=='proxy_surface' for item in report['materials'])
assert not any(item['dither'] for item in report['materials'])
assert report['environment_size']==[427,240]
assert len(tree.nodes)==nodes_before and strip.active_material.surface_render_method=='BLENDED'
assert not list(folder.glob('_temp*'))
src=load(folder/'layers'/'subject_000001.exr')
print('ALPHA',src[175,195:235:3,3],src[175,370,3])
assert src[175,370,3]<.1
assert abs(float(src[175,215,3])-.5)<.05
assert np.count_nonzero((src[:,:,3]>.15)&(src[:,:,3]<.85))>1500
assert np.max(np.abs(src-load(folder/'layers'/'subject_000004.exr')))>0.5
p.cache_env=False
uncached,check=take('uncached')
assert all(q['cache']=='off' for q in check)
for i in (2,6):
    im1=load(folder/f'frame_{i:06d}.png')
    im2=load(uncached/f'frame_{i:06d}.png')
    mae=255*float(np.abs(im1-im2).mean())
    print('CACHE_DIFF',i,mae)
    assert mae<.5
p.cache_env=True
s.use_preview_range=True
s.frame_preview_start=2
s.frame_preview_end=6
s.frame_step=2
p.keep_layers=False
p.contacts=False
p.mode='NATIVE'
s.render.engine='CYCLES'
stepped,check=take('step')
assert [q['frame'] for q in check]==['2','4','6']
assert all(q['cache']!='hit' for q in check)
assert not (stepped/'layers').exists()
s.use_preview_range=False
s.frame_end=80
s.frame_step=1
assert bpy.ops.rra.render(action='HYBRID',animation=True)=={'FINISHED'}
task=x._active
limit=time.monotonic()+80
while x._active and time.monotonic()<limit:
    x.poll_job()
    if x._status.get('completed',0)>=1:
        bpy.ops.rra.cancel()
        break
    time.sleep(.03)
assert x._status['state']=='cancelled' and not task.scratch.exists()
assert task.process.poll() is not None and (task.root/'frame_000001.png').is_file()
assert len(list(task.root.glob('frame*.png')))==x._status['completed']
print('RRA_HYBRID_PASS',flush=True)
