#!/usr/bin/env python3
# ncm_app.py <app_dir> [--demo]
# NetEase Cloud Music client for RG35XX SP.
# Screens: HOME (modules) -> LIST (module tracks) -> PLAYER (with lyrics)
# Renders bgr24 frames to stdout for ffplay, talks to mpv over its IPC socket.
import sys, os, json, ast, time, zlib, struct, socket, subprocess, threading, math

APP = sys.argv[1]
DEMO = '--demo' in sys.argv
W, H = 640, 480

# ---------------- palette ----------------
BLACK   = (0, 0, 0)
CARD_R  = (34, 12, 30)      # BGR of #1E0C22? no: keep simple red #C20C0C -> (12,12,194)
CARD_RED = (12, 12, 194)
CARD_WHT = (245, 245, 245)
FG      = (236, 236, 236)
DARK_TX = (20, 20, 20)
ACC     = (248, 180, 138)
DIM     = (120, 132, 148)
LINE    = (60, 60, 60)
HILITE  = (80, 220, 255)    # highlight border, BGR -> #FFDC50-ish warm
WARN    = (60, 60, 220)
# light theme (now bar / player / lyrics)
WBG   = (242, 242, 242)
WFG   = (32, 32, 32)
WSUB  = (120, 120, 120)
WACC  = (40, 30, 200)      # netease red #C81E28-ish
WLINE = (206, 206, 206)

# ---------------- font (packed 1-bit masks) ----------------
def load_font(app):
    chars, masks, cell, rowb = [], b'', 0, 0
    try:
        raw = zlib.decompress(open(os.path.join(app, 'ncm_font.bin.gz'), 'rb').read(), 31)
        cell, rowb = struct.unpack_from('<HH', raw, 0)
        masks = raw[4:]
        chars = open(os.path.join(app, 'ncm_font.txt'), encoding='utf-8').read().split('\n')
        if chars and chars[-1] == '':
            chars.pop()
    except Exception:
        pass
    return chars, masks, cell, rowb

CHARS, MASKS, CELL, ROWB = load_font(APP)
IDS = {c: i for i, c in enumerate(CHARS)}

TARGET = None

def put(x, y, color):
    if 0 <= x < W and 0 <= y < H:
        o = (y * W + x) * 3
        TARGET[o:o + 3] = bytes(color)

def rect(x0, y0, x1, y1, color):
    x0 = max(0, x0); y0 = max(0, y0); x1 = min(W, x1); y1 = min(H, y1)
    if x1 <= x0:
        return
    for y in range(y0, y1):
        o = (y * W + x0) * 3
        TARGET[o:o + (x1 - x0) * 3] = bytes(color) * (x1 - x0)

def _span(y, x0, y0, x1, y1, r):
    """horizontal extent of a rounded rect at row y (one sqrt per row)"""
    if y < y0 or y >= y1:
        return None
    if y < y0 + r:
        dy = (y0 + r) - y - 1
    elif y >= y1 - r:
        dy = y - (y1 - r)
    else:
        return x0, x1
    dy = min(dy, r)
    inset = r - int(math.sqrt(max(0.0, r * r - dy * dy)))
    return x0 + inset, x1 - inset

def _fill_span(y, sx, ex, color):
    if ex <= sx or y < 0 or y >= H:
        return
    sx = max(0, sx)
    ex = min(W, ex)
    if ex <= sx:
        return
    o = (y * W + sx) * 3
    TARGET[o:o + (ex - sx) * 3] = bytes(color) * (ex - sx)

def rounded_fill(x0, y0, x1, y1, r, color):
    r = max(0, min(r, (x1 - x0) // 2, (y1 - y0) // 2))
    for y in range(y0, y1):
        sp = _span(y, x0, y0, x1, y1, r)
        if sp:
            _fill_span(y, sp[0], sp[1], color)

def rounded_border(x0, y0, x1, y1, r, color, t=2):
    r = max(0, min(r, (x1 - x0) // 2, (y1 - y0) // 2))
    ir = max(1, r - t)
    for y in range(y0, y1):
        sp = _span(y, x0, y0, x1, y1, r)
        if not sp:
            continue
        isp = _span(y, x0 + t, y0 + t, x1 - t, y1 - t, ir)
        if isp is None:
            _fill_span(y, sp[0], sp[1], color)
        else:
            _fill_span(y, sp[0], isp[0], color)
            _fill_span(y, isp[1], sp[1], color)

def frame_rect(x0, y0, x1, y1, color, t=2):
    rect(x0, y0, x1, y0 + t, color)
    rect(x0, y1 - t, x1, y1, color)
    rect(x0, y0, x0 + t, y1, color)
    rect(x1 - t, y0, x1, y1, color)

def _cw(ch, scale):
    return int((CELL / 2.0 if ord(ch) < 128 else CELL) * scale)

def tw(s, scale):
    return sum(_cw(c, scale) for c in s)

def draw(s, x, y, scale, color):
    step = 2 if scale < 0.75 else 1
    cx = x
    for ch in s:
        i = IDS.get(ch)
        if i is not None:
            base = i * CELL * ROWB
            xs = 2 if ord(ch) < 128 else 1
            for dy in range(0, CELL, step):
                row = base + dy * ROWB
                if row + ROWB > len(MASKS):
                    continue
                for dx in range(0, CELL, step * xs):
                    k = row + (dx >> 3)
                    if k < len(MASKS) and (MASKS[k] & (1 << (dx & 7))):
                        px = cx + dx // (step * xs)
                        py = y + dy // step
                        if 0 <= px < W:
                            put(px, py, color)
        cx += _cw(ch, scale)

def fit(s, max_w, scale):
    out = ''
    for ch in s:
        if tw(out + ch, scale) > max_w:
            return out[:-1] + '..' if out else s[:1]
        out += ch
    return out

def ring(cx, cy, r, color, t=2):
    for deg in range(0, 720):
        a = deg * math.pi / 360.0
        for k in range(t):
            put(cx + int((r - k) * math.cos(a)), cy + int((r - k) * math.sin(a)), color)

def tri_shape(cx, cy, w, h, color, right=True):
    """triangle with explicit width/height, centred on (cx, cy)"""
    for dy in range(h):
        t = abs(dy - (h - 1) / 2.0) / max(1.0, (h - 1) / 2.0)
        ww = max(1, int(w * (1.0 - t)))
        for dx in range(ww):
            put(cx + dx if right else cx - dx, cy + dy, color)

def button(cx, cy, r, kind, filled):
    """round control button; kind = prev / play / pause / next"""
    if filled:
        disc(cx, cy, r, WACC)
        fg = (245, 245, 245)
    else:
        ring(cx, cy, r, WFG, 2)
        fg = WFG
    w = int(r * 0.52)
    h = int(r * 0.92)
    if kind == 'play':
        tri_shape(cx - w // 2 + 1, cy - h // 2, w, h, fg, True)
    elif kind == 'pause':
        bw = max(3, r // 7)
        gap = max(3, r // 6)
        rect(cx - gap - bw, cy - h // 2, cx - gap, cy + h // 2, fg)
        rect(cx + gap, cy - h // 2, cx + gap + bw, cy + h // 2, fg)
    else:
        bar = max(3, r // 6)
        gap = max(2, r // 9)
        tw = int(r * 0.42)
        th = int(r * 0.80)
        total = bar + gap + tw
        left = cx - total // 2
        top = cy - th // 2
        if kind == 'prev':
            rect(left, top, left + bar, top + th, fg)
            tri_shape(left + bar + gap + tw, top, tw, th, fg, False)
        else:  # next
            tri_shape(left, top, tw, th, fg, True)
            rect(left + tw + gap, top, left + tw + gap + bar, top + th, fg)

def disc(cx, cy, r, color):
    for dy in range(-r, r + 1):
        dx = int(max(0, r * r - dy * dy) ** 0.5)
        for x in range(cx - dx, cx + dx + 1):
            put(x, cy + dy, color)

def tri_right(x, y, size, color):
    for dy in range(size):
        w = size - abs(dy - size // 2)
        for dx in range(w):
            put(x + dx, y + dy, color)

def tri_left(x, y, size, color):
    for dy in range(size):
        w = size - abs(dy - size // 2)
        for dx in range(w):
            put(x + size - dx, y + dy, color)

# ---------------- device status ----------------
_BATT = {'t': 0.0, 'v': None}

def battery():
    """cached for 15s: the sysfs read used to happen on every frame"""
    now = time.time()
    if _BATT['t'] and now - _BATT['t'] < 15:
        return _BATT['v']
    v = _read_battery()
    _BATT['t'] = now
    _BATT['v'] = v
    return v

def _read_battery():
    """any power_supply node that reports a capacity"""
    import glob
    cands = sorted(glob.glob('/sys/class/power_supply/*/capacity'))
    cands.sort(key=lambda p: (0 if 'batt' in p.lower() or 'axp' in p.lower() else 1))
    for p in cands:
        try:
            v = int(open(p).read().strip())
            if 0 <= v <= 100:
                return v
        except Exception:
            continue
    for p in glob.glob('/sys/class/power_supply/*/uevent'):
        try:
            for line in open(p):
                if line.startswith('POWER_SUPPLY_CAPACITY='):
                    v = int(line.split('=', 1)[1].strip())
                    if 0 <= v <= 100:
                        return v
        except Exception:
            continue
    return None

def clock_text():
    t = time.localtime()
    return time.strftime('%H:%M', t), time.strftime('%m月%d日 %a', t)

# ---------------- netease API ----------------
CTX = None
try:
    import ssl, urllib.request, urllib.parse
    CTX = ssl.create_default_context()
    CTX.check_hostname = False
    CTX.verify_mode = ssl.CERT_NONE
except Exception:
    pass

def read_conf():
    d = {}
    try:
        for line in open(os.path.join(APP, 'ncm.conf'), encoding='utf-8'):
            line = line.strip()
            if not line or line.startswith('#') or '=' not in line:
                continue
            k, v = line.split('=', 1)
            d[k.strip()] = v.strip()
    except Exception:
        pass
    return d

CONF = read_conf()
COOKIE = CONF.get('COOKIE', '')
if not COOKIE:
    try:
        COOKIE = open(os.path.join(APP, 'cookie.txt')).read().strip()
    except Exception:
        COOKIE = ''
UID = CONF.get('NC_UID', '')
if not UID:
    try:
        UID = open(os.path.join(APP, 'uid.txt')).read().strip()
    except Exception:
        UID = ''

def api(path, timeout=12):
    if CTX is None:
        return None
    url = 'https://music.163.com' + path
    hdr = {'User-Agent': 'Mozilla/5.0', 'Referer': 'https://music.163.com/'}
    if COOKIE:
        hdr['Cookie'] = COOKIE
    try:
        req = urllib.request.Request(url, headers=hdr)
        with urllib.request.urlopen(req, timeout=timeout, context=CTX) as r:
            return json.loads(r.read().decode('utf-8', 'ignore'))
    except Exception:
        return None

def api_post(path, data, timeout=12):
    if CTX is None:
        return None
    url = 'https://music.163.com' + path
    hdr = {'User-Agent': 'Mozilla/5.0', 'Referer': 'https://music.163.com/',
           'Content-Type': 'application/x-www-form-urlencoded'}
    if COOKIE:
        hdr['Cookie'] = COOKIE
    try:
        body = urllib.parse.urlencode(data).encode()
        req = urllib.request.Request(url, data=body, headers=hdr)
        with urllib.request.urlopen(req, timeout=timeout, context=CTX) as r:
            return json.loads(r.read().decode('utf-8', 'ignore'))
    except Exception:
        return None

# ---------------- data model ----------------
LIST_TITLE = ''
LIST_IS_PLAYLISTS = False
MY_PLAYLISTS = []
MODULES = []          # [{'key':..,'title':..,'sub':..,'tracks':[(id,name,artist,dur)]}]
CUR_MODULE = 0
HOME_SEL = 0
LIST_SEL = 0
PLAYLIST = []         # current queue
CUR = 0
PLAYING = False
POS = 0.0
DUR = 0.0
LIKED = set()
LYRICS = []           # [(sec, text)]
SHOW_LYRICS = False
MODE = 'home'         # home | list | player
STATUS = '正在载入...'
COVER = None          # (w,h,bytearray bgr) current cover
COVER_ID = None
SKIP_STREAK = 0
STALL_T = 0.0
LAST_POS = 0.0
VERSION = 'v1.0'
GITHUB = 'github.com/a173987'
PROFILE = {}
AVATAR = None
LOADING = {'active': False, 'title': '', 'key': '', 'cancel': False, 'deadline': 0.0}
LIST_KEY = ''
LOAD_GEN = 0
PL_SEL = 0
PL_REV = 0
ABOUT_SEL = 0

def track_key(t):
    return t[0]

def set_playlist(tracks, start=0):
    global PLAYLIST, CUR
    PLAYLIST = tracks
    CUR = max(0, min(start, len(tracks) - 1)) if tracks else 0

def cur_track():
    if 0 <= CUR < len(PLAYLIST):
        return PLAYLIST[CUR]
    return (None, '-', '-', 0)

# ---------------- mpv IPC ----------------
class Mpv:
    def __init__(self):
        self.path = '/tmp/ncm_mpv.sock'
        self.proc = None
        self.req_id = 0
        self.lock = threading.Lock()

    def start(self):
        try:
            os.unlink(self.path)
        except Exception:
            pass
        args = ['mpv', '--idle=yes', '--no-video', '--no-terminal',
                '--ao=alsa', '--input-ipc-server=' + self.path,
                '--volume=100', '--msg-level=all=error']
        try:
            self.proc = subprocess.Popen(args, stdout=subprocess.DEVNULL,
                                         stderr=subprocess.DEVNULL)
        except Exception:
            self.proc = None
            return False
        for _ in range(50):
            if os.path.exists(self.path):
                return True
            time.sleep(0.1)
        return False

    def cmd(self, *parts):
        with self.lock:
            try:
                s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                s.settimeout(0.6)
                s.connect(self.path)
                self.req_id += 1
                payload = json.dumps({'command': list(parts), 'request_id': self.req_id})
                s.sendall(payload.encode() + b'\n')
                buf = b''
                while True:
                    chunk = s.recv(4096)
                    if not chunk:
                        break
                    buf += chunk
                    if b'\n' in buf:
                        break
                s.close()
                for line in buf.split(b'\n'):
                    if not line.strip():
                        continue
                    try:
                        obj = json.loads(line.decode('utf-8', 'ignore'))
                    except Exception:
                        continue
                    if obj.get('request_id') == self.req_id:
                        return obj.get('data')
            except Exception:
                return None
        return None

    def load(self, url):
        self.cmd('loadfile', url, 'replace')

    def pause(self, flag):
        self.cmd('set_property', 'pause', flag)

    def seek(self, sec):
        self.cmd('seek', sec, 'absolute')

MPV = Mpv()

# ---------------- data loading ----------------
def song_tuple(s):
    arts = s.get('ar') or s.get('artists') or []
    artist = '/'.join(a.get('name', '') for a in arts) if arts else ''
    name = s.get('name') or '?'
    dur = (s.get('dt') or s.get('duration') or 0)
    if dur > 1000:
        dur = dur // 1000
    return (s.get('id'), name, artist, dur)

def fetch_module_tracks(key):
    if DEMO:
        return demo_tracks()
    out = []
    if key == 'daily':
        d = api('/api/v2/discovery/recommend/songs') or {}
        for s in (d.get('data') or {}).get('dailySongs') or []:
            out.append(song_tuple(s))
    elif key == 'liked':
        out = fetch_liked()
        LIKED.update(str(t[0]) for t in out)
    elif key.startswith('pl:'):
        pid = key.split(':', 1)[1]
        d = api('/api/playlist/detail?id=%s' % pid) or {}
        for s in (d.get('result') or {}).get('tracks') or []:
            out.append(song_tuple(s))
    return out

DEMO_SONGS = [
    ('1', '海屿你', '马也_Crabbit', 295),
    ('2', '我不难过', '孙燕姿', 291),
    ('3', '两 难', '加木', 243),
    ('4', '99', 'TizzyT', 201),
    ('5', '愿与愁', '林俊杰', 280),
    ('6', '还是会想你', '林达浪/h3R3', 252),
    ('7', '晴天', '周杰伦', 269),
    ('8', '夜曲', '周杰伦', 227),
    ('9', '稻香', '周杰伦', 223),
    ('10', '倔强', '五月天', 263),
]

def demo_tracks():
    return list(DEMO_SONGS)

LIKED_CACHE = os.path.join(APP, 'liked.json')

def fetch_my_playlists():
    """账号下的全部歌单（含「我喜欢的音乐」）"""
    global MY_PLAYLISTS
    uid = current_uid()
    stamp = int(time.time() * 1000)
    d = api('/api/user/playlist?uid=%s&limit=1000&_t=%d' % (uid, stamp)) or {}
    items = []
    for pl in d.get('playlist') or []:
        if not pl.get('id'):
            continue
        creator = (pl.get('creator') or {}).get('userId')
        tag = '创建' if str(creator) == str(uid) else '收藏'
        items.append({'key': 'pl:%s' % pl['id'],
                      'pid': pl['id'],
                      'title': pl.get('name') or '歌单',
                      'sub': '%d 首 · %s' % (pl.get('trackCount') or 0, tag),
                      'tracks': None})
    MY_PLAYLISTS = items
    globals()['PL_REV'] = globals().get('PL_REV', 0) + 1
    sys.stderr.write('playlists: %d from api (uid=%r code=%s)\n'
                     % (len(items), uid, d.get('code')))
    return items

def current_uid():
    """UID from ncm.conf / uid.txt, falling back to the logged-in account"""
    global UID
    if UID:
        return UID
    uid = (PROFILE.get('id') or '').strip()
    if uid and uid != '-':
        UID = uid
        return UID
    fetch_profile()
    uid = (PROFILE.get('id') or '').strip()
    if uid and uid != '-':
        UID = uid
    sys.stderr.write('uid: resolved %r\n' % UID)
    return UID

def fetch_liked(limit=1000):
    """收藏歌曲。likelist 已下线（404），依次尝试：
       1) /api/song/like/get      旧点赞接口
       2) 账号歌单里 specialType=5 的「我喜欢的音乐」+ /api/playlist/detail
       3) 本地 liked.json 缓存
    """
    tracks = []
    ids = []
    uid = current_uid()
    stamp = int(time.time() * 1000)

    d = api('/api/song/like/get?uid=%s&_t=%d' % (uid, stamp)) or {}
    ids = d.get('ids') or []
    sys.stderr.write('liked: like/get code=%s ids=%d (uid=%r cookie=%d)\n'
                     % (d.get('code'), len(ids), uid, len(COOKIE or '')))

    if not ids:
        pl = api('/api/user/playlist?uid=%s&limit=1000&_t=%d' % (uid, stamp)) or {}
        special = None
        for pl_item in pl.get('playlist') or []:
            if pl_item.get('specialType') == 5:
                special = pl_item.get('id')
                break
        sys.stderr.write('liked: special playlist=%r\n' % special)
        if special:
            det = api('/api/playlist/detail?id=%s&_t=%d' % (special, stamp)) or {}
            res = det.get('result') or {}
            for tr in res.get('tracks') or []:
                tracks.append(song_tuple(tr))
            if tracks:
                sys.stderr.write('liked: %d tracks from playlist detail\n' % len(tracks))
            for tid in res.get('trackIds') or []:
                if isinstance(tid, dict) and tid.get('id'):
                    ids.append(tid['id'])

    if ids and not tracks:
        ids = ids[:limit]
        for i in range(0, len(ids), 100):
            chunk = ids[i:i + 100]
            q = urllib.parse.quote('[' + ','.join(str(x) for x in chunk) + ']')
            det = api('/api/song/detail?ids=' + q) or {}
            for s in det.get('songs') or []:
                tracks.append(song_tuple(s))

    if not tracks:
        sys.stderr.write('liked: nothing from the api (uid=%r cookie=%s)\n'
                         % (uid, bool(COOKIE)))
        try:
            cached = json.load(open(LIKED_CACHE, encoding='utf-8'))
            sys.stderr.write('liked: %d tracks from cache\n' % len(cached))
            return [tuple(x) for x in cached]
        except Exception:
            return []

    sys.stderr.write('liked: loaded %d tracks\n' % len(tracks))
    try:
        json.dump(tracks, open(LIKED_CACHE, 'w', encoding='utf-8'), ensure_ascii=False)
    except Exception:
        pass
    return tracks

def liked_count_hint():
    try:
        cached = json.load(open(LIKED_CACHE, encoding='utf-8'))
        return '%d 首' % len(cached)
    except Exception:
        return '收藏的歌'

def build_modules():
    global MODULES, STATUS
    global MY_PLAYLISTS
    mods = [
        {'key': 'daily', 'title': '每日推荐', 'sub': '今天听什么', 'tracks': None},
        {'key': 'liked', 'title': '我喜欢的音乐', 'sub': liked_count_hint(), 'tracks': None},
        {'key': 'lists', 'title': '我的歌单', 'sub': '同步自网易云', 'tracks': None},
        {'key': 'me', 'title': '我的', 'sub': '账号与设置', 'tracks': None},
    ]
    if not DEMO:
        d = api('/api/user/playlist?uid=%s&limit=1000' % current_uid()) or {}
        mine = []
        for pl in d.get('playlist') or []:
            if pl.get('id'):
                mine.append({'key': 'pl:%s' % pl['id'],
                             'title': pl.get('name') or '歌单',
                             'sub': '%d 首' % (pl.get('trackCount') or 0),
                             'tracks': None})
        MY_PLAYLISTS = mine
        if mine:
            mods[2]['sub'] = '%d 个歌单' % len(mine)
            mods[3]['sub'] = mine[0]['title']
        nick = ''
        prof = api('/api/user/account') or {}
        acc = prof.get('account') or {}
        nick = acc.get('userName') or ''
        if nick:
            mods[3]['sub'] = nick
    MODULES_ALL['main'] = mods
    MODULES[:] = mods

MODULES_ALL = {'lists': []}

# ---------------- cover art ----------------
def _bmp_to_bgr(blob, size):
    """24/32 bit BMP -> size*size bgr bytes (nearest sampling)"""
    try:
        off = struct.unpack_from('<I', blob, 10)[0]
        w, h = struct.unpack_from('<ii', blob, 18)
        bpp = struct.unpack_from('<H', blob, 28)[0]
        if bpp not in (24, 32):
            return None
        aw, ah = abs(w), abs(h)
        bottomup = h > 0
        stride = ((aw * bpp // 8) + 3) // 4 * 4
        out = bytearray(size * size * 3)
        for y in range(size):
            sy = y * ah // size
            row = (ah - 1 - sy) if bottomup else sy
            base = off + row * stride
            for x in range(size):
                sx = x * aw // size
                s = base + sx * (bpp // 8)
                if s + 3 > len(blob):
                    continue
                d = (y * size + x) * 3
                out[d] = blob[s]
                out[d + 1] = blob[s + 1]
                out[d + 2] = blob[s + 2]
        return bytes(out)
    except Exception:
        return None

def fetch_profile():
    """account id / nickname / avatar for the 我的 screen"""
    global PROFILE, AVATAR
    if DEMO:
        PROFILE = {'id': '1234567', 'nick': 'Demo 用户', 'logged': True}
        return
    try:
        # /api/user/account is gone on some gateways; nuser is what the web uses
        d = api('/api/nuser/account/get')
        if not d or d.get('code') != 200:
            d = api('/api/user/account') or {}
        acc = d.get('account') or {}
        prof = d.get('profile') or {}
        uid = prof.get('userId') or acc.get('id') or UID or ''
        nick = prof.get('nickname') or acc.get('userName') or ''
        av = prof.get('avatarUrl') or acc.get('avatarUrl') or ''
        logged = bool(uid and (prof or acc))
        PROFILE = {'id': str(uid or '-'), 'nick': nick, 'logged': logged}
        if uid and not UID:
            globals()['UID'] = str(uid)
            try:
                with open(os.path.join(APP, 'uid.txt'), 'w', encoding='utf-8') as f:
                    f.write(str(uid))
                sys.stderr.write('profile: uid.txt filled with %s\n' % uid)
            except Exception:
                pass
        sys.stderr.write('profile: code=%s logged=%s id=%s nick=%r\n'
                         % (d.get('code'), logged, PROFILE['id'], nick))
        if not logged:
            sys.stderr.write('profile: not logged in (cookie may be expired)\n')
            return
        if not av:
            return
        jpg = '/tmp/ncm_avatar.jpg'
        req = urllib.request.Request(av + '?param=110y110',
                                     headers={'User-Agent': 'Mozilla/5.0'})
        with urllib.request.urlopen(req, timeout=15, context=CTX) as r:
            blob = r.read()
        open(jpg, 'wb').write(blob)
        import jpgdec
        AVATAR = (110, 110, jpgdec.to_square_rgb(blob, 110))
        sys.stderr.write('profile: avatar ok (%d bytes)\n' % len(blob))
    except Exception as e:
        sys.stderr.write('profile: failed %s\n' % e)

def cover_for(song_id, size=180):
    """Download the album cover and decode it with ffmpeg into raw bgr."""
    if not song_id or DEMO:
        return None
    path = '/tmp/ncm_cover_%s.raw' % song_id
    if os.path.exists(path):
        try:
            data = open(path, 'rb').read()
            if len(data) >= size * size * 3:
                return (size, size, data[:size * size * 3])
        except Exception:
            pass
    # bracket encoding matters: some gateways reject bare []
    det = api('/api/song/detail?ids=%s' % urllib.parse.quote('[%s]' % song_id)) or {}
    songs = det.get('songs') or []
    if not songs:
        det = api('/api/song/detail?ids=%s' % song_id) or {}
        songs = det.get('songs') or []
    if not songs:
        sys.stderr.write('cover: song detail empty for %s\n' % song_id)
        return None
    al = songs[0].get('al') or songs[0].get('album') or {}
    url = al.get('picUrl')
    sys.stderr.write('cover: picUrl=%r\n' % (url[:70] if url else None))
    if not url:
        return None
    jpg = '/tmp/ncm_cover_%s.jpg' % song_id
    hdr = {'User-Agent': 'Mozilla/5.0', 'Referer': 'https://music.163.com/'}
    blob = b''
    # ?param lets netease resize server side: a 360px image decodes ~30x faster
    for cand in ('%s?param=%dy%d' % (url, size, size), url):
        try:
            req = urllib.request.Request(cand, headers=hdr)
            with urllib.request.urlopen(req, timeout=15, context=CTX) as r:
                blob = r.read()
            if len(blob) > 1000:
                sys.stderr.write('cover: got %d bytes from %s\n' % (len(blob), cand.split('?')[0][:50]))
                break
        except Exception as e:
            sys.stderr.write('cover: download failed %s\n' % e)
    try:
        open(jpg, 'wb').write(blob)
        sys.stderr.write('cover: url %s -> %d bytes\n' % (url[:60], len(blob)))
        if len(blob) < 1000:
            return None
    except Exception as e:
        sys.stderr.write('cover: download failed %s\n' % e)
        return None
    data = None
    # this ffmpeg build cannot write rawvideo/image2pipe, so the built-in
    # decoder is the primary path and ffmpeg is only a fallback
    try:
        import jpgdec
        t0 = time.time()
        data = jpgdec.to_square_rgb(open(jpg, 'rb').read(), size)
        sys.stderr.write('cover: python decode ok in %.1fs\n' % (time.time() - t0))
        try:
            open(path, 'wb').write(data)
        except Exception:
            pass
        return (size, size, data)
    except Exception as e:
        sys.stderr.write('cover: python decode failed %s\n' % e)
        data = None

    attempts = [
        ['ffmpeg', '-loglevel', 'error', '-i', jpg, '-vf', 'scale=%d:%d' % (size, size),
         '-f', 'rawvideo', '-pix_fmt', 'bgr24', '-'],
        ['ffmpeg', '-loglevel', 'error', '-i', jpg, '-s', '%dx%d' % (size, size),
         '-f', 'rawvideo', '-pix_fmt', 'bgr24', '-'],
        ['ffmpeg', '-loglevel', 'error', '-i', jpg, '-f', 'rawvideo',
         '-pix_fmt', 'bgr24', '-'],
    ]
    # 4th path: ffmpeg -> PPM on stdout (mjpeg decoder + ppm encoder only)
    try:
        r = subprocess.run(['ffmpeg', '-loglevel', 'error', '-i', jpg,
                            '-frames:v', '1', '-f', 'image2pipe', '-vcodec', 'ppm', '-'],
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=25)
        ppm = r.stdout or b''
        if ppm[:2] == b'P6':
            parts = ppm.split(b'\n', 3)
            w, h = [int(x) for x in parts[1].split()]
            px = parts[3]
            data = bytearray(size * size * 3)
            for y in range(size):
                sy = y * h // size
                for x in range(size):
                    sx = x * w // size
                    s = (sy * w + sx) * 3
                    d = (y * size + x) * 3
                    data[d] = px[s + 2]
                    data[d + 1] = px[s + 1]
                    data[d + 2] = px[s]
            sys.stderr.write('cover: ppm ok %dx%d\n' % (w, h))
            data = bytes(data)
            try:
                open(path, 'wb').write(data)
            except Exception:
                pass
            return (size, size, data)
        sys.stderr.write('cover: ppm rc=%d %s\n' % (r.returncode, (r.stderr or b'')[:160]))
    except Exception as e:
        sys.stderr.write('cover: ppm exception %s\n' % e)

    # 5th path: let ffmpeg write a BMP, then decode it here (no filters needed)
    try:
        bmp_path = '/tmp/ncm_cover_%s.bmp' % song_id
        r = subprocess.run(['ffmpeg', '-loglevel', 'error', '-y', '-i', jpg,
                            '-frames:v', '1', bmp_path],
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=25)
        if os.path.exists(bmp_path):
            data = _bmp_to_bgr(open(bmp_path, 'rb').read(), size)
            sys.stderr.write('cover: bmp path %s\n' % ('ok' if data else 'size mismatch'))
            if data:
                try:
                    open(path, 'wb').write(data)
                except Exception:
                    pass
                return (size, size, data)
        else:
            sys.stderr.write('cover: bmp path failed rc=%d %s\n'
                             % (r.returncode, (r.stderr or b'')[:160]))
    except Exception as e:
        sys.stderr.write('cover: bmp path exception %s\n' % e)

    for n, cmd in enumerate(attempts):
        try:
            raw = subprocess.run(cmd, stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, timeout=25)
        except Exception as e:
            sys.stderr.write('cover: attempt %d failed %s\n' % (n, e))
            continue
        if raw.returncode != 0:
            sys.stderr.write('cover: attempt %d rc=%d %s\n'
                             % (n, raw.returncode, (raw.stderr or b'')[:160]))
        out = raw.stdout or b''
        if len(out) == size * size * 3:
            data = out
            sys.stderr.write('cover: ok with attempt %d\n' % n)
            break
        # native size fallback: assume square, downscale by sampling
        if n == 2 and len(out) > 64 * 64 * 3:
            side = int((len(out) // 3) ** 0.5)
            if side > 0 and side * side * 3 <= len(out):
                data = bytearray(size * size * 3)
                for y in range(size):
                    sy = y * side // size
                    for x in range(size):
                        sx = x * side // size
                        s = (sy * side + sx) * 3
                        d = (y * size + x) * 3
                        data[d:d + 3] = out[s:s + 3]
                data = bytes(data)
                sys.stderr.write('cover: ok with native downscale %dpx\n' % side)
                break
        sys.stderr.write('cover: attempt %d gave %d bytes\n' % (n, len(out)))
    if data is None:
        # all ffmpeg paths failed (this build has no rawvideo/image2pipe muxer),
        # so decode the JPEG ourselves
        try:
            import jpgdec
            t0 = time.time()
            raw = open(jpg, 'rb').read() if os.path.exists(jpg) else blob
            data = jpgdec.to_square_rgb(raw, size)
            sys.stderr.write('cover: pure-python decode ok in %.1fs\n' % (time.time() - t0))
        except Exception as e:
            sys.stderr.write('cover: python decode failed %s\n' % e)
            return None
    if data is None:
        return None
    try:
        open(path, 'wb').write(data)
    except Exception:
        pass
    return (size, size, data)

def blit_cover(cov, x0, y0, dw=None, dh=None):
    """draw the cover at (x0,y0); dw/dh scale it down if given"""
    w, h, data = cov
    dw = dw or w
    dh = dh or h
    for y in range(dh):
        py = y0 + y
        if not (0 <= py < H):
            continue
        sy = y * h // dh
        row = sy * w * 3
        for x in range(dw):
            px = x0 + x
            if not (0 <= px < W):
                continue
            sx = x * w // dw
            s = row + sx * 3
            p = (py * W + px) * 3
            TARGET[p:p + 3] = data[s:s + 3]

# ---------------- lyrics ----------------
def parse_lrc(text):
    out = []
    for line in (text or '').split('\n'):
        line = line.strip()
        if not line.startswith('['):
            continue
        close = line.find(']')
        if close < 0:
            continue
        stamp = line[1:close]
        body = line[close + 1:].strip()
        if not body:
            continue
        try:
            mm, ss = stamp.split(':')[:2]
            out.append((float(mm) * 60 + float(ss), body))
        except Exception:
            continue
    return out

def load_lyrics(song_id):
    """original + chinese translation (tlyric) merged by timestamp"""
    global LYRICS
    LYRICS = []
    if not song_id:
        return
    d = api('/api/song/lyric?id=%s&lv=1&kv=1&tv=-1' % song_id) or {}
    orig = parse_lrc((d.get('lrc') or {}).get('lyric'))
    tran = parse_lrc((d.get('tlyric') or {}).get('lyric'))
    tmap = {}
    for sec, txt in tran:
        tmap[round(sec, 1)] = txt
    LYRICS = [(sec, txt, tmap.get(round(sec, 1), '')) for sec, txt in orig]
    sys.stderr.write('lyrics: %d lines, %d translated\n' % (len(LYRICS), len(tran)))
# ---------------- key map ----------------
# values measured on the RG35XX SP (H700): a=304 b=305 y=306 x=307
# l1=308 r1=309 select=310 start=311 home=312 l2=313 r2=314
KEYMAP = {'a': 304, 'b': 305, 'x': 307, 'y': 306, 'home': 312,
          'l2': 313, 'r2': 314,
          'l1': 308, 'r1': 309, 'select': 310, 'start': 311, 'start2': 354,
          'hatx': 16, 'haty': 17}

# keys.map lives next to the port scripts so every port can share it
SHARED_MAP = os.path.join(os.path.dirname(APP.rstrip('/')), 'keys.map')

def log_keymap():
    sys.stderr.write('keymap: a=%s b=%s x=%s y=%s l1=%s r1=%s l2=%s r2=%s home=%s select=%s\n'
                     % tuple(KEYMAP[k] for k in ('a', 'b', 'x', 'y', 'l1', 'r1',
                                                 'l2', 'r2', 'home', 'select')))

NEEDED_KEYS = ('a', 'b', 'x', 'y', 'l1', 'r1', 'l2', 'r2', 'home')

def load_keymap():
    """keys.map only wins when it is complete; an old 5-key file is ignored
    so the built-in (measured) values keep working"""
    path = SHARED_MAP if os.path.exists(SHARED_MAP) else os.path.join(APP, 'keys.map')
    found = {}
    try:
        for line in open(path, encoding='utf-8'):
            line = line.strip()
            if '=' in line and not line.startswith('#'):
                k, v = line.split('=', 1)
                if v.strip().isdigit():
                    found[k.strip()] = int(v.strip())
    except Exception:
        return
    missing = [k for k in NEEDED_KEYS if k not in found]
    if missing:
        sys.stderr.write('keymap: ignoring incomplete keys.map (missing %s), '
                         'using built-in values\n' % ','.join(missing))
        return
    KEYMAP.update(found)
    sys.stderr.write('keymap: loaded from %s\n' % path)

def save_keymap():
    body = ''.join('%s=%d\n' % (k, v) for k, v in sorted(KEYMAP.items()))
    for path in (SHARED_MAP, os.path.join(APP, 'keys.map')):
        try:
            with open(path, 'w', encoding='utf-8') as f:
                f.write(body)
        except Exception:
            pass

# ---------------- input ----------------
EVENTS = []
EV_LOCK = threading.Lock()

def input_thread():
    """non-blocking reads: a blocking read on one idle device would starve
    every other device, which made the app ignore all buttons"""
    import glob
    fds = []
    for path in glob.glob('/dev/input/event*'):
        try:
            fds.append(os.open(path, os.O_RDONLY | os.O_NONBLOCK))
            sys.stderr.write('input: %s open\n' % path)
        except Exception as e:
            sys.stderr.write('input: %s failed %s\n' % (path, e))
    if not fds:
        sys.stderr.write('input: no devices\n')
        return
    while True:
        for fd in list(fds):
            try:
                chunk = os.read(fd, 24)
            except BlockingIOError:
                continue
            except Exception:
                continue
            if not chunk or len(chunk) < 24:
                continue
            t, c, v = struct.unpack_from('<HHi', chunk, 16)
            if t == 1 and v == 1:
                sys.stderr.write('key %d\n' % c)
                with EV_LOCK:
                    EVENTS.append(('key', c))
            elif t == 3 and v != 0 and c in (16, 17):
                with EV_LOCK:
                    EVENTS.append(('hat', (c, v)))
        time.sleep(0.01)

def take_events():
    with EV_LOCK:
        out = list(EVENTS)
        EVENTS.clear()
    return out

# ---------------- status bar ----------------
def status_static():
    rect(0, 0, W, 30, BLACK)
    clk, date = clock_text()
    draw(clk, 10, 4, 0.5, FG)
    draw(date, 88, 6, 0.5, DIM)
    b = battery()
    if b is not None:
        txt = '%d%%' % b
        bx = W - 46
        frame_rect(bx, 8, bx + 30, 22, DIM, 1)
        rect(bx + 31, 12, bx + 34, 18, DIM)
        fillw = int(28 * max(0, min(100, b)) / 100.0)
        col = FG if b > 20 else WARN
        rect(bx + 1, 9, bx + 1 + fillw, 21, col)
        draw(txt, bx - tw(txt, 0.5) - 6, 6, 0.5, DIM)
    else:
        draw('--%', W - 60, 6, 0.5, DIM)
    rect(0, 29, W, 30, LINE)

# ---------------- home ----------------
CARDS = [(24, 70, 312, 220), (328, 70, 616, 220), (24, 236, 312, 386), (328, 236, 616, 386)]

# checkerboard: 每日推荐 red, 我喜欢的音乐 white, 我的歌单 white, 我的 red
CARD_COLORS = [CARD_RED, CARD_WHT, CARD_WHT, CARD_RED]

def card_style(i):
    bg = CARD_COLORS[i] if i < len(CARD_COLORS) else CARD_RED
    return (bg, DARK_TX if bg == CARD_WHT else FG)

_LAYER_CACHE = {}

def cached_layer(key, builder):
    """build a screen layer once and reuse the pixels until the key changes"""
    hit = _LAYER_CACHE.get(key[0])
    if hit is not None and hit[0] == key:
        return bytearray(hit[1])
    frame = bytearray(bytes(BLACK) * (W * H))
    globals()['TARGET'] = frame
    builder()
    _LAYER_CACHE[key[0]] = (key, bytes(frame))
    return bytearray(frame)

def home_static(frame_color=BLACK):
    rect(0, 30, W, H, frame_color)
    draw('网易云音乐', 24, 38, 0.5, DIM)

    for i, m in enumerate(MODULES):
        x0, y0, x1, y1 = CARDS[i]
        bg, fg = card_style(i)
        rounded_fill(x0, y0, x1, y1, 14, bg)
        if i == HOME_SEL:
            rounded_border(x0 - 3, y0 - 3, x1 + 3, y1 + 3, 17, HILITE, 3)
        draw(fit(m['title'], x1 - x0 - 40, 0.75), x0 + 18, y0 + 26, 0.75, fg)
        draw(fit(m['sub'], x1 - x0 - 40, 0.5), x0 + 18, y0 + 86, 0.5,
             dim_on(fg))

def home_screen():
    global TARGET
    key = ('home', HOME_SEL, tuple((m['title'], m['sub']) for m in MODULES))
    frame = cached_layer(key, home_static)
    TARGET = frame
    now_bar()

def dim_on(fg):
    return (120, 120, 120) if fg == DARK_TX else (170, 170, 170)

_BAR = {'key': None, 'rows': None}

def now_bar_static():
    """bar chrome + cover + titles: only rebuilt when the track changes"""
    y0 = 404
    rect(0, y0, W, H, BLACK)
    rounded_fill(10, y0 + 4, W - 10, H - 6, 8, WBG)
    rounded_border(10, y0 + 4, W - 10, H - 6, 8, WLINE, 1)
    name, artist = cur_track()[1], cur_track()[2]
    if COVER is not None:
        blit_cover(COVER, 16, y0 + 9, 56, 56)
    else:
        rect(14, y0 + 10, 74, y0 + 70, (24, 24, 24))
        disc(44, y0 + 44, 9, ACC)
        rect(52, y0 + 22, 55, y0 + 44, ACC)
    draw(fit(name, 380, 0.5), 86, y0 + 8, 0.5, WFG)
    draw(fit(artist, 340, 0.5), 86, y0 + 32, 0.5, WSUB)

def now_bar():
    global TARGET
    y0 = 404
    key = (CUR, id(COVER), len(PLAYLIST))
    if _BAR['key'] != key:
        saved = TARGET
        tmp = bytearray(bytes(BLACK) * (W * H))
        TARGET = tmp
        now_bar_static()
        _BAR['rows'] = bytes(tmp[y0 * W * 3:])
        _BAR['key'] = key
        TARGET = saved
    if _BAR['rows'] is not None:
        TARGET[y0 * W * 3:] = _BAR['rows']

    # dynamic: times + progress
    lx0, lx1, ly = 86, W - 24, y0 + 60
    draw(fmt(POS), W - 142, y0 + 32, 0.5, WSUB)
    draw(fmt(DUR), W - 80, y0 + 32, 0.5, WSUB)
    rect(lx0, ly, lx1, ly + 2, WLINE)
    frac = 0.0 if DUR <= 0 else min(1.0, max(0.0, POS / DUR))
    dx = int(lx0 + (lx1 - lx0) * frac)
    rect(lx0, ly, dx + 1, ly + 2, WACC)
    disc(dx, ly + 1, 4, WFG)

def fmt(s):
    s = max(0, int(s))
    return '%d:%02d' % (s // 60, s % 60)

# ---------------- list screen ----------------
def plists_static():
    """2x2 card grid, four playlists per page"""
    rect(0, 30, W, H, BLACK)
    total = len(MY_PLAYLISTS)
    pages = max(1, (total + 3) // 4)
    page = PL_SEL // 4
    draw('我的歌单', 24, 38, 0.5, FG)
    pg = '%d/%d 页   L2/R2 翻页' % (page + 1, pages)
    draw(pg, W - 24 - tw(pg, 0.5), 40, 0.5, DIM)
    rect(24, 64, W - 24, 65, LINE)

    for slot in range(4):
        idx = page * 4 + slot
        x0, y0, x1, y1 = CARDS[slot]
        if idx >= total:
            rounded_fill(x0, y0, x1, y1, 14, (18, 18, 20))
            rounded_border(x0, y0, x1, y1, 14, (40, 40, 44), 1)
            continue
        pl = MY_PLAYLISTS[idx]
        bg = CARD_COLORS[slot % len(CARD_COLORS)]
        fg = DARK_TX if bg == CARD_WHT else FG
        rounded_fill(x0, y0, x1, y1, 14, bg)
        if idx == PL_SEL:
            rounded_border(x0 - 3, y0 - 3, x1 + 3, y1 + 3, 17, HILITE, 3)
        draw(fit(pl['title'], x1 - x0 - 40, 0.75), x0 + 18, y0 + 26, 0.75, fg)
        draw(pl.get('sub') or '', x0 + 18, y0 + 86, 0.5, dim_on(fg))

    rect(0, H - 34, W, H, BLACK)
    rect(0, H - 34, W, H - 33, LINE)
    hint = '方向键选择 L2/R2翻页 L1/R1切歌 A打开 B返回'
    draw(hint, (W - tw(hint, 0.5)) // 2, H - 24, 0.5, DIM)

def loading_static():
    rect(0, 30, W, H, BLACK)
    t = '正在载入 ' + (LOADING.get('title') or '')
    draw(fit(t, W - 120, 0.75), (W - tw(fit(t, W - 120, 0.75), 0.75)) // 2, 200, 0.75, FG)
    sub = '首次载入会慢一些，之后走本地缓存'
    draw(sub, (W - tw(sub, 0.5)) // 2, 250, 0.5, DIM)
    hint = 'B 返回'
    draw(hint, (W - tw(hint, 0.5)) // 2, H - 24, 0.5, DIM)

def about_static():
    rect(0, 30, W, H, BLACK)
    draw('我的', 24, 40, 0.75, FG)
    rect(24, 80, W - 24, 81, LINE)

    if AVATAR is not None:
        blit_cover(AVATAR, 40, 98, 110, 110)
        frame_rect(40, 98, 150, 208, LINE, 2)
    else:
        rect(40, 98, 150, 208, (24, 24, 28))
        msg = '头像'
        draw(msg, 40 + (110 - tw(msg, 0.5)) // 2, 145, 0.5, DIM)

    logged = bool(PROFILE.get('logged'))
    nick = (PROFILE.get('nick') or '').strip() if logged else ''
    if not nick:
        nick = '未登录'
    draw(fit(nick, 420, 0.75), 176, 106, 0.75, FG if logged else DIM)
    idt = 'ID  ' + (str(PROFILE.get('id') or '-') if logged else '-')
    draw(idt, 176, 160, 0.5, ACC if logged else DIM)
    st = '已登录' if logged else '未登录：请在 ncm.conf 填入 COOKIE 或删除 cookie.txt 重新扫码'
    draw(fit(st, 430, 0.5), 176, 190, 0.5, DIM)

    rows = [('版本', VERSION), ('GitHub', GITHUB), ('音源', '网易云 / 酷我')]
    y = 246
    for k, v in rows:
        draw(k, 40, y, 0.5, DIM)
        draw(fit(v, 460, 0.5), 140, y, 0.5, FG)
        y += 44

    # switch account: the only selectable row on this screen
    sel = ABOUT_SEL == 1
    if sel:
        rect(28, y - 6, W - 28, y + 34, (26, 46, 40))
        rect(28, y - 6, 32, y + 34, ACC)
    draw('切换账号', 44, y, 0.5, ACC if sel else DIM)


    rect(0, H - 34, W, H, BLACK)
    rect(0, H - 34, W, H - 33, LINE)
    hint = '上下选择 A确认 B返回 HOME退出'
    draw(hint, (W - tw(hint, 0.5)) // 2, H - 24, 0.5, DIM)

def list_static():
    rect(0, 30, W, H, BLACK)
    title = LIST_TITLE or '播放列表'
    draw(fit(title, W - 160, 0.5), 24, 40, 0.5, ACC)
    draw('%d 首' % len(PLAYLIST), W - 90, 40, 0.5, DIM)
    rect(0, 62, W, 63, LINE)

    if not PLAYLIST:
        msg = '列表为空：请确认已登录（ncm.conf 的 COOKIE / NC_UID）'
        draw(fit(msg, W - 80, 0.5), 24, 120, 0.5, DIM)
        hint0 = 'Y 刷新   B 返回   HOME 退出'
        draw(hint0, (W - tw(hint0, 0.5)) // 2, H - 24, 0.5, DIM)
        return

    rows = 7
    first = max(0, LIST_SEL - rows // 2)
    first = min(first, max(0, len(PLAYLIST) - rows))
    for k in range(rows):
        i = first + k
        if i >= len(PLAYLIST):
            break
        y = 74 + k * 48
        t = PLAYLIST[i]
        if i == LIST_SEL:
            rect(0, y - 6, W, y + 42, (24, 24, 28))
            rect(0, y - 6, 4, y + 42, ACC)
        col = FG if i == LIST_SEL else DIM
        draw(fit(t[1], 460, 0.5), 22, y, 0.5, col)
        draw(fit(t[2], 460, 0.5), 22, y + 22, 0.5, ACC if i == LIST_SEL else (110, 110, 110))


    rect(0, H - 34, W, H, BLACK)
    rect(0, H - 34, W, H - 33, LINE)
    hint = '上下选择 L2/R2翻页 L1/R1切歌 A播放 B返回'
    draw(hint, (W - tw(hint, 0.5)) // 2, H - 24, 0.5, DIM)

# ---------------- player ----------------
def player_static():
    """everything that only changes when the track / pause state changes"""
    rect(0, 30, W, H, WBG)
    if COVER is not None:
        blit_cover(COVER, 24, 48)
        frame_rect(24, 48, 24 + COVER[0], 48 + COVER[1], WLINE, 1)
    else:
        rect(24, 48, 204, 228, (226, 226, 226))
        disc(96, 130, 26, (170, 150, 150))
        rect(120, 74, 126, 130, (170, 150, 150))
    name, artist = cur_track()[1], cur_track()[2]
    draw(fit(name, 380, 1.0), 224, 60, 1.0, WFG)
    draw(fit(artist, 380, 0.5), 224, 120, 0.5, WSUB)

    cy = 344
    bx = W // 2
    button(bx - 88, cy, 22, 'prev', False)
    button(bx, cy, 30, 'pause' if PLAYING else 'play', True)
    button(bx + 88, cy, 22, 'next', False)

    rect(0, H - 34, W, H, (232, 232, 232))
    rect(0, H - 34, W, H - 33, WLINE)
    hint = 'L1/R1切歌 A播放 X歌词 B返回 SELECT列表 HOME退出'
    draw(hint, (W - tw(hint, 0.5)) // 2, H - 24, 0.5, WSUB)

def player_progress():
    """only the moving parts: bar, dot, times"""
    lx0, lx1, ly = 24, W - 24, 258
    rect(lx0, ly, lx1, ly + 3, WLINE)
    frac = 0.0 if DUR <= 0 else min(1.0, max(0.0, POS / DUR))
    dx = int(lx0 + (lx1 - lx0) * frac)
    rect(lx0, ly, dx + 1, ly + 3, WACC)
    disc(dx, ly + 1, 5, WFG)
    rect(lx0, ly + 9, lx1, ly + 34, WBG)
    draw(fmt(POS), lx0, ly + 10, 0.5, WACC)
    draw(fmt(DUR), lx1 - tw(fmt(DUR), 0.5), ly + 10, 0.5, WSUB)

def player_screen():
    global TARGET
    key = ('player', CUR, PLAYING, bool(COVER), id(COVER))
    frame = cached_layer(key, player_static)
    TARGET = frame
    player_progress()

def lyrics_static():
    """dedicated lyrics page: original line + chinese translation under it"""
    rect(0, 30, W, H, WBG)
    name = fit(cur_track()[1], 460, 0.5)
    draw(name, 24, 38, 0.5, WFG)
    rect(0, 64, W, 65, WLINE)

    if not LYRICS:
        msg = '暂无歌词' if not DEMO else '演示模式没有歌词'
        draw(msg, (W - tw(msg, 0.5)) // 2, 220, 0.5, WSUB)
    else:
        now = POS
        idx = 0
        for i, item in enumerate(LYRICS):
            if item[0] <= now:
                idx = i
            else:
                break
        y = 78
        for k in range(-1, 4):
            j = idx + k
            if not (0 <= j < len(LYRICS)):
                continue
            sec, txt, trans = LYRICS[j]
            cur = (k == 0)
            c1 = WACC if cur else (150, 150, 150)
            c2 = (90, 90, 90) if cur else (185, 185, 185)
            s1 = fit(txt, W - 60, 0.5)
            draw(s1, (W - tw(s1, 0.5)) // 2, y, 0.5, c1)
            if trans:
                s2 = fit(trans, W - 80, 0.5)
                draw(s2, (W - tw(s2, 0.5)) // 2, y + 26, 0.5, c2)
                y += 72
            else:
                y += 52

    rect(0, H - 34, W, H, (232, 232, 232))
    rect(0, H - 34, W, H - 33, WLINE)
    hint = 'X/B返回 L1/R1切歌 SELECT列表 HOME退出'
    draw(hint, (W - tw(hint, 0.5)) // 2, H - 24, 0.5, WSUB)
# ---------------- playback ----------------
def kuwo_search(title, artist, timeout=10):
    """find a playable url on kuwo (works for many copyright-blocked songs)"""
    try:
        kw = urllib.parse.quote(('%s %s' % (title, artist)).strip())
        u = ('http://search.kuwo.cn/r.s?all=%s&ft=music&itemset=web_2013'
             '&client=kt&pn=0&rn=5&rformat=json&encoding=utf8' % kw)
        req = urllib.request.Request(u, headers={'User-Agent': 'Mozilla/5.0'})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read().decode('utf-8', 'ignore')
        obj = ast.literal_eval(raw)
        items = obj.get('abslist') or []
        if not items:
            sys.stderr.write('kuwo: no result for %s\n' % title)
            return None
        for it in items[:3]:
            rid = (it.get('MUSICRID') or '').split('_')[-1]
            if not rid:
                continue
            cu = ('http://antiserver.kuwo.cn/anti.s?type=convert_url'
                  '&format=mp3&response=url&rid=MUSIC_%s' % rid)
            req2 = urllib.request.Request(cu, headers={'User-Agent': 'Mozilla/5.0'})
            with urllib.request.urlopen(req2, timeout=timeout) as r2:
                url = r2.read().decode('utf-8', 'ignore').strip()
            if not url.startswith('http'):
                continue
            # verify it really serves audio
            with urllib.request.urlopen(urllib.request.Request(
                    url, headers={'User-Agent': 'Mozilla/5.0'}), timeout=15) as r3:
                head = r3.read(8)
            if head[:3] == b'ID3' or head[:2] in (b'\xff\xfb', b'\xff\xf1'):
                sys.stderr.write('kuwo: hit %s (%s)\n' % (it.get('NAME'), it.get('ARTIST')))
                return url
    except Exception as e:
        sys.stderr.write('kuwo: failed %s\n' % e)
    return None

TRIAL_IDS = set()

def netease_is_trial(song_id):
    """the enhance api tells us whether the url is only a 30s preview"""
    try:
        d = api('/api/song/enhance/player/url?id=%s&br=320' % song_id) or {}
        for it in d.get('data') or []:
            if it.get('freeTrialInfo'):
                return True
            if it.get('url') and it.get('code') == 200 and not it.get('freeTrialInfo'):
                return False
    except Exception:
        pass
    return False

def resolve_url(song_id, title='', artist=''):
    if DEMO:
        return None
    if str(song_id) in TRIAL_IDS or netease_is_trial(song_id):
        TRIAL_IDS.add(str(song_id))
        sys.stderr.write('trial: %s is preview-only, switching source\n' % song_id)
        if CONF.get('KUWO', '1') != '0' and title:
            u = kuwo_search(title, artist)
            if u:
                return u
        return None

    try:
        url = 'https://music.163.com/song/media/outer/url?id=%s.mp3' % song_id
        hdr = {'User-Agent': 'Mozilla/5.0', 'Referer': 'https://music.163.com/'}
        if COOKIE:
            hdr['Cookie'] = COOKIE
        req = urllib.request.Request(url, headers=hdr)
        with urllib.request.urlopen(req, timeout=12, context=CTX) as r:
            head = r.read(512)
            if head[:3] == b'ID3' or head[:2] == b'\xff\xfb' or head[:2] == b'\xff\xf1':
                return r.geturl()
    except Exception:
        pass
    # second source: the enhanced player api (some vip tracks resolve when logged in)
    try:
        d = api('/api/song/enhance/player/url?id=%s&br=320' % song_id) or {}
        for it in d.get('data') or []:
            u = it.get('url')
            if u:
                sys.stderr.write('resolve: fallback source hit\n')
                return u
    except Exception:
        pass
    # other platform: kuwo (歌名+歌手 搜索，再转到可播地址)
    if CONF.get('KUWO', '1') != '0' and title:
        u = kuwo_search(title, artist)
        if u:
            return u
    return None

def play_track(i):
    global CUR, POS, DUR, PLAYING, STATUS, COVER, SHOW_LYRICS
    if not (0 <= i < len(PLAYLIST)):
        return
    CUR = i
    t = PLAYLIST[i]
    DUR = t[3] or 0
    POS = 0.0
    SHOW_LYRICS = False
    STATUS = '正在解析...'
    if DEMO:
        PLAYING = True
        DUR = t[3]
        return
    url = resolve_url(t[0], t[1], t[2])
    if not url:
        global SKIP_STREAK
        SKIP_STREAK += 1
        if SKIP_STREAK >= max(4, len(PLAYLIST)):
            STATUS = '没有可播放的歌曲'
            SKIP_STREAK = 0
            PLAYING = False
            return
        STATUS = '无资源/VIP，跳过：' + t[1]
        PLAYING = False
        sys.stderr.write('skip: %s\n' % t[1])
        threading.Thread(target=_auto_next, args=(0.5,), daemon=True).start()
        return
    SKIP_STREAK = 0
    MPV.load(url)
    MPV.pause(False)
    PLAYING = True
    STATUS = t[1]
    threading.Thread(target=load_lyrics, args=(t[0],), daemon=True).start()
    threading.Thread(target=_cover_worker, args=(t[0],), daemon=True).start()

def _cover_worker(song_id):
    global COVER, COVER_ID
    c = cover_for(song_id)
    if c:
        COVER = c
        COVER_ID = song_id

def play_step(delta):
    """switch track AND start playing it"""
    if not PLAYLIST:
        return
    play_track((CUR + delta) % len(PLAYLIST))

_BEAT = {'t': 0.0, 'n': 0}
POLL = {'pos': 0.0, 'dur': 0.0, 'eof': False, 'idle': False, 'fresh': False}

def poller():
    """talk to mpv off the UI thread: a stuck socket used to freeze the UI"""
    while True:
        alive = globals().get('PLAYING')
        if not DEMO and alive:
            p = MPV.cmd('get_property', 'time-pos')
            if isinstance(p, (int, float)) and p >= 0:
                POLL['pos'] = float(p)
            d = MPV.cmd('get_property', 'duration')
            if isinstance(d, (int, float)) and d > 0:
                POLL['dur'] = float(d)
            POLL['eof'] = MPV.cmd('get_property', 'eof-reached') is True
            POLL['idle'] = MPV.cmd('get_property', 'idle-active') is True
            POLL['fresh'] = True
        time.sleep(0.4)

def _retry_alt_source(track):
    """called when netease gave us a preview clip instead of the whole song"""
    global PLAYING, POS, DUR
    u = kuwo_search(track[1], track[2])
    if not u or DEMO:
        return
    MPV.load(u)
    MPV.pause(False)
    PLAYING = True
    POS = 0.0
    DUR = float(track[3] or 0)
    sys.stderr.write('trial: switched to alt source for %s\n' % track[1])

def _auto_next(delay):
    time.sleep(delay)
    step(1)

def toggle_pause():
    global PLAYING
    if not PLAYLIST:
        return
    PLAYING = not PLAYING
    if not DEMO:
        MPV.pause(not PLAYING)

def step(delta):
    if not PLAYLIST:
        return
    play_track((CUR + delta) % len(PLAYLIST))

def apply_module(m, tracks, gen=None):
    global PLAYLIST, LIST_TITLE, LIST_SEL, CUR, MODE, STATUS, LIST_KEY
    if gen is not None and gen != LOAD_GEN:
        sys.stderr.write('apply_module %s: stale gen %s != %s, ignored\n'
                         % (m['key'], gen, LOAD_GEN))
        return
    LOADING['deadline'] = 0.0
    LIST_KEY = m['key']
    sys.stderr.write('apply_module %s: %d tracks (gen=%s)\n'
                     % (m['key'], len(tracks or []), gen))
    PLAYLIST = tracks or []
    LIST_TITLE = m['title']
    LIST_SEL = 0
    CUR = 0
    STATUS = m['title']
    MODE = 'list'

def open_playlist(i):
    """enter the tracks of playlist i"""
    if not (0 <= i < len(MY_PLAYLISTS)):
        return
    pl = MY_PLAYLISTS[i]
    sys.stderr.write('open_playlist: %s\n' % pl.get('title'))
    fake = {'key': pl['key'], 'title': pl['title'], 'tracks': None}
    global LOAD_GEN
    LOAD_GEN += 1
    gen = LOAD_GEN
    LOADING['active'] = True
    LOADING['title'] = pl['title']
    LOADING['key'] = pl['key']
    LOADING['cancel'] = False
    LOADING['deadline'] = time.time() + 30
    globals()['MODE'] = 'loading'

    def work():
        t0 = time.time()
        tracks = []
        try:
            tracks = fetch_module_tracks(pl['key'])
        except Exception as e:
            sys.stderr.write('open_playlist failed %s\n' % e)
        sys.stderr.write('open_playlist: %d tracks in %.1fs\n' % (len(tracks), time.time() - t0))
        fake['tracks'] = tracks
        if LOADING['active'] and LOADING['key'] == pl['key']:
            LOADING['active'] = False
            apply_module(fake, tracks, gen)
    threading.Thread(target=work, daemon=True).start()

def refresh_list():
    """Y in the list: forget the cache and reload this module"""
    if not LIST_KEY:
        return
    idx = -1
    for i, m in enumerate(MODULES):
        if m['key'] == LIST_KEY:
            idx = i
            break
    if idx < 0:
        return
    m = MODULES[idx]
    sys.stderr.write('refresh: module=%s title=%r tracks=%s\n'
                     % (LIST_KEY, LIST_TITLE, 'cached' if m['tracks'] is not None else 'none'))
    m['tracks'] = None
    if LIST_KEY == 'liked':
        try:
            os.unlink(LIKED_CACHE)
            sys.stderr.write('refresh: removed liked cache\n')
        except Exception:
            pass
    global LIST_SEL
    LIST_SEL = 0
    module_open(idx)

def module_open(i):
    global MODULES, LIST_TITLE, LIST_SEL, MODE, PLAYLIST, CUR, STATUS
    m = MODULES[i]
    if (m['key'] == 'me'):
        MODE = 'about'
        if not PROFILE:
            threading.Thread(target=fetch_profile, daemon=True).start()
        return
    if m['key'] == 'lists':
        global PL_SEL
        PL_SEL = 0
        # always resync with the account, so playlists made in the app show up
        MODE = 'plists' if MY_PLAYLISTS else 'loading'
        if not DEMO:
            LOADING['active'] = True
            LOADING['title'] = m['title']
            LOADING['key'] = 'lists'
            LOADING['deadline'] = time.time() + 30

            def load_pl():
                items = []
                try:
                    items = fetch_my_playlists()
                except Exception as e:
                    sys.stderr.write('playlists failed %s\n' % e)
                LOADING['active'] = False
                LOADING['deadline'] = 0.0
                sys.stderr.write('playlists: %d ready\n' % len(items))
                globals()['MODE'] = 'plists'
            threading.Thread(target=load_pl, daemon=True).start()
        return
    # 每日推荐 / 我喜欢的都在服务端变化，打开时总是重新拉取
    if m['key'] in ('liked', 'daily'):
        m['tracks'] = None

    if m['tracks'] is None:
        globals()['LOAD_GEN'] += 1
        gen = globals()['LOAD_GEN']
        LOADING['active'] = True
        LOADING['title'] = m['title']
        LOADING['key'] = m['key']
        # hard fallback: 30s on the loading screen and we leave the app
        LOADING['deadline'] = time.time() + 30
        MODE = 'loading'

        LOADING['cancel'] = False

        def work(mod=m, gen=gen):
            t0 = time.time()
            sys.stderr.write('loading: %s start\n' % mod['key'])
            try:
                tracks = fetch_module_tracks(mod['key'])
            except Exception as e:
                sys.stderr.write('module %s failed %s\n' % (mod['key'], e))
                tracks = []
            sys.stderr.write('loading: %s got %d tracks in %.1fs\n'
                             % (mod['key'], len(tracks), time.time() - t0))
            mod['tracks'] = tracks
            if LOADING['active'] and LOADING['key'] == mod['key'] and not LOADING['cancel']:
                LOADING['active'] = False
                apply_module(mod, tracks, gen)

        def guard(mod=m, started=time.time(), gen=gen):
            # never sit on the loading screen forever
            while LOADING['active'] and LOADING['key'] == mod['key']:
                if LOADING['cancel']:
                    return
                if time.time() - started > 15:
                    sys.stderr.write('loading: %s timeout 15s, giving up\n' % mod['key'])
                    LOADING['active'] = False
                    apply_module(mod, mod['tracks'] or [], gen)
                    return
                time.sleep(0.5)
        threading.Thread(target=guard, daemon=True).start()

        threading.Thread(target=work, daemon=True).start()
        return
    LIST_TITLE = m['title']
    LIST_KEY = m['key']
    LIST_SEL = 0
    # always replace the queue, even when the module came back empty
    PLAYLIST = m['tracks'] or []
    CUR = 0
    MODE = 'list'

# ---------------- wizard ----------------
WIZ = {'active': False, 'step': 0, 'last': '',
       'order': ['home', 'a', 'b', 'x', 'y', 'l2', 'r2'], 'seen': {}}
WIZ_TEXT = {'a': 'A 键', 'b': 'B 键', 'x': 'X 键', 'y': 'Y 键', 'home': 'HOME 键',
            'l2': 'L2 键', 'r2': 'R2 键'}

def wizard_screen():
    rect(0, 30, W, H, BLACK)
    draw('按键设置', 24, 60, 1.0, FG)
    key = WIZ['order'][WIZ['step']]
    draw('请按一下 ' + WIZ_TEXT[key], 24, 150, 1.0, ACC)
    draw('只按一次，按完自动进入下一个', 24, 210, 0.5, DIM)
    draw('全部按完后自动保存到 keys.map', 24, 250, 0.5, DIM)
    if WIZ.get('last'):
        draw('已记录 ' + WIZ['last'], 24, 290, 0.5, (120, 220, 140))
    done = '已完成：' + ' '.join(WIZ_TEXT[k] for k in WIZ['order'][:WIZ['step']])
    draw(done, 24, 330, 0.5, DIM)

def wizard_key(code):
    """records every button; START aborts unless it is the key being captured"""
    key = WIZ['order'][WIZ['step']]
    if code in (KEYMAP['start'], KEYMAP.get('start2')):
        sys.stderr.write('wizard: START ignored while setting up\n')
        return
    if code == 354 and key == 'home':
        sys.stderr.write('wizard: 354 looks like HOME on this device\n')
    KEYMAP[key] = code
    WIZ['step'] += 1
    sys.stderr.write('wizard: %s = %d\n' % (key, code))
    if WIZ['step'] >= len(WIZ['order']):
        WIZ['active'] = False
        save_keymap()
        sys.stderr.write('wizard: saved keys.map\n')

# ---------------- dispatch ----------------
def open_list(title=None, is_playlists=False):
    global MODE, LIST_TITLE, LIST_SEL, LIST_IS_PLAYLISTS
    LIST_TITLE = title or '播放列表'
    LIST_IS_PLAYLISTS = is_playlists
    LIST_SEL = 0 if is_playlists else CUR
    MODE = 'list'

def quit_app(rc=0, keep_viewer=False):
    """leave the app; the viewer is only killed for a real exit"""
    sys.stderr.write('exit rc=%d keep_viewer=%s\n' % (rc, keep_viewer))
    sys.stderr.flush()
    if not keep_viewer:
        for cmd in (['pkill', '-9', '-x', 'ffplay'], ['pkill', '-9', '-x', 'mpv']):
            try:
                subprocess.Popen(cmd, stdin=subprocess.DEVNULL,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except Exception:
                pass
        time.sleep(0.2)      # let pkill deliver
    try:
        sys.stdout.flush()
    except Exception:
        pass
    os._exit(rc)

def home_watcher():
    """its own reader: HOME must work even if the main loop is stuck"""
    import glob
    fds = []
    for path in glob.glob('/dev/input/event*'):
        try:
            fds.append(os.open(path, os.O_RDONLY | os.O_NONBLOCK))
        except Exception:
            pass
    if not fds:
        return
    while True:
        for fd in fds:
            try:
                chunk = os.read(fd, 24)
            except Exception:
                continue
            if not chunk or len(chunk) < 24:
                continue
            t, c, v = struct.unpack_from('<HHi', chunk, 16)
            if t == 1 and v == 1 and c == KEYMAP['home'] and not WIZ['active']:
                sys.stderr.write('home_watcher: exit\n')
                quit_app(0)
        time.sleep(0.05)

VOLCTL = ''

def detect_volume():
    global VOLCTL
    if VOLCTL:
        return VOLCTL
    try:
        r = subprocess.run(['amixer', 'scontrols'], stdout=subprocess.PIPE,
                           stderr=subprocess.DEVNULL, timeout=5)
        out = (r.stdout or b'').decode('utf-8', 'ignore')
    except Exception:
        return ''
    for name in ('lineout volume', 'digital volume', 'Master', 'Playback', 'PCM'):
        if ("'%s'" % name) in out:
            VOLCTL = name
            sys.stderr.write('volume: control=%s\n' % name)
            return VOLCTL
    sys.stderr.write('volume: no control found\n')
    return ''

def volume_step(sign):
    ctl = detect_volume()
    if not ctl:
        return
    try:
        subprocess.run(['amixer', '-q', 'sset', ctl, '5%%%s' % sign],
                       stdin=subprocess.DEVNULL, timeout=5)
        sys.stderr.write('volume: %s\n' % sign)
    except Exception:
        pass

def volume_mute():
    ctl = detect_volume()
    if not ctl:
        return
    try:
        subprocess.run(['amixer', '-q', 'sset', ctl, 'toggle'],
                       stdin=subprocess.DEVNULL, timeout=5)
    except Exception:
        pass

def on_key(code):
    global MODE, HOME_SEL, LIST_SEL, SHOW_LYRICS, PL_SEL, ABOUT_SEL

    # volume keys work on every screen
    if code == 115:
        volume_step('+')
        return
    if code == 114:
        volume_step('-')
        return
    if code == 113:
        volume_mute()
        return

    if WIZ['active']:
        wizard_key(code)
        return

    # global keys
    if code == KEYMAP['home']:
        sys.stderr.write('exit: key %d\n' % code)
        quit_app(0)
    if code == KEYMAP['select']:
        if MODE == 'list':
            MODE = 'home'
        else:
            open_list()
        return

    if MODE == 'home':
        if code == KEYMAP['l1']:
            play_step(-1)
        elif code == KEYMAP['r1']:
            play_step(1)
        elif code == KEYMAP['x']:
            MODE = 'player'
        elif code == KEYMAP['a']:
            module_open(HOME_SEL)
    elif MODE == 'list':
        if code == KEYMAP['y']:
            refresh_list()
        elif code == KEYMAP['l1']:
            play_step(-1)
            LIST_SEL = CUR
        elif code == KEYMAP['r1']:
            play_step(1)
            LIST_SEL = CUR
        elif code == KEYMAP['l2']:
            LIST_SEL = max(0, LIST_SEL - 7)
        elif code == KEYMAP['r2']:
            LIST_SEL = min(max(0, len(PLAYLIST) - 1), LIST_SEL + 7)
        elif code == KEYMAP['a']:
            if LIST_IS_PLAYLISTS:
                enter_playlist(LIST_SEL)
            else:
                play_track(LIST_SEL)
                MODE = 'player'

        elif code == KEYMAP['b']:
            MODE = 'home'

    elif MODE == 'plists':
        total = len(MY_PLAYLISTS)
        if code == KEYMAP['a'] and total:
            open_playlist(PL_SEL)
        elif code in (KEYMAP['b'],):
            MODE = 'home'
        elif code == KEYMAP['y']:
            MY_PLAYLISTS.clear()
            for _i, _m in enumerate(MODULES):
                if _m['key'] == 'lists':
                    module_open(_i)
                    break
        elif code == KEYMAP['l1']:
            play_step(-1)
        elif code == KEYMAP['r1']:
            play_step(1)
        elif code == KEYMAP['l2']:
            PL_SEL = max(0, PL_SEL - 4)
        elif code == KEYMAP['r2']:
            PL_SEL = min(max(0, total - 1), PL_SEL + 4)

    elif MODE == 'loading':
        sys.stderr.write('loading: cancelled by key %d\n' % code)
        LOADING['active'] = False
        LOADING['cancel'] = True
        LOADING['deadline'] = 0.0
        MODE = 'home'

    elif MODE == 'about':
        if code == KEYMAP['b']:
            MODE = 'home'
        elif code == KEYMAP['a']:
            if ABOUT_SEL == 1:
                sys.stderr.write('switch account requested\n')
                quit_app(4, keep_viewer=True)
            else:
                MODE = 'home'

    elif MODE == 'player':
        if code == KEYMAP['x']:
            MODE = 'lyrics'
        elif code == KEYMAP['b']:
            MODE = 'home'
        elif code == KEYMAP['a']:
            if PLAYING:
                toggle_pause()
            elif POS > 0:
                toggle_pause()
            else:
                play_track(CUR)
        elif code == KEYMAP['l1']:
            play_step(-1)
        elif code == KEYMAP['r1']:
            play_step(1)

    elif MODE == 'lyrics':
        if code == KEYMAP['x'] or code == KEYMAP['b']:
            MODE = 'player'
        elif code == KEYMAP['l1']:
            play_step(-1)
        elif code == KEYMAP['r1']:
            play_step(1)

def on_hat(axis, val):
    global HOME_SEL, LIST_SEL, PL_SEL, ABOUT_SEL
    if WIZ['active']:
        return
    if MODE == 'home':
        # 2x2 grid
        if axis == 16:
            if val == -1 and HOME_SEL % 2 == 1:
                HOME_SEL -= 1
            elif val == 1 and HOME_SEL % 2 == 0:
                HOME_SEL += 1
        elif axis == 17:
            if val == 1 and HOME_SEL < 2:
                HOME_SEL += 2
            elif val == -1 and HOME_SEL >= 2:
                HOME_SEL -= 2
        HOME_SEL = max(0, min(len(MODULES) - 1, HOME_SEL))
    elif MODE == 'about':
        if axis == 17:
            ABOUT_SEL = 1 if val == 1 else 0
    elif MODE == 'plists':
        total = len(MY_PLAYLISTS)
        if total:
            if axis == 16:
                PL_SEL = max(0, min(total - 1, PL_SEL + (1 if val == 1 else -1)))
            elif axis == 17:
                PL_SEL = max(0, min(total - 1, PL_SEL + (2 if val == 1 else -2)))
    elif MODE in ('list', 'lyrics'):
        if MODE == 'list' and axis == 17:
            LIST_SEL = max(0, min(len(PLAYLIST) - 1, LIST_SEL + (1 if val == 1 else -1)))

def enter_playlist(i):
    """from the 'me' module: load a playlist into the queue"""
    global PLAYLIST, LIST_TITLE, LIST_SEL, LIST_IS_PLAYLISTS, MODE
    pls = MY_PLAYLISTS
    if not (0 <= i < len(pls)):
        return
    pl = pls[i]
    tracks = fetch_module_tracks('pl:%s' % pl['id'])
    if tracks:
        PLAYLIST = tracks
        LIST_TITLE = pl['name']
        LIST_SEL = 0
        LIST_IS_PLAYLISTS = False

# ---------------- main ----------------
def render_current():
    """draw whatever screen MODE says; returns the frame buffer"""
    global TARGET
    if WIZ['active']:
        frame = bytearray(bytes(BLACK) * (W * H))
        TARGET = frame
        wizard_screen()
        return frame
    if MODE == 'home':
        home_screen()
        return TARGET
    if MODE == 'plists':
        frame = cached_layer(('plists', PL_SEL, len(MY_PLAYLISTS),
                              PL_SEL // 4, PL_REV), plists_static)
        TARGET = frame
        return frame
    if MODE == 'list':
        frame = cached_layer(('list', LIST_SEL, LIST_TITLE, len(PLAYLIST),
                              bool(PLAYLIST)), list_static)
        TARGET = frame
        return frame
    if MODE == 'loading':
        frame = cached_layer(('loading', LOADING['title']), loading_static)
        TARGET = frame
        return frame
    if MODE == 'about':
        frame = cached_layer(('about', PROFILE.get('id'), PROFILE.get('logged'),
                              AVATAR is not None, ABOUT_SEL), about_static)
        TARGET = frame
        return frame
    if MODE == 'lyrics':
        frame = cached_layer(('lyrics', CUR, int(POS), len(LYRICS)), lyrics_static)
        TARGET = frame
        return frame
    player_screen()
    return TARGET

def main():
    global POS, DUR, PLAYING, COVER, MODE, STATUS, STALL_T, LAST_POS
    load_keymap()
    # defaults come from the codes measured on this device; the wizard only
    # runs when ncm.conf asks for it (WIZARD=1) and no keys.map exists yet
    # keys are built in; the wizard only runs when explicitly requested
    if not DEMO and CONF.get('WIZARD', '0') == '1':
        WIZ['active'] = True
        sys.stderr.write('wizard: forced by ncm.conf WIZARD=1\n')

    # 2 minute startup watchdog: if the home screen is not up by then,
    # something is stuck (login / network) -> clean up and exit
    READY = threading.Event()

    def watchdog():
        if not READY.wait(120):
            sys.stderr.write('watchdog: not ready after 120s, exiting\n')
            quit_app(2)

    threading.Thread(target=watchdog, daemon=True).start()

    # START must work while the data is still loading, not only after the
    # home screen is up; this watcher drops other keys during that phase
    def load_guard():
        # only alive until the first frame is on screen; it must never steal
        # events from the wizard or from the main loop
        t0 = time.time()
        while not READY.is_set() and not WIZ['active'] and time.time() - t0 < 10:
            for kind, payload in take_events():
                if kind == 'key' and payload == KEYMAP['start']:
                    quit_app(0)
            time.sleep(0.1)

    threading.Thread(target=load_guard, daemon=True).start()
    threading.Thread(target=poller, daemon=True).start()
    threading.Thread(target=home_watcher, daemon=True).start()

    # show something immediately so the screen is never blank
    frame = bytearray(bytes(BLACK) * (W * H))
    globals()['TARGET'] = frame
    rect(0, 30, W, H, BLACK)
    draw('正在载入...', (W - tw('正在载入...', 0.5)) // 2, 210, 0.5, DIM)
    status_static()
    try:
        sys.stdout.buffer.write(frame)
        sys.stdout.buffer.flush()
    except Exception:
        pass

    if not DEMO:
        MPV.start()
    build_modules()
    MODULES[:] = MODULES_ALL['main']
    log_keymap()
    threading.Thread(target=fetch_profile, daemon=True).start()
    daily = fetch_module_tracks('daily') if not DEMO else demo_tracks()
    if daily:
        set_playlist(daily, 0)

    threading.Thread(target=input_thread, daemon=True).start()

    # preview hook: NCM_PREVIEW=player|list renders that screen on start
    pv = os.environ.get('NCM_PREVIEW', '')
    if pv == 'wizard':
        WIZ['active'] = True
    if pv == 'plists':
        MODE = 'plists'
    if pv == 'about':
        MODE = 'about'
    if pv == 'lyrics':
        MODE = 'lyrics'
        if DEMO and not LYRICS:
            LYRICS.extend([
                (0, '海风轻轻吹过', 'The sea breeze blows gently'),
                (12, '带走我的思念', 'Taking away my longing'),
                (24, '我在原地等你', 'I am waiting here for you'),
                (36, '直到星光熄灭', 'Until the starlight fades'),
            ])
    if pv in ('player', 'list'):
        MODE = pv
        LIST_TITLE = '每日推荐'
        if pv == 'player':
            threading.Thread(target=_cover_worker, args=(cur_track()[0],), daemon=True).start()

    out = sys.stdout.buffer
    last_poll = 0
    while True:
        t_frame = time.time()
        for kind, payload in take_events():
            if kind == 'key':
                try:
                    on_key(payload)
                except Exception:
                    import traceback
                    traceback.print_exc()
                    sys.stderr.write('on_key failed for %d\n' % payload)
            elif kind == 'hat':
                try:
                    on_hat(payload[0], payload[1])
                except Exception:
                    import traceback
                    traceback.print_exc()
        # loading screen has a hard 30s fallback
        if (MODE == 'loading' and LOADING['deadline']
                and time.time() > LOADING['deadline']):
            sys.stderr.write('loading: 30s fallback hit (%s), exiting\n'
                             % LOADING.get('title'))
            sys.stderr.flush()
            quit_app(3)

        # playback state comes from the poller thread, never from here
        if POLL['fresh']:
            POLL['fresh'] = False
            POS = POLL['pos']
            if POLL['dur'] > 0:
                DUR = POLL['dur']
                t = cur_track()
                real = float(t[3] or 0)
                if (PLAYING and real > 60 and DUR < real * 0.6
                        and str(t[0]) not in TRIAL_IDS):
                    TRIAL_IDS.add(str(t[0]))
                    sys.stderr.write('trial: runtime %.0fs vs %.0fs, switching source\n'
                                     % (DUR, real))
                    threading.Thread(target=_retry_alt_source, args=(t,), daemon=True).start()
            if PLAYING and (POLL['eof'] or POLL['idle']):
                PLAYING = False
                sys.stderr.write('eof: next track\n')
                threading.Thread(target=_auto_next, args=(0.5,), daemon=True).start()
            elif PLAYING:
                if abs(POS - LAST_POS) < 0.05:
                    STALL_T += 0.5
                else:
                    STALL_T = 0.0
                    LAST_POS = POS
                if STALL_T >= 5.0:
                    STALL_T = 0.0
                    t0 = cur_track()
                    sys.stderr.write('stall: 5s at %.0fs of %s, advancing\n' % (POS, t0[1]))
                    PLAYING = False
                    if (str(t0[0]) not in TRIAL_IDS and (DUR <= 0 or POS < DUR - 3)
                            and float(t0[3] or 0) > 60):
                        TRIAL_IDS.add(str(t0[0]))
                        threading.Thread(target=_retry_alt_source, args=(t0,), daemon=True).start()
                    else:
                        threading.Thread(target=_auto_next, args=(0.5,), daemon=True).start()

        global TARGET
        try:
            frame = render_current()
        except Exception:
            import traceback
            traceback.print_exc()
            sys.stderr.write('render failed, showing a plain screen\n')
            frame = bytearray(bytes(BLACK) * (W * H))
            TARGET = frame
            try:
                rect(0, 30, W, H, BLACK)
                draw('界面出错，按 HOME 退出', 40, 200, 0.5, FG)
            except Exception:
                pass
        try:
            sb = cached_layer(('status', time.strftime('%H:%M'), battery()), status_static)
            TARGET = frame
            frame[0:W * 30 * 3] = sb[0:W * 30 * 3]
        except Exception:
            TARGET = frame
        try:
            try:
                import select as _sel
                _, w, _ = _sel.select([], [out.fileno()], [], 0.25)
                if w:
                    out.write(frame)
                    out.flush()
            except (OSError, ValueError):
                # select() is unavailable for pipes on some platforms
                out.write(frame)
                out.flush()
        except Exception:
            break
        if not READY.is_set():
            READY.set()
        dt = time.time() - t_frame
        if _BEAT['n'] == 0:
            sys.stderr.write('frame1 ok in %.2fs\n' % dt)
        elif dt > 1.0:
            sys.stderr.write('slow frame %.2fs mode=%s\n' % (dt, MODE))
        _BEAT['n'] += 1
        if time.time() - _BEAT['t'] > 5:
            _BEAT['t'] = time.time()
            sys.stderr.write('hb mode=%s frames=%d pos=%.0f playing=%s\n'
                             % (MODE, _BEAT['n'], POS, PLAYING))
            sys.stderr.flush()
        time.sleep(0.12)

if __name__ == '__main__':
    try:
        main()
    except KeyboardInterrupt:
        pass
    except Exception as e:
        sys.stderr.write('fatal: %s\n' % e)
    finally:
        try:
            MPV.cmd('quit')
        except Exception:
            pass

