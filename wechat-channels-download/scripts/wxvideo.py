"""微信视频号视频下载（Windows 微信 4.x）。

原理：视频号在 WeChatAppEx / Weixin 进程里播放，feed JSON 留在进程内存中，
每条视频带 url（.../20302/stodownload?encfilekey=...）、decode_key、url_token。
读内存拿到这三样 → curl 下载（url + url_token）→ ISAAC64(seed=decode_key) 生成密钥流，
与文件前 131072 字节异或 → 标准 MP4。decode_key 与 url_token 一一对应，必须成对使用。

用法：
  python wxvideo.py list [关键词]                 列出内存里的视频（可按关键词过滤）
  python wxvideo.py get <关键词> [--out 目录] [--name 文件名]
                                                  下载标题/描述含关键词的视频，默认存到 ~/Downloads
  python wxvideo.py decrypt <加密文件> <decode_key> <输出文件>
"""
import ctypes, ctypes.wintypes as wt, re, sys, os, subprocess, csv, io, shutil, argparse, json

# ---------------- 进程内存读取 ----------------
k32 = ctypes.WinDLL('kernel32', use_last_error=True)
PROCESS_QUERY_INFORMATION, PROCESS_VM_READ = 0x0400, 0x0010
MEM_COMMIT, PAGE_GUARD, PAGE_NOACCESS = 0x1000, 0x100, 0x01


class MBI(ctypes.Structure):
    _fields_ = [('BaseAddress', ctypes.c_void_p), ('AllocationBase', ctypes.c_void_p),
                ('AllocationProtect', wt.DWORD), ('PartitionId', wt.WORD),
                ('RegionSize', ctypes.c_size_t), ('State', wt.DWORD),
                ('Protect', wt.DWORD), ('Type', wt.DWORD)]


k32.OpenProcess.restype = wt.HANDLE
k32.VirtualQueryEx.argtypes = [wt.HANDLE, ctypes.c_void_p, ctypes.POINTER(MBI), ctypes.c_size_t]
k32.VirtualQueryEx.restype = ctypes.c_size_t
k32.ReadProcessMemory.argtypes = [wt.HANDLE, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t,
                                  ctypes.POINTER(ctypes.c_size_t)]


def wechat_pids():
    out = subprocess.run(['tasklist', '/FO', 'CSV', '/NH'], capture_output=True).stdout.decode('gbk', 'replace')
    return [int(r[1]) for r in csv.reader(io.StringIO(out))
            if len(r) > 1 and r[0].lower() in ('wechatappex.exe', 'weixin.exe', 'wechat.exe')]


def iter_buffers(pid):
    h = k32.OpenProcess(PROCESS_QUERY_INFORMATION | PROCESS_VM_READ, False, pid)
    if not h:
        return
    try:
        addr, mbi = 0, MBI()
        while k32.VirtualQueryEx(h, ctypes.c_void_p(addr), ctypes.byref(mbi), ctypes.sizeof(mbi)):
            base, size = mbi.BaseAddress or 0, mbi.RegionSize
            if (mbi.State == MEM_COMMIT and not mbi.Protect & (PAGE_GUARD | PAGE_NOACCESS)
                    and size < 512 * 1024 * 1024):
                buf, n = ctypes.create_string_buffer(size), ctypes.c_size_t()
                k32.ReadProcessMemory(h, ctypes.c_void_p(base), buf, size, ctypes.byref(n))
                if n.value:
                    yield buf.raw[:n.value]
            addr = base + size
            if addr >= 0x7FFFFFFFFFFF:
                break
    finally:
        k32.CloseHandle(h)


# JSON 可能是普通的，也可能被转义了一层（\"），正则都兼容
Q = rb'\\?"'
PAT_KEY = re.compile(rb'"decode_key' + Q + rb'\s*:\s*' + Q + rb'(\d+)' + Q + rb',\s*' + Q +
                     rb'url_token' + Q + rb'\s*:\s*' + Q + rb'([\x21\x23-\x5b\x5d-\x7e]+)' + Q)
PAT_URL = re.compile(rb'"url' + Q + rb'\s*:\s*' + Q +
                     rb'(https://[a-z0-9.]+/\d+/20302/stodownload\?[\x21\x23-\x5b\x5d-\x7e]+)' + Q)
PAT_DESC = re.compile(rb'"(?:description|short_title|nickname)' + Q + rb'\s*:\s*' + Q + rb'([^"\\]{2,300})')


def dec_text(b):
    for enc in ('utf-8', 'gbk'):
        try:
            return b.decode(enc)
        except UnicodeDecodeError:
            pass
    return b.decode('utf-8', 'replace')


def scan(keyword=None):
    """返回 {decode_key: {...}}。keyword 给定时统计关键词落在该 key 附近（±8KB）的次数作为 hits。"""
    kws = [keyword.encode('utf-8'), keyword.encode('gbk', 'ignore')] if keyword else []
    found = {}
    for pid in wechat_pids():
        for data in iter_buffers(pid):
            if b'decode_key' not in data:
                continue
            keys = list(PAT_KEY.finditer(data))
            if not keys:
                continue
            kw_pos = sorted({m.start() for kw in kws if kw for m in re.finditer(re.escape(kw), data)})
            for km in keys:
                urls = list(PAT_URL.finditer(data, max(0, km.start() - 30000), km.start()))
                if not urls:
                    continue
                key = km.group(1).decode()
                c = found.setdefault(key, {'key': key, 'url': urls[-1].group(1).decode(),
                                           'token': km.group(2).decode(), 'desc': [], 'hits': 0, 'seen': 0})
                c['seen'] += 1
                lo, hi = km.start() - 8000, km.end() + 8000
                c['hits'] += sum(1 for p in kw_pos if lo <= p <= hi)
                if len(c['desc']) < 4:
                    for d in PAT_DESC.finditer(data, km.end(), min(len(data), km.end() + 8000)):
                        t = dec_text(d.group(1)).strip()
                        if t and t not in c['desc'] and '�' not in t:
                            c['desc'].append(t)
                        if len(c['desc']) >= 4:
                            break
    return found


# ---------------- ISAAC64 解密 ----------------
M = (1 << 64) - 1
RSZ = 256


class Isaac64:
    def __init__(self, seed):
        self.rsl = [0] * RSZ
        self.rsl[0] = seed & M
        self.mm = [0] * RSZ
        self.aa = self.bb = self.cc = 0
        g = [0x9e3779b97f4a7c13] * 8
        for _ in range(4):
            g = self._mix(g)
        for src in (self.rsl, self.mm):
            for i in range(0, RSZ, 8):
                g = self._mix([(g[j] + src[i + j]) & M for j in range(8)])
                self.mm[i:i + 8] = g
        self._isaac64()
        self.cnt = RSZ

    @staticmethod
    def _mix(v):
        a, b, c, d, e, f, g, h = v
        a = (a - e) & M; f ^= h >> 9; h = (h + a) & M
        b = (b - f) & M; g ^= (a << 9) & M; a = (a + b) & M
        c = (c - g) & M; h ^= b >> 23; b = (b + c) & M
        d = (d - h) & M; a ^= (c << 15) & M; c = (c + d) & M
        e = (e - a) & M; b ^= d >> 14; d = (d + e) & M
        f = (f - b) & M; c ^= (e << 20) & M; e = (e + f) & M
        g = (g - c) & M; d ^= f >> 17; f = (f + g) & M
        h = (h - d) & M; e ^= (g << 14) & M; g = (g + h) & M
        return [a, b, c, d, e, f, g, h]

    def _isaac64(self):
        mm, r, half = self.mm, self.rsl, RSZ // 2
        a = self.aa
        self.cc = (self.cc + 1) & M
        b = (self.bb + self.cc) & M
        for base, off in ((0, half), (half, -half)):
            for i in range(base, base + half):
                s = i & 3
                mix = ((~(a ^ (a << 21))) if s == 0 else (a ^ (a >> 5)) if s == 1
                       else (a ^ (a << 12)) if s == 2 else (a ^ (a >> 33))) & M
                x = mm[i]
                a = (mix + mm[i + off]) & M
                y = (mm[(x >> 3) & 255] + a + b) & M
                mm[i] = y
                b = (mm[(y >> 11) & 255] + x) & M
                r[i] = b
        self.bb, self.aa = b, a

    def rand(self):
        if self.cnt == 0:
            self._isaac64()
            self.cnt = RSZ
        self.cnt -= 1
        return self.rsl[self.cnt]


def decrypt(data, seed, n=131072):
    r, ks = Isaac64(int(seed)), bytearray()
    n = min(n, len(data))
    while len(ks) < n:
        ks += r.rand().to_bytes(8, 'big')
    return bytes(x ^ y for x, y in zip(data[:n], ks)) + data[n:]


# ---------------- 下载 ----------------
UA = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) '
      'Chrome/132.0.0.0 Safari/537.36 MicroMessenger/7.0.20.1781 NetType/WIFI '
      'MiniProgramEnv/Windows WindowsWechat/WMPF XWEB/14185')


def download(url, path):
    # 视频服务器在国内，绕开本机代理直连
    r = subprocess.run(['curl', '-sS', '-L', '-m', '600', '--noproxy', '*', '-A', UA, '-o', path,
                        '-w', '%{http_code}', url], capture_output=True, text=True)
    if r.returncode != 0 or r.stdout.strip() != '200':
        raise RuntimeError(f'下载失败 curl={r.returncode} http={r.stdout.strip()} {r.stderr.strip()}')


def safe_name(s, limit=50):
    s = re.sub(r'[\\/:*?"<>|\r\n\t#]+', ' ', s).strip()
    s = re.sub(r'\s+', '_', s)
    return s[:limit] or 'wx_video'


def ffprobe(path):
    if not shutil.which('ffprobe'):
        return None
    r = subprocess.run(['ffprobe', '-v', 'error', '-show_entries',
                        'format=duration:stream=codec_type,codec_name,width,height', '-of', 'json', path],
                       capture_output=True, text=True, encoding='utf-8')
    return json.loads(r.stdout) if r.returncode == 0 else {'error': r.stderr.strip()}


def cmd_list(keyword):
    found = scan(keyword)
    rows = sorted(found.values(), key=lambda c: (-c['hits'], -c['seen']))
    if keyword:
        rows = [c for c in rows if c['hits'] or any(keyword in d for d in c['desc'])]
    for c in rows:
        print(f"key={c['key']:<11} hits={c['hits']:<3} seen={c['seen']:<3} {' | '.join(c['desc'])[:120]}")
    print(f'共 {len(rows)} 条')
    return rows


def cmd_get(keyword, out_dir, name):
    found = scan(keyword)
    cands = sorted((c for c in found.values() if c['hits'] or any(keyword in d for d in c['desc'])),
                   key=lambda c: (-c['hits'], -c['seen']))
    if not cands:
        sys.exit('内存里没找到含该关键词的视频：先在微信里点开这条视频播放（窗口不要关），再重试；或换个关键词')
    os.makedirs(out_dir, exist_ok=True)
    tmp = os.path.join(out_dir, '.wxvideo_tmp.bin')
    # 同一视频常有多组 url_token/decode_key，按命中排序逐个试，解出 ftyp 即成功
    for c in cands[:6]:
        try:
            download(c['url'] + c['token'], tmp)
        except RuntimeError as e:
            print(f"key={c['key']} {e}")
            continue
        data = open(tmp, 'rb').read()
        plain = decrypt(data, c['key'])
        if plain[4:8] != b'ftyp':
            print(f"key={c['key']} 解密后不是 MP4，换下一组")
            continue
        # desc[0] 一般是 short_title（短标题），比长描述更适合当文件名
        title = name or (c['desc'][0] if c['desc'] else keyword)
        path = os.path.join(out_dir, safe_name(title) + '.mp4')
        with open(path, 'wb') as f:
            f.write(plain)
        os.remove(tmp)
        print('已保存', path, f'{len(plain) / 1048576:.1f}MB', f"key={c['key']}")
        print('ffprobe', json.dumps(ffprobe(path), ensure_ascii=False))
        return path
    if os.path.exists(tmp):
        os.remove(tmp)
    sys.exit('所有候选都失败了：token 可能已过期，在微信里重新播放这条视频后再试')


if __name__ == '__main__':
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest='cmd', required=True)
    p = sub.add_parser('list'); p.add_argument('keyword', nargs='?')
    p = sub.add_parser('get'); p.add_argument('keyword')
    p.add_argument('--out', default=os.path.join(os.path.expanduser('~'), 'Downloads'))
    p.add_argument('--name')
    p = sub.add_parser('decrypt'); p.add_argument('src'); p.add_argument('key'); p.add_argument('dst')
    a = ap.parse_args()
    if a.cmd == 'list':
        cmd_list(a.keyword)
    elif a.cmd == 'get':
        cmd_get(a.keyword, a.out, a.name)
    else:
        open(a.dst, 'wb').write(decrypt(open(a.src, 'rb').read(), a.key))
        print('ok')
