# SPDX-License-Identifier: GPL-3.0-or-later
"""Embed raw PNGs into an offline HTML report for the two test series."""
from pathlib import Path
import base64,csv,json,sys

def value(s):
    if not s:
        return None
    try:
        return float(s)
    except ValueError:
        return s

def build(base,stats,destination):
    def table(name):
        with (stats/f'{name}-0.5.3.csv').open(encoding='utf8') as f:
            return [{k:value(v) for k,v in row.items()} for row in csv.DictReader(f)]
    tables={k:table(k) for k in ('bench','frames','cross','stress')}
    assert len(tables['frames'])==192 and len(tables['stress'])==12
    images={}
    for size in ('1920x1080','2560x1440','3840x2160'):
        images[size]={}
        for tag,label,mode in [('old','old','parallel'),('new','final','parallel'),('native','final','native')]:
            p,=(base/label/('clean-'+size)/mode).glob('RRA_*/frame_000012.png')
            images[size][tag]='data:image/png;base64,'+base64.b64encode(p.read_bytes()).decode()
    template=Path(__file__).with_name('report-0.5.3.html').read_text('utf8')
    html=template.replace('__DATA__',json.dumps(tables,allow_nan=False)).replace('__IMAGES__',json.dumps(images))
    with destination.open('x',encoding='utf8',newline='\n') as out:
        out.write(html)
    print(destination,len(html))

if __name__=='__main__':
    build(*map(Path,sys.argv[1:]))
