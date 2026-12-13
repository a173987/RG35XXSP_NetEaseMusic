#!/usr/bin/env python3
# ncm_url.py <conf> <song_id>
# Prints a playable URL on stdout, or nothing when the song cannot be resolved.
# Order: netease outer url -> configured fallback source (if any).
import sys, os, json, ssl, urllib.request

def read_conf(path):
    d = {}
    try:
        for line in open(path, encoding='utf-8'):
            line = line.strip()
            if not line or line.startswith('#'):
                continue
            if '=' in line:
                k, v = line.split('=', 1)
                d[k.strip()] = v.strip()
    except Exception:
        pass
    return d

conf_path, sid = sys.argv[1], sys.argv[2]
c = read_conf(conf_path)
cookie = c.get('COOKIE', '')
if not cookie:
    try:
        cookie = open(os.path.join(conf_path.rsplit('/', 1)[0], 'cookie.txt')).read().strip()
    except Exception:
        cookie = ''
fallback = c.get('FALLBACK', '').rstrip('/')

ctx = ssl.create_default_context()
ctx.check_hostname = False
ctx.verify_mode = ssl.CERT_NONE
hdrs = {'User-Agent': 'Mozilla/5.0', 'Referer': 'https://music.163.com/'}
if cookie:
    hdrs['Cookie'] = cookie

def probe(url):
    """Return the final url when it serves real audio, else None."""
    try:
        req = urllib.request.Request(url, headers=hdrs)
        with urllib.request.urlopen(req, timeout=12, context=ctx) as r:
            if r.getcode() != 200:
                return None
            ct = (r.headers.get('Content-Type') or '').lower()
            head = r.read(512)
            if head[:4] == b'ID3\x04' or head[:3] == b'ID3' or head[:2] == b'\xff\xfb' or head[:2] == b'\xff\xf1':
                return r.geturl()
            if 'audio' in ct or 'octet-stream' in ct:
                return r.geturl()
            if 'text/html' in ct or head[:5] == b'<!DOC' or head[:1] == b'{':
                return None
            return None
    except Exception:
        return None

url = probe('https://music.163.com/song/media/outer/url?id=%s.mp3' % sid)
if url:
    print(url)
    sys.exit(0)

if fallback:
    try:
        raw = urllib.request.urlopen(urllib.request.Request(
            '%s/match?id=%s&br=320' % (fallback, sid), headers=hdrs),
            timeout=12, context=ctx).read()
        d = json.loads(raw.decode('utf-8', 'ignore'))
        u = d.get('url') or d.get('data', {}).get('url')
        if u:
            print(u)
            sys.exit(0)
    except Exception as e:
        sys.stderr.write('fallback failed: %s\n' % e)

sys.exit(2)

