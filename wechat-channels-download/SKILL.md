---
name: wechat-channels-download
description: Use when 用户要下载 / 保存微信视频号（Channels）视频，或在 Windows 微信聊天、朋友圈里看到视频号视频想存成 MP4；关键词：下载视频号、视频号视频保存、微信视频下载、finder 视频、stodownload、decode_key、视频号解密。
---

# 微信视频号视频下载

## 原理

Windows 微信 4.x 的视频号在 `WeChatAppEx.exe` / `Weixin.exe` 里播放。feed JSON 留在进程内存里，每条视频都带三个字段：

| 字段 | 作用 |
|---|---|
| `url` | `https://finder.video.qq.com/251/20302/stodownload?encfilekey=...`（20302 是视频，20304 是图片） |
| `url_token` | `&token=...`，拼在 url 后面才能下载 |
| `decode_key` | ISAAC64 的种子。文件只有**前 131072 字节**加密，用种子生成的密钥流（每 8 字节大端序）异或即可还原 |

`decode_key` 和 `url_token` **是成对的**：同一条视频可能有几组，每组 token 下到的文件只能用同组 key 解开。

不用代理、不装证书、不需要管理员权限，读的是当前用户自己的进程内存。

## 用法

脚本：`~/.claude/skills/wechat-channels-download/scripts/wxvideo.py`（只依赖 Python 标准库、curl；有 ffprobe 时会自动校验）

1. **让用户先在微信里点开这条视频播放**，右侧视频号窗口不要关。只在聊天列表里看到封面是不够的，没打开过的视频内存里没有。
   如果用户已经打开过，就直接执行第 2 步。
2. 按标题里的几个字查一下：
   ```bash
   python -I ~/.claude/skills/wechat-channels-download/scripts/wxvideo.py list 关键词
   ```
   不带关键词会列出内存里所有视频（短标题 | 描述 | 作者），8 秒左右扫完。`hits` 越高越可能是目标。
3. 下载：
   ```bash
   python -I ~/.claude/skills/wechat-channels-download/scripts/wxvideo.py get 关键词 [--out 目录] [--name 文件名]
   ```
   默认保存到 `~/Downloads/<短标题>.mp4`。脚本会按候选组逐个尝试，解密后文件头出现 `ftyp` 才保存。
4. 校验后再汇报：看输出的 ffprobe 时长和分辨率，再用 `ffmpeg -ss 5 -i 文件 -frames:v 1 x.jpg` 截一帧，用看图工具确认画面就是用户要的那条，然后告诉用户文件路径。

已经有加密文件和 key 时，只做解密：`wxvideo.py decrypt <加密文件> <decode_key> <输出.mp4>`

## 排错

| 现象 | 处理 |
|---|---|
| `内存里没找到含该关键词的视频` | 让用户重新点开播放；换个更短的关键词（标题里的 4～6 个字）；用 `list` 不带关键词看看实际有哪些 |
| 所有候选都失败 / HTTP 403 | token 过期了。让用户在微信里重新播放这条视频，再 `get` |
| 解密后不是 MP4 | key 和 token 没配对，脚本会自动换下一组；全部失败就重新播放后再试 |
| 下载很慢或超时 | 脚本用 `--noproxy '*'` 直连腾讯 CDN，检查网络本身 |

## 注意

- 只下载用户自己要看的视频；转发或二次使用前提醒一句注意原作者的版权。
- 不要只拿 `finder_videoCache_*` 缓存文件：那只是预加载的几段，而且是加密的，拼不出完整视频。
- 不要装 res-downloader 这类代理 / 抓包工具：需要装根证书、改系统代理，这里用不着。
