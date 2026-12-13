#!/usr/bin/env python3
# jpgdec.py - minimal baseline JPEG decoder (no dependencies).
# Supports SOF0/SOF1 8-bit, 1 or 3 components, optional 4:2:0 / 4:2:2 subsampling
# and restart markers. Enough for album covers fetched from music.126.net.
import struct

ZIGZAG = [
    0, 1, 8, 16, 9, 2, 3, 10, 17, 24, 32, 25, 18, 11, 4, 5,
    12, 19, 26, 33, 40, 48, 41, 34, 27, 20, 13, 6, 7, 14, 21, 28,
    35, 42, 49, 56, 57, 50, 43, 36, 29, 22, 15, 23, 30, 37, 44, 51,
    58, 59, 52, 45, 38, 31, 39, 46, 53, 60, 61, 54, 47, 55, 62, 63,
]

def _idct_block(coef):
    """8x8 inverse DCT (float, good enough for cover art)"""
    import math
    out = [0.0] * 64
    for y in range(8):
        for x in range(8):
            s = 0.0
            for v in range(8):
                for u in range(8):
                    c = coef[v * 8 + u]
                    if c:
                        cu = 0.7071067811865476 if u == 0 else 1.0
                        cv = 0.7071067811865476 if v == 0 else 1.0
                        s += cu * cv * c * math.cos((2 * x + 1) * u * math.pi / 16.0) \
                             * math.cos((2 * y + 1) * v * math.pi / 16.0)
            out[y * 8 + x] = s / 4.0 + 128.0
    return out

class BitReader:
    def __init__(self, data, pos):
        self.d = data
        self.p = pos
        self.b = 0
        self.n = 0

    def bit(self):
        if self.n == 0:
            if self.p >= len(self.d):
                return 0
            byte = self.d[self.p]
            self.p += 1
            if byte == 0xFF:
                nxt = self.d[self.p] if self.p < len(self.d) else 0
                if nxt == 0x00:
                    self.p += 1
                elif 0xD0 <= nxt <= 0xD7:
                    pass
            self.b = byte
            self.n = 8
        self.n -= 1
        return (self.b >> self.n) & 1

    def bits(self, k):
        v = 0
        for _ in range(k):
            v = (v << 1) | self.bit()
        return v

    def align(self):
        self.n = 0

def _huff_table(counts, symbols):
    table = {}
    code = 0
    k = 0
    for length in range(1, 17):
        for _ in range(counts[length - 1]):
            table[(length, code)] = symbols[k]
            k += 1
            code += 1
        code <<= 1
    return table

def _decode_huff(br, table):
    code = 0
    for length in range(1, 17):
        code = (code << 1) | br.bit()
        v = table.get((length, code))
        if v is not None:
            return v
    return 0

def _extend(v, t):
    if t == 0:
        return 0
    return v if v >= (1 << (t - 1)) else v - (1 << t) + 1

def decode(data):
    """returns (w, h, rgb_bytes) or raises ValueError"""
    if data[:2] != b'\xff\xd8':
        raise ValueError('not a jpeg')
    qt = {}
    huff_dc = {}
    huff_ac = {}
    frame = None
    ri = 0
    i = 2
    n = len(data)
    while i < n - 1:
        if data[i] != 0xFF:
            i += 1
            continue
        marker = data[i + 1]
        i += 2
        if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
            continue
        if marker == 0xD9:
            break
        if i + 2 > n:
            break
        ln = struct.unpack_from('>H', data, i)[0]
        seg = data[i + 2:i + ln]
        if marker == 0xDB:  # DQT
            p = 0
            while p < len(seg):
                pq = seg[p] >> 4
                tq = seg[p] & 15
                p += 1
                tbl = []
                for _ in range(64):
                    if pq:
                        tbl.append(struct.unpack_from('>H', seg, p)[0])
                        p += 2
                    else:
                        tbl.append(seg[p])
                        p += 1
                nat = [0] * 64
                for zz in range(64):
                    nat[ZIGZAG[zz]] = tbl[zz]
                qt[tq] = nat
        elif marker == 0xC4:  # DHT
            p = 0
            while p < len(seg):
                tc = seg[p] >> 4
                th = seg[p] & 15
                counts = list(seg[p + 1:p + 17])
                total = sum(counts)
                syms = list(seg[p + 17:p + 17 + total])
                p += 17 + total
                if tc == 0:
                    huff_dc[th] = _huff_table(counts, syms)
                else:
                    huff_ac[th] = _huff_table(counts, syms)
        elif marker in (0xC0, 0xC1):  # SOF0/1 baseline
            prec = seg[0]
            h, w = struct.unpack_from('>HH', seg, 1)
            nc = seg[5]
            comps = []
            p = 6
            for _ in range(nc):
                cid = seg[p]
                hv = seg[p + 1]
                tq = seg[p + 2]
                comps.append({'id': cid, 'h': hv >> 4, 'v': hv & 15, 'tq': tq,
                              'dc': 0, 'pred': 0})
                p += 3
            frame = {'w': w, 'h': h, 'comps': comps, 'prec': prec}
        elif marker == 0xDD:  # DRI
            ri = struct.unpack_from('>H', seg, 0)[0]
        elif marker == 0xDA:  # SOS
            if frame is None:
                raise ValueError('no frame')
            ns = seg[0]
            p = 1
            for k in range(ns):
                cs = seg[p]
                td = seg[p + 1] >> 4
                ta = seg[p + 1] & 15
                for c in frame['comps']:
                    if c['id'] == cs:
                        c['td'] = td
                        c['ta'] = ta
                p += 2
            scan_start = i + ln
            return _scan(data, scan_start, frame, qt, huff_dc, huff_ac, ri)
        i += ln
    raise ValueError('no scan')

def _scan(data, pos, frame, qt, huff_dc, huff_ac, ri):
    w, h = frame['w'], frame['h']
    comps = frame['comps']
    hmax = max(c['h'] for c in comps)
    vmax = max(c['v'] for c in comps)
    mcux = (w + 8 * hmax - 1) // (8 * hmax)
    mcuy = (h + 8 * vmax - 1) // (8 * vmax)

    # component planes at full sampling resolution
    planes = []
    for c in comps:
        pw = mcux * c['h'] * 8
        ph = mcuy * c['v'] * 8
        planes.append({'w': pw, 'h': ph, 'd': [0] * (pw * ph),
                       'hs': c['h'], 'vs': c['v']})

    br = BitReader(data, pos)
    mcu_count = 0

    for my in range(mcuy):
        for mx in range(mcux):
            if ri and mcu_count and mcu_count % ri == 0:
                # skip to the next restart marker
                br.align()
                while br.p < len(data) - 1:
                    if data[br.p] == 0xFF and 0xD0 <= data[br.p + 1] <= 0xD7:
                        br.p += 2
                        break
                    br.p += 1
                for c in comps:
                    c['pred'] = 0
            mcu_count += 1
            for ci, c in enumerate(comps):
                pl = planes[ci]
                for by in range(c['v']):
                    for bx in range(c['h']):
                        blk = [0] * 64
                        t = _decode_huff(br, huff_dc[c['td']])
                        diff = _extend(br.bits(t), t) if t else 0
                        c['pred'] += diff
                        blk[0] = c['pred']
                        k = 1
                        while k < 64:
                            rs = _decode_huff(br, huff_ac[c['ta']])
                            r = rs >> 4
                            s = rs & 15
                            if s == 0:
                                if r == 15:
                                    k += 16
                                    continue
                                break
                            k += r
                            if k > 63:
                                break
                            blk[ZIGZAG[k]] = _extend(br.bits(s), s)
                            k += 1
                        q = qt[c['tq']]
                        coef = [blk[j] * q[j] for j in range(64)]
                        px = _idct_block(coef)
                        ox = (mx * c['h'] + bx) * 8
                        oy = (my * c['v'] + by) * 8
                        for yy in range(8):
                            base = (oy + yy) * pl['w'] + ox
                            row = px[yy * 8:yy * 8 + 8]
                            for xx in range(8):
                                v = row[xx]
                                pl['d'][base + xx] = 0 if v < 0 else (255 if v > 255 else int(v))

    hmax = max(c['h'] for c in comps)
    vmax = max(c['v'] for c in comps)
    out = bytearray(w * h * 3)
    for y in range(h):
        for x in range(w):
            vals = []
            for ci, c in enumerate(comps):
                pl = planes[ci]
                sx = x * c['h'] // hmax
                sy = y * c['v'] // vmax
                if sx >= pl['w']:
                    sx = pl['w'] - 1
                if sy >= pl['h']:
                    sy = pl['h'] - 1
                vals.append(pl['d'][sy * pl['w'] + sx])
            if len(vals) == 1:
                r = g = b = vals[0]
            else:
                Y, Cb, Cr = vals[0], vals[1] - 128, vals[2] - 128
                r = Y + 1.402 * Cr
                g = Y - 0.344136 * Cb - 0.714136 * Cr
                b = Y + 1.772 * Cb
            o = (y * w + x) * 3
            out[o] = 0 if r < 0 else (255 if r > 255 else int(r))
            out[o + 1] = 0 if g < 0 else (255 if g > 255 else int(g))
            out[o + 2] = 0 if b < 0 else (255 if b > 255 else int(b))
    return w, h, bytes(out)

def to_square_rgb(data, size):
    """decode jpeg bytes and return size*size*3 bgr bytes"""
    w, h, rgb = decode(data)
    out = bytearray(size * size * 3)
    for y in range(size):
        sy = y * h // size
        for x in range(size):
            sx = x * w // size
            s = (sy * w + sx) * 3
            d = (y * size + x) * 3
            out[d] = rgb[s + 2]
            out[d + 1] = rgb[s + 1]
            out[d + 2] = rgb[s]
    return bytes(out)

