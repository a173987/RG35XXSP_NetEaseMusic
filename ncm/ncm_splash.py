#!/usr/bin/env python3
# ncm_splash.py <app_dir> <message> [sub]
# Streams a centred message to stdout as raw bgr24 frames until killed.
# Used while logging in and while fetching playlists, so the screen never
# sits on the launcher while network work happens.
import sys, os, zlib, struct, time

APP = sys.argv[1]
MSG = sys.argv[2] if len(sys.argv) > 2 else '载入中...'
SUB = sys.argv[3] if len(sys.argv) > 3 else ''
W, H = 640, 480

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

buf = bytearray(bytes((0, 0, 0)) * (W * H))

def draw_text(s, x, y, scale, color):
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

def text_w(s, scale):
    w = 0
    for ch in s:
        w += int((CELL / 2 if ord(ch) < 128 else CELL) * scale)
    return w

ACC = (248, 180, 138)
FG = (236, 236, 236)
HINT = (106, 128, 150)

draw_text(MSG, (W - text_w(MSG, 1)) // 2, 200, 1, FG)
if SUB:
    draw_text(SUB, (W - text_w(SUB, 0.5)) // 2, 270, 0.5, ACC)
draw_text('START 退出', (W - text_w('START 退出', 0.5)) // 2, 430, 0.5, HINT)

out = sys.stdout.buffer
spin = '|/-\\'
i = 0
try:
    while True:
        f = bytearray(buf)
        if SUB:
            draw_text(SUB + ' ' + spin[i % 4], (W - text_w(SUB, 0.5)) // 2, 270, 0.5, ACC)
        out.write(f)
        out.flush()
        i += 1
        time.sleep(0.2)
except Exception:
    pass
