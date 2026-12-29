"""根据 读书记录.csv 生成年度读书报告。

报告是一个 HTML 文件，图表脚本和封面图都内嵌其中，可以离线打开。

用法:
    python build_report.py                              # 生成今年的报告
    python build_report.py --year 2025 --out 2025读书报告.html
    python build_report.py --rating-png 2026读书报告-评分分布.png   # 指定 2.1 用的评分分布图

封面图有防盗链，所以先带豆瓣的 Referer 下载再嵌入，下载结果缓存在系统临时目录。
图表库 echarts.min.js 放在本脚本旁边；找不到时报告改为从 CDN 加载，需要联网才能看到图表。
1.3 的作者词云卡片和 2.1 的评分分布图、以及单独分享用的作者国籍、五星封面等卡片，样式都在这个文件里，
由 build_cards.py 渲染并导出成 PNG；这里不再单独导出卡片。
"""

from __future__ import annotations

import argparse
import base64
import collections
import csv
import datetime
import html
import io
import json
import re
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

try:
    from zhconv import convert as _zh_convert
except ImportError:
    def to_simplified(text: str) -> str:
        # 没装 zhconv 时，同一位作者的繁体和简体写法会被分开统计
        return text
else:
    def to_simplified(text: str) -> str:
        return _zh_convert(text, "zh-cn")

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)
ECHARTS_CDN = "https://registry.npmmirror.com/echarts/5.6.0/files/dist/echarts.min.js"
PUBLISHER_MIN = 3  # 1.2 的出版社条形图只放读了这么多本及以上的
COUNTRY_PREFIX = re.compile(r"^\s*[\[【［(（]\s*[^\]】［)）]{1,4}\s*[\]】］)）]\s*")
AUTHOR_SEPARATORS = re.compile(r"\s*[、，,；;]\s*|\s*/\s*|\s+&\s+")
CJK = re.compile(r"[\u4e00-\u9fff]")
FOREIGN_NAME = re.compile(r"\s*[(（]\s*[^()（）\u4e00-\u9fff]*[A-Za-z\uac00-\ud7af][^()（）\u4e00-\u9fff]*\s*[)）]\s*$")
RATING_GROUPS = [
    ("五星", lambda r: r == 5, "#b5442d"),
    ("四星", lambda r: r == 4, "#e08a3c"),
    ("三星", lambda r: r == 3, "#e3c469"),
    ("三星以下", lambda r: r is not None and r <= 2, "#7d8f9a"),
    ("未评分", lambda r: r is None, "#cfd4da"),
]


def rating_of(book: dict) -> int | None:
    return int(book["评分"]) if book["评分"] else None


def share(count: int, total: int) -> float:
    return count / total * 100 if total else 0.0


def books_in_period(rows: list[dict], year: int, as_of: datetime.date) -> list[dict]:
    """某一年的记录；年份还没过完时截止到 as_of。"""
    start = f"{year}-01-01"
    end = min(datetime.date(year, 12, 31), as_of).isoformat()
    return [b for b in rows if start <= b["标记日期"] <= end]


def hidden_in_year(hidden: list[dict], year: int) -> tuple[list[dict], list[dict]]:
    """把 fetch_douban.py 记下的未显示条目分成两类：标记日期确定在某一年的，和可能在这一年的。"""
    sure, maybe = [], []
    for item in hidden:
        dates = re.findall(r"\d{4}-\d{2}-\d{2}", item.get("标记日期介于", ""))
        if len(dates) != 2:
            continue
        inside = [f"{year}-01-01" <= d <= f"{year}-12-31" for d in dates]
        if all(inside):
            sure.append(item)
        elif any(inside):
            maybe.append(item)
    return sure, maybe


def cut_after_first_word(name: str) -> str:
    """中日文作者名后面用空格隔开的是身份词、外文原名或第二作者（如「李孟苏 著」），只留第一个词；括号里的原名不动。"""
    depth = 0
    for i, ch in enumerate(name):
        if ch in "(（":
            depth += 1
        elif ch in ")）":
            depth = max(depth - 1, 0)
        elif ch.isspace() and depth == 0 and i > 0:
            return name[:i].strip()
    return name


def first_author(author: str) -> str:
    """取作者字段里的第一位作者：去掉国别标注和括号里的外文原名，繁体统一成简体。"""
    name = COUNTRY_PREFIX.sub("", author.strip(), count=1)
    name = AUTHOR_SEPARATORS.split(name, maxsplit=1)[0].strip()
    if CJK.search(name):
        for _ in range(2):
            name = FOREIGN_NAME.sub("", name).strip()
            name = cut_after_first_word(name)
    return to_simplified(name.replace("•", "·"))


def is_image(data: bytes) -> bool:
    return data[:3] in (b"\xff\xd8\xff", b"GIF") or data[:8] == b"\x89PNG\r\n\x1a\n" or data[12:16] == b"WEBP"


def download_cover(url: str) -> bytes:
    """每一轮依次试原地址和同一 CDN 的其他节点。有的节点请求多了会返回一段验证脚本而不是图片，这时直接换节点。"""
    path = url.split("doubanio.com", 1)[-1]
    candidates = [url] + [f"https://{host}{path}" for host in ("img3", "img2", "img1") if host + "." not in url]
    headers = {"User-Agent": UA, "Referer": "https://book.douban.com/"}
    error = "返回的不是图片"
    for attempt in range(1, 6):
        for candidate in candidates:
            try:
                with urllib.request.urlopen(urllib.request.Request(candidate, headers=headers), timeout=15) as resp:
                    data = resp.read()
            except OSError as e:
                error = e
                continue
            if is_image(data):
                time.sleep(0.2)
                return data
        time.sleep(3 * attempt)
    print(f"  封面下载失败 {url}: {error}", file=sys.stderr, flush=True)
    return b""


def cover_data_uri(url: str, cache: Path | None) -> str:
    if not url:
        return ""
    cache_file = cache / url.rsplit("/", 1)[-1] if cache else None
    data = cache_file.read_bytes() if cache_file and cache_file.exists() else b""
    if not is_image(data):
        data = download_cover(url)
        if not data:
            return ""
        if cache_file:
            cache_file.write_bytes(data)
    mime = {"webp": "image/webp", "jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png"}
    thumb = make_thumb(data)
    if thumb is not data:
        return "data:image/jpeg;base64," + base64.b64encode(thumb).decode()
    return f"data:{mime.get(url.rsplit('.', 1)[-1].lower(), 'image/jpeg')};base64,{base64.b64encode(data).decode()}"


def make_thumb(data: bytes) -> bytes:
    """封面缩到宽 160、高 240 以内，控制报告体积。豆瓣有些封面是放在正方形白底画布上的，先把白边裁掉。
    没装 Pillow 时原样返回。"""
    try:
        from PIL import Image, ImageChops
    except ImportError:
        return data
    img = Image.open(io.BytesIO(data)).convert("RGB")
    w, h = img.size
    if 0.95 <= w / h <= 1.05:
        non_white = ImageChops.difference(img, Image.new("RGB", img.size, "white")).convert("L")
        box = non_white.point(lambda v: 255 if v > 24 else 0).getbbox()
        if box:
            img = img.crop(box)
    img.thumbnail((160, 240))
    out = io.BytesIO()
    img.save(out, "JPEG", quality=82, optimize=True)
    return out.getvalue()


def esc(text: str) -> str:
    return html.escape(text, quote=True)


def cell(value: str) -> str:
    return esc(value) if value else '<span class="muted">—</span>'


def stars_html(rating: int | None) -> str:
    if rating is None:
        return '<span class="muted">未评分</span>'
    on, off = "★" * rating, "★" * (5 - rating)
    return f'<span class="stars" role="img" aria-label="{rating} 星">{on}<span class="stars-off" aria-hidden="true">{off}</span></span>'


def join_cn(items: list[str]) -> str:
    if len(items) <= 1:
        return "".join(items)
    return "、".join(items[:-1]) + "和" + items[-1]


def js_json(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")


def group_sorted(books: list[dict], key) -> list[list[dict]]:
    """按 key 分组，组内保持原来的阅读顺序，组间按本数从多到少。"""
    groups: dict[str, list[dict]] = {}
    for book in books:
        groups.setdefault(key(book) or "（未注明）", []).append(book)
    return sorted(groups.values(), key=len, reverse=True)


def chart_items(groups: list[list[dict]], name_of) -> list[dict]:
    return [{"name": name_of(group), "value": len(group),
             "books": [[rating_of(b), b["书名"]] for b in group]} for group in groups]


def data_table(items: list[dict], head: str) -> str:
    rows = "".join(f'<tr><td>{esc(item["name"])}</td><td class="num">{item["value"]}</td></tr>' for item in items)
    return (f'<details class="data"><summary>数据表</summary><table class="mini">'
            f'<thead><tr><th>{head}</th><th class="num">本数</th></tr></thead><tbody>{rows}</tbody></table></details>')


def related_publishers(items: list[dict]) -> list[str]:
    """找出名字前四个字相同、图里却没有合并的出版社，只提示合并后会超过榜首的。"""
    notes = []
    for item in items:
        same = [other for other in items if other["name"][:4] == item["name"][:4]]
        total = sum(other["value"] for other in same)
        if len(same) > 1 and item is same[0] and total > items[0]["value"]:
            names = "、".join(f"「{other['name']}」" for other in same)
            notes.append(f"{names}名字相近，图里没有合并，合计 {total} 本。")
    return notes


BOOK_COLS = ("idx", "cover", "title", "author", "translator", "publisher", "year", "price", "rating", "date")
BOOK_TABLE_HEAD = ('<div class="table-wrap"><table class="books"><colgroup>'
                   + "".join(f'<col class="n-{col}">' for col in BOOK_COLS)
                   + "</colgroup><thead><tr><th>#</th><th>封面</th><th>书名</th><th>作者</th><th>译者</th>"
                   "<th>出版社</th><th>出版年</th><th>定价</th><th>评分</th><th>标记日期</th></tr></thead><tbody>")


def book_rows(books: list[dict], covers: dict[str, str]) -> str:
    parts = []
    for i, b in enumerate(books, 1):
        url, title = b["链接"], b["书名"]
        # 封面只存一份（在页面末尾的 COVERS 里），由脚本按链接填进来
        cover_tag = (f'<img class="cover" data-cover="{esc(url)}" alt="" width="44" height="62" loading="lazy">'
                     if covers.get(url) else '<span class="cover cover-empty" aria-hidden="true"></span>')
        comment = esc(b["短评"]) if b["短评"] else '<span class="muted">没有写短评</span>'
        parts.append(
            f'<tr class="main"><td class="idx" rowspan="2">{i}</td><td rowspan="2">{cover_tag}</td>'
            f'<td class="title"><a href="{esc(url)}" target="_blank" rel="noopener">{esc(title)}</a></td>'
            + "".join(f"<td>{cell(b[key])}</td>" for key in ("作者", "译者", "出版社"))
            + f'<td class="nowrap">{cell(b["出版年月"])}</td><td class="nowrap">{cell(b["定价"])}</td>'
            f'<td class="nowrap">{stars_html(rating_of(b))}</td><td class="nowrap">{esc(b["标记日期"])}</td></tr>'
            f'<tr class="cmt-row"><td class="cmt" colspan="8">{comment}</td></tr>'
        )
    return "".join(parts)


def compact_rows(books: list[dict]) -> str:
    parts = []
    for i, b in enumerate(books, 1):
        url, title = b["链接"], b["书名"]
        comment_len = str(len(b["短评"])) if b["短评"] else ""
        parts.append(
            f'<tr><td class="idx">{i}</td><td class="nowrap">{esc(b["标记日期"])}</td>'
            f'<td class="title"><a href="{esc(url)}" target="_blank" rel="noopener">{esc(title)}</a></td>'
            f'<td>{cell(first_author(b["作者"]))}</td><td>{cell(b["出版社"])}</td>'
            f'<td class="nowrap">{stars_html(rating_of(b))}</td><td class="num">{comment_len}</td></tr>'
        )
    return "".join(parts)


def logo_data_uri(path: Path, size: int = 160) -> str:
    """把 logo 以画面中心为准裁成正方形、缩小并切成圆形，嵌进报告。没装 Pillow 时原样嵌入，由样式负责裁圆。"""
    data = path.read_bytes()
    try:
        from PIL import Image, ImageDraw
    except ImportError:
        return "data:image/png;base64," + base64.b64encode(data).decode()
    img = Image.open(io.BytesIO(data)).convert("RGBA")
    side = min(img.size)
    left, top = (img.width - side) // 2, (img.height - side) // 2
    img = img.crop((left, top, left + side, top + side)).resize((size, size), Image.LANCZOS)
    # 遮罩先按 4 倍大小画再缩小，圆边才有抗锯齿
    mask = Image.new("L", (size * 4, size * 4), 0)
    ImageDraw.Draw(mask).ellipse((0, 0, size * 4 - 1, size * 4 - 1), fill=255)
    img.putalpha(mask.resize((size, size), Image.LANCZOS))
    out = io.BytesIO()
    img.save(out, "PNG", optimize=True)
    return "data:image/png;base64," + base64.b64encode(out.getvalue()).decode()


def wecard_head(card_id: str, title: str, subtitle: str, year: int, user: str, logo: str) -> str:
    """顶端卡片共用的 header：左边标题、年份和一句说明，右上角是用户名和裁成圆形的 logo。"""
    brand = f'<span class="wecard-handle">@{esc(user)}</span>' if user else ""
    brand += f'<img class="wecard-logo" src="{logo}" alt="" width="56" height="56">' if logo else ""
    return f"""  <header class="wecard-head">
    <div>
      <h2 class="wecard-title" id="{card_id}-title">{title} <span class="wecard-year">{year} 年</span></h2>
      <p class="wecard-sub">{subtitle}</p>
    </div>
    <p class="wecard-brand">{brand}</p>
  </header>
"""


def author_card(year: int, user: str, logo: str) -> str:
    """顶端的作者词云卡片，名字和封面由页面脚本填入。"""
    return f"""
<section class="wecard" id="author-card" aria-labelledby="author-card-title">
{wecard_head("author-card", "这一年，你读了谁", "名字越大，今年读过的书越多。把鼠标放到名字上，看看读了 ta 的哪些书", year, user, logo)}  <div class="ac-cloud" id="author-cloud"><noscript>需要启用 JavaScript 才能显示作者词云。</noscript></div>
  <div class="wecard-band">
    <div class="ac-band-info">
      <p class="ac-band-name" id="author-band-name"></p>
      <p class="ac-band-count" id="author-band-count"></p>
      <p class="ac-band-hint">点一下词云里的名字，这里会换成那位作者</p>
    </div>
    <div class="ac-band-books" id="author-band-books"></div>
  </div>
  <div class="wecard-tip" id="author-tip" role="tooltip" hidden></div>
</section>
"""


def load_author_info(path: Path) -> dict[str, dict]:
    """读 作者信息.csv（fetch_author_info.py 抓出来、再人工核对过的那张）：
    作者 → {"country": 国家或地区, "year": 出生年份（没查到是 None）, "org": 是不是机构}。"""
    info = {}
    with path.open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            year = (row.get("出生年份") or "").strip()
            info[row["作者"].strip()] = {
                "country": (row.get("国家或地区") or "").strip(),
                "year": int(year) if re.fullmatch(r"-?\d{1,4}", year) else None,
                "org": "机构" in (row.get("依据") or ""),
            }
    return info


def text_width(text: str, size: float) -> float:
    """粗略估算文字宽度：汉字、全角标点和人名里的间隔点按一个字宽，其余按半个多一点。"""
    return sum(size if ord(ch) > 0x2E7F or ch in "·•・" else size * 0.56 for ch in text)


def fmt_year(year: int) -> str:
    """公元前的年份写成「前551」，其余照常。"""
    return f"前{-year}" if year < 0 else str(year)


def nation_chart(points: list[dict], width: int = 1100) -> str:
    """按出生年份排的点图：每 10 年（年份很集中的话每 5 年）一列，一个点是一位作者。
    被标注的作者排在那一列的最上面，其余外国作家在上、中国作家在下。
    points 里每项有 year、cn（是否中国作家）、name、label（标注的优先级，0 表示不标）。返回一段 SVG。"""
    step = 10 if max(p["year"] for p in points) - min(p["year"] for p in points) >= 60 else 5
    columns: dict[int, list[dict]] = {}
    for p in points:
        columns.setdefault(p["year"] // step * step, []).append(p)
    first, last = min(columns), max(columns)
    # 中间空了太多年（比如从古代直接跳到近代）就把那一段折起来，只留两头各一格
    slots, i, bins = [], 0, list(range(first, last + step, step))
    while i < len(bins):
        if bins[i] in columns:
            slots.append(bins[i])
            i += 1
        else:
            j = i
            while j < len(bins) and bins[j] not in columns:
                j += 1
            run = bins[i:j]
            slots.extend((run[0], "break", run[-1]) if len(run) > 6 else run)
            i = j
    left = right = 14
    unit = (width - left - right) / sum(0.7 if s == "break" else 1 for s in slots)
    xs, break_xs, x = {}, [], left
    for s in slots:
        w = unit * (0.7 if s == "break" else 1)
        if s == "break":
            break_xs.append(x + w / 2)
        else:
            xs[s] = x + w / 2
        x += w

    callout, bottom = 104, 40
    radius, gap = 6.5, 12
    tallest = max(len(v) for v in columns.values())
    height = callout + tallest * gap + bottom
    baseline = height - bottom
    top_of = lambda items: baseline - radius - 2 - (len(items) - 1) * gap
    label_half = lambda p: max(text_width(p["name"], 13), text_width(fmt_year(p["year"]), 11)) / 2 + 6

    for every in (1, 2, 5, 10, 20, 50):
        ticks = [b for b in xs if b % (step * every) == 0]
        if len(ticks) <= 10:
            break
    parts = [f'<svg class="nc-chart" viewBox="0 0 {width} {height}" role="img" aria-labelledby="nc-chart-title">',
             '<title id="nc-chart-title">作者出生年代分布</title>',
             f'<desc>横轴是出生年份，每一个点是一位作者，共 {len(points)} 位；粉色是中国作家，深灰色是外国作家。</desc>']
    for t in ticks:
        parts.append(f'<line class="grid" x1="{xs[t]:.1f}" x2="{xs[t]:.1f}" y1="{callout}" y2="{baseline}"/>')
        parts.append(f'<text x="{xs[t]:.1f}" y="{baseline + 22}" text-anchor="middle">{fmt_year(t)}</text>')
    parts.append(f'<line class="axis" x1="{left - 8}" x2="{width - right + 8}" y1="{baseline}" y2="{baseline}"/>')
    parts.append(f'<line class="axis" x1="{left - 8}" x2="{left - 8}" y1="{callout - 6}" y2="{baseline}"/>')
    for bx in break_xs:
        parts.append(f'<rect x="{bx - unit * 0.35:.1f}" y="{baseline - 6}" width="{unit * 0.7:.1f}" height="12" fill="#faf7f1"/>')
        for dx in (-3, 3):
            parts.append(f'<line class="axis" x1="{bx + dx - 3:.1f}" x2="{bx + dx + 3:.1f}" y1="{baseline + 5}" y2="{baseline - 5}"/>')

    # 标注名字：最早出生、最年轻和读得最多的作者。标签分上下两层，同一层里不能左右重叠；
    # 放不下就往上挪一层，再放不下就看看挡路的那个能不能自己往上挪，还不行就省略
    placed: dict[str, tuple[float, float, int, float]] = {}  # 名字 → (左边缘, 右边缘, 层, 引线的 x)

    def label_box(p: dict) -> tuple[float, float]:
        """标签实际画在哪儿：尽量以引线为中心，贴到左右边缘时就往里挪。"""
        half, cx = label_half(p), xs[p["year"] // step * step]
        center = min(max(cx, half), width - half)
        return center - half, center + half

    def fits(p: dict, level: int, skip: str | None = None) -> bool:
        x0, x1 = label_box(p)
        cx = xs[p["year"] // step * step]
        for name, (a, b, other_level, lead_x) in placed.items():
            if name == skip:
                continue
            if other_level == level:
                if x1 >= a and x0 <= b:
                    return False
            elif level > other_level and a - 4 <= cx <= b + 4:  # 新标签的引线会穿过低一层的标签
                return False
            elif other_level > level and x0 - 4 <= lead_x <= x1 + 4:  # 高一层标签的引线会穿过新标签
                return False
        return True

    def put(p: dict, level: int) -> None:
        x0, x1 = label_box(p)
        placed[p["name"]] = (x0, x1, level, xs[p["year"] // step * step])

    by_name = {p["name"]: p for p in points}
    for p in sorted((p for p in points if p.get("label")), key=lambda p: p["label"]):
        if fits(p, 0):
            put(p, 0)
        elif fits(p, 1):
            put(p, 1)
        else:
            x0, x1 = label_box(p)
            for name, (a, b, level, _) in list(placed.items()):
                if level != 0 or a > x1 or b < x0:
                    continue
                old = placed.pop(name)
                if fits(by_name[name], 1):
                    put(by_name[name], 1)
                    if fits(p, 0):
                        put(p, 0)
                        break
                    del placed[name]
                placed[name] = old
    labelled = [(p, xs[p["year"] // step * step], placed[p["name"]][2]) for p in points if p["name"] in placed]
    labelled.sort(key=lambda item: item[0]["label"])
    labelled_names = set(placed)

    for start, items in columns.items():
        items.sort(key=lambda p: (p["name"] not in labelled_names, p["cn"]))
        for i, p in enumerate(items):
            cy = top_of(items) + i * gap
            cls = "cn" if p["cn"] else "foreign"
            tip = f"{esc(p['name'])}，{fmt_year(p['year'])} 年出生" + (f"，今年读了 {p['count']} 本" if p.get("count") else "")
            ring = " ring" if p["name"] in labelled_names else ""
            parts.append(f'<circle class="{cls}{ring}" cx="{xs[start]:.1f}" cy="{cy:.1f}" r="{radius}"><title>{tip}</title></circle>')

    for p, cx, level in labelled:
        name_y, year_y = callout - 46 - 36 * level, callout - 30 - 36 * level
        lead_end = top_of(columns[p["year"] // step * step]) - radius - 3
        tx = (placed[p["name"]][0] + placed[p["name"]][1]) / 2
        parts.append(f'<line class="lead" x1="{cx:.1f}" x2="{cx:.1f}" y1="{year_y + 8}" y2="{lead_end:.1f}"/>')
        parts.append(f'<text class="name" x="{tx:.1f}" y="{name_y}" text-anchor="middle">{esc(p["name"])}</text>')
        parts.append(f'<text x="{tx:.1f}" y="{year_y}" text-anchor="middle">{fmt_year(p["year"])}</text>')
    parts.append("</svg>")
    return "".join(parts)


def nation_card(ctx: dict) -> str:
    """书页里的世界：今年读过的书，按第一作者的国籍和出生年代来看。
    作者的国籍和出生年份来自 作者信息.csv，多作者的书只算第一作者。"""
    year, info = ctx["year"], ctx["author_info"]
    country_books: dict[str, int] = {}
    points, no_year, no_country = [], [], []
    for a in ctx["card_authors"]:
        rec = info.get(a["name"], {})
        country, born = rec.get("country") or "", rec.get("year")
        if country:
            country_books[country] = country_books.get(country, 0) + a["count"]
        else:
            no_country.append(a["name"])
        if born:
            points.append({"name": a["name"], "year": born, "cn": country.startswith("中国"), "count": a["count"]})
        else:
            no_year.append(a["name"])
    if len(points) < 2:
        raise SystemExit("作者信息.csv 里已知的出生年份太少，画不出出生年代分布图，请先补全")

    ranked = sorted(country_books.items(), key=lambda kv: (-kv[1], kv[0]))
    foreign = [(c, k) for c, k in ranked if not c.startswith("中国")]
    country_note = (f"除了中国作家，你还读了 {len(foreign)} 个国家和地区的作者" if any(c.startswith("中国") for c, _ in ranked)
                    else f"今年读的作者来自 {len(ranked)} 个国家和地区")
    if foreign:
        country_note += f"；外国作家里读得最多的是{foreign[0][0]}作家，一共 {foreign[0][1]} 本"
    country_note += "。"

    by_year = sorted(points, key=lambda p: p["year"])
    earliest, latest = by_year[0], by_year[-1]
    priority = {}
    for p in [earliest, latest, *sorted(points, key=lambda p: -p["count"])[:3]]:
        priority.setdefault(p["name"], len(priority) + 1)
    for p in points:
        p["label"] = priority.get(p["name"], 0)

    orgs = sum(1 for name in no_year if info.get(name, {}).get("org"))
    missing = ""
    if no_year:
        missing = f"另有 {len(no_year)} 位作者的出生年份没有查到，没有画进图里" + (f"（其中 {orgs} 位是机构）" if orgs else "") + "。"
    if no_country:
        missing += f"另有 {len(no_country)} 位作者的国籍没有查到。"
    span_note = (f"最早的一位是 {fmt_year(earliest['year'])} 年出生的{earliest['name']}，"
                 f"最年轻的是{latest['name']}（{fmt_year(latest['year'])} 年）。{missing}")

    largest = max(k for _, k in ranked)
    size_of = lambda k: 16 + 18 * ((k - 1) / (largest - 1)) ** 0.5 if largest > 1 else 25
    country_html = "".join(f'<span class="nc-country" style="font-size:{size_of(k):.0f}px">{esc(c)}<sup>{k}</sup></span>'
                           for c, k in ranked)
    span = latest["year"] - earliest["year"]
    return f"""
<section class="wecard" id="nation-card" aria-labelledby="nation-card-title">
{wecard_head("nation-card", "书页里的世界", "按作者的国籍和出生年代，看看这一年的书去过哪里、跨越了多少年", year, ctx["user"], ctx["logo"])}  <div class="nc-stats">
    <div class="nc-stat">
      <p class="nc-big">{len(ranked)}<span class="nc-unit">个国家和地区</span></p>
      <p class="nc-note">{country_note}</p>
    </div>
    <div class="nc-stat">
      <p class="nc-big">{span}<span class="nc-unit">年</span></p>
      <p class="nc-note">{span_note}</p>
    </div>
  </div>
  {nation_chart(points)}
  <p class="nc-legend"><span><span class="nc-dot nc-dot-cn"></span>中国作家</span><span><span class="nc-dot nc-dot-foreign"></span>外国作家</span></p>
  <p class="nc-countries">{country_html}</p>
</section>
"""


def render(ctx: dict) -> str:
    books, covers, d = ctx["books"], ctx["covers"], ctx["data"]
    year, n = ctx["year"], len(books)
    counts = ctx["counts"]
    rated = sum(counts.values()) - counts["未评分"]
    hi = counts["五星"] + counts["四星"]
    top_pub, top_author = ctx["publishers_all"][0], ctx["authors"][0]

    tiles = [
        ("读过", f"{n} 本", f"月均 {ctx['month_avg']} 本"),
        ("平均评分", f"{ctx['avg_rating']:.2f} 星", f"{rated} 本有评分"),
        ("五星 + 四星", f"{hi} 本", f"占全部的 {hi / n * 100:.1f}%"),
        ("写了短评", f"{ctx['with_comment']} 本", f"占 {ctx['with_comment'] / n * 100:.1f}%，共 {ctx['comment_chars']} 字"),
        ("出版社", f"{len(ctx['publishers_all'])} 家", f"最多：{top_pub['name']}，{top_pub['value']} 本"),
        ("第一作者", f"{len(ctx['authors'])} 位", f"最多：{top_author['name']}，{top_author['value']} 本"),
    ]
    tile_html = "".join(
        f'<div class="stat"><div class="k">{esc(k)}</div><div class="v">{esc(v)}</div><div class="s">{esc(s)}</div></div>'
        for k, v, s in tiles)

    rating_rows = "".join(
        f'<tr><td class="nowrap"><span class="dot" style="background:{color}"></span>{name}</td>'
        f'<td class="num">{counts[name]}</td><td class="num">{counts[name] / n * 100:.1f}%</td>'
        f'<td>{ctx["rating_books_html"][name]}</td></tr>'
        for name, _, color in RATING_GROUPS)

    publisher_notes = "".join(ctx["publisher_notes"])
    shown = ctx["publishers"]
    hidden_pubs = ctx["publishers_total"] - len(shown)

    if ctx["rating_image"]:
        rating_lead = "按你的评分分为四档，图里每一格是一本书，右边列出了本数和占比。"
        rating_image_html = (f'<img class="card-image" src="{ctx["rating_image"]}" '
                             f'alt="{year} 年评分分布：每一格是一本书，颜色是星级">')
    else:
        rating_lead = "按你的评分分为四档，饼图上标注了本数和占比。"
        rating_image_html = '<div class="card rating-card"><div class="chart" id="chart-rating" style="height:420px"></div></div>'

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{year} 年度读书报告 · {esc(ctx["name"])}</title>
<style>{CSS}</style>
{ctx["echarts_tag"]}
</head>
<body>
<div class="wrap">
<header class="hero">
  <p class="eyebrow">豆瓣读书 · 读过</p>
  <h1>{year} 年度读书报告</h1>
  <p class="sub">{esc(ctx["name"])} · 统计区间 {ctx["start"]} 至 {ctx["end"]} · 生成于 {ctx["today"]}</p>
</header>
<nav class="toc" aria-label="目录">
  <a href="#overview">概览</a><a href="#monthly">每月阅读量</a><a href="#publisher">出版社</a><a href="#author">作者</a>
  <a href="#rating">评分分布</a><a href="#five">五星书单</a><a href="#four">四星书单</a><a href="#all">全部图书</a><a href="#notes">统计口径</a>
</nav>

<section id="overview">
  <h2>概览</h2>
  <div class="stats">{tile_html}</div>
  <p class="summary">{ctx["summary"]}</p>
  <div class="card">
    <h3>历年阅读量</h3>
    <div class="chart" id="chart-years" style="height:220px"></div>
  </div>
</section>

<h2 id="amount">一、阅读量 <span class="count">共 {n} 本</span></h2>

<section id="monthly">
  <h3>1.1 每月阅读量</h3>
  <p class="lead">按标记「读过」的日期所在月份统计，鼠标悬停可以看到当月读了哪些书。</p>
  <div class="card">
    <div class="chart" id="chart-month" style="height:360px"></div>
    {data_table(d["months"], "月份")}
  </div>
</section>

<section id="publisher">
  <h3>1.2 按出版社</h3>
  <p class="lead">共 {ctx["publishers_total"]} 家，这里只列出读了 {PUBLISHER_MIN} 本及以上的 {len(shown)} 家，按本数从多到少排列；其余 {hidden_pubs} 家各读了 {PUBLISHER_MIN - 1} 本以内，可以在附录 A 里查到。{publisher_notes}</p>
  <div class="card">
    <div class="chart" id="chart-publisher"></div>
    {data_table(d["publishers"], "出版社")}
  </div>
</section>

<section id="author">
  <h3>1.3 按作者</h3>
  <p class="lead">共 {len(ctx["authors"])} 位第一作者。多作者的书只算第一位作者，国别标注和外文原名已去掉，繁体统一为简体。</p>
  {author_card(year, ctx["user"], ctx["logo"])}
  <div class="card">{data_table(d["authors"], "作者")}</div>
</section>

<section id="rating">
  <h2>二、评分分布 <span class="count">{year} 年共 {n} 本</span></h2>
  <h3>2.1 {year} 年的评分分布</h3>
  <p class="lead">{rating_lead}</p>
  {rating_image_html}
  <div class="table-wrap"><table class="rating-table">
    <thead><tr><th>评分</th><th class="num">本数</th><th class="num">占比</th><th>图书</th></tr></thead>
    <tbody>{rating_rows}</tbody></table></div>
</section>

<h2 id="lists">三、五星与四星书单</h2>

<section id="five">
  <h3>3.1 五星 <span class="count">{counts["五星"]} 本</span></h3>
  <p class="lead">按标记日期从新到旧排列，点击书名可以打开豆瓣条目。</p>
  {BOOK_TABLE_HEAD}{book_rows(ctx["groups"]["五星"], covers)}</tbody></table></div>
</section>

<section id="four">
  <h3>3.2 四星 <span class="count">{counts["四星"]} 本</span></h3>
  {BOOK_TABLE_HEAD}{book_rows(ctx["groups"]["四星"], covers)}</tbody></table></div>
</section>

<h2 id="all">附录 A <span class="count">{year} 年全部图书 {n} 本</span></h2>
<div class="table-wrap"><table class="compact">
  <colgroup><col style="width:4%"><col style="width:11%"><col style="width:36%"><col style="width:14%"><col style="width:19%"><col style="width:10%"><col style="width:6%"></colgroup>
  <thead><tr><th>#</th><th>标记日期</th><th>书名</th><th>第一作者</th><th>出版社</th><th>评分</th><th class="num">短评字数</th></tr></thead>
  <tbody>{compact_rows(books)}</tbody></table></div>

<h2 id="notes">附录 B 统计口径</h2>
<ul class="notes">
  <li>{ctx["source_note"]}</li>
  <li>「今年」指标记「读过」的日期在 {ctx["start"]} 至 {ctx["end"]} 之间，共 {n} 本。豆瓣只记录标记日期，没有实际的读完日期，所以每月阅读量是按标记日期统计的。</li>
  <li>出版社按豆瓣条目里的出版方原名归类，没有合并不同写法。</li>
  <li>作者只取作者字段里的第一位：去掉 [日]、(美) 这类国别标注和「主编」「著」等身份词，括号里的外文原名不参与归类，繁体统一为简体。书单表格里的作者一栏仍是豆瓣上的完整写法。</li>
  <li>评分分四档：五星、四星、三星、三星以下（一星和二星）。没打分的书单列为「未评分」，不计入平均分。</li>
  <li>书名、链接、封面、作者、译者、出版社、出版年、定价都来自豆瓣条目；定价是条目标注的定价，不是实际买入的价格。</li>
</ul>
<footer>数据来自本人豆瓣的公开读书记录，由 <code>scripts/fetch_douban.py</code> 和 <code>scripts/build_report.py</code> 生成。</footer>
</div>
<script>const DATA = {js_json(d)};{JS_HEAD}{JS_BODY}</script>
<script>const COVERS = {js_json(covers)};const AUTHORS = {js_json(ctx["card_authors"])};{CARD_JS}</script>
</body>
</html>
"""


CSS = """
:root{--ink:#26231f;--muted:#6f6a63;--line:#e6e1d8;--paper:#f6f3ed;--card:#fffdf9;--accent:#b5573c;--accent-soft:#f3e5de;--zebra:#faf7f2}
*{box-sizing:border-box}
html{scroll-behavior:smooth}
body{margin:0;background:var(--paper);color:var(--ink);font:15px/1.75 "PingFang SC","Microsoft YaHei","Noto Sans CJK SC","Source Han Sans SC",system-ui,sans-serif;-webkit-font-smoothing:antialiased}
.wrap{max-width:1280px;margin:0 auto;padding:0 32px 72px}
a{color:inherit}
.hero{padding:56px 0 28px;border-bottom:1px solid var(--line)}
.eyebrow{margin:0 0 8px;font-size:13px;letter-spacing:.2em;color:var(--accent);font-weight:600}
h1{margin:0;font-size:40px;line-height:1.2;font-weight:700;letter-spacing:.02em}
.sub{margin:14px 0 0;color:var(--muted)}
.toc{display:flex;flex-wrap:wrap;gap:6px 22px;padding:16px 0 0;font-size:14px}
.toc a{text-decoration:none;color:var(--muted)}
.toc a:hover{color:var(--accent)}
h2{margin:64px 0 6px;font-size:24px;line-height:1.3;font-weight:700;scroll-margin-top:16px}
h2 .count,h3 .count{font-size:15px;font-weight:600;color:var(--muted);margin-left:8px}
h3{margin:36px 0 6px;font-size:19px;font-weight:700;scroll-margin-top:16px}
.lead{margin:0 0 14px;color:var(--muted)}
.stats{display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:14px;margin-top:24px}
.stat{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:16px 18px}
.stat .k{font-size:13px;color:var(--muted)}
.stat .v{font-size:28px;font-weight:700;line-height:1.3;font-variant-numeric:tabular-nums}
.stat .s{font-size:13px;color:var(--muted);line-height:1.5;margin-top:2px;text-wrap:balance}
.summary{margin:20px 0 0;font-size:16px}
.summary b{color:var(--accent)}
.card{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:18px 20px;margin-top:14px}
.card h3{margin:0 0 4px;font-size:16px}
.chart{width:100%}
.chart-fallback{margin:0;color:var(--muted)}
.bars-wrap{max-height:560px;overflow-y:auto;overscroll-behavior:contain}
.bars-wrap.open{max-height:none}
.toggle{display:block;margin:12px 0 0;padding:5px 14px;border:1px solid var(--line);border-radius:999px;background:#fff;color:var(--muted);font:inherit;font-size:13px;cursor:pointer}
.toggle:hover{color:var(--accent);border-color:var(--accent)}
.data{margin-top:12px;font-size:13px}
.data summary{color:var(--muted);cursor:pointer;user-select:none}
.data summary:hover{color:var(--accent)}
.table-wrap{overflow-x:auto;margin-top:14px;background:var(--card);border:1px solid var(--line);border-radius:14px}
table{width:100%;border-collapse:collapse;font-size:14px}
th{padding:10px 12px;text-align:left;font-weight:600;white-space:nowrap;font-size:13px;color:var(--muted);background:#f1ece4}
td{padding:12px;border-bottom:1px solid var(--line);vertical-align:top}
.num{text-align:right;font-variant-numeric:tabular-nums}
.nowrap{white-space:nowrap}
.idx{color:var(--muted);font-variant-numeric:tabular-nums}
.muted{color:var(--muted)}
table.mini{max-width:360px}
table.mini th,table.mini td{padding:6px 10px}
.rating-table td{padding:10px 12px}
.rating-table .num{width:64px;white-space:nowrap}
.rating-table tr:last-child td{border-bottom:0}
.rating-table td a{text-decoration:none;border-bottom:1px solid var(--line)}
.rating-table td a:hover{border-bottom-color:var(--accent)}
.dot{display:inline-block;width:10px;height:10px;border-radius:50%;margin-right:8px;vertical-align:1px}
.books{table-layout:fixed}
.books col.n-idx{width:3%}.books col.n-cover{width:6%}.books col.n-title{width:22%}.books col.n-author{width:13%}.books col.n-translator{width:8%}.books col.n-publisher{width:12%}.books col.n-year{width:8%}.books col.n-price{width:7%}.books col.n-rating{width:11%}.books col.n-date{width:10%}
.cover{display:block;width:44px;height:62px;object-fit:cover;border-radius:4px;background:#ece7df;box-shadow:0 1px 3px rgba(0,0,0,.18)}
.title a{font-weight:600;text-decoration:none;border-bottom:1px solid var(--accent-soft)}
.title a:hover{border-bottom-color:var(--accent)}
.stars{color:var(--accent);letter-spacing:1px;white-space:nowrap}
.stars-off{color:#ddd6cb}
.cmt{color:#4a4540}
tr.main td{border-bottom:0;padding-bottom:4px}
tr.cmt-row td{padding-top:0;padding-bottom:16px}
tbody tr.main:nth-child(4n+1) td,tbody tr.main:nth-child(4n+1)+tr td{background:var(--zebra)}
table.compact td{padding:9px 12px}
table.compact .title a{border:0}
table.compact tbody tr:nth-child(even) td{background:var(--zebra)}
.rating-card{display:grid;grid-template-columns:minmax(0,1.15fr) minmax(0,1fr);gap:0 8px;align-items:center}
.rating-card .table-wrap{margin-top:0;border:0}
.card .table-wrap{border:0;background:transparent}
.notes{padding-left:20px}
.notes li{margin:8px 0;color:#44403b}
footer{margin-top:64px;padding-top:20px;border-top:1px solid var(--line);color:var(--muted);font-size:13px}
code{font-family:Consolas,"SF Mono",monospace;font-size:13px}
.card-image{display:block;width:100%;height:auto;margin-top:14px;border-radius:18px}
@media (max-width:900px){.rating-card{grid-template-columns:1fr}}
@media (max-width:720px){.wrap{padding:0 16px 48px}h1{font-size:30px}.books{min-width:900px}table.compact{min-width:720px}}
@media print{body{background:#fff}.bars-wrap{max-height:none;overflow:visible}.toggle,.toc{display:none}.card,.stat,.table-wrap{break-inside:avoid}h2{break-before:page}}

:root{--serif:"Songti SC","SimSun","Noto Serif CJK SC","Source Han Serif SC",serif;--serif-bold:"Source Han Serif SC Heavy","Source Han Serif SC","Songti SC","SimSun","Noto Serif CJK SC",serif;--pink:#e0477e}
.wecard{position:relative;margin-top:30px;padding:34px 46px 30px;border:1px solid var(--line);border-radius:18px;color:var(--ink);background-color:#faf7f1;background-image:url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='180' height='180'%3E%3Cfilter id='n'%3E%3CfeTurbulence type='fractalNoise' baseFrequency='.85' numOctaves='2' stitchTiles='stitch'/%3E%3CfeColorMatrix values='0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 .07 0'/%3E%3C/filter%3E%3Crect width='100%25' height='100%25' filter='url(%23n)'/%3E%3C/svg%3E");font-family:var(--serif)}
.wecard-head{display:flex;justify-content:space-between;align-items:center;gap:16px;padding-bottom:16px;border-bottom:1px solid #d8d2c6}
.wecard-title{margin:0;font-size:28px;line-height:1.3;font-weight:700;font-family:var(--serif-bold)}
.wecard-year{margin-left:12px;font-size:15px;font-weight:400;color:var(--muted)}
.wecard-sub{margin:6px 0 0;font-size:14px;color:var(--muted)}
.wecard-brand{display:flex;align-items:center;gap:12px;margin:0;flex:none}
.wecard-handle{color:var(--pink);font-size:17px;font-weight:700;font-family:var(--serif-bold);white-space:nowrap}
.wecard-logo{display:block;width:56px;height:56px;border-radius:50%;object-fit:cover;background:#fff;box-shadow:0 2px 8px rgba(60,45,30,.22)}
.ac-cloud{margin-top:22px;text-align:center}
.ac-row{display:flex;justify-content:center;align-items:baseline;column-gap:34px;padding:5px 0}
.ac-row:has(.ac-top){padding:14px 0 10px}
.ac-name{appearance:none;-webkit-appearance:none;background:none;border:0;border-radius:6px;margin:0;padding:2px 5px;font-family:inherit;font-weight:400;color:var(--ink);line-height:1.25;white-space:nowrap;cursor:pointer;transition:color .15s}
.ac-name:hover,.ac-name:focus-visible,.ac-name.is-active{color:var(--accent);text-decoration:underline;text-decoration-thickness:1px;text-underline-offset:6px}
.ac-name:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
.ac-top{font-weight:700;color:var(--pink);text-decoration:underline;text-decoration-thickness:3px;text-underline-offset:11px;padding:0 12px 8px}
.ac-top:hover,.ac-top:focus-visible,.ac-top.is-active{color:var(--pink);text-decoration-thickness:3px;text-underline-offset:11px}
.wecard-band{display:flex;flex-wrap:wrap;align-items:flex-start;gap:18px 36px;margin-top:20px;padding-top:22px;border-top:1px solid #d8d2c6}
.ac-band-info{min-width:190px;padding-top:4px}
.ac-band-name{margin:0;font-size:24px;line-height:1.3;font-weight:700;font-family:var(--serif-bold)}
.ac-band-count{margin:6px 0 0;font-size:14px}
.ac-band-hint{margin:16px 0 0;font-size:12px;color:var(--muted)}
.ac-band-books{display:flex;flex:1 1 0;flex-wrap:wrap;gap:18px;min-width:0}
.ac-book{display:flex;flex-direction:column;width:96px;color:var(--ink);text-decoration:none}
.ac-book img{display:block;width:96px;height:138px;object-fit:cover;border-radius:4px;background:#fff;box-shadow:4px 5px 12px rgba(60,45,30,.22)}
.ac-book-title{margin-top:9px;font-size:12px;line-height:1.45;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
.ac-stars{color:var(--accent);letter-spacing:1px;white-space:nowrap}
.ac-stars .off{color:#ddd6cb}
.ac-stars .none{color:var(--muted);letter-spacing:0}
.ac-book-stars{margin-top:2px;font-size:12px}
.wecard-tip{position:absolute;z-index:6;max-width:380px;padding:12px 15px;background:#fffdf9;border:1px solid var(--line);border-radius:10px;box-shadow:0 10px 30px rgba(0,0,0,.16);font-size:13px;line-height:1.75;pointer-events:none}
.wecard-tip b{font-size:15px}
.ac-tip-count{margin-left:8px;color:var(--muted)}
.ac-tip-book{display:flex;align-items:baseline;gap:9px}
.ac-tip-book .ac-stars{flex:none;font-size:12px}
.nc-stats{display:flex;align-items:stretch;margin-top:28px}
.nc-stat{flex:1 1 0;min-width:0;padding-right:44px}
.nc-stat+.nc-stat{padding:0 0 0 44px;border-left:1px solid #d8d2c6}
.nc-big{margin:0;font-size:46px;line-height:1;font-weight:700;font-family:var(--serif-bold)}
.nc-unit{margin-left:10px;font-size:13px;font-weight:400;color:var(--muted)}
.nc-note{margin:12px 0 0;font-size:13px;line-height:1.75}
.nc-chart{display:block;width:100%;height:auto;margin-top:4px}
.nc-chart text{font-family:var(--serif);font-size:11px;fill:var(--muted)}
.nc-chart .name{font-size:13px;font-weight:700;fill:var(--ink);font-family:var(--serif-bold)}
.nc-chart .grid{stroke:#e6e0d4;stroke-width:1}
.nc-chart .axis{stroke:#b9b2a4;stroke-width:1;fill:none}
.nc-chart circle{stroke:#faf7f1;stroke-width:1.5}
.nc-chart .cn{fill:var(--pink)}
.nc-chart .foreign{fill:#565656}
.nc-chart .ring{stroke:#fff}
.nc-chart .lead{stroke:#b9b2a4;stroke-width:1}
.nc-legend{display:flex;justify-content:flex-end;gap:24px;margin:2px 0 0;font-size:12px}
.nc-legend span{display:flex;align-items:center;gap:7px}
.nc-dot{display:inline-block;width:10px;height:10px;border-radius:50%}
.nc-dot-cn{background:var(--pink)}
.nc-dot-foreign{background:#565656}
.nc-countries{display:flex;flex-wrap:wrap;align-items:baseline;column-gap:24px;row-gap:8px;margin:30px 0 0;padding-top:24px;border-top:1px solid #d8d2c6;font-family:var(--serif-bold);line-height:1.15}
.nc-country{font-weight:700;white-space:nowrap}
.nc-country sup{position:relative;top:1px;margin-left:2px;font-size:11px;font-weight:400;color:var(--muted)}
@media (max-width:720px){.wecard{padding:22px 16px}.ac-row{column-gap:14px}.wecard-band{flex-direction:column}.ac-band-books{flex-basis:auto;width:100%}.wecard-head{flex-direction:column;align-items:stretch}.wecard-brand{order:-1;align-self:flex-end;margin-bottom:12px}.nc-stats{flex-direction:column}.nc-stat{padding:0}.nc-stat+.nc-stat{margin-top:22px;padding:22px 0 0;border-left:0;border-top:1px solid #d8d2c6}.nc-legend{justify-content:flex-start}}
"""

JS_HEAD = r"""
(function () {
  if (typeof echarts === 'undefined') {
    document.querySelectorAll('.chart').forEach(el => { el.innerHTML = '<p class="chart-fallback">图表没能加载（缺少 echarts.min.js 且无法联网），下面的数据表里有同样的数字。</p>'; });
    return;
  }
  const INK = '#26231f', MUTED = '#6f6a63', GRID = '#e6e1d8', ACCENT = '#b5573c', ACCENT_SOFT = '#dd9d86', BLUE = '#3f6c8e', GREEN = '#5b8a72';
  const charts = [];
  const esc = s => String(s).replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
  const stars = r => r ? '★'.repeat(r) : '未评分';
  const tip = extra => Object.assign({
    trigger: 'item', confine: true, backgroundColor: '#fffdf9', borderColor: GRID,
    textStyle: { color: INK, fontSize: 13 }, padding: [10, 14],
    extraCssText: 'box-shadow:0 6px 24px rgba(0,0,0,.12);border-radius:10px;max-width:440px;'
  }, extra);
  const listTip = p => '<b>' + esc(p.name) + ' · ' + p.data.value + ' 本</b>' + p.data.books.map(b => '<br>' + stars(b[0]) + ' ' + esc(b[1])).join('');
  const axis = { axisLine: { lineStyle: { color: GRID } }, axisTick: { show: false }, axisLabel: { color: MUTED, fontSize: 12 } };
  const valueAxis = Object.assign({}, axis, { type: 'value', minInterval: 1, axisLine: { show: false }, splitLine: { lineStyle: { color: GRID } } });
  function init(id, option) {
    const chart = echarts.init(document.getElementById(id));
    chart.setOption(option);
    charts.push(chart);
    return chart;
  }

  // 历年阅读量
  init('chart-years', {
    grid: { left: 8, right: 8, top: 28, bottom: 4, containLabel: true },
    tooltip: tip({ formatter: p => esc(p.name) + ' 年：' + p.value + ' 本' }),
    xAxis: Object.assign({}, axis, { type: 'category', data: DATA.years.names }),
    yAxis: valueAxis,
    series: [{
      type: 'bar', barMaxWidth: 26,
      data: DATA.years.values.map((v, i) => ({ value: v, itemStyle: { color: i === DATA.years.current ? ACCENT : ACCENT_SOFT, borderRadius: [4, 4, 0, 0] } })),
      label: { show: true, position: 'top', color: INK, fontSize: 12 }
    }]
  });

  // 每月阅读量
  const maxMonth = Math.max.apply(null, DATA.months.map(d => d.value));
  init('chart-month', {
    grid: { left: 8, right: 8, top: 36, bottom: 4, containLabel: true },
    tooltip: tip({ formatter: listTip }),
    xAxis: Object.assign({}, axis, { type: 'category', data: DATA.months.map(d => d.name) }),
    yAxis: valueAxis,
    series: [{
      type: 'bar', barMaxWidth: 46, data: DATA.months,
      itemStyle: { borderRadius: [6, 6, 0, 0], color: p => (p.data.value === maxMonth ? ACCENT : ACCENT_SOFT) },
      label: { show: true, position: 'top', color: INK, fontSize: 13, fontWeight: 600 }
    }]
  });

  // 出版社、作者
  function barList(id, items, color) {
    document.getElementById(id).style.height = items.length * 26 + 8 + 'px';
    init(id, {
      grid: { left: 8, right: 40, top: 4, bottom: 4, containLabel: true },
      tooltip: tip({ formatter: listTip }),
      xAxis: { type: 'value', show: false },
      yAxis: Object.assign({}, axis, {
        type: 'category', inverse: true, data: items.map(d => d.name), axisLine: { show: false },
        axisLabel: { color: INK, fontSize: 13, width: 170, overflow: 'truncate' }
      }),
      series: [{
        type: 'bar', barMaxWidth: 16, data: items,
        itemStyle: { borderRadius: [0, 4, 4, 0], color },
        label: { show: true, position: 'right', color: INK, fontSize: 12 }
      }]
    });
  }
  // 出版社
  barList('chart-publisher', DATA.publishers, BLUE);
"""

JS_BODY = r"""
  // 评分分布（2.1 用的是单独导出的评分分布图；没有那张图时才画饼图）
  if (document.getElementById('chart-rating')) {
    init('chart-rating', {
      tooltip: tip({ formatter: p => esc(p.name) + '：' + p.value + ' 本（' + p.percent + '%）' }),
      title: {
        text: DATA.total + ' 本', subtext: DATA.year + ' 年读过', left: 'center', top: '40%', itemGap: 4,
        textStyle: { fontSize: 28, fontWeight: 700, color: INK }, subtextStyle: { color: MUTED, fontSize: 13 }
      },
      series: [{
        type: 'pie', radius: ['44%', '70%'], center: ['50%', '46%'], percentPrecision: 1,
        itemStyle: { borderColor: '#fffdf9', borderWidth: 3, borderRadius: 6 },
        label: { color: INK, fontSize: 14, lineHeight: 20, formatter: '{b}\n{c} 本 · {d}%' },
        labelLine: { length: 14, length2: 12, lineStyle: { color: MUTED } },
        data: DATA.ratings
      }]
    });
  }

  document.querySelectorAll('.toggle').forEach(btn => btn.addEventListener('click', () => {
    const wrap = document.getElementById(btn.dataset.target);
    const open = wrap.classList.toggle('open');
    btn.textContent = open ? btn.dataset.close : btn.dataset.open;
    btn.setAttribute('aria-expanded', String(open));
  }));
  window.addEventListener('resize', () => charts.forEach(c => c.resize()));
})();
"""


CARD_JS = r"""
(function () {
  // 表格和作者卡片里的封面都按链接从这里填入，同一张封面在文件里只存一份
  function fillCovers(root) {
    root.querySelectorAll("img[data-cover]").forEach(function (img) {
      var src = COVERS[img.dataset.cover];
      if (src) img.src = src;
      img.removeAttribute("data-cover");
    });
  }
  fillCovers(document);

  var card = document.getElementById("author-card");
  if (!card) return;
  var cloud = document.getElementById("author-cloud");
  var tip = document.getElementById("author-tip");
  var bandName = document.getElementById("author-band-name");
  var bandCount = document.getElementById("author-band-count");
  var bandBooks = document.getElementById("author-band-books");
  var authors = AUTHORS;  // 按本数从多到少排好，authors[0] 是读得最多的一位
  // 和样式表里的 --serif 保持一致，否则量出来的宽度和实际排版对不上
  var SERIF = '"Songti SC","SimSun","Noto Serif CJK SC","Source Han Serif SC",serif';
  var ctx = document.createElement("canvas").getContext("2d");
  var selected = 0;

  function esc(s) {
    return String(s).replace(/[&<>"]/g, function (c) { return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]; });
  }
  function stars(r) {
    return r ? '★★★★★'.slice(0, r) + '<span class="off">' + '★★★★★'.slice(r) + "</span>" : '<span class="none">未评分</span>';
  }
  // 字号随本数线性增大：读过 1 本的最小，读得最多的最大
  function fontSize(count, min, max) {
    var top = authors[0].count;
    return top > 1 ? Math.round(min + (max - min) * (count - 1) / (top - 1)) : max;
  }

  // 逐行排布：量出每个名字的宽度，把名字一行行装满，每行居中；读得最多的那位单独一行，插在整片的正中
  function layout() {
    var width = cloud.clientWidth;
    var narrow = width < 720;
    var min = narrow ? 14 : 19, max = narrow ? 38 : 58, gap = narrow ? 14 : 34;
    var rows = [], row = { items: [], width: 0 };
    authors.slice(1).forEach(function (a, i) {
      ctx.font = fontSize(a.count, min, max) + "px " + SERIF;
      var w = ctx.measureText(a.name).width + 10;  // 名字左右各有 5px 内边距
      if (row.items.length && row.width + gap + w > width) { rows.push(row); row = { items: [], width: 0 }; }
      row.width += (row.items.length ? gap : 0) + w;
      row.items.push([i + 1, fontSize(a.count, min, max)]);
    });
    if (row.items.length) rows.push(row);
    rows.splice(Math.floor(rows.length / 2), 0, { items: [[0, max]] });
    cloud.innerHTML = rows.map(function (r) {
      return '<div class="ac-row">' + r.items.map(function (item) {
        var cls = "ac-name" + (item[0] === 0 ? " ac-top" : "") + (item[0] === selected ? " is-active" : "");
        return '<button type="button" class="' + cls + '" data-i="' + item[0] + '" style="font-size:' + item[1] + 'px">' + esc(authors[item[0]].name) + "</button>";
      }).join("") + "</div>";
    }).join("");
  }

  function showTip(btn) {
    var a = authors[+btn.dataset.i];
    tip.innerHTML = "<b>" + esc(a.name) + '</b><span class="ac-tip-count">今年读了 ' + a.count + " 本</span>" +
      a.books.map(function (b) {
        return '<div class="ac-tip-book"><span class="ac-stars">' + stars(b.rating) + "</span>" + esc(b.title) + "</div>";
      }).join("");
    tip.hidden = false;
    var c = card.getBoundingClientRect(), r = btn.getBoundingClientRect();
    var left = r.left + r.width / 2 - tip.offsetWidth / 2 - c.left;
    left = Math.max(16, Math.min(left, c.width - tip.offsetWidth - 16));
    var top = r.top - c.top - tip.offsetHeight - 14;
    if (top < 8) top = r.bottom - c.top + 14;
    tip.style.left = left + "px";
    tip.style.top = top + "px";
  }
  function hideTip() { tip.hidden = true; }

  // 水平线下方：选中的作者、今年读了几本，以及这些书的封面（评分高的排前面，同分保持阅读顺序）
  function showBand() {
    var a = authors[selected];
    bandName.textContent = a.name;
    bandCount.textContent = "今年读了 " + a.count + " 本";
    var books = a.books.slice().sort(function (x, y) { return (y.rating || 0) - (x.rating || 0); });
    bandBooks.innerHTML = books.map(function (b) {
      return '<a class="ac-book" href="' + esc(b.link) + '" target="_blank" rel="noopener"><img alt="" data-cover="' + esc(b.link) + '" width="96" height="138">' +
        '<span class="ac-book-title">' + esc(b.title) + '</span><span class="ac-stars ac-book-stars">' + stars(b.rating) + "</span></a>";
    }).join("");
    fillCovers(bandBooks);
    cloud.querySelectorAll(".ac-name").forEach(function (b) { b.classList.toggle("is-active", +b.dataset.i === selected); });
  }

  function nameOf(e) {
    var el = e.target.closest(".ac-name");
    return el && cloud.contains(el) ? el : null;
  }
  cloud.addEventListener("mouseover", function (e) { var b = nameOf(e); if (b) showTip(b); });
  cloud.addEventListener("mouseout", function (e) { if (nameOf(e)) hideTip(); });
  cloud.addEventListener("focusin", function (e) { var b = nameOf(e); if (b) showTip(b); });
  cloud.addEventListener("focusout", hideTip);
  cloud.addEventListener("click", function (e) { var b = nameOf(e); if (b) { selected = +b.dataset.i; showBand(); hideTip(); } });
  window.addEventListener("scroll", hideTip, { passive: true });

  layout();
  showBand();
  var lastWidth = cloud.clientWidth;
  window.addEventListener("resize", function () {
    if (cloud.clientWidth !== lastWidth) { lastWidth = cloud.clientWidth; layout(); }
  });
  if (document.fonts && document.fonts.ready) document.fonts.ready.then(layout);
})();
"""


def main() -> None:
    ap = argparse.ArgumentParser(description="根据 读书记录.csv 生成年度读书报告")
    ap.add_argument("--csv", default="读书记录.csv", help="fetch_douban.py 生成的 CSV")
    ap.add_argument("--year", type=int, default=datetime.date.today().year, help="统计年份，默认今年")
    ap.add_argument("--out", help="输出的 HTML，默认 <年份>读书报告.html")
    ap.add_argument("--rating-png", type=Path,
                    help="2.1 用的评分分布图，build_cards.py 导出的 PNG；默认 <年份>读书报告-评分分布.png，没有就退回饼图")
    ap.add_argument("--logo", default="logo.png", help="1.3 作者词云卡片右上角的 logo 图片，没有这个文件就不显示")
    ap.add_argument("--cover-cache", type=Path, default=Path(tempfile.gettempdir()) / "douban_covers",
                    help="封面缓存目录")
    args = ap.parse_args()

    csv_path = Path(args.csv)
    with csv_path.open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    meta_path = csv_path.with_suffix(".meta.json")
    meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.exists() else {}

    year = args.year
    today = datetime.date.today()
    # 数据是哪天抓的，统计区间就到哪天为止
    fetched = meta.get("抓取日期") or ""
    data_until = today
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", fetched):
        data_until = min(today, datetime.date.fromisoformat(fetched))
    start = f"{year}-01-01"
    end = min(datetime.date(year, 12, 31), data_until).isoformat()
    books = books_in_period(rows, year, data_until)
    if not books:
        raise SystemExit(f"{csv_path} 里没有 {start} 至 {end} 之间标记的书")
    n = len(books)

    by_month = [[b for b in books if int(b["月"]) == m] for m in range(1, 13)]
    month_counts = [len(g) for g in by_month]
    months = [{"name": f"{m} 月", "value": len(g), "books": [[rating_of(b), b["书名"]] for b in g]}
              for m, g in enumerate(by_month, 1)]
    publisher_groups = group_sorted(books, lambda b: b["出版社"])
    publishers_all = chart_items(publisher_groups, lambda g: g[0]["出版社"])
    # 1.2 只放读了 PUBLISHER_MIN 本及以上的；一家都不到的话就全放
    publishers = [p for p in publishers_all if p["value"] >= PUBLISHER_MIN] or publishers_all
    author_groups = group_sorted(books, lambda b: first_author(b["作者"]))
    authors = chart_items(author_groups, lambda g: first_author(g[0]["作者"]))
    card_authors = [{"name": first_author(g[0]["作者"]), "count": len(g),
                     "books": [{"title": b["书名"], "rating": rating_of(b), "link": b["链接"]} for b in g]}
                    for g in author_groups]
    groups = {name: [b for b in books if test(rating_of(b))] for name, test, _ in RATING_GROUPS}
    counts = {name: len(g) for name, g in groups.items()}
    rated = [b for b in books if rating_of(b)]
    commented = [b for b in books if b["短评"]]
    longest = max(commented, key=lambda b: len(b["短评"])) if commented else None

    year_counts = collections.Counter(int(b["年"]) for b in rows if b["年"])
    year_names = [str(y) for y in range(min(year_counts), max(max(year_counts), year) + 1)]
    prev_year_count = year_counts.get(year - 1)

    max_n, min_n = max(month_counts), min(month_counts)
    max_months = join_cn([f"{m} 月" for m, c in enumerate(month_counts, 1) if c == max_n])
    min_months = join_cn([f"{m} 月" for m, c in enumerate(month_counts, 1) if c == min_n])
    max_text = (f"{max_months.replace('、', '和')}并列最多（各 {max_n} 本）" if "、" in max_months else f"{max_months}最多（{max_n} 本）")
    min_text = (f"{min_months.replace('、', '和')}并列最少（各 {min_n} 本）" if "、" in min_months else f"{min_months}最少（{min_n} 本）")
    hi = counts["五星"] + counts["四星"]
    months_elapsed = 12 if year < data_until.year else data_until.month
    avg_rating = sum(rating_of(b) for b in rated) / len(rated) if rated else 0

    hidden = meta.get("未显示的条目") or []
    # 概览里顺带提一句上一年的本数和平均分
    compare_year = year - 1
    prev_books = books_in_period(rows, compare_year, data_until)
    avg_note = prev_note = ""
    if prev_books:
        prev_rated = [rating_of(b) for b in prev_books if rating_of(b)]
        if prev_rated and rated:
            avg_note = f"（{compare_year} 年为 {sum(prev_rated) / len(prev_rated):.2f} 星）"
        compare_hidden, _ = hidden_in_year(hidden, compare_year)
        prev_note = f"（{compare_year} 年另有 {len(compare_hidden)} 条记录未对访客显示）" if compare_hidden else ""

    summary = (
        f"{start} 至 {end} 共标记读过 <b>{n}</b> 本，来自 {len(publishers_all)} 家出版社、{len(authors)} 位第一作者。"
        f"{max_text}，{min_text}；上半年 {sum(month_counts[:6])} 本，下半年 {sum(month_counts[6:])} 本。"
        f"有评分的 {len(rated)} 本平均 <b>{avg_rating:.2f} 星</b>{avg_note}，五星和四星合计 {hi} 本，占 {hi / n * 100:.1f}%。"
        + (f"另有 {counts['未评分']} 本没有打分。" if counts["未评分"] else "")
        + (f"{len(commented)} 本写了短评（{len(commented) / n * 100:.1f}%），共 {sum(len(b['短评']) for b in commented)} 字，"
           f"最长的一条是《{longest['书名']}》，{len(longest['短评'])} 字。" if longest else "今年没有写短评。")
    )
    if prev_year_count is not None:
        diff = n - prev_year_count
        trend = "持平" if diff == 0 else (f"多 {diff} 本" if diff > 0 else f"少 {-diff} 本")
        summary += f"和 {compare_year} 年的 {prev_year_count} 本相比{trend}{prev_note}。"

    def rating_links(group: list[dict], otherwise: str) -> str:
        if len(group) > 6:
            return f'<span class="muted">{otherwise}</span>'
        return "、".join(f'<a href="{esc(b["链接"])}" target="_blank" rel="noopener">{esc(b["书名"])}</a>' for b in reversed(group))

    rating_books_html = {
        "五星": rating_links(groups["五星"], "见 3.1 五星书单"),
        "四星": rating_links(groups["四星"], "见 3.2 四星书单"),
        "三星": rating_links(groups["三星"], "见附录 A"),
        "三星以下": rating_links(groups["三星以下"], "见附录 A"),
        "未评分": rating_links(groups["未评分"], "见附录 A"),
    }

    if meta:
        count = (meta.get("页面显示总数") or 0) - len(rows)
        if count > 0:
            where = "、".join(item["标记日期介于"] for item in hidden)
            hidden_text = (f"，另有 {count} 条没有出现在未登录访客看到的页面里（{where}），不在统计范围内" if where
                           else f"，另有 {count} 条没有出现在未登录访客看到的页面里，不在统计范围内")
        else:
            hidden_text = ""
        who = meta.get("用户名") or meta.get("用户 id")
        source_note = (f"数据来自豆瓣用户 {who} 公开的「读过」记录，抓取于 {meta.get('抓取日期')}，"
                       f"共 {len(rows)} 条（{min(year_counts)}–{max(year_counts)} 年）{hidden_text}。")
    else:
        source_note = f"数据来自 {csv_path.name}（豆瓣公开的「读过」记录），共 {len(rows)} 条。"

    print(f"{year} 年：{n} 本 | 每月 {month_counts} | 评分 {counts} | 出版社 {len(publishers_all)}（图里 {len(publishers)} 家）| 作者 {len(authors)}")
    out = Path(args.out or f"{year}读书报告.html")
    rating_png = args.rating_png or out.with_name(f"{year}读书报告-评分分布.png")
    rating_image = ""
    if rating_png.is_file():
        rating_image = "data:image/png;base64," + base64.b64encode(rating_png.read_bytes()).decode()
    else:
        print(f"没有找到 {rating_png}，2.1 退回饼图（先用 build_cards.py --cards rating 导出那张图）", file=sys.stderr)
    args.cover_cache.mkdir(parents=True, exist_ok=True)
    cover_by_url: dict[str, str] = {}
    failures_in_row = 0
    for url in sorted({b["封面"] for b in books if b["封面"]}):
        cover_by_url[url] = cover_data_uri(url, args.cover_cache)
        failures_in_row = 0 if cover_by_url[url] else failures_in_row + 1
        if failures_in_row >= 3:
            raise SystemExit("封面连续下载失败，网络似乎不稳定。已下载的封面留在缓存里，网络恢复后重新运行即可。")
    covers = {b["链接"]: cover_by_url[b["封面"]] for b in books if cover_by_url.get(b["封面"])}
    print(f"封面：{len(covers)} / {n} 张")

    lib = Path(__file__).with_name("echarts.min.js")
    echarts_tag = (f"<script>{lib.read_text(encoding='utf-8')}</script>" if lib.exists()
                   else f'<script src="{ECHARTS_CDN}"></script>')
    data = {
        "total": n,
        "year": year,
        "months": months,
        "publishers": publishers,
        "authors": authors,
        "ratings": [{"name": name, "value": counts[name], "itemStyle": {"color": color}}
                    for name, _, color in RATING_GROUPS if counts[name]],
        "years": {"names": year_names, "values": [year_counts.get(int(y), 0) for y in year_names],
                  "current": year_names.index(str(year))},
    }

    ctx = {
        "books": books, "covers": covers, "data": data, "groups": groups, "card_authors": card_authors,
        "user": meta.get("用户名") or "",
        "logo": logo_data_uri(Path(args.logo)) if Path(args.logo).is_file() else "",
        "rating_image": rating_image,
        "year": year, "name": meta.get("用户名") or meta.get("用户 id") or "豆瓣",
        "start": start, "end": end, "today": today.isoformat(),
        "counts": counts, "rating_books_html": rating_books_html,
        "month_avg": f"{n / months_elapsed:.1f}", "avg_rating": avg_rating,
        "with_comment": len(commented), "comment_chars": sum(len(b["短评"]) for b in commented),
        "publishers": publishers, "publishers_all": publishers_all, "publishers_total": len(publishers_all),
        "authors": authors,
        "summary": summary, "publisher_notes": related_publishers(publishers_all), "source_note": source_note,
        "echarts_tag": echarts_tag,
    }
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(render(ctx), encoding="utf-8")
    print(f"已写入 {out}（{out.stat().st_size / 1024 / 1024:.1f} MB）")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    main()
