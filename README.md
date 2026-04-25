# Bilibili readlist Markdown 导出工具

用于批量下载哔哩哔哩专栏合集（readlist）文章，输出单篇 Markdown、合集 Markdown 和本地图片目录。

## 安装

要求 Python 3.9+。

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

Playwright 作为 JS 渲染回退方案时再安装：

```bash
pip install playwright
playwright install chromium
```

Pandoc 转 PDF：

```bash
brew install pandoc basictex
```

## 使用

```bash
python bilibili_readlist_exporter.py "https://www.bilibili.com/read/readlist/rl933813" -o output
```

使用 Cookie 访问登录后可见内容：

```bash
python bilibili_readlist_exporter.py rl933813 -o output --cookie-file cookie.txt
```

常用参数：

```bash
python bilibili_readlist_exporter.py rl933813 \
  -o output \
  --delay 1.5 \
  --retries 3 \
  --playwright-fallback
```

默认增量导出：输出目录里已存在 `- CV: cv数字` 和对应 `- 来源: https://www.bilibili.com/read/cv数字` 的单篇 Markdown 时，脚本会跳过该文章的网络抓取，并复用本地文件生成合集 Markdown。

强制重新抓取已存在文章：

```bash
python bilibili_readlist_exporter.py rl933813 -o output --refresh-existing
```

输出结构：

```text
output/
├── 001_文章标题.md
├── 002_文章标题.md
├── 合集标题.md
└── images/
    ├── cvxxxx/
    └── cvyyyy/
```

## PDF 转换

单篇 Markdown 转 PDF：

```bash
pandoc output/001_文章标题.md -o output/001_文章标题.pdf --pdf-engine=xelatex
```

合集转 PDF：

```bash
pandoc output/合集标题.md -o output/合集标题.pdf --pdf-engine=xelatex
```

中文字体缺失时指定字体：

```bash
pandoc output/合集标题.md -o output/合集标题.pdf \
  --pdf-engine=xelatex \
  -V CJKmainfont="PingFang SC"
```

## 关键实现

文章列表优先调用 `https://api.bilibili.com/x/article/list/web/articles`，正文优先调用 `https://api.bilibili.com/x/article/view`；接口失败或正文为空时，脚本会抓取网页 HTML，用 BeautifulSoup 解析正文区域。

图片下载使用 URL 的 SHA1 前 16 位作为文件名，同一 URL 只下载 1 次；Markdown 中图片路径写成相对路径，例如 `images/cv123/abcdef.jpg`。

增量导出以单篇 Markdown 头部的 CV 元数据作为本地索引；需要覆盖本地旧内容时使用 `--refresh-existing`。

重试机制默认 2 次，429/5xx 和网络异常会重试；`--delay` 控制请求间隔，用于降低 412/风控概率。

## 常见问题

403：Cookie 缺失、Cookie 过期、文章权限不足或图片 Referer 校验失败；重新导出浏览器 Cookie，或确认账号有访问权限。

412：请求过快或触发风控；把 `--delay` 调到 2-5 秒，减少并发访问，必要时提供登录 Cookie。

图片失效：远程图片已删除、URL 带过期参数或网络被拦截；可用 `--no-images` 保留原始远程 URL。

页面结构变化：先使用 API 路径；若 API 返回字段变化，启用 `--playwright-fallback` 让脚本读取浏览器渲染后的 HTML。
