#!/usr/bin/env python3
"""由航照判讀車道，結果放在 aerial.tsv，再併入 v1/limits.bin。App 顯示時註明「參考級別車道級」。

python3 aerial.py scan roads.bin 結果檔 緯度下 緯度上 經度左 經度右 [道路等級，預設 PS] [秒數] [fine]
python3 aerial.py select roads.bin 結果檔...     挑出前後一致的，寫入 aerial.tsv（只換掉掃過的範圍）；要在 scan 用過的快取還在時執行，拍攝年由圖磚上的字樣讀出
python3 aerial.py merge               併入 v1/limits.bin
python3 aerial.py publish             同 merge，沒有變就不動，並檢查車道以外的內容沒有變
python3 aerial.py update roads.bin 秒數  雲端定期執行：找出航照換新的地方重看，並用標線模型（lanes_net.py）核對，更新 aerial.tsv 與 aerial_cells.tsv

影像：內政部國土測繪中心正射影像（圖磚服務，免申請）。只留判讀結果，不保存、不散布影像；同時最多六個連線。
scan 可以中斷，再執行一次會接著做；先每隔一處看一次，再加 fine 執行一次，只補看還沒有結果的路段，每 40 公尺一處。需要 numpy、scipy、Pillow、urllib3。

只判讀公布資料沒有車道數的路。沿道路每 80 公尺取 60 公尺長的一段，找出實線、4 公尺線段加 6 公尺間距的虛線與黃線；
兩側都有邊界、中間都是路面才算一條車道，看不清楚的不記。高架下方、隧道、會和旁邊道路混淆的位置不判讀。
aerial.tsv 每列：路名 緯度 經度 方向 拍攝年（照片上讀不出來時為 1） 各車道（. 一般 l 慢車道 n 禁行機車）相鄰車道線（s 實線 d 虛線）[e：右側白實線外還有一條路肩寬的路面]
"""
import collections as C, hashlib, io, json, math, multiprocessing, os, re, struct, sys, tempfile, threading, time
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from pathlib import Path
import numpy as np
from PIL import Image, ImageDraw, ImageFont
from scipy import ndimage as nd
import urllib3
import lanes_net, lanes_read, roads, tools
from limits import VIEWED, meters, points, viewed

HERE = Path(__file__).parent
LAYER = 'PHOTO2'  # 通用版，隨時是最新一年
URL = 'https://wmts.nlsc.gov.tw/wmts/%s/default/GoogleMapsCompatible/%d/%d/%d'
Z = 19  # 一像素約 0.28 公尺；和 20 級比對過，結果相同，圖磚少四分之三
CACHE = Path(os.environ.get('AERIAL_CACHE') or tempfile.gettempdir()) / 'aerial'


def world(lat, lon):
    lat, lon = np.asarray(lat, float), np.asarray(lon, float); n = 2 ** Z * 256
    return (lon + 180) / 360 * n, (1 - np.arcsinh(np.tan(np.radians(lat))) / math.pi) / 2 * n


NET = urllib3.ProxyManager(os.environ['HTTPS_PROXY'], maxsize=6, block=True, ca_certs=os.environ.get('SSL_CERT_FILE')) if os.environ.get('HTTPS_PROXY') else urllib3.PoolManager(maxsize=6, block=True)


def load_tile(x, y):
    """不在快取就下載"""
    p = CACHE / f'{LAYER}_{Z}_{x}_{y}.jpg'
    if not p.exists():
        for wait in (1, 4, 15, None):
            try:
                got = NET.request('GET', URL % (LAYER, Z, y, x), headers={'User-Agent': 'map-tile-client/1.0'}, timeout=20, retries=False)
                if got.status == 200: break
                raise OSError(got.status)
            except (OSError, urllib3.exceptions.HTTPError) as e:
                if wait is None: raise OSError(str(e))
                time.sleep(wait)
        q = p.with_suffix(f'.{threading.get_ident()}'); q.write_bytes(got.data); q.replace(p)
    return p


def tile(x, y):
    data = load_tile(x, y).read_bytes()
    return np.asarray(Image.open(io.BytesIO(data)).convert('RGB')) if data else np.zeros((256, 256, 3), np.uint8)


def around(px,py,x0,y0,x1,y1):
    """蓋到這些位置的圖磚"""
    need=set(zip((px//256).astype(int).ravel()[::40],(py//256).astype(int).ravel()[::40]))|{(int(px[i,j]//256),int(py[i,j]//256)) for i in (0,-1) for j in (0,-1)}
    # 補齊邊緣
    need={(i,j) for i in range(x0,x1+2) for j in range(y0,y1+2) if any((i+u,j+v) in need for u in (-1,0,1) for v in (-1,0,1)) and px.min()-2<(i+1)*256 and px.max()+2>i*256 and py.min()-2<(j+1)*256 and py.max()+2>j*256}
    return need


def straighten(pts,start,length,half=16,step=.1,only=False):
    """沿折線 pts（緯經度）從 start 公尺起取 length 公尺，左右各 half 公尺；回傳 [沿線, 橫向(左到右), rgb]；only 只回傳要用的圖磚"""
    p=np.array(pts); k=111320; c=math.cos(math.radians(p[0,0])); xy=np.stack([(p[:,1]-p[0,1])*k*c,(p[:,0]-p[0,0])*k],1)
    seg=np.hypot(*np.diff(xy,axis=0).T); run=np.r_[0,np.cumsum(seg)]; s=start+np.arange(int(length/step))*step
    x=np.interp(s,run,xy[:,0]); y=np.interp(s,run,xy[:,1])
    # 方向取前後 6 公尺，轉折處才不會撕裂
    dx=np.interp(s+6,run,xy[:,0])-np.interp(s-6,run,xy[:,0]); dy=np.interp(s+6,run,xy[:,1])-np.interp(s-6,run,xy[:,1]); d=np.hypot(dx,dy)+1e-9; rx,ry=dy/d,-dx/d
    a=np.arange(-half,half,step); X=x[:,None]+rx[:,None]*a; Y=y[:,None]+ry[:,None]*a
    px,py=world(p[0,0]+Y/k,p[0,1]+X/k/c); x0,y0=int(px.min()//256),int(py.min()//256); x1,y1=int(px.max()//256)+0,int(py.max()//256)+0
    need=around(px,py,x0,y0,x1,y1)
    if only: return need
    big=np.zeros(((y1-y0+2)*256,(x1-x0+2)*256,3),np.float32)
    for (i,j),t in ((q,tile(*q)) for q in need): big[(j-y0)*256:(j-y0+1)*256,(i-x0)*256:(i-x0+1)*256]=t
    u,v=px-x0*256-.5,py-y0*256-.5; iu,iv=np.floor(u).astype(int).clip(0),np.floor(v).astype(int).clip(0); fu,fv=(u-iu)[...,None].astype(np.float32),(v-iv)[...,None].astype(np.float32)
    return big[iv,iu]*(1-fu)*(1-fv)+big[iv,iu+1]*fu*(1-fv)+big[iv+1,iu]*(1-fu)*fv+big[iv+1,iu+1]*fu*fv


# 影像 → 標線（橫向位置、顏色、實線或虛線）
STEP=.1; SLAB=20; REACH=15
def smooth(a,n,axis): return nd.uniform_filter1d(a,n,axis=axis,mode='nearest')
def ridge(a,wide,off):
    """比左右兩旁都亮的程度（取較小的一側，單側明暗交界不算）"""
    c=smooth(a,wide,1); return np.minimum(c-np.roll(c,off,1),c-np.roll(c,-off,1))
def move(a,d):
    """每一列橫移 d（像素，可有小數）"""
    n,w=a.shape; x=np.arange(w,dtype=np.float32)[None]+np.asarray(d,np.float32)[:,None]; x=np.clip(x,0,w-1.001); i=x.astype(np.int32); f=x-i
    return np.take_along_axis(a,i,1)*(1-f)+np.take_along_axis(a,i+1,1)*f
def floor_noise(a):
    """柏油的雜訊量：切成 3×10 公尺的小塊，取較平整的那些（樹與屋頂的紋理大）"""
    b=np.abs(a[::5,60:-60:3]); h,w=min(21,b.shape[0]),11; n,m=b.shape[0]//h,b.shape[1]//w
    q=np.median(b[:n*h,:m*w].reshape(n,h,m,w).transpose(0,2,1,3).reshape(n*m,h*w),1); return float(np.percentile(q,20))/.67
def align(sig):
    """道路圖資的線和實際標線會差一點，每 2 公尺估一次橫移，讓各條標線拉直"""
    n=len(sig)//SLAB; s=smooth(sig[:n*SLAB].reshape(n,SLAB,-1).mean(1),3,1); mid=slice(20,s.shape[1]-20); shifts=np.arange(-REACH,REACH+1)
    pile=np.stack([np.roll(s,-k,1)[:,mid] for k in shifts],1); jump=np.abs(shifts[:,None]-shifts[None])
    best=max(((np.stack([pile[i,int(np.clip(round((i-n/2)*k),-REACH,REACH))+REACH] for i in range(n)]).mean(0)**2).sum(),k) for k in np.arange(-1.4,1.41,.1))[1]
    d=np.clip(np.round((np.arange(n)-n/2)*best),-REACH,REACH).astype(int)
    for _ in range(4):
        cur=pile[np.arange(n),d+REACH]; total=cur.sum(0); gain=np.einsum('ikx,ix->ik',pile,(total-cur)/max(1,n-1))
        cost=gain/(gain.max()+1e-6); back=np.zeros((n,len(shifts)),int); v=cost[0]
        for i in range(1,n):
            w=v[None]-.25*np.where(jump>3,99,jump*.35); back[i]=w.argmax(1); v=w.max(1)+cost[i]
        q=int(v.argmax()); e=np.zeros(n,int)
        for i in range(n-1,-1,-1): e[i]=shifts[q]; q=back[i,q]
        if (e==d).all(): break
        d=e
    return np.interp(np.arange(len(sig)),(np.arange(n)+.5)*SLAB,nd.gaussian_filter1d(d.astype(float),1))
PATTERN={}
def patterns(n):
    """線段 4 公尺、間距 6 公尺的各種起點與些微的週期差，已減平均、正規化"""
    if n not in PATTERN:
        t=np.arange(n)+.5; P=np.stack([(((t-a)%p)<4.2).astype(float) for p in (9.6,9.8,10,10.2,10.4) for a in np.arange(0,p,.5)]); P-=P.mean(1,keepdims=True); P/=np.linalg.norm(P,axis=1,keepdims=True); PATTERN[n]=P
    return PATTERN[n]
def detect(im):
    f=im.astype(np.float32); lum=smooth(f.mean(2),5,0); yel=smooth((f[...,0]+f[...,1])/2-f[...,2],9,0)
    w=np.maximum(ridge(lum,3,6),ridge(lum,1,4)); y=ridge(yel,5,9)
    # 雜訊以畫面裡最平整的部分（柏油）為準
    nw=max(floor_noise(w),1.2)*1.6; ny=max(floor_noise(y),.6)*1.6
    sig=np.clip(np.maximum(w/nw,y/ny)-1.2,0,2.5); d=align(sig); W,Y=move(np.clip(w/nw,-3,6),d),move(np.clip(y/ny,-3,6),d); G=move(w,d); U=move(y,d)
    n=len(W)//10; per=lambda a:nd.maximum_filter1d(smooth(a[:n*10].reshape(n,10,-1).mean(1),1,1),1,axis=1)
    A,B,H=per(W),per(Y),per(G); V=per(U); M=np.maximum(A,B)
    on=(M>.9); frac=on.mean(0); med=np.median(M,0)
    clip=np.clip(M,-.5,3); z=clip-clip.mean(0); rho=(patterns(n)@z).max(0)/(np.linalg.norm(z,axis=0)+1e-6)
    depth=np.array([M[on[:,k],k].mean() if on[:,k].any() else 0 for k in range(M.shape[1])])
    solid=np.where((frac>.55)&(med>1.),frac*np.minimum(1,.5+med/4),0); dash=np.where((rho>(.5 if n>=50 else .58))&(frac>.15)&(frac<.72)&(depth>1.4),rho,0)
    score=np.maximum(solid,dash); free=score.copy(); out=[]
    while True:
        k=int(np.argmax(free*np.maximum(med,depth*.5)*(free>.4)))
        if free[k]<=.4: break
        m=on[:,k]; a,b=max(0,k-2),k+3; yy=float(np.median(V[m,a:b].max(1))); ww=float(np.median(H[m,a:b].max(1)))
        out.append(dict(x=round((k-M.shape[1]/2)*STEP,1),kind='d' if dash[k]>solid[k] or dash[k]>.7 else 's',frac=round(float(frac[k]),2),rho=round(float(rho[k]),2),y=round(yy,1),w=round(ww,1)))
        free[max(0,k-6):k+7]=0
    # 黃或白和同一張照片裡的其他標線比：整張偏暖時白線也帶黃，偏冷時黃線不明顯
    hue=[o['y']/max(o['w'],1) for o in out if o['w']>12] or [0]; low,top=min(hue),max(hue); base=min(low,0)
    for o in out:
        h=o['y']/max(o['w'],1); o['yellow']=bool(o['y']>1.6 and h-base>.1 and h>.4*top and (h>.25 or h-low>.1))
    return d,sorted(out,key=lambda o:o['x'])


# 標線 → 本向車道
NARROW,LO,HI=1.6,2.45,4.6
SPARE='右邊還有'  # 右側白實線外還有路面：路肩、停車空間或沒畫線的慢車道
APRON=2.2,4.6  # 這個寬度才當成路肩記下來；更寬的多半是旁邊的空地
def profile(im,d):
    f=nd.uniform_filter1d(im.astype(np.float32),5,axis=0)[::5]; f=np.stack([move(f[...,c],d[::5]) for c in range(3)],2); return f
class Road:
    def __init__(s,im):
        s.d,s.L=detect(im); s.im=im.astype(np.float32); s.full=None; s.f=profile(im,s.d); s.half=im.shape[1]//2; s.lum=s.f.mean(2)
    def col(s,x): return int(round(s.half+x*10))
    def set_ref(s,x0,x1):
        s.ref=np.median(s.f[:,s.col(x0):s.col(x1)],1,keepdims=True); rl=s.ref.mean(2); dl=s.lum-rl; sat=np.abs((s.f-s.lum[...,None])-(s.ref-rl[...,None])).max(2)
        s.ok=((np.abs(dl)<.2*rl+6)&(sat<8)).mean(0); s.dev=np.median(dl/(rl+1),0)
    def clean(s,a,b):
        """兩線之間都是路面：沒有分隔島、護欄、路緣"""
        i,j=s.col(a+.55),s.col(b-.55)
        return j>i and nd.uniform_filter1d(s.ok[i:j],min(5,j-i)).min()>.5 and np.abs(s.dev[i:j]).max()<.13
    def edge(s,x,sign):
        """線外還有多寬的路面"""
        i=s.col(x)+sign*6; j=i
        while 0<=j<len(s.ok) and (s.ok[j]>.45 and abs(s.dev[j])<.2): j+=sign
        return round(max(.5,abs(j-i)/10+.5),1)
def groups(im,oneway,r=None):
    """影像裡所有看得出邊界的車道組合；是不是要找的那條路由 select 依位置決定"""
    r=r or Road(im); L=[l for l in r.L if abs(l['x'])<15.2 and l['w']>5]; out={}
    if oneway: pairs=[(p,q) for p,q in zip(L,L[1:]) if LO<=q['x']-p['x']<=HI]
    else:
        pairs=[]
        for p in (l for l in L if l['yellow'] and abs(l['x'])<9):
            y2=[l for l in L if l['yellow'] and .7<l['x']-p['x']<2.4]; p=y2[-1] if y2 else p; b=[l for l in L if l['x']>p['x']+NARROW]
            if b and LO<=b[0]['x']-p['x']<=HI: pairs.append((p,b[0]))
    for p,q in pairs:
        g=infer(r,L,p,q,oneway)
        if g: out.setdefault((g['xs'][0],g['xs'][-1]),g)
    return list(out.values())
def infer(r,L,p,q,oneway):
    r.set_ref(p['x']+.5,q['x']-.5)
    if not r.clean(p['x'],q['x']): return None
    def walk(start,sign,chain):
        """往外一格一格走；回傳 (結尾方式, 線外寬度)"""
        cur=start
        while True:
            rest=r.edge(cur['x'],sign); nxt=[l for l in L if sign*(l['x']-cur['x'])>.7]; n=min(nxt,key=lambda l:abs(l['x']-cur['x'])) if nxt else None; g=sign*(n['x']-cur['x']) if n else 99
            stop=cur['kind']=='s' and (cur['yellow'] or g>HI or g<NARROW)
            if stop: return 'line',rest
            flat=n is not None and g<=HI and r.clean(*sorted((cur['x'],n['x'])))
            if flat and g>=LO: chain.append((n,'.')); cur=n; continue
            if flat and g>=NARROW and cur['kind']=='s' and n['kind']=='s' and sign>0: chain.append((n,'l')); return 'line',r.edge(n['x'],sign)
            if cur['kind']=='s': return 'line',rest
            return ('edge',rest) if LO<=rest<=HI+.4 else ('open',rest)
    right=[]; er=walk(q,1,right); left=[]; el=walk(p,-1,left) if oneway else ('line',0)
    xs=[c[0] for c in left[::-1]]+[p,q]+[c[0] for c in right]; lanes='.'*(len(left)+1)+''.join(c[1] for c in right)
    if er[0]=='edge': lanes+='.'
    if el[0]=='edge': lanes='.'+lanes
    inner=xs[1:-1] if er[0]!='edge' else xs[1:]
    if el[0]=='edge': inner=[xs[0]]+inner
    n=len(lanes); out=dict(yellow=xs[0]['yellow'],lanes=lanes,div=''.join(l['kind'] for l in inner),end=el[0][0]+er[0][0],rest=er[1],left=el[1],xs=[l['x'] for l in xs],lines=[(l['x'],l['kind'],l['yellow']) for l in xs],why='')
    wide=[b['x']-a['x'] for a,b in zip(xs,xs[1:])]; last=er[0]=='line' and len(wide)>1 and xs[-2]['kind']=='s' and xs[-1]['kind']=='s'
    if last and (wide[-1]<=2.6 or (wide[-1]<=3.1 and wide[-1]<min(wide[:-1])-.4)): lanes=out['lanes']=lanes[:-1]+'l'
    if 'open' in (el[0],er[0]): out['why']='沒有邊界'
    elif oneway and xs[-1]['yellow']: out['why']='黃線在右'
    elif oneway and len(wide)>1 and wide[0]<2.9 and xs[0]['yellow'] and xs[1]['kind']=='s': out['why']='跨分隔島'
    elif oneway and el[0]=='line' and not xs[0]['yellow'] and el[1]>2.2: out['why']='左邊還有'
    elif er[0]=='line' and lanes[-1]!='l' and er[1]>2.4: out['why']=SPARE
    elif n>6 or (not oneway and any(l['yellow'] for l in xs[1:-1])): out['why']='太多'
    out['text']=texts(r,xs,er[0]=='edge',el[0]=='edge',n) if not out['why'] else []; out['xs'][0]-=3.4*(el[0]=='edge'); out['xs'][-1]+=3.4*(er[0]=='edge')
    return out
def texts(r,xs,e,w,n):
    """各車道中間的字塊 [位置, 長度, 黃的程度]，三塊以上間隔約三公尺半才留；「禁行機車」由 select 判斷"""
    b=[l['x'] for l in xs]; b=([b[0]-3.4] if w else [])+b+([b[-1]+3.4] if e else []); out=[]
    if r.full is None: r.full=np.stack([move(r.im[...,c],r.d) for c in range(3)],2)
    lum=r.full.mean(2); yel=(r.full[...,0]+r.full[...,1])/2-r.full[...,2]
    for a,c in zip(b,b[1:]):
        m=(a+c)/2; i,j=r.col(m-.7),r.col(m+.7); y,l=smooth(yel[:,i:j].mean(1),3,0),smooth(lum[:,i:j].mean(1),3,0)
        y=y-nd.median_filter(y,301,mode='nearest'); l=l-nd.median_filter(l,301,mode='nearest'); on=l>np.maximum(5,.4*nd.maximum_filter1d(np.minimum(l,45),71))
        seg=[[round((q.start+q.stop)/20,1),round((q.stop-q.start)/10,1),round(float(y[q].mean()/l[q].mean()),2)] for (q,) in nd.find_objects(nd.label(on)[0]) if 1.1<=(q.stop-q.start)/10<=3.6]
        out.append(seg if any(2.6<=v[0]-u[0]<=4.4 for u,v in zip(seg,seg[1:])) and len(seg)>2 else [])
    return out


# 要判讀的位置
def bearing(a, b): return math.degrees(math.atan2((b[1] - a[1]) * math.cos(math.radians(a[0])), b[0] - a[0])) % 360


def turn(a, b): return abs((a - b + 180) % 360 - 180)


class Ways:
    def __init__(self, source, box):
        self.ways, self.near, checks, seen = [], C.defaultdict(list), C.defaultdict(list), set(); south, north, west, east = box
        inside = lambda k: south * 100 - 2 <= k // 100000 <= north * 100 + 1 and west * 100 - 2 <= k % 100000 <= east * 100 + 1
        for name in ('marks.bin', 'limits.bin'):
            for k, lines in roads.read((HERE / 'v1' / name).read_bytes()):
                if inside(k):
                    for f in (l.split('\t') for l in lines if l[:2] == 'V\t'):
                        if f[4] != '0': checks[f[5]].append((float(f[1]), float(f[2])))
        self.checks = checks
        for k, lines in roads.read(Path(source).read_bytes()):
            if not inside(k): continue
            for l in lines:
                if l[:2] == 'Z\t' or l in seen: continue
                seen.add(l); f = l.split('\t'); p = points(f[16]); i = len(self.ways); run = [0]
                for a, b in zip(p, p[1:]): run.append(run[-1] + meters(*a, *b))
                self.ways.append((f, p, run))
                for d in np.arange(0, run[-1] + .1, 10): a, o, h = self.at(i, d); self.near[int(a * 2000), int(o * 2000)].append((i, a, o, h))

    def at(self, i, d):
        f, p, run = self.ways[i]; j = max(1, min(len(run) - 1, int(np.searchsorted(run, d)))); u = (d - run[j - 1]) / max(.01, run[j] - run[j - 1])
        return p[j - 1][0] + u * (p[j][0] - p[j - 1][0]), p[j - 1][1] + u * (p[j][1] - p[j - 1][1]), bearing(p[j - 1], p[j])

    def beside(self, i, a, o, h):
        """旁邊的路：[(橫向距離，右為正), 是否同向或平行, 是否在上方]"""
        out = {}; x, y = int(a * 2000), int(o * 2000); c, s = math.cos(math.radians(h)), math.sin(math.radians(h)); mine = int(self.ways[i][0][3])
        for u in (-1, 0, 1):
            for v in (-1, 0, 1):
                for j, a2, o2, h2 in self.near.get((x + u, y + v), ()):
                    if j == i: continue
                    n, e = (a2 - a) * 111320, (o2 - o) * 111320 * math.cos(math.radians(a)); along, side = n * c + e * s, e * c - n * s
                    if abs(along) < 25 and abs(side) < 22:
                        t = turn(h, h2); par = t < 25 or t > 155
                        if par or abs(along) < 25 and int(self.ways[j][0][3]) > mine: out.setdefault((j, par), []).append((abs(along), side, int(self.ways[j][0][3]) - mine))
        return [(min(v)[1], par, min(v)[2]) for (_, par), v in out.items()]

    def blocks(self, i):
        """扣掉與其他幹道交會處，剩下的路段 [起, 迄]"""
        run = self.ways[i][2]; cut = []; me = int(self.ways[i][0][3])
        for d in np.arange(0, run[-1] + .1, 5):
            a, o, h = self.at(i, d); x, y = int(a * 2000), int(o * 2000)
            for k in ((x + u, y + v) for u in (-1, 0, 1) for v in (-1, 0, 1)):
                if any(j != i and self.ways[j][0][2][0] in 'PSRT' and int(self.ways[j][0][3]) == me and 30 < turn(h, h2) % 180 < 150 and meters(a, o, a2, o2) < 9 for j, a2, o2, h2 in self.near.get(k, ())): cut.append(d); break
        out = []; at = 0.
        for d in cut + [run[-1] + 14]:
            if d - 14 - at >= 36: out.append((at, d - 14))
            at = max(at, d + 14)
        return out

    def jobs(self, kinds, box, held=None):
        """held：已採用的結果 {路名: [(緯度, 經度, 方向)]}，有給時只看還沒有結果的地方，每 40 公尺一處"""
        south, north, west, east = box; step = 40 if held is not None else 80
        for i, (f, p, run) in enumerate(self.ways):
            t = f[2]
            if t[0] not in kinds or 't' in t or 'k' in t or 'n' in t or run[-1] < 36: continue
            if int(f[5]) + int(f[6]) or f[7] or f[8] or f[4] != '0' and t[0] in 'MT': continue
            label = f[0] or f[1]
            for start, end in self.blocks(i):
                size = 60 if end - start >= 60 else 40 if end - start >= 40 else 36; n = max(1, round((end - start - size) / step) + 1)
                for q in range(n):
                    m = start + size / 2 + (end - start - size) * (q / (n - 1) if n > 1 else .5); a, o, h = self.at(i, m)
                    if not (south <= a < north and west <= o < east) or any(meters(a, o, *c) < 60 for c in self.checks.get(label, ())): continue
                    if held is not None and all(any(turn(h + back, h2) < 40 and meters(a, o, a2, o2) < 90 for a2, o2, h2 in held.get(label, ())) for back in ((0,) if 'o' in t else (0, 180))): continue
                    side = self.beside(i, a, o, h)
                    if any(up > 0 for _, _, up in side): continue
                    yield dict(name=label, lat=round(a, 5), lon=round(o, 5), way=i, start=m - size / 2, size=size, one='o' in t, head=round(h), total=int(f[4]), off=sorted(round(s, 1) for s, par, _ in side if par), odd=(i, start, q) if q % 2 else None, last=q == n - 1)


def look(job, net=False):
    """一個位置裡所有可能的車道組合；雙向道路兩個方向分開。net 時另外回傳要給模型看的影像與各條標線（量不出來的是 None）"""
    *where, one = job; im = straighten(*where).astype(np.uint8); out = []; views = []
    for back in (False,) if one else (False, True):
        side = im[::-1, ::-1] if back else im
        try: road = Road(side); found = groups(side, one, road)
        except (IndexError, ValueError): road, found = None, []
        out.append([[g['lanes'], g['div'], g['text'], g['why'], g['xs'][0], g['xs'][-1], g['yellow'], g['rest']] for g in found])
        if net: views.append((lanes_net.small(road.f if road else profile(side, np.zeros(len(side)))), [g['lines'] for g in found] if any(g['why'] in ('', SPARE) for g in found) else None))
    return (out, views) if net else out


def agree(p, lines):
    """模型看到的標線（每 20 公分四種的機率）和量到的一不一樣：每一條都看得到、種類相同、中間沒有多出來的"""
    at = lambda x: (x + 16) / .2 - .5; some = 1 - p[:, 0]
    for x, kind, yellow in lines:
        k = int(round(at(x))); a, b = max(0, k - 2), k + 3
        if not 0 <= k < len(p) or some[a:b].max() < .5: return False
        q = p[a + int(some[a:b].argmax())]
        if q[3] > .8 and not yellow or yellow and q[3] < .2 or not yellow and q[1 if kind == 's' else 2] > .8: return False
    for u, v in zip(lines, lines[1:]):
        i, j = int(at(u[0] + .9)), int(at(v[0] - .9)) + 1
        if j > i and some[max(0, i):j].max() > .7: return False
    return True


def line(j, r): return '\t'.join([j['name'], str(j['lat']), str(j['lon']), str(j['way']), str(j['head']), str(int(j['one'])), str(j['total']), str(j['size']), json.dumps(j['off']), json.dumps(r, ensure_ascii=False, separators=(',', ':'))]) + '\n'


def work(ways, jobs, cpu, write, until=math.inf, net=None, views=None):
    """下載與判讀同時進行，各自最多排 200 個；回傳下載失敗幾處。net：標線模型，結果附在每一組的最後（相同為 1）；views：留下每個位置的影像 {(緯度, 經度, 路, 方向): 影像}"""
    def fetch(j):
        try:
            for q in straighten(ways.ways[j['way']][1], j['start'], j['size'], step=.5, only=True): load_tile(*q)
            return True
        except OSError: return False
    lost = 0; held = []

    def check():
        p = iter(net(np.stack([v[0] for _, _, seen in held for v in seen if v[1]] or [np.zeros((*lanes_net.SIZE, 3), np.uint8)])))
        for j, r, seen in held:
            for back, (side, v) in enumerate(zip(r, seen)):
                if views is not None: views[j['lat'], j['lon'], str(j['way']), back] = v[0]
                if not v[1]: continue
                q = next(p)
                for g, lines in zip(side, v[1]): g.append(int(agree(q, lines)))
            write(j, r)
        held.clear()
    with ThreadPoolExecutor(6) as pool:
        loading, looking, rest = C.deque(), C.deque(), iter(jobs)
        while True:
            while len(loading) < 200 and time.time() < until and (j := next(rest, None)): loading.append((j, pool.submit(fetch, j)))
            if not loading and not looking: break
            while loading and len(looking) < 200 and (loading[0][1].done() or not looking):
                j, f = loading.popleft()
                if f.result(): looking.append((j, cpu.submit(look, (ways.ways[j['way']][1], j['start'], j['size'], j['one']), bool(net))))
                else: lost += 1
            if looking:
                j, f = looking.popleft()
                if not net: write(j, f.result()); continue
                held.append((j, *f.result()))
                if len(held) >= 64: check()
    if held: check()
    return lost


def scan(source, target, *rest):
    box = tuple(map(float, rest[:4])); kinds = rest[4] if len(rest) > 4 else 'PS'; until = time.time() + float(rest[5]) if len(rest) > 5 else math.inf; fine = 'fine' in rest[6:]
    CACHE.mkdir(parents=True, exist_ok=True); target = Path(target); done = set()
    if target.exists():
        text = target.read_text(); whole = text[:text.rfind('\n') + 1]  # 上次中斷時最後一列可能只寫到一半
        if whole != text: target.write_text(whole)
        done = {tuple(l.split('\t')[1:4]) for l in whole.splitlines()[1:]}
    else: target.write_text('\t'.join(['#', *map(str, box), kinds]) + '\n')
    ways = Ways(source, box)
    if fine:
        # 已經看過的 15 公尺內不重看
        rows, _ = load([target]); held = C.defaultdict(list); seen = C.defaultdict(list)
        for r in choose(rows, shifts(rows))[1]: held[r['name']].append((r['lat'], r['lon'], r['head']))
        for r in rows: seen[r['way'][1]].append((r['lat'], r['lon']))
        jobs = [j for j in ways.jobs(kinds, box, held) if not any(meters(j['lat'], j['lon'], *q) < 15 for q in seen[str(j['way'])])]
    else: jobs = [j for j in ways.jobs(kinds, box) if (str(j['lat']), str(j['lon']), str(j['way'])) not in done and (not j['odd'] or j['last'])]
    print('道路', len(ways.ways), '待判讀', len(jobs), '已完成', len(done), flush=True); t0 = time.time(); n = good = 0

    def write(j, r):
        nonlocal n, good
        n += 1; good += any(not g[3] for side in r for g in side); out.write(line(j, r))
        if n % 500 == 0: out.flush(); print(n, '有結果', good, round(time.time() - t0), '秒', flush=True)
    with ProcessPoolExecutor(os.cpu_count()) as cpu, target.open('a') as out: work(ways, jobs, cpu, write, until)
    print('完成' if n == len(jobs) else '未完', n, '有結果', good, round(time.time() - t0), '秒')


def shifts(rows):
    """道路圖資和航照的位移：每個約 1 公里的格子，取附近最多車道組合說得通的 (東, 北) 公尺數"""
    cells = C.defaultdict(list)
    for r in rows:
        h = math.radians(r['head'])
        for back, side in enumerate(r['found']):
            for g in side:
                if g[3] and not (g[6] and g[3] == '右邊還有'): continue
                # 單行道圖資畫在車道中間，雙向的畫在中線
                c = (g[4] + g[5]) / 2 if r['one'] else -g[4] if back else g[4]
                if abs(c) < 7: cells[int(r['lat'] * 100), int(r['lon'] * 100)].append((c, math.cos(h), -math.sin(h), 1 if r['one'] else 1.5))
    axis = np.arange(-6, 6.1, .5); E, N = np.meshgrid(axis, axis); out = {}
    for k in {(a + u, o + v) for a, o in cells for u in (-1, 0, 1) for v in (-1, 0, 1)}:
        near = [q + (1. if (u, v) == (0, 0) else .4,) for u in (-1, 0, 1) for v in (-1, 0, 1) for q in cells.get((k[0] + u, k[1] + v), ())]
        if not near: continue
        c, e, n, w, z = (np.array(x)[:, None, None] for x in zip(*near)); vote = (w * z * np.exp(-((e * E + n * N - c) / .9) ** 2)).sum(0) - .15 * np.sqrt(len(near)) * np.hypot(E, N) / 2
        j = np.unravel_index(vote.argmax(), vote.shape); out[k] = float(E[j]), float(N[j])
    return out


def load(files):
    rows = []; boxes = []
    for name in files:
        lines = Path(name).read_text().splitlines(); boxes.append(tuple(map(float, lines[0].split('\t')[1:5])))
        rows += parse(lines[1:], name)
    return rows, boxes


def parse(lines, name=''):
    return [dict(name=f[0], lat=float(f[1]), lon=float(f[2]), way=(name, f[3]), head=int(f[4]), one=f[5] == '1', total=int(f[6]), size=int(f[7]), off=json.loads(f[8]), found=json.loads(f[9])) for f in (l.rstrip('\n').split('\t') for l in lines) if len(f) == 10]


def centered(r, back, g):
    """雙向道路：中線的另一側也認得出車道，才確定那條是中線而不是路邊"""
    return r['one'] or any(abs(o[4] + g[4]) < .7 and o[3] != '黃線在右' for o in r['found'][1 - back])


def pick(r, shift):
    """這個位置每個方向是哪一組車道；分不出來是 None"""
    e, n = shift.get((int(r['lat'] * 100), int(r['lon'] * 100)), (0, 0)); h = math.radians(r['head']); at = e * math.cos(h) - n * math.sin(h); out = []
    for back, side in enumerate(r['found']):
        x = -at if back else at; off = [(-s if back else s) + x for s in r['off']]; mid = lambda g: (g[4] + g[5]) / 2 if r['one'] else g[4]
        # 同一段路面認出大小兩組時，取完整的那組
        fine = [g for g in side if g[3] in ('', SPARE)]; side = [g for g in side if not any(q is not g and q[4] < g[4] + .4 and q[5] > g[5] - .4 and q[5] - q[4] > g[5] - g[4] + 1.5 for q in fine)]
        fit = [g for g in side if (abs(mid(g) - x) < 3.2 and g[4] < x < g[5] if r['one'] else abs(g[4] - x) < 2.5)]
        fit.sort(key=lambda g: abs(mid(g) - x)); g = fit[0] if fit else None
        if g is None:
            # 圖資的線有時差到五、六公尺：離這條路最近、離旁邊的路明顯較遠、也沒有另一組差不多近的才算
            near = sorted((abs(mid(q) - x), k) for k, q in enumerate(side) if q[3] in ('', SPARE) and centered(r, back, q))
            if near and near[0][0] < 6 and (len(near) < 2 or near[1][0] >= near[0][0] + 2.5) and not any(abs(s - mid(side[near[0][1]])) < near[0][0] + 1.5 for s in off): g = side[near[0][1]]
        # 旁邊另一條路落在這幾條車道裡：不知道哪幾條屬於哪條路。車道之間有虛線、又有連續兩條實線的，中間那條是分隔島或隔離帶。右側還有路面時，緊接另一組車道、或和圖資寫的車道數不同、或在路口前（車道之間是實線）還寬得能再有車道，就是沒認完整
        if g and (any(g[4] + .5 < s < g[5] - .5 for s in off) or 'd' in g[1] and 'ss' in g[1]): g = None
        if g and g[3] == SPARE and (any(q is not g and abs(q[4] - g[5]) < .7 for q in side) or r['one'] and (len(g[0]) < 2 or r['total'] and r['total'] != len(g[0]) or g[1][-1:] == 's' and len(g) > 7 and g[7] > APRON[1])): g = None
        # 更左邊還有一條像中線的：不知道哪一條才是
        if g and not r['one'] and any(q[4] < g[4] - 1.5 and centered(r, back, q) for q in side): g = None
        out.append(g)
    return out


def words(text):
    """有黃色「禁行機車」字樣的車道：四個字各約兩公尺、間隔約三公尺半"""
    out = []
    for i, seg in enumerate(text):
        run = best = seg[:1]
        for u, v in zip(seg, seg[1:]):
            run = run + [v] if 2.7 <= v[0] - u[0] <= 4 and 1.4 <= v[1] <= 3.2 else [v]; best = max(best, run, key=len)
        if len(best) >= 3 and np.median([b[2] for b in best]) >= .3: out.append(i)
    return out


def banned(lanes, text):
    """禁行機車由最內側算起；中間有字、內側被車擋住時一併算，只有最外側有字的不採用"""
    w = words(text)
    if not w or len(lanes) < 2 or w != list(range(len(w))) and w[-1] == len(lanes) - 1: return 0
    return w[-1] + 1


# 圖磚上印的「NLSC 年份」：位置固定，把同一帶的平均起來再讀
MARK_ROWS = {1: 128, 3: 33, 4: 193, 6: 98}


def digits():
    font = ImageFont.load_default(64); out = []
    for c in '0123456789':
        im = Image.new('L', (80, 100), 0); ImageDraw.Draw(im).text((10, 5), c, font=font, fill=255); im = im.crop(im.getbbox()).resize((6 if c == '1' else 11, 17), Image.LANCZOS)
        a = np.zeros((21, 15), np.float32); w = im.size[0]; a[2:19, (15 - w) // 2:(15 - w) // 2 + w] = np.asarray(im, np.float32) / 255; a = nd.gaussian_filter(a, .6); a -= a.mean(); out.append(a / np.linalg.norm(a))
    return out


def read_year(m, shapes):
    """平均後的字塊 → 年份，看不清楚為 0"""
    def like(g, y, x):
        p = m[y:y + 21, x:x + 15]
        if p.shape != (21, 15): return -1
        p = p - p.mean(); return float((p * g).sum() / (np.linalg.norm(p) + 1e-6))
    s, y, x = max(((like(shapes[2], y, x) + like(shapes[0], y, x + 13) + like(shapes[2], y, x + 26)) / 3, y, x) for y in range(9) for x in range(10))
    d = sorted(((max(like(shapes[k], y + u, x + 39 + v) for u in (-1, 0, 1) for v in (-1, 0, 1)), k) for k in range(10)), reverse=True)
    year = 2020 + d[0][1]
    return year if s >= .55 and d[0][0] >= .6 and d[0][0] - d[1][0] >= .05 and year <= time.gmtime().tm_year else 0


def mark(path):
    """一張圖磚上的年份字塊"""
    y, top = path; p = CACHE / y
    if not p.stat().st_size: return None
    a = np.asarray(Image.open(p).convert('L'), np.float32)[top:top + 32, :64]; return np.clip(a - nd.uniform_filter(a, 15), -8, 8)


def years(boxes, cpu=None):
    """每約 2 公里一格的拍攝年，讀不出來的用五公里內最近的"""
    wide = [(world(s, w), world(n, e)) for s, n, w, e in boxes]; todo = []
    for p in os.listdir(CACHE):
        f = p[:-4].split('_')
        if not p.startswith(LAYER) or len(f) != 4 or f[1] != str(Z): continue
        x, y = int(f[2]), int(f[3])
        if x % 2 and y % 8 in MARK_ROWS and any(a[0] / 256 - 1 <= x <= b[0] / 256 + 1 and b[1] / 256 - 1 <= y <= a[1] / 256 + 1 for a, b in wide): todo.append((x // 32, y // 32, (p, MARK_ROWS[y % 8])))
    total, count = {}, C.Counter()
    if cpu: marks = cpu.map(mark, [t[2] for t in todo], chunksize=50)
    else:
        with ProcessPoolExecutor(os.cpu_count()) as own: marks = list(own.map(mark, [t[2] for t in todo], chunksize=200))
    for (x, y, _), m in zip(todo, marks):
        if m is not None: total[x, y] = total.get((x, y), 0) + m; count[x, y] += 1
    shapes = digits(); known = {k: v for k in total if count[k] >= 4 and (v := read_year(total[k] / count[k], shapes))}
    print('年份', dict(C.Counter(known.values())), '讀不出來', len(total) - len(known), '格'); memo = {}

    def at(lat, lon):
        x, y = (float(v) / 256 / 32 for v in world(lat, lon)); k = int(x * 4), int(y * 4)
        if k not in memo:
            near = min(((math.hypot(a + .5 - x, b + .5 - y), v) for (a, b), v in known.items()), default=(9, 0)); memo[k] = near[1] if near[0] < 2.2 else 0
        return memo[k]
    return at


def lines_of(source, names, boxes):
    """有判讀結果的路，每 30 公尺一點：{路名: [(緯度, 經度, 方向)]}，雙向道路兩個方向都有"""
    out = C.defaultdict(list); seen = set()
    for k, lines in roads.read(Path(source).read_bytes()):
        if not any(s * 100 - 2 <= k // 100000 <= n * 100 + 1 and w * 100 - 2 <= k % 100000 <= e * 100 + 1 for s, n, w, e in boxes): continue
        for l in lines:
            if l[:2] == 'Z\t' or l in seen: continue
            seen.add(l); f = l.split('\t'); label = f[0] or f[1]
            if label not in names or any(c in f[2] for c in 'tkn'): continue
            p = points(f[16])
            for a, b in zip(p, p[1:]):
                n = max(1, round(meters(*a, *b) / 30)); h = bearing(a, b)
                for i in range(n):
                    at = a[0] + (b[0] - a[0]) * (i + .5) / n, a[1] + (b[1] - a[1]) * (i + .5) / n
                    out[label].append((*at, h))
                    if 'o' not in f[2]: out[label].append((*at, (h + 180) % 360))
    return out


def read_more(rows, shift, by, keep, views, reader):
    """量不出來的位置交給判讀模型；把握夠高、而且前後的結果都一樣才採用，直接加進 keep"""
    held = {(r['lat'], r['lon'], r['way'][1], r['head']) for r in keep}; todo = []
    for v in by.values():
        for r in v:
            x = views.get((r['lat'], r['lon'], r['way'][1], r['back']))
            if x is None or (r['lat'], r['lon'], r['way'][1], r['head']) in held: continue
            e, n = shift.get((int(r['lat'] * 100), int(r['lon'] * 100)), (0, 0)); h = math.radians(r['head']); at = e * math.cos(h) - n * math.sin(h)
            off = [(-s if r['back'] else s) + at for s in r['off']][:4]; todo.append((r, x, [at, float(r['one'])] + off + [lanes_read.NONE] * (4 - len(off))))
    got = []
    for i in range(0, len(todo), 512):
        part = todo[i:i + 512]
        for (r, _, _), g in zip(part, reader(np.stack([t[1] for t in part]), np.array([t[2] for t in part], np.float32))):
            if g and g[2] >= READ[0]: got.append((r, g))
    both = C.defaultdict(list); put = 0
    for r in keep: both[r['name']].append((r, r['lanes'], 1.))
    for r, g in got: both[r['name']].append((r, g[0], g[2]))
    for r, g in got:
        near = [(d, l) for q, l, sure in both[r['name']] if q is not r and turn(q['head'], r['head']) < 40 and (d := meters(r['lat'], r['lon'], q['lat'], q['lon'])) < 200]; same = sum(l == g[0] for _, l in near)
        # 量到的和讀到的不同時不採用
        if r['lanes'] and r['lanes'] != g[0] or same * 4 < len(near) * 3 or not same and g[2] < READ[1] or any(l != g[0] and d < 60 for d, l in near): continue
        r.update(lanes=g[0], div=g[1], text='', bad='', rest=0); keep.append(r); put += 1
    print('模型讀到', len(got), '／', len(todo), '採用', put, flush=True)


# 判讀模型的把握要多高才採用：前後有相同結果時、旁邊都沒有結果時
READ = .9, .97
# 汽車專用的快速公路：最外側兩條實線之間是路肩，不是慢車道
FAST = re.compile('快速公路|快速道路|中投公路')


def gather(source, rows, boxes, cpu=None, views=None, reader=None):
    """採用的車道，寫成 aerial.tsv 的列；另回傳每條路所有位置的結果"""
    shift = shifts(rows); by, keep = choose(rows, shift)
    if reader: read_more(rows, shift, by, keep, views, reader)
    for r in keep:
        if r['one'] and r['lanes'][-1:] == 'l' and len(r['lanes']) > 1 and FAST.search(r['name']): r.update(lanes=r['lanes'][:-1], div=r['div'][:-1], text=r['text'][:-1], bad=SPARE, rest=APRON[0])
    year = years(boxes, cpu); lines = lines_of(source, {r['name'] for r in keep}, boxes)
    held = C.defaultdict(list)
    for r in keep: held[r['name']].append(r)
    out = []
    for name, v in held.items():
        for r in v: r['ban'] = banned(r['lanes'], r['text'])
        like = lambda a, b, far: len(a['lanes']) == len(b['lanes']) and turn(a['head'], b['head']) < 40 and meters(a['lat'], a['lon'], b['lat'], b['lon']) < far
        # 「禁行機車」每隔一段才寫一次：前後都有，或就在旁邊的，同樣車道數才算
        seen = {id(r): r['ban'] for r in v}
        for r in v:
            if seen[id(r)]: continue
            near = [(meters(r['lat'], r['lon'], q['lat'], q['lon']), q) for q in v if seen[id(q)] and like(r, q, 320)]
            if not near: continue
            d, q = min(near, key=lambda n: n[0]); two = [p for _, p in near if turn(bearing((r['lat'], r['lon']), (p['lat'], p['lon'])), bearing((r['lat'], r['lon']), (q['lat'], q['lon']))) > 120]
            if d < 120 or two: r['ban'] = min([seen[id(q)]] + [seen[id(p)] for p in two])
        rest = [q for q in by[name] if q['lanes'] and not any(q is k for k in v)]; put = [(r['lat'], r['lon'], r['head'], r) for r in v]
        # App 只用 70 公尺內的結果；前後兩處車道數相同、中間沒有不同結果時，補上中間的路段
        for i, a in enumerate(v):
            for b in v[i + 1:]:
                gap = meters(a['lat'], a['lon'], b['lat'], b['lon'])
                if gap < 60 or not like(a, b, 260): continue
                between = lambda la, lo, h: turn(h, a['head']) < 45 and (x := meters(la, lo, a['lat'], a['lon'])) < gap and (y := meters(la, lo, b['lat'], b['lon'])) < gap and x + y < gap * 1.12 + 6 and (x, y)
                if any(len(q['lanes']) != len(a['lanes']) and between(q['lat'], q['lon'], q['head']) for q in v + rest): continue
                for la, lo, h in lines[name]:
                    d = between(la, lo, h)
                    if d and min(d) > 40: put.append((la, lo, round(h) % 360, a if d[0] < d[1] else b))
        done = []
        for la, lo, h, r in put:
            if r is not None and any(turn(h, h2) < 45 and meters(la, lo, a2, o2) < 40 for a2, o2, h2 in done): continue
            y = year(la, lo) or 1
            done.append((la, lo, h)); out.append('\t'.join([name, f'{la:.5f}', f'{lo:.5f}', str(h % 360), str(y), ''.join('n' if i < r['ban'] else c for i, c in enumerate(r['lanes'])), r['div']] + ['e'] * (r['bad'] == SPARE and APRON[0] <= r['rest'] <= APRON[1])))
    lanes = C.Counter(len(l.split('\t')[5]) for l in out); print('寫入', len(out), '（原位置', len(keep), '） 車道數', dict(sorted(lanes.items())), '有慢車道', sum('l' in l.split('\t')[5] for l in out), '有禁行機車', sum('n' in l.split('\t')[5] for l in out), flush=True)
    return out, by


def select(source, *files):
    rows, boxes = load(files); out, _ = gather(source, rows, boxes); target = HERE / 'aerial.tsv'; old = target.read_text().splitlines() if target.exists() else []
    inside = lambda l: any(s <= float(f[1]) < n and w <= float(f[2]) < e for f in (l.split('\t'),) for s, n, w, e in boxes)
    kept = [l for l in old if not inside(l)]; target.write_text('\n'.join(sorted(kept + out)) + '\n')
    print('其他範圍保留', len(kept))


def merge():
    """只換掉 v1/limits.bin 裡判讀的車道，其他內容不動"""
    path = HERE / 'v1' / 'limits.bin'; data = path.read_bytes(); pack = roads.Pack(); cells = C.defaultdict(set); before = 0
    for k, lines in roads.read(data):
        for l in lines:
            if l.startswith(VIEWED): before += 1
            else: cells[k].add(l)
    after = viewed(cells); pack.cells = {k: sorted(v) for k, v in cells.items() if v}; pack.roads = struct.unpack_from('>iiqi', data)[3]; new = pack.data(int(time.time() * 1000)); path.write_bytes(new)
    print('判讀的車道', before, '→', after, '列，', len(data), '→', len(new), 'bytes'); tools.manifest()


# 雲端定期更新：0.02 度一格，記下航照圖磚的雜湊，換了新影像或判讀方法改版就重看那一格
CELL, BLOCK, SIDE = 50, 8, .006
METHOD = '3'  # 判讀方法或模型改了就加一，之後幾次執行會把全部重看一遍
CELLS = HERE / 'aerial_cells.tsv'


def print_of(cell):
    """格子裡固定三張圖磚的雜湊；下載不到回傳空字串"""
    out = ''
    for u, v in ((.25, .3), (.5, .7), (.8, .45)):
        x, y = world((cell[0] + u) / CELL, (cell[1] + v) / CELL)
        try: out += hashlib.sha256(load_tile(int(x // 256), int(y // 256)).read_bytes()).hexdigest()[:8]
        except OSError: return ''
    return out


def road_cells(source, kinds):
    """有路要判讀的格子，裡面大約有幾公尺"""
    out = C.Counter(); seen = set()
    for _, lines in roads.read(Path(source).read_bytes()):
        for l in lines:
            if l[:2] == 'Z\t' or l in seen: continue
            seen.add(l); f = l.split('\t')
            if f[2][0] not in kinds or any(c in f[2] for c in 'tkn'): continue
            p = points(f[16])
            for a, b in zip(p, p[1:]): out[math.floor((a[0] + b[0]) / 2 * CELL), math.floor((a[1] + b[1]) / 2 * CELL)] += meters(*a, *b)
    return out


def update(source, seconds, kinds='PST', most='9999'):
    """只看有新航照的格子，再看還沒用目前方法看過的；時間到就停，下次接著做"""
    t0 = time.time(); until = t0 + float(seconds); CACHE.mkdir(parents=True, exist_ok=True); target = HERE / 'aerial.tsv'
    state = {(int(f[0]), int(f[1])): f[2:] for f in (l.split('\t') for l in CELLS.read_text().splitlines())} if CELLS.exists() else {}
    cells = [c for c, n in road_cells(source, kinds).items() if n > 60]
    with ThreadPoolExecutor(6) as pool: prints = dict(zip(cells, pool.map(print_of, cells)))
    bad = sum(not v for v in prints.values())
    if bad > len(cells) * .05: raise SystemExit(f'航照連不上：{bad}／{len(cells)} 格')
    fresh = {c for c, v in prints.items() if v and c in state and state[c][0] != v}; old = {c for c, v in prints.items() if v and c not in fresh and (c not in state or state[c][1] != METHOD)}
    print('格子', len(cells), '有新航照', len(fresh), '還沒用目前方法看過', len(old), round(time.time() - t0), '秒', flush=True)
    blocks = C.defaultdict(set)
    for c in fresh | old: blocks[c[0] // BLOCK, c[1] // BLOCK].add(c)
    order = sorted(blocks, key=lambda b: (-len(blocks[b] & fresh), -len(blocks[b]), b))[:int(most)]; net = lanes_net.Net(); reader = lanes_read.Reader(); done = lost = 0; lines = target.read_text().splitlines(); first = len(lines); cell = lambda f: (math.floor(float(f[1]) * CELL), math.floor(float(f[2]) * CELL))
    with ProcessPoolExecutor(os.cpu_count(), mp_context=multiprocessing.get_context('spawn')) as cpu:
        for b in order:
            if time.time() > until: break
            due = blocks[b]; a, o = [c[0] for c in due], [c[1] for c in due]; box = min(a) / CELL - SIDE, (max(a) + 1) / CELL + SIDE, min(o) / CELL - SIDE, (max(o) + 1) / CELL + SIDE; ways = Ways(source, box); text = []; views = {}
            # 邊緣多看一點，前後才比得出一不一致
            wide = lambda j: any((math.floor((j['lat'] + u) * CELL), math.floor((j['lon'] + v) * CELL)) in due for u in (-SIDE, 0, SIDE) for v in (-SIDE, 0, SIDE))
            jobs = [j for j in ways.jobs(kinds, box) if (not j['odd'] or j['last']) and wide(j)]; fail = work(ways, jobs, cpu, lambda j, r: text.append(line(j, r)), net=net, views=views); n = len(jobs); rows = parse(text); held = C.defaultdict(list); seen = C.defaultdict(list)
            for r in choose(rows, shifts(rows))[1]: held[r['name']].append((r['lat'], r['lon'], r['head']))
            for r in rows: seen[r['way'][1]].append((r['lat'], r['lon']))
            jobs = [j for j in ways.jobs(kinds, box, held) if wide(j) and not any(meters(j['lat'], j['lon'], *q) < 15 for q in seen[str(j['way'])])]; fail += work(ways, jobs, cpu, lambda j, r: text.append(line(j, r)), net=net, views=views); n += len(jobs)
            if fail > n * .02: lost += 1; print('下載不完整，下次再看', b, fail, n, flush=True); continue
            new, by = gather(source, parse(text), [box], cpu, views, reader) if text else ([], {}); new = [l for l in new if cell(l.split('\t')) in due]; before = [l for l in lines if cell(l.split('\t')) in due]
            # 新航照被樹或車擋住、看不出來的地方，用目前方法看過的舊結果先留著（年份照舊）；新的看出來不同就換掉
            near = lambda f, r, far: turn(int(f[3]), r[2]) < 45 and meters(float(f[1]), float(f[2]), r[0], r[1]) < far; got = C.defaultdict(list); stay = []; here = {w[0][0] or w[0][1] for w in ways.ways}
            for l in new: f = l.split('\t'); got[f[0]].append((float(f[1]), float(f[2]), int(f[3])))
            for l in before:
                f = l.split('\t')
                if cell(f) in fresh and state[cell(f)][1] == METHOD and int(f[4]) >= time.gmtime().tm_year - 4 and f[0] in here and not any(near(f, r, 60) for r in got[f[0]]) and not any(r['lanes'] and len(r['lanes']) != len(f[5]) and near(f, (r['lat'], r['lon'], r['head']), 90) for r in by.get(f[0], ())): stay.append(l)
            gone = set(before); lines = [l for l in lines if l not in gone] + new + stay; done += len(due); today = time.strftime('%Y-%m-%d', time.gmtime())
            for c in due: state[c] = [prints[c], METHOD, today]
            target.write_text('\n'.join(sorted(lines)) + '\n'); CELLS.write_text(''.join(f'{a}\t{o}\t' + '\t'.join(v) + '\n' for (a, o), v in sorted(state.items())))
            print('完成', b, len(due), '格', len(before), '→', len(new), '＋保留', len(stay), '列；共', done, '／', len(fresh | old), '格', round(time.time() - t0), '秒', flush=True)
    print('這次看了', done, '格，', first, '→', len(lines), '列，下載不完整', lost, '區')
    if len(lines) < first * .7: raise SystemExit('少太多，不更新')


def publish():
    """aerial.tsv 有變才併入 v1；車道以外的內容必須一字不差，否則不更新"""
    other = lambda: {(k, l) for k, lines in roads.read((HERE / 'v1' / 'limits.bin').read_bytes()) for l in lines if not l.startswith(VIEWED)}
    want = C.defaultdict(set); viewed(want); have = C.defaultdict(set)
    for k, lines in roads.read((HERE / 'v1' / 'limits.bin').read_bytes()):
        for l in lines:
            if l.startswith(VIEWED): have[k].add(l)
    if want == have: print('車道沒有變'); return
    for l in (HERE / 'aerial.tsv').read_text().splitlines():
        f = l.split('\t')
        if len(f) not in (7, 8) or not (21.8 < float(f[1]) < 26.5 and 118 < float(f[2]) < 122.2 and 0 <= int(f[3]) < 360 and 1 <= len(f[5]) <= 6 and not set(f[5]) - set('.ln') and len(f[6]) == len(f[5]) - 1): raise SystemExit('內容不對：' + l)
    before = other(); merge()
    if other() != before: raise SystemExit('車道以外的內容變了，不更新')
    j = json.loads((HERE / 'v1' / 'addons.json').read_text())
    for name, v in {**j['files'], **j['more']}.items():
        if hashlib.sha256((HERE / 'v1' / name).read_bytes()).hexdigest() != v: raise SystemExit('雜湊不對：' + name)


def choose(rows, shift):
    """每個方向挑一組，前後一致的才留"""
    by = C.defaultdict(list); why = C.Counter()
    for r in rows:
        e, n = shift.get((int(r['lat'] * 100), int(r['lon'] * 100)), (0, 0)); h = math.radians(r['head']); at = e * math.cos(h) - n * math.sin(h)
        for back, g in enumerate(pick(r, shift)):
            why['無' if g is None else '模型看的不同' if g[3] in ('', SPARE) and len(g) > 8 and not g[8] else g[3] or '可用'] += 1
            if g and len(g) > 8 and not g[8]: g = None
            by[r['name']].append(dict(r, back=back, head=(r['head'] + 180 * back) % 360, lanes=g[0] if g and g[3] in ('', SPARE) else '', div=g[1] if g else '', text=g[2] if g else '', bad=g[3] if g else '無', rest=g[7] if g and len(g) > 7 else 0, sure=bool(g) and centered(r, back, g), gap=g[4] - (-at if back else at) if g else 0, span=(g[4], g[5]) if g else None))
    keep = []
    for name, v in by.items():
        for r in v:
            if not r['lanes']: continue
            near = [q for q in v if q is not r and q['lanes'] and turn(q['head'], r['head']) < 40 and meters(r['lat'], r['lon'], q['lat'], q['lon']) < 320]
            same = [q for q in near if len(q['lanes']) == len(r['lanes'])]
            # 前後至少一處一致，且多數一致；或圖資寫的總數相同。中線只看得到一側的，附近要有兩側都看得到、位置也一樣的才算
            # 路口前車道數會變多：90 公尺內有第二處相同、而且不比附近少，也算
            usual = C.Counter(len(q['lanes']) for q in near).most_common(1)[0][0] if near else 0
            more = not r['bad'] and len(r['lanes']) >= usual and any(meters(r['lat'], r['lon'], q['lat'], q['lon']) < 90 for q in same)
            if (same and (len(same) * 2 >= len(near) or more) and (r['sure'] or any(q['sure'] and abs(q['gap'] - r['gap']) < 1.3 for q in same))) or (r['one'] and r['total'] == len(r['lanes'])): keep.append(r)
    print('位置', len(rows), dict(why.most_common()), '採用', len(keep)); return by, keep


if __name__ == '__main__': dict(scan=scan, select=select, merge=merge, publish=publish, update=update)[sys.argv[1]](*sys.argv[2:])
