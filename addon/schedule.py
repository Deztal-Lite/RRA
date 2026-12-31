# SPDX-License-Identifier: GPL-3.0-or-later
"""Plan optional allocations once per worker, in bytes. No Blender dependencies."""

MIB = 1 << 20


def gpu_room(budget, used):
    # Leave at least 512 MiB or 1/8 of the process budget for scene growth.
    return max(0, budget - used - max(512*MIB, budget//8))


def plan(job, remaining, vector, ram=0, gpu=0, used=0):
    w, h = job['target']
    iw, ih = job['internal']
    area, source = w*h, iw*ih
    hybrid = job['action'] == 'HYBRID'
    fsr = job['mode'] != 'NATIVE'
    pipeline = fsr and job['precompose']
    linear = hybrid or pipeline
    textures = (16*source + 48*area if linear else 4*source + 16*area) if fsr else 0
    multi = job['animation'] and remaining > 1 and not job['compact']
    queue = 2*MIB + (4*area if (fsr and not pipeline) or job['stability'] else 0)
    overlap = not hybrid and job['parallel']
    eligible = overlap and fsr and not pipeline and not job['patch'] and not job['stability']
    exr = 16*(area + source) + 4*(w+h) if pipeline else 0
    # Three optional helpers, including filtering, deflate state and packed bytes.
    png = 6*MIB if pipeline and job.get('fast_rgba') and area>=262144 else 0
    plate = area * (32 if vector else 16)
    plates = min(8 if job['reuse'] else 1,remaining)*plate if hybrid and (job['reuse'] or job['cache_env']) else 0
    auto = job.get('auto_budget',False)
    limit = job['budget'] * MIB
    safe = not gpu or gpu_room(gpu,used) >= textures
    if auto and multi:
        need = (queue if overlap else 0) + plates + exr + png
        if safe:
            need += textures + (4*source if eligible else 0)
        # Round up to 16 MiB, never claim more than 1/8 of available RAM.
        cap = min(1024*MIB, ram//8) if ram else 160*MIB
        if fsr and not gpu:
            cap = min(cap,160*MIB)
        limit = min(cap//MIB*MIB, max(16*MIB, ((need+16*MIB-1)//(16*MIB))*16*MIB))
    free = limit if multi else 0
    reserved = {}

    def reserve(name, size):
        nonlocal free
        if not size or size > free:
            return False
        reserved[name] = size
        free -= size
        return True

    # Prefer requested overlap. One immutable pending frame, including space
    # for filtering, deflate and checksumming. Avoid GPU overlap if only the
    # encoder fits. In that case the main thread scales after the previous join.
    parallel = overlap and reserve('queue', queue)
    async_scale = parallel and eligible and safe and textures + 4*source <= free
    if async_scale:
        reserve('decode', 4*source)
    texture_cache = safe and reserve('textures', textures)
    exr_cache = pipeline and reserve('exr', exr)
    reserve('rgba_stripes',png)
    batch = 1
    env_cache = False
    if hybrid and (job['reuse'] or job['cache_env']):
        slots = min(8 if job['reuse'] else 1, remaining, free // plate)
        if reserve('plates', slots*plate):
            batch = slots
            env_cache = job['cache_env']
    reason = ('compact' if job['compact'] else 'single' if not multi else
              'hybrid' if hybrid else 'disabled' if not job['parallel'] else
              'budget' if not parallel else 'scale_encode' if async_scale else 'publish')
    return dict(budget_bytes=limit, reserved_bytes=sum(reserved.values()), allocations=reserved,
                auto_budget=auto, available_ram_bytes=ram, gpu_budget_bytes=gpu,
                gpu_used_bytes=used, gpu_limited=not safe, texture_evictions=0,
                parallel=parallel, parallel_mode=reason, async_scale=async_scale,
                queue_mib=round(reserved.get('queue', 0)/MIB, 2),
                fsr_buffers_mib=round(textures/MIB, 2), texture_cache=texture_cache,
                exr_cache=exr_cache, batch=batch, env_cache=env_cache)
