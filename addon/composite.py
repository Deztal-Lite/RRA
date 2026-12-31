# SPDX-License-Identifier: GPL-3.0-or-later
"""Reconstruct a single EEVEE layer before running its original compositor."""
import csv
import ctypes as ct
from time import perf_counter

import bpy
import numpy as np


def new_source(tree, image):
    node = tree.nodes.new('CompositorNodeImage')
    node.image = image
    return node


def auxiliary_output(tree, socket, folder, key):
    output = tree.nodes.new("CompositorNodeOutputFile")
    output.directory = str(folder)
    output.file_name = "aux"
    output.format.media_type = 'IMAGE'
    output.format.file_format = 'OPEN_EXR'
    output.format.color_mode = 'RGB'
    output.format.color_depth = '32'
    output.format.exr_codec = 'NONE'
    output.save_as_render = False
    output.file_output_items.new('RGBA', key)
    tree.links.new(socket, output.inputs[0])
    return folder / ("aux" + key + ".exr")


def prepare(scene, job, folder):
    width, height = job['target']
    if scene.render.use_compositing and scene.compositing_node_group:
        if len([layer for layer in scene.view_layers if layer.use]) != 1:
            raise RuntimeError('多视图层合成请使用原生模式')
    post = scene.copy()
    post.render.resolution_x, post.render.resolution_y = width, height
    post.render.use_compositing = True
    if scene.render.use_compositing and scene.compositing_node_group:
        tree = scene.compositing_node_group.copy()
    else:
        tree = bpy.data.node_groups.new('RRA Output', 'CompositorNodeTree')
        tree.interface.new_socket(name='Image', in_out='OUTPUT', socket_type='NodeSocketColor')
        source = tree.nodes.new('CompositorNodeRLayers')
        tree.links.new(source.outputs[0], tree.nodes.new('NodeGroupOutput').inputs[0])
    post.compositing_node_group = tree
    sources = [n for n in tree.nodes if n.type == 'R_LAYERS']
    if len(sources) != 1 or sources[0].scene not in (None, scene):
        raise RuntimeError('合成超分需要一个本场景的渲染层节点，请改用原生')
    original = sources[0]
    if original.mute:
        raise RuntimeError('渲染层节点已静音，请启用该节点或改用原生模式')
    layer = scene.view_layers.get(original.layer)
    if not layer or not layer.use:
        raise RuntimeError("合成使用的视图层未启用")
    aovs = {a.name for a in layer.aovs if a.type == 'COLOR'}
    raw_tree = bpy.data.node_groups.new('RRA Guides', 'CompositorNodeTree')
    scene.compositing_node_group = raw_tree
    raw_tree.interface.new_socket(name='Image', in_out='OUTPUT', socket_type='NodeSocketColor')
    render = raw_tree.nodes.new('CompositorNodeRLayers')
    render.scene = scene
    render.layer = layer.name
    raw_tree.links.new(render.outputs['Image'], raw_tree.nodes.new('NodeGroupOutput').inputs[0])
    layer.update_render_passes()
    images = {}
    paths = {}
    for socket in original.outputs:
        # Muted processing nodes still route their inputs through internal links.
        # Snapshot the edges before links.new invalidates the old RNA handles.
        links = [(link.to_socket, link.is_muted) for link in socket.links
                 if link.to_node.type != 'OUTPUT_FILE']
        if not links:
            continue
        name = socket.name
        if name not in {'Image','Alpha','Depth'} and name not in aovs:
            raise RuntimeError(f'合成超分暂不支持 {name} 通道，请改用原生')
        if not socket.enabled or not render.outputs.get(name) or not render.outputs[name].enabled:
            raise RuntimeError(f'请先启用 {name} 通道')
        key = 'Image' if name == 'Alpha' else name
        if key not in images:
            image = bpy.data.images.new('RRA '+key, width=width, height=height, alpha=True,
                                        float_buffer=True, is_data=key!='Image')
            image.alpha_mode='PREMUL'
            images[key] = new_source(tree, image)
            if key!='Image':
                paths[key] = auxiliary_output(raw_tree,render.outputs[key],folder,str(len(paths)))
        replacement = images[key].outputs['Alpha' if name=='Alpha' else 'Image']
        for dest, muted in links:
            if dest.is_multi_input:
                raise RuntimeError('合成超分无法保证多输入插槽的连接顺序，请改用原生模式')
            link = tree.links.new(replacement, dest)
            if link.is_muted != muted:
                link.is_muted = muted
            if link.is_muted != muted or link.from_socket != replacement or link.to_socket != dest:
                raise RuntimeError('无法保留原合成连接状态，请改用原生模式')
    if 'Image' not in images:
        raise RuntimeError('请连接渲染层的图像输出，或改用原生')
    tree.nodes.remove(original)
    scene.render.use_compositing = bool(paths)
    im=scene.render.image_settings
    im.file_format='OPEN_EXR'
    im.color_mode='RGBA'
    im.color_depth='16'
    im.exr_codec='NONE'
    return post,images,paths


class Pipeline:
    def __init__(self, scene, job, root, tools, dll, cache, exr_io, info):
        self.scratch=root/'_temp'
        self.tools=tools
        self.scene=scene
        self.job=job
        self.post,self.nodes,self.paths=prepare(scene,job,self.scratch)
        self.fn=dll.upscale_rgba
        self.fn.argtypes=[ct.c_void_p,ct.c_uint,ct.c_uint]*2+[ct.c_float,ct.c_int]
        w,h=job['target']
        self.cache = cache
        self.exr_io = exr_io
        self.info = info
        self.saver = None
        self.buffer = None
        self.input = None
        self.timings=root/'pipeline.csv'
        self.timings.write_text('frame,render_exr,read_exr,fsr,restore_passes,composite_png,'
                                'image_upload,aux_read,aux_expand,aux_upload,exr_mapped,exr_blender,'
                                'composite_stage,rgba_encode,staged_tiff\n',encoding='ascii')

    def read_pass(self,path,auxiliary):
        if self.info['exr_policy']=='auto':
            if self.exr_io.read(path,self.input,auxiliary):
                self.info['exr_mapped']+=1
                return self.input
            self.info['exr_fallbacks']+=1
        h,w = self.input.shape[:2]
        data = self.tools.read_linear(path,w,h,self.input)
        self.info['exr_blender']+=1
        return data

    def capture(self,frame,subframe,size,samples,dest):
        job=self.job
        w,h=job['target']
        sw,sh=size
        mapped,loaded=self.info['exr_mapped'],self.info['exr_blender']
        t0=perf_counter()
        if self.scene.frame_current != frame or self.scene.frame_subframe != subframe:
            self.scene.frame_set(frame,subframe=subframe)
        self.scene.render.resolution_x,self.scene.render.resolution_y=size
        self.scene.eevee.taa_render_samples=samples
        raw=self.scratch/'source.exr'
        self.tools.render(self.scene,raw)
        t1=perf_counter()
        if self.input is None or self.input.shape[:2] != (sh,sw):
            if self.buffer is None:
                self.buffer = np.empty((h,w,4),np.float32)
            self.input = np.empty((sh,sw,4),np.float32)
            self.xs = ((np.arange(w)+.5)*sw/w).astype(np.int32)
            self.ys = ((np.arange(h)+.5)*sh/h).astype(np.int32)
        plate=self.read_pass(raw,False)
        raw.unlink()
        t2=perf_counter()
        rc=self.fn(plate.ctypes.data,sw,sh,self.buffer.ctypes.data,w,h,job['sharp'],job['guard'])
        if rc:
            raise RuntimeError(f'透明超分失败 ({rc})')
        del plate
        t3=perf_counter()
        self.post.frame_set(frame,subframe=subframe)
        self.post.camera=self.scene.camera
        self.upload('Image',self.buffer)
        upload=perf_counter()-t3
        read=expand=aux_upload=0.
        if self.paths:
            for key,path in self.paths.items():
                before=perf_counter()
                if not path.is_file():
                    raise RuntimeError('合成辅助通道缺失 '+key)
                data=self.read_pass(path,True)
                path.unlink()
                ready=perf_counter()
                read+=ready-before
                self.exr_io.expand(data,self.buffer,self.xs,self.ys)
                expanded=perf_counter()
                expand+=expanded-ready
                self.upload(key,self.buffer)
                aux_upload+=perf_counter()-expanded
                del data
        if not self.cache:
            self.input = self.buffer = self.xs = self.ys = None
        t4=perf_counter()
        if self.saver is not None:
            self.ready,self.tags=self.saver.render(dest,frame)
        else:
            self.tools.render(self.post,dest)
        t5=perf_counter()
        times=[t0,t1,t2,t3,t4,t5]
        row=([frame]+[round(b-a,6) for a,b in zip(times,times[1:])]
             +[round(x,6) for x in (upload,read,expand,aux_upload)]
             +[self.info['exr_mapped']-mapped,self.info['exr_blender']-loaded])
        if self.saver is not None:
            self.timing=row
        else:
            self.record(row)
        return t1-t0

    def record(self,row,encode=0.,staged=False):
        # For a TIFF stage completion is deferred until the publisher joins.
        # Keep the original column as the sum of the two components, not wall time.
        row=row.copy()
        row.extend([row[5],round(encode,6),int(staged)])
        row[5]=round(row[5]+encode,6)
        with self.timings.open('a',encoding='ascii',newline='') as f:
            csv.writer(f).writerow(row)

    def upload(self,name,buf):
        image=self.nodes[name].image
        image.pixels.foreach_set(buf.ravel())
        image.update()
