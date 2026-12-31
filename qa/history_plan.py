# SPDX-License-Identifier: GPL-3.0-or-later
"""Exercise every gap pattern on a short timeline and reject changed inputs."""
from pathlib import Path
from tempfile import TemporaryDirectory
import itertools
import sys

if 'bpy' in sys.modules:
    from bl_ext.user_default.rra_render import checkpoint as cp
else:
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'addon'))
    import checkpoint as cp


def path(f):
    return base/f'frame_{f:06d}.png'


with TemporaryDirectory() as tmp:
    base = Path(tmp)
    frames = range(-2,4)
    opts = dict(action='RENDER', mode='BALANCED', target=[4,4], precompose=False,
                stability=True, restore_history=True, range=[-2,3,1], patch=False)
    cases = 0
    for bits,cut,patch,vector in itertools.product(range(64), [None,*frames], (False,True), (False,True)):
        missing = [f for i,f in enumerate(frames) if bits & (1<<i)]
        job = dict(opts,patch=patch)
        output = cp.Outputs(base,base,job)
        output.reused = {path(f):b'ok' for f in frames if f not in missing}
        work,method = output.plan_history(missing,job,{cut},vector)
        assert work == sorted(set(work)) and set(work).issubset(frames)
        assert set(work)-output.warmup == set(missing)
        assert not output.warmup.intersection(missing)
        expected,extra = set(),set()
        for f in missing:
            for depth in range(1,3 if patch else 2):
                prev = f-depth
                if prev not in frames or prev in missing or prev+1 == cut:
                    break
                if depth == 1:
                    expected.add(prev)
                if patch or vector:
                    extra.add(prev)
        assert output.sources == expected and output.warmup == extra
        cases += 1
    for change in (dict(restore_history=False),dict(stability=False),dict(range=[-2,3,2])):
        job = dict(opts,**change)
        output = cp.Outputs(base,base,job)
        output.reused = {path(0):b'ok'}
        assert output.plan_history([1],job,set(),True)[0] == [1] and not output.sources
    # Frame 0 already needs a layer repair and can provide the previous guide.
    job = dict(opts,action='HYBRID',keep_layers=True,patch=True)
    output = cp.Outputs(base,base,job)
    output.reused = {path(0):b'ok',path(-1):b'ok'}
    assert output.plan_history([0,1],job,set(),True) == ([0,1],'png_guides')
    assert output.sources == {0} and not output.warmup
    (base/'_temp').mkdir()
    output = cp.Outputs(base,base,dict(opts,checkpoint=True))
    good = b'checked input'
    path(0).write_bytes(good)
    receipt = output.book/(path(0).name+'.sha256')
    stamp = cp.digest(path(0)).encode()
    output.reused[path(0)] = stamp
    receipt.write_bytes(stamp)
    assert output.history_image(0,Path.read_bytes) == good
    def reject_decode(_):
        raise AssertionError('unverified data reached decoder')
    for changed,record in ((good,b'bad'),(b'changed input',stamp)):
        path(0).write_bytes(changed)
        receipt.write_bytes(record)
        try:
            output.history_image(0,reject_decode)
        except RuntimeError as error:
            assert '已改变' in str(error)
        else:
            raise AssertionError('changed after scan')
        assert not (base/'_temp'/'history.png').exists()
print('RRA_HISTORY_PLAN_PASS', cases)
