#!/usr/bin/env python3
# ncm_login.py <app_dir>
# QR login for NetEase.
#   * rendering and network run in separate threads, so SELECT/START answer at once
#   * polling tries both the stateless and the session flavours, and both the
#     old /api/login/qrcode/client/login and the /login/qr/check route
#   * 803 may carry the session in Set-Cookie headers or in the json body
# Keys: SELECT / L1 / R1 = new QR, START = quit.
import sys, os, json, time, zlib, ssl, struct, glob, threading
import http.cookiejar, urllib.request, urllib.parse

APP = sys.argv[1]
W, H = 640, 480

ctx = ssl.create_default_context()
ctx.check_hostname = False
ctx.verify_mode = ssl.CERT_NONE
HDRS = {'User-Agent': 'Mozilla/5.0', 'Referer': 'https://music.163.com/'}

def make_opener(with_cookies=True):
    handlers = [urllib.request.HTTPSHandler(context=ctx)]
    jar = http.cookiejar.CookieJar()
    if with_cookies:
        handlers.append(urllib.request.HTTPCookieProcessor(jar))
    return urllib.request.build_opener(*handlers), jar

OPENER, JAR = make_opener(True)
PLAIN, _ = make_opener(False)
# some netease endpoints only answer properly to a client that says os=pc.
# this jar is used for polling only: sending it to the unikey call breaks it.
POLL_OPENER, POLL_JAR = make_opener(True)
try:
    POLL_JAR.set_cookie(http.cookiejar.Cookie(
        0, 'os', 'pc', None, False, 'music.163.com', True, False, '/', True,
        False, None, True, None, None, {}))
    POLL_JAR.set_cookie(http.cookiejar.Cookie(
        0, 'appver', '2.10.6', None, False, 'music.163.com', True, False, '/', True,
        False, None, True, None, None, {}))
except Exception:
    pass

def fetch(url, opener, timeout=12, headers=None):
    return opener.open(urllib.request.Request(url, headers=headers or HDRS), timeout=timeout)

# ---------------- png ----------------
def load_png(data):
    if data[:8] != b'\x89PNG\r\n\x1a\n':
        raise ValueError('not png')
    pos, idat, plte = 8, b'', None
    w = h = bd = ct = 0
    while pos < len(data):
        ln, typ = struct.unpack('>I4s', data[pos:pos + 8])
        pos += 8
        chunk = data[pos:pos + ln]
        pos += ln + 4
        if typ == b'IHDR':
            w, h, bd, ct = struct.unpack('>IIBB', chunk[:10])
        elif typ == b'PLTE':
            plte = chunk
        elif typ == b'IDAT':
            idat += chunk
        elif typ == b'IEND':
            break
    raw = zlib.decompress(idat)
    channels = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}.get(ct, 1)
    bpp = max(1, channels * bd // 8)
    stride = (w * channels * bd + 7) // 8
    rows = []
    prev = bytearray(stride)
    p = 0
    for _ in range(h):
        f = raw[p]; p += 1
        line = bytearray(raw[p:p + stride]); p += stride
        if f == 1:
            for i in range(bpp, stride):
                line[i] = (line[i] + line[i - bpp]) & 255
        elif f == 2:
            for i in range(stride):
                line[i] = (line[i] + prev[i]) & 255
        elif f == 3:
            for i in range(stride):
                a = line[i - bpp] if i >= bpp else 0
                line[i] = (line[i] + ((a + prev[i]) >> 1)) & 255
        elif f == 4:
            for i in range(stride):
                a = line[i - bpp] if i >= bpp else 0
                b = prev[i]
                c = prev[i - bpp] if i >= bpp else 0
                pa, pb, pc = abs(b - c), abs(a - c), abs(a + b - 2 * c)
                pr = a if (pa <= pb and pa <= pc) else (b if pb <= pc else c)
                line[i] = (line[i] + pr) & 255
        rows.append(bytes(line))
        prev = line
    return w, h, bd, ct, plte, rows

def make_dark_matrix(w, h, bd, ct, plte, rows):
    def is_dark(x, y):
        row = rows[y]
        if ct == 3:
            if bd == 1:
                idx = (row[x >> 3] >> (7 - (x & 7))) & 1
            elif bd == 8:
                idx = row[x]
            else:
                idx = 0
            if plte and len(plte) >= (idx + 1) * 3:
                r, g, b = plte[idx * 3], plte[idx * 3 + 1], plte[idx * 3 + 2]
                return (r + g + b) < 384
            return idx == 1
        if ct == 0:
            v = row[x] if bd == 8 else ((row[x >> 3] >> (7 - (x & 7))) & 1) * 255
            return v < 128
        if ct == 2:
            o = x * 3
            return (row[o] + row[o + 1] + row[o + 2]) < 384
        return False
    return is_dark

# ---------------- font ----------------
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

def draw_text(buf, s, x, y, scale, color):
    cx = x
    for ch in s:
        i = IDS.get(ch)
        if i is not None:
            step = 2 if scale < 1 else 1
            sq = 2 if ord(ch) < 128 else 1
            b = i * CELL * ROWB
            for ry in range(0, CELL, step):
                row = b + ry * ROWB
                for cxx in range(0, CELL, step * sq):
                    k = row + (cxx >> 3)
                    if k < len(MASKS) and (MASKS[k] & (1 << (cxx & 7))):
                        px = cx + cxx // (step * sq)
                        py = y + ry // step
                        if 0 <= px < W and 0 <= py < H:
                            o = (py * W + px) * 3
                            buf[o:o + 3] = bytes(color)
        cx += int((CELL / 2 if ord(ch) < 128 else CELL) * scale)

# ---------------- shared state ----------------
REFRESH = threading.Event()
SKIP = threading.Event()
ABORT = threading.Event()
DONE = threading.Event()
LOCK = threading.Lock()
STATE = {'status': '正在获取二维码...', 'qr': None, 'key': None}

def set_status(s):
    with LOCK:
        STATE['status'] = s
    sys.stderr.write('status: %s\n' % s)

# ---------------- netease ----------------
def new_qr():
    set_status('正在获取二维码...')
    with LOCK:
        STATE['qr'] = None
        STATE['key'] = None
    try:
        raw = fetch('https://music.163.com/api/login/qrcode/unikey?type=1&_=%d'
                    % int(time.time() * 1000), OPENER).read()
        key = json.loads(raw.decode('utf-8', 'ignore'))['unikey']
        # a browser polling the login page also carries these; adding them after
        # the unikey call keeps that call clean but makes the poll look native
        try:
            for name, val in (('os', 'pc'), ('appver', '2.10.6')):
                JAR.set_cookie(http.cookiejar.Cookie(
                    0, name, val, None, False, 'music.163.com', True, False,
                    '/', True, False, None, True, None, None, {}))
        except Exception:
            pass
        target = 'https://music.163.com/login?codekey=' + key
        q = urllib.parse.quote(target, safe='')
        m = None
        for u in ('https://api.qrserver.com/v1/create-qr-code/?size=430x430&margin=0&data=' + q,
                  'https://quickchart.io/qr?size=430&margin=0&text=' + q):
            try:
                m = make_dark_matrix(*load_png(fetch(u, PLAIN).read()))
                break
            except Exception as e:
                sys.stderr.write('qr image failed: %s\n' % e)
        if m is None:
            raise RuntimeError('no qr image')
        with LOCK:
            STATE['key'] = key
            STATE['qr'] = m
        set_status('请用网易云音乐APP扫码')
        sys.stderr.write('new qr key=%s\n' % key)
    except Exception as e:
        set_status('获取二维码失败，按SELECT重试')
        sys.stderr.write('new_qr failed: %s\n' % e)

def extract_cookie(body, headers):
    parts = []
    for k in ('MUSIC_U', '__csrf', 'NMTID'):
        v = (body.get('cookie') or '')
        for seg in v.replace(';', '; ').split(';'):
            seg = seg.strip()
            if seg.startswith(k + '='):
                parts.append(seg)
    for c in list(JAR) + list(POLL_JAR):
        if c.name in ('MUSIC_U', '__csrf', 'NMTID'):
            s = '%s=%s' % (c.name, c.value)
            if s not in parts:
                parts.append(s)
    if headers:
        for raw in (headers.get_all('Set-Cookie') or []):
            first = raw.split(';')[0].strip()
            if first.split('=')[0] in ('MUSIC_U', '__csrf', 'NMTID') and first not in parts:
                parts.append(first)
    return parts

def poll_once(key):
    ts = int(time.time() * 1000)
    # exactly one request per round: the phone confirmation is single use, so
    # asking several endpoints at once made the winner consume it and the rest
    # report 800 (expired)
    ph = dict(HDRS)
    ph['Referer'] = 'https://music.163.com/login?codekey=' + key
    ph['Origin'] = 'https://music.163.com'
    urls = [
        ('https://music.163.com/api/login/qrcode/client/login?key=%s&type=1&_=%d' % (key, ts), OPENER, ph),
    ]
    # ask all variants and keep the most advanced answer: the stateless call may
    # report 801 while the session call already sees 802/803
    best = None
    best_code = -1
    last = None
    for url, op, hdr in urls:
        try:
            r = fetch(url, op, timeout=6, headers=hdr)
            body = json.loads(r.read().decode('utf-8', 'ignore'))
            code = body.get('code') or 0
            if code > best_code:
                best, best_code = (body, r.headers), code
            if code == 803:
                break
        except Exception as e:
            last = e
    if best is None:
        raise last or RuntimeError('poll failed')
    return best

def poller():
    next_at = 0
    while not ABORT.is_set() and not DONE.is_set():
        with LOCK:
            key = STATE['key']
        if not key:
            time.sleep(0.3)
            continue
        if time.time() < next_at:
            time.sleep(0.15)
            continue
        next_at = time.time() + 1.2
        try:
            body, headers = poll_once(key)
        except Exception as e:
            sys.stderr.write('poll error: %s\n' % e)
            continue
        code = body.get('code')
        if code == 800:
            set_status('二维码已过期，正在刷新...')
            REFRESH.set()
        elif code == 801:
            set_status('等待扫码...')
        elif code == 802:
            set_status('已扫码，请在手机上确认')
        elif code == 502:
            # documented behaviour: after the scan the stateless call may answer
            # 502; the session call in the same round usually has the real state
            set_status('已扫码，正在确认...')
        elif code == 803:
            keep = extract_cookie(body, headers)
            if keep:
                open(os.path.join(APP, 'cookie.txt'), 'w').write('; '.join(keep))
                acc = body.get('account') or {}
                uid = acc.get('id') or (body.get('profile') or {}).get('userId')
                if uid:
                    open(os.path.join(APP, 'uid.txt'), 'w').write(str(uid))
                set_status('登录成功')
                sys.stderr.write('login ok uid=%s\n' % uid)
                DONE.set()
            else:
                set_status('登录失败：没有拿到 cookie')
                sys.stderr.write('803 without cookie: %s\n' % json.dumps(body)[:300])
                DONE.set()

def input_watcher():
    fds = []
    last_c, last_t = 0, 0.0
    while not ABORT.is_set():
        if not fds:
            for path in glob.glob('/dev/input/event*'):
                try:
                    fds.append(os.open(path, os.O_RDONLY | os.O_NONBLOCK))
                except Exception:
                    pass
            time.sleep(1.0)
            continue
        for fd in list(fds):
            try:
                data = os.read(fd, 24)
            except BlockingIOError:
                continue
            except Exception:
                fds.remove(fd)
                continue
            if len(data) < 24:
                continue
            t = data[16] | (data[17] << 8)
            c = data[18] | (data[19] << 8)
            v = int.from_bytes(data[20:24], 'little', signed=True)
            if t == 1 and v == 1:
                now = time.time()
                if c == last_c and now - last_t < 1.2:
                    continue
                last_c, last_t = c, now
                # HOME quits, START skips the login and goes straight to the app
                if c in (312, 158, 172, 1):
                    sys.stderr.write('login: quit key %d\n' % c)
                    ABORT.set()
                    return
                if c in (311, 354):
                    sys.stderr.write('login: skip key %d\n' % c)
                    SKIP.set()
                    return
                if c in (310, 308, 309):
                    REFRESH.set()
        time.sleep(0.05)

# ---------------- main ----------------
def main():
    out = sys.stdout.buffer
    BG = (0, 0, 0)
    FG = (236, 236, 236)
    ACC = (248, 180, 138)
    HINT = (106, 128, 150)

    base = bytearray(bytes(BG) * (W * H))
    title = '扫码登录网易云音乐'
    draw_text(base, title, (W - len(title) * int(CELL / 2 * 0.5)) // 2, 8, 0.5, FG)
    hint = 'SELECT 刷新   START 跳过   HOME 退出'
    draw_text(base, hint, (W - len(hint) * int(CELL / 2 * 0.5)) // 2, 452, 0.5, HINT)

    QS = 356
    x0 = (W - QS) // 2
    y0 = 48

    threading.Thread(target=input_watcher, daemon=True).start()
    threading.Thread(target=poller, daemon=True).start()

    threading.Thread(target=new_qr, daemon=True).start()

    while True:
        if ABORT.is_set():
            sys.stderr.write('aborted by user\n')
            return 2
        if SKIP.is_set():
            sys.stderr.write('login skipped by user\n')
            return 3
        if DONE.is_set():
            break
        if REFRESH.is_set():
            REFRESH.clear()
            DONE.clear()
            threading.Thread(target=new_qr, daemon=True).start()

        with LOCK:
            status = STATE['status']
            qr = STATE['qr']

        frame = bytearray(base)
        if qr is not None:
            for y in range(y0 - 6, y0 + QS + 6):
                for x in range(x0 - 6, x0 + QS + 6):
                    if 0 <= x < W and 0 <= y < H:
                        o = (y * W + x) * 3
                        frame[o:o + 3] = bytes((250, 250, 250))
            for yy in range(QS):
                sy = yy * 430 // QS
                for xx in range(QS):
                    if qr(xx * 430 // QS, sy):
                        o = ((y0 + yy) * W + (x0 + xx)) * 3
                        frame[o:o + 3] = b'\x00\x00\x00'
        draw_text(frame, status, (W - len(status) * int(CELL / 2 * 0.5)) // 2, 414, 0.5, ACC)
        try:
            out.write(frame)
            out.flush()
        except Exception:
            return 1
        time.sleep(0.25)

    # success frame
    frame = bytearray(base)
    draw_text(frame, '登录成功', (W - 3 * int(CELL / 2 * 0.5)) // 2, 200, 0.5, ACC)
    for _ in range(6):
        try:
            out.write(frame); out.flush()
        except Exception:
            break
        time.sleep(0.2)
    return 0

if __name__ == '__main__':
    try:
        rc = main()
    except Exception as e:
        sys.stderr.write('fatal: %s\n' % e)
        rc = 1
    sys.stdout.flush()
    os._exit(rc)
