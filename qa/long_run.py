# SPDX-License-Identifier: GPL-3.0-or-later
"""Load examples/Motion.blend in isolated Blender. Never save the original."""
import bpy, sys, time, ctypes as ct, csv, math, json, shutil
from pathlib import Path
import bl_ext.user_default.rra_render as addon

class Item(ct.Structure):
    _fields_ = [('name',ct.c_wchar_p),('status',ct.c_ulong),('value',ct.c_longlong)]

class VRAM:
    """Windows PDH. Sum dedicated bytes only for the private worker PID."""
    def __init__(self):
        self.api = ct.WinDLL('pdh')
        self.query = ct.c_void_p()
        self.counter = ct.c_void_p()
        assert not self.api.PdhOpenQueryW(None,0,ct.byref(self.query))
        assert not self.api.PdhAddEnglishCounterW(self.query,
                    r'\GPU Process Memory(*)\Dedicated Usage',0,ct.byref(self.counter))

    def sample(self, pid):
        if self.api.PdhCollectQueryData(self.query):
            return 0
        size, count = ct.c_ulong(), ct.c_ulong()
        get = self.api.PdhGetFormattedCounterArrayW
        args = (self.counter,0x400,ct.byref(size),ct.byref(count))
        get(*args,None)
        if not size.value:
            return 0
        data = ct.create_string_buffer(size.value)
        if get(*args,data):
            return 0
        items = (Item*count.value).from_buffer(data)
        return sum(i.value for i in items if i.status in (0,1) and i.name.startswith(f'pid_{pid}_'))

    def close(self):
        self.api.PdhCloseQuery(self.query)


def details(s):
    # Repeat the original camera and rig, with separately animated lighting.
    for action in bpy.data.actions:
        for layer in action.layers:
            for strip in layer.strips:
                for bag in strip.channelbags:
                    for fc in bag.fcurves:
                        if not any(m.type=='CYCLES' for m in fc.modifiers):
                            fc.modifiers.new('CYCLES')
    for i in range(3):
        lamp = bpy.data.lights.new('Moving rim','POINT')
        lamp.color = [(1,.14,.035),(.04,.68,1),(.58,.26,1)][i]
        lamp.shadow_soft_size = .18
        obj = bpy.data.objects.new('Moving rim',lamp)
        s.collection.objects.link(obj)
        for f in range(1,218,6):
            a = math.tau*((f-1)/108+i/3)
            obj.location = (3.4*math.sin(a),1.9+1.3*math.cos(a),1.65+1.1*math.sin(a*2))
            lamp.energy = 120+65*math.cos(a*3)
            lamp.keyframe_insert('energy',frame=f)
            obj.keyframe_insert('location',frame=f)
    # Fine reflective wiring and dense arrays of backlit metal louvers.
    for side in (-1,1):
        curve = bpy.data.curves.new('Signal loom','CURVE')
        curve.dimensions='3D'
        curve.bevel_depth=.004
        curve.bevel_resolution=2
        curve.materials.append(bpy.data.materials['Steel'])
        curve.materials.append(bpy.data.materials['Cyan signal'])
        for i in range(32):
            sp=curve.splines.new('POLY')
            sp.points.add(128)
            sp.material_index=int(i%11==0)
            for j,pt in enumerate(sp.points):
                t=j/128
                pt.co=(side*(1.55+t*4.1),2.75+.35*math.sin(5*t+i*.04),
                       2.6+i*.018-1.42*math.sin(t*math.pi)+.09*math.sin(t*11+i*.16),1)
        s.collection.objects.link(bpy.data.objects.new('Signal loom',curve))
        for row in range(6):
            for col in range(28):
                ob=bpy.data.objects['Fin'].copy()
                ob.location=(side*(1.43+.17*col),3.13,.25+.235*row)
                ob.scale=(1.1,1,.026)
                ob.rotation_euler.y=side*math.sin(col*.45+row*.4)*.75
                s.collection.objects.link(ob)
        mat=bpy.data.materials['Night glass'].copy()
        mat.surface_render_method='BLENDED'
        shader=mat.node_tree.nodes.get('Principled BSDF')
        shader.inputs['Alpha'].default_value=.32
        shader.inputs['Base Color'].default_value=(.08,.48,.62,1)
        bpy.ops.mesh.primitive_cube_add(size=1,location=(side*3.4,2.36,1.26))
        pane=bpy.context.object
        pane.scale=(2.65,.015,1.52)
        pane.data.materials.append(mat)
    s.frame_set(1)
    bpy.context.view_layer.update()
    print('SCENE',s.statistics(bpy.context.view_layer),flush=True)

def run(s,root,case,n):
    p=s.rra
    p.mode='NATIVE' if case=='native' else 'BALANCED'
    p.parallel=case=='parallel'
    s.frame_end=n
    s.frame_set(1)
    dest=root/case
    dest.mkdir(parents=True,exist_ok=False)
    p.path=str(dest)
    mem=VRAM()
    assert shutil.disk_usage(root).free> (n*9+1024)*1048576
    assert bpy.ops.rra.render(animation=True)=={'FINISHED'}
    task=addon._active
    pid=task.process.pid
    print('START',case,pid,task.root,flush=True)
    last=-1
    peak=0
    try:
        with (dest/'vram.csv').open('w',newline='') as file:
            writer=csv.writer(file)
            writer.writerow(['seconds','completed','dedicated_bytes','pid'])
            while addon._active:
                now=time.monotonic()-task.started
                if now>2700:
                    bpy.ops.rra.cancel()
                    raise TimeoutError(case)
                addon.poll_job()
                done=addon._status.get('completed',0)
                if now-last>=.10:
                    value=mem.sample(pid)
                    peak=max(value,peak)
                    writer.writerow([round(now,4),done,value,pid])
                    last=now
                    file.flush()
                time.sleep(.02)
    finally:
        mem.close()
    result=addon._status
    print('END',case,peak,result,flush=True)
    assert result['state']=='complete' and result['completed']==n
    assert peak>0 and not task.scratch.exists()
    if case!='native':
        assert '7700 XT' in result['fsr_device']
        assert result['parallel']==p.parallel
    assert len(list(task.root.glob('frame_*.png')))==n


if __name__ == "__main__":
    import os
    root,n,*cases=sys.argv[sys.argv.index('--')+1:]
    root=Path(root).resolve()
    s=bpy.context.scene
    s.render.engine='BLENDER_EEVEE'
    s.render.resolution_x,s.render.resolution_y,s.render.resolution_percentage=(*map(int,os.environ.get('RRA_BENCH_SIZE','1920x1080').split('x')),100)
    s.render.use_compositing=False
    s.render.film_transparent=False
    if os.getenv('RRA_BENCH_SHADOW')=='1':
        # Shared test fixture for both versions. Avoid exhausting EEVEE pages
        # at 4K. The user's scene and the extension defaults remain untouched.
        s.eevee.shadow_pool_size='1024'
        s.eevee.shadow_resolution_scale=.75
    print('SHADOW',s.eevee.shadow_pool_size,s.eevee.shadow_resolution_scale,flush=True)
    s.use_preview_range=False
    s.frame_start,s.frame_step=1,1
    p=s.rra
    p.workflow='SINGLE'
    p.budget=160
    if hasattr(p, 'transfer'):
        p.transfer = os.environ.get('RRA_BENCH_TRANSFER', 'AUTO')
    if hasattr(p,'auto_budget'):
        p.auto_budget=os.environ.get('RRA_BENCH_AUTO','1')=='1'
    p.ee_samples=16
    p.tune=True
    p.rt=p.gi='2'
    p.stability=p.patch=p.compact=p.retain=False
    p.sharp=.2
    p.guard=True
    details(s)
    for case in cases:
        run(s,root,case,int(n))
