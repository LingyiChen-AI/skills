# wechat-channels-download

下载 Windows 微信里的视频号视频，保存成普通 MP4。不用抓包代理，不装证书，也不需要管理员权限：
直接从微信进程内存里读出视频地址和解密 key，下载后在本地解密。

## 依赖

- Windows + 微信 4.x（`Weixin.exe` / `WeChatAppEx.exe`）。
- Python 3.8+，脚本只用标准库。
- `curl`（Windows 10 以后自带）。
- `ffprobe` / `ffmpeg`（可选，用来校验下载结果。Windows 用 `winget install Gyan.FFmpeg` 安装）。

## 用法

先在微信里点开要下载的视频播放（右侧视频号窗口不要关），然后：

```bash
python scripts/wxvideo.py list 关键词        # 列出内存里的视频：短标题 | 描述 | 作者
python scripts/wxvideo.py get 关键词         # 下载 + 解密 + 校验，默认存到 ~/Downloads/<短标题>.mp4
python scripts/wxvideo.py get 关键词 --out D:/videos --name 自定义文件名
python scripts/wxvideo.py decrypt 加密文件 decode_key 输出.mp4   # 只做解密
```

## 原理

| 字段 | 说明 |
| --- | --- |
| `url` | `https://finder.video.qq.com/251/20302/stodownload?encfilekey=...`，20302 是视频，20304 是图片 |
| `url_token` | `&token=...`，拼在 url 后面才能下载 |
| `decode_key` | ISAAC64 的种子。文件只有前 131072 字节加密，用种子生成的密钥流（每 8 字节按大端序输出）异或即可还原 |

这三个字段都在视频号 feed JSON 里，播放过或预加载过的视频会留在进程内存中。

## 几个实测出来的点

- `decode_key` 和 `url_token` 是成对的。同一条视频可能有好几组，每组 token 下到的文件只能用同组 key 解开，混着用解出来是乱码。
  脚本会按命中次数逐组尝试，解密后文件头出现 `ftyp` 才算成功。
- 微信本地的 `finder_videoCache_*` 缓存文件只是预加载的几段，而且是加密的，拼不出完整视频。
- 没点开过、只被预加载的视频也在内存里，`list` 能列出来，也能下载。
- token 有时效。下载报 403 或者所有候选都失败时，在微信里重新播放一下这条视频再试。
- 视频走腾讯国内 CDN，脚本用 `--noproxy '*'` 直连，不经过本机代理。

仅供下载自己要看的视频，转发或二次使用请尊重原作者版权。
