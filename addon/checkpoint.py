# SPDX-License-Identifier: GPL-3.0-or-later
"""Immutable animation snapshot and per-output receipts. No Blender API calls."""
import hashlib
import json
import os
import struct
import zlib


def digest(path):
    with path.open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def save(path, obj):
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding='utf8')
    tmp.replace(path)


def load(path):
    return json.loads(path.read_text(encoding='utf8'))


def seal(folder, project, version):
    save(folder / 'checkpoint.json', dict(
        schema=1, project=os.path.normcase(project), blender=version,
        job=digest(folder / 'job.json'), snapshot=digest(folder / 'snapshot.blend')))


def effective_settings(job):
    """Ignore only known unused controls. Unknown and future fields stay strict."""
    ignore = {'transfer', 'fast_exr', 'fast_rgba'}
    hybrid = job.get('action') == 'HYBRID'
    dx12 = job.get('mode') == 'DX12'
    if job.get('action') != 'PROBE':
        ignore.add('tolerance')
    if not hybrid:
        ignore.update(('split_source', 'bind_rig', 'proxy', 'alpha_fix', 'contacts',
                       'cache_env', 'keep_layers'))
        if job.get('engine') == 'BLENDER_EEVEE':
            ignore.update(('cycles_samples', 'adaptive', 'threshold', 'hip', 'reuse'))
        elif job.get('engine') == 'CYCLES':
            ignore.update(('ee_samples', 'tune', 'rt', 'gi'))
    else:
        ignore.update(('patch', 'parallel'))
        if job.get('split_source') == 'SELECTION':
            ignore.add('subject')
    if dx12:
        ignore.update(('budget', 'auto_budget', 'compact', 'parallel', 'guard',
                       'patch', 'subject', 'stability', 'temporal_mode', 'strength'))
    if job.get('mode') == 'NATIVE':
        ignore.update(('patch', 'guard', 'sharp'))
    if not hybrid and (not job.get('patch') or job.get('mode') == 'NATIVE'):
        ignore.add('subject')
    if not job.get('stability'):
        ignore.update(('temporal_mode', 'strength'))
    if not job.get('tune'):
        ignore.update(('rt', 'gi'))
    if not job.get('adaptive'):
        ignore.add('threshold')
    return {k: v for k, v in job.items() if k not in ignore}


def verify(folder, project, version, options):
    if not (folder / 'checkpoint.json').is_file():
        raise ValueError("请选择开启了保留副本的 RRA 动画任务目录")
    meta = load(folder / 'checkpoint.json')
    if meta.get('schema') != 1 or meta.get('blender') != version:
        raise ValueError("续渲格式或 Blender 版本不同")
    if not project or meta['project'] != os.path.normcase(project):
        raise ValueError("工程路径不符，请先打开原工程")
    if meta['job'] != digest(folder / 'job.json'):
        raise ValueError("原任务参数文件已改变，无法续渲")
    old = load(folder / 'job.json')
    # Legacy jobs have no automatic scheduling option. Scheduling does not
    # affect image settings. Still require the original manual budget.
    if 'auto_budget' not in old and 'auto_budget' in options:
        old['auto_budget'] = options['auto_budget']
    old, options = effective_settings(old), effective_settings(options)
    keys = sorted(k for k in old.keys() | options.keys() if old.get(k) != options.get(k))
    if keys or old != options:
        raise ValueError("场景或设置不符，请恢复原参数或新建动画任务（" + ', '.join(keys[:5]) + "）")
    if meta['snapshot'] != digest(folder / 'snapshot.blend'):
        raise ValueError("工程副本已改变，无法续渲")


def acquire(folder):
    # Exclusive Win32 handle inherited by the worker. Even if the editor dies,
    # the folder stays locked until the worker exits. No stale PID files.
    import ctypes as ct
    open_file = ct.WinDLL('kernel32', use_last_error=True).CreateFileW
    open_file.restype = ct.c_void_p
    handle = open_file(str(folder / '.rra.lock'), 0x40000000, 0, None, 4, 0x80, None)
    if handle == ct.c_void_p(-1).value:
        if ct.get_last_error() == 32:
            raise ValueError("此任务已有渲染进程在运行")
        raise ct.WinError(ct.get_last_error())
    return handle


def release(handle):
    import ctypes as ct
    ct.windll.kernel32.CloseHandle(ct.c_void_p(handle))


SIGNATURE = b'\x89PNG\r\n\x1a\n'
END = b'\0\0\0\0IEND\xaeB\x60\x82'
STRIPE = 256 * 1024


def ihdr(size, rgba):
    return struct.pack('>IIBBBBB', *size, 8, 6 if rgba else 2, 0, 0, 0)


def png_header(path, size, rgba):
    with path.open('rb') as f:
        if f.read(29) != SIGNATURE + b'\0\0\0\rIHDR' + ihdr(size, rgba):
            return False
        f.seek(-12, 2)
        return f.read() == END


def _rgba_block(src,last,deflate):
    """Encode at most 256 KiB. Never drop colour on transparent pixels."""
    import numpy as np
    h,w=src.shape[:2]
    strip=np.empty((h,4*w+1),np.uint8)
    strip[:,0]=1
    row=strip[:,1:].reshape(h,w,4)
    row[:,0]=src[:,0,:4]
    np.subtract(src[:,1:,:4],src[:,:-1,:4],out=row[:,1:])
    # Sparse residuals favour repeated sequences. Dense, irregular residuals
    # tend to favour the native literal code. Avoid literal-only gradients.
    changed=np.count_nonzero(strip)
    alpha=src[::4,::8,3]
    # Dither leaves non-zero RGB even at alpha zero. Use alpha only to
    # choose compression, never as a mask to discard those values.
    transparent=(changed*10 < strip.size*3 and np.count_nonzero(alpha)*2 < alpha.size)
    sparse=transparent or changed*5 < strip.size
    if not sparse and w>16:
        sample=row[::4,1::8]
        sparse=np.count_nonzero(sample[:,1:]!=sample[:,:-1])*16 < sample[:,1:].size
    if sparse:
        coder=zlib.compressobj(3 if transparent else 1,wbits=-15)
        data=coder.compress(strip)+coder.flush(zlib.Z_FINISH if last else zlib.Z_SYNC_FLUSH)
    else:
        packed=np.empty(strip.nbytes+128,np.uint8)
        size=deflate(strip.ctypes.data,strip.nbytes,packed.ctypes.data,packed.nbytes,int(last))
        if not 0<size<=packed.nbytes:
            raise RuntimeError('RGBA 编码失败，未发布本帧')
        data=memoryview(packed)[:size]
    return strip,data


def _rgba_stream(pixels,deflate,executor,chunk):
    """Byte-aligned blocks, one zlib header, one ordered checksum and writer."""
    from concurrent.futures import wait
    h,w=pixels.shape[:2]
    rows=STRIPE//(4*w+1)
    group=4 if executor is not None else 1
    adler=1
    chunk(b'IDAT',b'\x78\x01')
    for start in range(0,h,rows*group):
        pending=[]
        try:
            for y in range(start+rows,min(h,start+group*rows),rows):
                pending.append(executor.submit(_rgba_block,pixels[y:y+rows],y+rows>=h,deflate))
            strip,data=_rgba_block(pixels[start:start+rows],start+rows>=h,deflate)
            adler=zlib.adler32(strip,adler)
            chunk(b'IDAT',data)
            for future in pending:
                strip,data=future.result()
                adler=zlib.adler32(strip,adler)
                chunk(b'IDAT',data)
            del strip,data
        finally:
            # Never close the source mapping while a failed or interrupted
            # group still has readers. Only the owning thread writes bytes.
            if pending and not all(f.done() for f in pending):
                wait(pending)
    chunk(b'IDAT',struct.pack('>I',adler))


def encode_png(file, pixels, alpha=False, receipt=False, sub_rgb=None, deflate_rgb=None, tags=None, executor=None):
    """One Sub-filter stripe and one continuous zlib stream across all IDATs."""
    import numpy as np
    h, w, channels = pixels.shape
    ch = 4 if alpha else 3
    if channels < ch or pixels.dtype != np.uint8 or min(h, w) < 1 or max(h, w) > 8192:
        raise ValueError("PNG 像素格式或尺寸不符")
    stride = w*ch + 1
    stamp = hashlib.sha256() if receipt else None
    packed = None
    fast = sub_rgb is not None and not alpha and channels == 4 and pixels.flags.c_contiguous
    adaptive = alpha and deflate_rgb is not None and stride*h >= STRIPE
    with file.open('wb') as f:
        def write(data):
            f.write(data)
            if stamp is not None:
                stamp.update(data)

        def chunk(key, data):
            write(struct.pack('>I4s', len(data), key))
            write(data)
            write(struct.pack('>I', zlib.crc32(data, zlib.crc32(key))))

        write(SIGNATURE)
        chunk(b'IHDR', ihdr((w, h), alpha))
        if tags is None:
            chunk(b'sRGB', b'\0')
        else:
            for key,data in tags:
                chunk(key,data)
        if adaptive:
            _rgba_stream(pixels,deflate_rgb,executor,chunk)
            chunk(b'IEND',b'')
            return stamp.hexdigest().encode() if stamp is not None else None
        rows = np.empty((min(h, STRIPE // stride), stride), dtype=np.uint8)
        rows[:, 0] = 1
        for y in range(0, h, len(rows)):
            src = pixels[y:y+len(rows), :, :ch]
            strip = rows[:len(src)]
            if fast:
                if sub_rgb(src.ctypes.data, w, len(src), strip.ctypes.data):
                    raise RuntimeError("PNG 行滤波失败")
            else:
                rgb = strip[:, 1:].reshape(len(src), w, ch)
                rgb[:, 0] = src[:, 0]
                np.subtract(src[:, 1:], src[:, :-1], out=rgb[:, 1:])
            if y == 0:
                # A small trial avoids penalizing large flat regions where
                # repeated sequences compress better than Huffman alone.
                strategy = zlib.Z_DEFAULT_STRATEGY
                if fast and stride*h >= 2*STRIPE:
                    sample = memoryview(strip).cast('B')[:32768]
                    trial = zlib.compressobj(1, strategy=zlib.Z_HUFFMAN_ONLY)
                    if len(trial.compress(sample)) + len(trial.flush()) < len(zlib.compress(sample, 1)):
                        strategy = zlib.Z_HUFFMAN_ONLY
                if strategy == zlib.Z_HUFFMAN_ONLY and deflate_rgb is not None:
                    # Eight raw DEFLATE blocks at most per 256 KiB stripe.
                    packed = np.empty(STRIPE + 8 * 16, np.uint8)
                    adler = 1
                    chunk(b'IDAT', b'\x78\x01')
                else:
                    stream = zlib.compressobj(1, strategy=strategy)
            if packed is not None:
                size = deflate_rgb(strip.ctypes.data, strip.nbytes, packed.ctypes.data,
                                   packed.nbytes, int(y + len(strip) == h))
                if not 0 < size <= packed.nbytes:
                    raise RuntimeError('PNG 编码失败，未发布本帧')
                chunk(b'IDAT', memoryview(packed)[:size])
                adler = zlib.adler32(strip, adler)
            else:
                data = stream.compress(strip)
                if data:
                    chunk(b'IDAT', data)
        chunk(b'IDAT', struct.pack('>I', adler) if packed is not None else stream.flush())
        chunk(b'IEND', b'')
    return stamp.hexdigest().encode() if stamp is not None else None


def png_digest(path, size, rgba):
    """Validate and hash in one forward pass. Return None on malformed data."""
    stride = 1 + size[0] * (4 if rgba else 3)
    total = stride * size[1]
    dec = zlib.decompressobj()
    stamp = hashlib.sha256()
    written = 0
    seen_data = closed = False
    with path.open('rb') as f:
        def take(n):
            data = f.read(n)
            stamp.update(data)
            return data

        first = ihdr(size, rgba)
        if take(29) != SIGNATURE + b'\0\0\0\rIHDR' + first:
            return None
        if take(4) != struct.pack('>I', zlib.crc32(b'IHDR' + first)):
            return None
        while True:
            header = take(8)
            if len(header) != 8:
                return None
            length, key = struct.unpack('>I4s', header)
            if length > 0x7fffffff or not key.isalpha():
                return None
            if key == b'IEND':
                if length or not dec.eof or written != total or take(4) != END[-4:] or f.read(1):
                    return None
                return stamp.hexdigest().encode()
            if key == b'IDAT':
                if closed:
                    return None
                seen_data = True
            elif key == b'PLTE':
                if seen_data or not length or length > 768 or length % 3:
                    return None
            elif not key[0] & 32:
                return None
            elif seen_data:
                closed = True
            crc = zlib.crc32(key)
            while length:
                part = take(min(length, 65536))
                if not part:
                    return None
                length -= len(part)
                crc = zlib.crc32(part, crc)
                if key != b'IDAT':
                    continue
                while part:
                    try:
                        block = dec.decompress(part, min(total - written + 1, STRIPE))
                    except zlib.error:
                        return None
                    if dec.unused_data or written + len(block) > total or any(
                            v > 4 for v in block[(-written) % stride::stride]):
                        return None
                    written += len(block)
                    part = dec.unconsumed_tail
            if take(4) != struct.pack('>I', crc):
                return None


def valid_png(path, size, rgba):
    return png_digest(path, size, rgba) is not None


def frame_paths(folder, frame, layers):
    name = f'{frame:06d}'
    yield folder / f'frame_{name}.png'
    if layers:
        for kind in ('environment', 'subject'):
            yield folder / 'layers' / f'{kind}_{name}.exr'


def reconcile(folder, run, job, status):
    """Account for a published frame not yet acknowledged by the main thread.

    A single publisher writes all files of a frame before starting another.
    Recheck at most one frame, never rescan an entire animation on the UI thread.
    """
    cursor = run / 'publishing.json'
    if not cursor.is_file():
        if 'skipped' not in status or status.get('phase', '').startswith(('正在校验', '校验 ')):
            status['count_uncertain'] = True
        return
    record = load(cursor)
    frame, before = record['frame'], record['before']
    first, last, step = job['range']
    if (type(frame) is not int or type(before) is not int or type(record['skipped']) is not int
            or frame not in range(first, last+1, step) or not 0 <= record['skipped'] <= before < job['total']):
        raise ValueError("续渲进度记录无效")
    if status.get('completed', 0) > before:
        return
    layers = job['action'] == 'HYBRID' and job['keep_layers']
    rgba = job['mode'] == 'NATIVE' or job['precompose'] or job['action'] == 'HYBRID'
    complete = True
    for path in frame_paths(folder, frame, layers):
        receipt = folder / 'checksums' / (path.name + '.sha256')
        if not path.is_file() or not receipt.is_file() or receipt.read_bytes() != (
                png_digest(path, job['target'], rgba) if path.suffix == '.png' else digest(path).encode()):
            complete = False
            break
    status['completed'] = before + int(complete)
    status['skipped'] = record['skipped']
    if complete:
        status['last'] = f'frame_{frame:06d}.png'


class Outputs:
    def __init__(self, folder, run, job):
        self.folder = folder
        self.run = run
        self.book = folder / 'checksums' if job.get('checkpoint') else None
        self.size = job['target']
        self.rgba = job['mode'] == 'NATIVE' or job['precompose'] or job['action'] == 'HYBRID'
        self.layers = job['action'] == 'HYBRID' and job['keep_layers']
        self.replace = {}
        self.reused = {}
        self.sources = set()
        self.warmup = set()
        self.publishing = None
        self.started = 0
        if self.book:
            self.book.mkdir(exist_ok=True)

    def scan(self, frames, progress):
        pending = []
        damaged = missing = 0
        for i, frame in enumerate(frames, 1):
            ok = True
            for path in frame_paths(self.folder, frame, self.layers):
                if not path.exists():
                    missing += 1
                    ok = False
                    continue
                stat = path.stat()
                receipt = self.book / (path.name + '.sha256')
                expected = receipt.read_bytes() if receipt.is_file() else b''
                good = len(expected) == 64 and expected == (
                    png_digest(path, self.size, self.rgba) if path.suffix == '.png'
                    else digest(path).encode())
                if good:
                    self.reused[path] = expected
                else:
                    damaged += 1
                    self.replace[path] = stat
                    ok = False
            if not ok:
                pending.append(frame)
            if i % 20 == 0 or i == len(frames):
                progress(i, i - len(pending), missing, damaged)
        self.skipped = len(frames) - len(pending)
        return pending

    def plan_history(self, pending, job, cuts, vector):
        """Return chronological work and the strategy used only by this retry.

        A hybrid frame may need an EXR repair despite having a valid PNG.
        It can supply history to its successor without being rendered twice.
        """
        first, _, step = job['range']
        if not job['stability']:
            return pending, 'off'
        if not job.get('restore_history') or step != 1:
            return pending, 'reset'
        def good(frame):
            return self.folder / f'frame_{frame:06d}.png' in self.reused
        self.sources = {f-1 for f in pending if f > first and f not in cuts
                        and not good(f) and good(f-1)}
        if not self.sources:
            return pending, 'reset'
        if job['action'] != 'HYBRID' and job['patch'] and job['mode'] != 'NATIVE':
            # The saved output includes a native patch that came AFTER filtering.
            # Rebuild the unpatched history instead of feeding that patch back.
            self.warmup = self.sources | {f-1 for f in self.sources
                                          if f > first and f not in cuts and good(f-1)}
            method = 'replay'
        elif vector:
            self.warmup = self.sources.difference(pending)
            method = 'png_guides'
        else:
            return pending, 'png'
        return sorted(self.warmup.union(pending)), method

    def history_image(self, frame, decode):
        """Give the native decoder only the same bytes that passed the scan."""
        path = self.folder / f'frame_{frame:06d}.png'
        expected = self.reused[path]
        temp = self.run / '_temp' / 'history.png'
        receipt = self.book / (path.name + '.sha256')
        stamp = hashlib.sha256()
        with path.open('rb') as src, temp.open('xb') as dst:
            while part := src.read(STRIPE):
                stamp.update(part)
                dst.write(part)
        try:
            if stamp.hexdigest().encode() != expected or receipt.read_bytes() != expected:
                raise RuntimeError("防闪烁参考帧在校验后已改变，请重新校验 " + path.name)
            return decode(temp)
        finally:
            temp.unlink()

    def publish(self, src, dest, stamp=None):
        # Mixed-layer recovery can require only one of the three files.
        if dest in self.reused:
            src.unlink()
            return
        if dest.suffix == '.png' and stamp is None:
            if self.book:
                stamp = png_digest(src, self.size, self.rgba)
            if not (stamp if self.book else png_header(src, self.size, self.rgba)):
                raise RuntimeError('输出 PNG 不完整或尺寸不符 ' + dest.name)
        if self.book:
            if stamp is None:
                stamp = digest(src).encode()
            if dest in self.replace:
                old = self.replace[dest]
                now = dest.stat()
                if (old.st_ino, old.st_size, old.st_mtime_ns) != (now.st_ino, now.st_size, now.st_mtime_ns):
                    raise RuntimeError('扫描后文件已变化 ' + dest.name)
                backup = self.run / 'replaced'
                backup.mkdir(exist_ok=True)
                dest.rename(backup / dest.name)
            elif dest.exists():
                raise FileExistsError(dest)
            if self.run != self.folder:
                # Record the boundary before committing the first repaired file.
                # Hybrid EXR-only repairs count once, even if the PNG is reused.
                frame = int(dest.stem.rsplit('_', 1)[1])
                if frame != self.publishing:
                    save(self.run / 'publishing.json', dict(frame=frame, skipped=self.skipped,
                         before=self.skipped + self.started))
                    self.publishing = frame
                    self.started += 1
            # Commit the receipt first. A kill between the two renames leaves
            # a missing output, never a published frame without its receipt.
            receipt = self.book / (dest.name + '.sha256')
            tmp = self.run / '_temp' / 'receipt.tmp'
            tmp.write_bytes(stamp)
            tmp.replace(receipt)
        src.rename(dest)  # Windows rename refuses an existing destination.


def spans(sequence, step):
    """Keep Blender animation rendering for each consecutive run."""
    first = prev = sequence[0]
    for frame in sequence[1:]:
        if frame != prev + step:
            yield first, prev
            first = frame
        prev = frame
    yield first, prev
