# SPDX-License-Identifier: GPL-3.0-or-later
"""Resolve the split without relinking or modifying the editing scene."""

GEOMETRY = {'MESH','CURVE','SURFACE','META','FONT','VOLUME','CURVES','POINTCLOUD','GREASEPENCIL'}


def animated_hide(block):
    data = block.animation_data
    if not data:
        return False
    if any(fc.data_path == 'hide_render' for fc in data.drivers):
        return True
    # Include NLA actions, even if they are not the active action at this frame.
    def actions(strips):
        for strip in strips:
            if strip.action:
                yield strip.action
            if strip.type == 'META':
                yield from actions(strip.strips)
    clips = [data.action] if data.action else []
    for track in data.nla_tracks:
        clips.extend(actions(track.strips))
    return any(fc.data_path == 'hide_render' for clip in clips
               for layer in clip.layers for strip in layer.strips
               for bag in strip.channelbags for fc in bag.fcurves)


def visibility(scene, groups, animation):
    """Check render restrictions without removing animated objects from the split."""
    enabled = [layer for layer in scene.view_layers if layer.use]
    if not enabled:
        raise ValueError("请启用至少一个渲染视图层")
    visible, possible, restricted = set(), set(), set()

    def visit(branch, now=True):
        if branch.exclude or branch.holdout or branch.indirect_only:
            return
        collection = branch.collection
        if collection.hide_render:
            restricted.update(collection.all_objects)
            if not animation or not animated_hide(collection):
                return
            now = False
        possible.update(collection.objects)
        if now:
            visible.update(collection.objects)
        for child in branch.children:
            visit(child, now)

    for layer in enabled:
        visit(layer.layer_collection)
    hidden = {}
    for key, names in groups.items():
        hidden[key] = reasons = {}
        usable = False
        for name in names:
            ob = scene.objects[name]
            if ob not in visible:
                reasons[name] = "集合禁止渲染" if ob in restricted else "视图层排除或遮挡"
            elif ob.hide_render:
                reasons[name] = "对象禁止渲染"
            if ob in possible and (not ob.hide_render or (animation and animated_hide(ob))):
                usable = True
        if not usable and key in ('subjects', 'background'):
            label = '主体' if key == 'subjects' else '环境'
            raise ValueError(f"{label}没有可渲染的几何体，请检查对象、集合和视图层的渲染开关")
    return hidden


def split(scene, settings, selected):
    objects = list(scene.objects)
    root = settings.subject
    if settings.split_source == 'GROUP':
        if not root:
            raise ValueError("请选择主体集合，或改用当前选择 / 骨架")
        seeds = set(root.all_objects)
    else:
        seeds = set(selected)
        if not seeds:
            raise ValueError("请先选中骨架、父物体或主体网格")
    seeds.intersection_update(objects)
    if settings.bind_rig:
        # Follow parent links in both directions for armatures but never promote
        # a shared world/stage Empty from a single mesh selection.
        rigs = {o for o in seeds if o.type == 'ARMATURE'}
        for ob in tuple(seeds):
            rigs.update(m.object for m in ob.modifiers if m.type=='ARMATURE' and m.object)
            par = ob.parent
            while par:
                if par.type=='ARMATURE':
                    rigs.add(par)
                par = par.parent
        seeds.update(rigs)
        for ob in objects:
            if any(m.type=='ARMATURE' and m.object in rigs for m in ob.modifiers):
                seeds.add(ob)
        for ob in objects:
            par = ob.parent
            while par:
                if par in seeds:
                    seeds.add(ob)
                    break
                par = par.parent
    geo = {ob for ob in objects if ob.type in GEOMETRY}
    front = set(settings.foreground.all_objects) & geo if settings.foreground else set()
    hero = (seeds & geo) - front
    rest = geo - hero - front
    if len({o.name for o in geo}) != len(geo):
        raise ValueError("存在同名链接对象，请为参与合成的物体使用独立名称")
    if not hero:
        raise ValueError("没有可用的主体几何体，请检查集合和前景是否重叠")
    if not rest:
        raise ValueError("需要留出独立的环境几何体，请检查分层范围")
    if any(o.is_holdout for o in geo):
        raise ValueError("混合模式暂不支持已有对象阻隔，请先检查分层")
    return {k:sorted(ob.name for ob in group)
            for k,group in [('subjects',hero),('foreground',front),('background',rest)]}

