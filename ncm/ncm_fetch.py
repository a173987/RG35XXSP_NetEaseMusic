#!/usr/bin/env python3
# ncm_fetch.py <conf> <out_tracks>
# Reads playlist ids from the config, writes "id|name|artist|duration_ms" lines.
import sys, os, json, ssl, urllib.request

def read_conf(path):
    d = {}
    for line in open(path, encoding='utf-8'):
        line = line.strip()
        if not line or line.startswith('#'):
            continue
        if '=' in line:
            k, v = line.split('=', 1)
            d[k.strip()] = v.strip()
    return d

conf_path, out_path = sys.argv[1], sys.argv[2]
c = read_conf(conf_path)
cookie = c.get('COOKIE', '')
if not cookie:
    try:
        cookie = open(os.path.join(conf_path.rsplit('/', 1)[0], 'cookie.txt')).read().strip()
    except Exception:
        cookie = ''
ids = [x for x in c.get('PLAYLISTS', '').replace(',', ' ').split() if x]
uid = c.get('NC_UID', '') or c.get('UID_', '')
if not uid:
    try:
        uid = open(os.path.join(conf_path.rsplit('/', 1)[0], 'uid.txt')).read().strip()
    except Exception:
        uid = ''

ctx = ssl.create_default_context()
ctx.check_hostname = False
ctx.verify_mode = ssl.CERT_NONE
hdrs = {'User-Agent': 'Mozilla/5.0', 'Referer': 'https://music.163.com/'}
if cookie:
    hdrs['Cookie'] = cookie

def get(url):
    req = urllib.request.Request(url, headers=hdrs)
    with urllib.request.urlopen(req, timeout=12, context=ctx) as r:
        return r.read()

rows = []

# when a cookie + uid are configured, pull every playlist of that account
if cookie and uid:
    try:
        raw = get('https://music.163.com/api/user/playlist?uid=%s&limit=1000&offset=0' % uid)
        d = json.loads(raw.decode('utf-8', 'ignore'))
        got = []
        for pl in (d.get('playlist') or []):
            if pl.get('id'):
                got.append(str(pl['id']))
        sys.stderr.write('user %s playlists: %d\n' % (uid, len(got)))
        ids = got + ids
    except Exception as e:
        sys.stderr.write('user playlist failed: %s\n' % e)

seen = set()
uniq = []
for i in ids:
    if i not in seen:
        seen.add(i)
        uniq.append(i)
ids = uniq

for pid in ids:
    try:
        raw = get('https://music.163.com/api/playlist/detail?id=%s' % pid)
        d = json.loads(raw.decode('utf-8', 'ignore'))
        res = d.get('result') or {}
        tracks = res.get('tracks') or []
        pname = res.get('name') or pid
        sys.stderr.write('playlist %s: %s, %d tracks\n' % (pid, pname, len(tracks)))
        for t in tracks:
            arts = t.get('artists') or []
            artist = '/'.join(a.get('name', '') for a in arts) if arts else ''
            name = (t.get('name') or '?').replace('|', ' ')
            artist = artist.replace('|', ' ')
            rows.append((t.get('id'), name, artist, t.get('duration') or 0))
    except Exception as e:
        sys.stderr.write('playlist %s failed: %s\n' % (pid, e))

with open(out_path, 'w', encoding='utf-8') as f:
    for r in rows:
        f.write('%s|%s|%s|%d\n' % r)
print('tracks %d' % len(rows))



