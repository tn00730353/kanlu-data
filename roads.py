"""把 OpenStreetMap 台灣檔整理成看路使用的道路圖資（每週由 .github/workflows/roads.yml 執行）。

python3 roads.py taiwan-latest.osm.pbf 輸出資料夾 [上一份 roads.json]
資料 © OpenStreetMap 貢獻者，ODbL。
"""
import hashlib, json, math, os, re, struct, sys, zlib

MAGIC, VERSION, MARGIN = 0x4B4C5244, 4, 0.0004
CLASSES = {'motorway': 'M', 'trunk': 'T', 'primary': 'P', 'secondary': 'S', 'tertiary': 'R', 'unclassified': 'L', 'residential': 'L', 'living_street': 'L'}
# 南、北、西、東：本島、澎湖、金門、馬祖、東引
AREAS = [(2185, 2535, 119.9, 122.1), (2310, 2385, 119.25, 119.8), (2436, 2454, 118.205, 118.5), (2594, 2627, 119.88, 120.08), (2634, 2640, 120.45, 120.55)]
INT = re.compile(r'[+-]?\d+\Z')
up = lambda v: math.floor(v + .5)


def lane_rules(moto, moped, bus, closed):
    def merge(side):
        split = lambda p: p[side].split('|') if p[side] else []
        m, s, b, c = split(moto), split(moped), [split(x) for x in bus], [split(x) for x in closed]
        sizes = {len(x) for x in [m, s] + b + c if x}
        if not sizes: return ''
        if len(sizes) > 1: return '?'
        at = lambda x, i: x[i] if i < len(x) else None
        out = []
        for i in range(sizes.pop()):
            if any(at(x, i) == 'designated' for x in b): out.append('bus')
            elif at(s, i) == 'designated' or at(m, i) == 'designated': out.append('designated')
            elif any(at(x, i) == 'no' for x in c): out.append('?')
            else: out.append(at(m, i) or '')
        return '|'.join(out) if any(out) else ''
    return merge(0), merge(1)


def moto_rule(kind, tags):
    plain = tags.get('motorcycle', '')
    if re.search(r'2[45]\d', tags.get('motorcycle:conditional', '')): return 's'
    if plain == 'no': return 'x'
    if plain in ('yes', 'designated', 'permissive'): return 'y'
    if kind == 'M': return 'x'
    return 's' if tags.get('motorroad') == 'yes' else ''


def curb(tags, side):
    values = [tags.get(k) for k in (f'parking:{side}:restriction', 'parking:both:restriction', f'parking:lane:{side}', 'parking:lane:both')]
    return 1 if 'no_stopping' in values else 2 if 'no_parking' in values else 0


def encode(tags, pts):
    """一條路一列；不需要的道路回傳 None。欄位順序要和 App 的 RoadPack.decode 一致。"""
    highway = tags.get('highway')
    if not highway: return None
    kind = CLASSES.get(highway.removesuffix('_link')) or ('L' if highway == 'service' and tags.get('name', '').strip() else None)
    if not kind or len(pts) < 2 or tags.get('area') == 'yes': return None
    tag = lambda k: tags.get(k, '').replace('\t', ' ').strip()
    name, ref = tag('name:zh') or tag('name'), tag('ref:zh') or tag('ref')
    backwards = tag('oneway') == '-1'
    oneway = backwards or tag('oneway') in ('yes', 'true', '1') or (kind == 'M' and tag('oneway') != 'no') or tag('junction') == 'roundabout'
    bridge = tag('bridge') not in ('', 'no')
    t = kind + ('k' if highway.endswith('_link') else '')
    if tag('tunnel') not in ('', 'no'): t += 't'
    elif bridge and (tag('bridge') == 'viaduct' or '高架' in name + tag('alt_name') + tag('bridge:name') + tag('bridge:name:zh')): t += 'v'
    elif bridge: t += 'b'
    elif '高架' in name: t += 'v'
    t += ('o' if oneway else '') + ('n' if tag('lane_markings') == 'no' else '') + moto_rule(kind, tags)
    if tag('bicycle') == 'no' or kind == 'M' or tag('motorroad') == 'yes': t += 'c'
    number = lambda k: int(tag(k)) if INT.match(tag(k)) else None
    count = lambda k: number(k) if number(k) in range(1, 13) else 0
    pair = lambda k: (tag(k + ':lanes') or tag(k + ':lanes:forward'), '') if oneway else (tag(k + ':lanes:forward'), tag(k + ':lanes:backward'))
    turns = pair('turn')
    moto = lane_rules(pair('motorcycle'), pair('moped'), [pair('bus'), pair('psv')], [pair('motor_vehicle'), pair('vehicle')])
    fixed = 'no' if tag('change') == 'no' else ''
    change = [v or fixed for v in pair('change')]
    if oneway: center = 'UNKNOWN'
    elif tag('divider') in ('double_solid_yellow', 'double_solid_line', 'solid_line') or tag('overtaking') == 'no': center = 'SOLID'
    elif tag('divider') == 'dashed_line' or tag('overtaking') in ('yes', 'both'): center = 'DASHED'
    else: center = 'UNKNOWN'
    curbs = [curb(tags, 'right'), curb(tags, 'left')]
    if backwards: curbs.reverse(); pts = pts[::-1]
    line, x, y = [], 0, 0
    for lat, lon in pts:
        la, lo = up(lat * 1e5), up(lon * 1e5)
        line += [str(la - y), str(lo - x)]
        y, x = la, lo
    # 速限只收單純的數字（公里/小時）；兩個方向不同時寫「前進/後退」。放在最後一欄，沒有時不寫
    speed = [int(v) if INT.match(v) and 10 <= int(v) <= 110 else 0 for v in (tag('maxspeed:' + d) or tag('maxspeed') for d in ('forward', 'backward'))]
    if backwards: speed.reverse()
    limit = [f'{speed[0]}/{speed[1]}' if speed[0] != speed[1] else speed[0]] if any(speed) else []
    if limit: LIMITED[0] += 1
    return '\t'.join(map(str, [name, ref, t, number('layer') or 0, count('lanes'), count('lanes:forward'), count('lanes:backward'), *turns, *moto,
                               LINES.index(center), *change, *curbs, ' '.join(line), *limit]))


LIMITED = [0]
LINES = ['UNKNOWN', 'DASHED', 'SOLID', 'SOLID_LEFT', 'SOLID_RIGHT']


def is_zebra(tags):
    if tags.get('highway') != 'crossing': return False
    m = tags.get('crossing:markings', '')
    if m == 'no' or tags.get('crossing') in ('unmarked', 'no'): return False
    return 'zebra' in m or 'ladder' in m or tags.get('crossing') == 'zebra' or tags.get('crossing_ref') == 'zebra'


def tiles(pts):
    f = lambda v: math.floor(v * 100)
    return {a * 100000 + o for (a1, o1), (a2, o2) in zip(pts, pts[1:])
            for a in range(f(min(a1, a2) - MARGIN), f(max(a1, a2) + MARGIN) + 1) for o in range(f(min(o1, o2) - MARGIN), f(max(o1, o2) + MARGIN) + 1)}


def inside(key):
    row, lon = key // 100000, key % 100000 / 100
    return any(s <= row < n and w - .01 <= lon <= e for s, n, w, e in AREAS)


def key(lat, lon): return math.floor(lat * 100) * 100000 + math.floor(lon * 100)


class Pack:
    def __init__(self): self.cells, self.roads = {}, 0

    def way(self, tags, pts):
        line = encode(tags, pts)
        keys = [k for k in tiles(pts) if inside(k)] if line else []
        for k in keys: self.cells.setdefault(k, []).append(line)
        self.roads += bool(keys)

    def node(self, tags, lat, lon):
        if is_zebra(tags) and inside(key(lat, lon)): self.cells.setdefault(key(lat, lon), []).append(f'Z\t{lat!r}\t{lon!r}')

    def data(self, date):
        body, index, at = [], [], 32
        for k in sorted(self.cells):
            z = zlib.compress('\n'.join(self.cells[k]).encode(), 9)
            index.append(struct.pack('>iii', k, at, len(z))); body.append(z); at += len(z)
        return struct.pack('>iiqiiq', MAGIC, VERSION, date, self.roads, len(index), at) + b''.join(body) + b''.join(index)


def read(data):
    """格子編號 → 各列，供比對"""
    magic, version, _, _, n, at = struct.unpack_from('>iiqiiq', data)
    assert (magic, version) == (MAGIC, VERSION)
    for i in range(n):
        k, o, size = struct.unpack_from('>iii', data, at + i * 12)
        yield k, zlib.decompress(data[o:o + size]).decode().split('\n')


def main(source, out, last=None):
    import osmium
    base = osmium.io.Reader(source).header().get('osmosis_replication_timestamp')
    import datetime
    date = int(datetime.datetime.fromisoformat(base.replace('Z', '+00:00')).timestamp() * 1000)
    pack = Pack()
    # 只有道路與行人穿越道需要標籤；線形的節點由 with_locations 補上座標
    for o in osmium.FileProcessor(source).with_locations().with_filter(osmium.filter.KeyFilter('highway')):
        tags = {t.k: t.v for t in o.tags}
        if o.is_node(): pack.node(tags, o.location.lat, o.location.lon)
        elif o.is_way(): pack.way(tags, [(n.lat, n.lon) for n in o.nodes if n.location.valid()])
    data = pack.data(date)
    sha = hashlib.sha256(data).hexdigest()
    for s, n, w, e in AREAS:
        assert any(s <= k // 100000 < n and w <= k % 100000 / 100 <= e for k in pack.cells), f'{s} 沒有資料'
    old = json.load(open(last)) if last and os.path.exists(last) else None
    # 數量異常減少時不發布，沿用上一份
    assert pack.roads > 250_000 and len(data) > 15_000_000, f'太少：{pack.roads} 條 {len(data)} bytes'
    if old: assert len(data) > old['size'] * .9 and date >= old['date'], '比上一份少或舊'
    name = f'roads-{sha[:12]}.bin'
    os.makedirs(out, exist_ok=True)
    open(f'{out}/{name}', 'wb').write(data)
    json.dump({'version': VERSION, 'date': date, 'file': name, 'sha256': sha, 'size': len(data), 'roads': pack.roads}, open(f'{out}/roads.json', 'w'), indent=1)
    print(pack.roads, '條', LIMITED[0], '條有速限', len(pack.cells), '格', len(data), 'bytes', base)


if __name__ == '__main__': main(*sys.argv[1:])
