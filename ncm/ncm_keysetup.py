#!/usr/bin/env python3
# ncm_keysetup.py <app_dir>
# Standalone key setup: press HOME / A / B / X / Y once each.
# Writes keys.map next to the port scripts (shared by all ports) and into ncm/.
# Frames go to stdout as raw bgr24 for ffplay; the result is also echoed to stderr
# so it can be read with: tail -n 30 ncm/ncm.log
import sys, os, glob, struct, time, zlib

APP = sys.argv[1] if len(sys.argv) > 1 else '/mnt/mmc/Roms/PORTS/ncm'
PORTS = os.path.dirname(APP.rstrip('/'))
W, H = 640, 480

STEPS = [('home', 'HOME 键'), ('a', 'A 键'), ('b', 'B 键'), ('x', 'X 键'), ('y', 'Y 键'),
         ('l2', 'L2 键'), ('r2', 'R2 键')]
DEFAULTS = {'home': 312, 'a': 305, 'b': 306, 'x': 307, 'y': 314,
            'l2': 313, 'r2': 314,
            'l1': 308, 'r1': 309, 'select': 310, 'start': 311}
TIMEOUT = 20
DEADLINE = 120          # hard cap for the whole setup
IDLE_LIMIT = 30         # 30s without any press -> save and leave
TEST_IDLE = 15          # 15s without any press in the tester -> leave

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
TARGET = None

def put(x, y, color):
    if 0 <= x < W and 0 <= y < H:
        o = (y * W + x) * 3
        TARGET[o:o + 3] = bytes(color)

def rect(x0, y0, x1, y1, color):
    x0 = max(0, x0); x1 = min(W, x1)
    if x1 <= x0:
        return
    for y in range(max(0, y0), min(H, y1)):
        o = (y * W + x0) * 3
        TARGET[o:o + (x1 - x0) * 3] = bytes(color) * (x1 - x0)

def tw(s, scale):
    return sum(int((CELL / 2.0 if ord(c) < 128 else CELL) * scale) for c in s)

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
        cx += int((CELL / 2.0 if ord(ch) < 128 else CELL) * scale)

BG = (0, 0, 0)
FG = (236, 236, 236)
ACC = (248, 180, 138)
DIM = (120, 132, 148)
OKC = (120, 220, 140)

# ---------------- input ----------------
def open_devices():
    fds = []
    for path in glob.glob('/dev/input/event*'):
        try:
            fds.append(os.open(path, os.O_RDONLY | os.O_NONBLOCK))
        except Exception as e:
            sys.stderr.write('keysetup: %s failed %s\n' % (path, e))
    sys.stderr.write('keysetup: %d devices\n' % len(fds))
    return fds

def read_codes(fds, budget):
    """collect key codes for `budget` seconds; returns list of codes"""
    out = []
    end = time.time() + budget
    while time.time() < end:
        for fd in fds:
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
                out.append(c)
        time.sleep(0.01)
    return out

def render(step_idx, keys, msg=''):
    frame = bytearray(bytes(BG) * (W * H))
    globals()['TARGET'] = frame
    title = '键位设置'
    draw(title, 24, 40, 1.0, FG)
    if step_idx < len(STEPS):
        ask = '请按一下 ' + STEPS[step_idx][1]
        draw(ask, (W - tw(ask, 1.0)) // 2, 140, 1.0, ACC)
        sub = '%d / %d' % (step_idx + 1, len(STEPS))
        draw(sub, (W - tw(sub, 0.5)) // 2, 200, 0.5, DIM)
    else:
        draw('设置完成', (W - tw('设置完成', 1.0)) // 2, 140, 1.0, OKC)
    y = 248
    for i, (k, label) in enumerate(STEPS):
        done = k in keys
        txt = '%s  %s' % (label, ('= %d' % keys[k]) if done else '-')
        col = OKC if done else (90, 96, 108)
        draw(txt, 60, y, 0.5, col)
        y += 34
    if msg:
        draw(msg, (W - tw(msg, 0.5)) // 2, 420, 0.5, ACC)
    hint = '30 秒无按键自动保存退出'
    draw(hint, (W - tw(hint, 0.5)) // 2, 450, 0.5, DIM)
    return frame

def render_test(keys, last):
    """live key tester: press any button, the name and code show up"""
    frame = bytearray(bytes(BG) * (W * H))
    globals()['TARGET'] = frame
    draw('按键测试', 24, 40, 1.0, FG)
    sub = '随便按，看名称对不对；SELECT 结束'
    draw(sub, (W - tw(sub, 0.5)) // 2, 96, 0.5, DIM)

    if last is None:
        msg = '等待按键...'
        col = DIM
    else:
        code, name = last
        msg = '%s  =  %d' % (name or '未知键', code)
        col = ACC if name else (250, 120, 120)
    draw(msg, (W - tw(msg, 1.0)) // 2, 150, 1.0, col)

    y = 230
    for k, label in STEPS:
        v = keys.get(k)
        txt = '%s   %s' % (label, ('= %d' % v) if v else '-')
        draw(txt, 80, y, 0.5, OKC if v else (90, 96, 108))
        y += 30
    hint = 'SELECT / START 结束并保存'
    draw(hint, (W - tw(hint, 0.5)) // 2, H - 40, 0.5, DIM)
    return frame

def main():
    out = sys.stdout.buffer
    fds = open_devices()
    if not fds:
        sys.stderr.write('keysetup: no input devices\n')
        return 1
    keys = {}
    step = 0
    t0 = time.time()
    last_press = time.time()
    timed_out = False
    while step < len(STEPS):
        if time.time() - t0 > DEADLINE:
            sys.stderr.write('keysetup: 120s budget reached, saving what we have\n')
            timed_out = True
            break
        if time.time() - last_press > IDLE_LIMIT:
            sys.stderr.write('keysetup: 30s no key press, saving what we have\n')
            timed_out = True
            break
        frame = render(step, keys)
        try:
            out.write(frame)
            out.flush()
        except Exception:
            return 1
        codes = read_codes(fds, 0.4)
        if not codes:
            continue
        last_press = time.time()
        code = codes[0]
        if code in (310, 311):          # SELECT / START = give up
            sys.stderr.write('keysetup: aborted by user\n')
            return 1
        key, label = STEPS[step]
        keys[key] = code
        sys.stderr.write('keysetup: %s = %d\n' % (key, code))
        sys.stderr.flush()
        # show the captured value briefly
        for _ in range(6):
            frame = render(step, keys, msg='已记录 %s = %d' % (label, code))
            try:
                out.write(frame)
                out.flush()
            except Exception:
                break
            time.sleep(0.08)
        step += 1

    # let the user verify every button before saving (skipped after a timeout)
    if timed_out:
        sys.stderr.write('keysetup: skip tester (timed out)\n')
    last = None
    t_end = 0 if timed_out else time.time() + 30
    last_test = time.time()
    while time.time() < t_end:
        if time.time() - last_test > TEST_IDLE:
            sys.stderr.write('keysetup: tester idle 15s, finishing\n')
            break
        try:
            out.write(render_test(keys, last))
            out.flush()
        except Exception:
            break
        codes = read_codes(fds, 0.08)
        if codes:
            code = codes[0]
            if code in (310, 311):
                sys.stderr.write('keysetup: test finished\n')
                break
            name = None
            for k, label in STEPS:
                if keys.get(k) == code:
                    name = label
                    break
            last = (code, name)
            last_test = time.time()
            sys.stderr.write('keysetup: test key %d -> %s\n' % (code, name or 'unknown'))
    # finish: merge with defaults and save
    merged = dict(DEFAULTS)
    merged.update(keys)
    body = ''.join('%s=%d\n' % (k, v) for k, v in sorted(merged.items()))
    paths = [os.path.join(PORTS, 'keys.map'), os.path.join(APP, 'keys.map')]
    for p in paths:
        try:
            with open(p, 'w', encoding='utf-8') as f:
                f.write(body)
            sys.stderr.write('keysetup: wrote %s\n' % p)
        except Exception as e:
            sys.stderr.write('keysetup: write %s failed %s\n' % (p, e))
    sys.stderr.write('keysetup: done %s\n' % keys)

    for _ in range(40):
        frame = render(len(STEPS), keys, msg='已保存 keys.map')
        try:
            out.write(frame)
            out.flush()
        except Exception:
            break
        time.sleep(0.1)
    return 0

if __name__ == '__main__':
    try:
        rc = main()
    except Exception as e:
        sys.stderr.write('keysetup: fatal %s\n' % e)
        rc = 1
    sys.stdout.flush()
    os._exit(rc)
