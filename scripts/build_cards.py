"""单独生成几张和报告同风格的卡片图片。

用法:
    python build_cards.py --year 2026                        # 作者词云、作者国籍、评分分布、五星封面、四星封面全出
    python build_cards.py --year 2026 --cards author rating  # 只出其中几张

每张卡片先写成一个独立的 HTML（放在系统临时目录的 douban_cards 下），再用 Playwright + Edge
截成 2 倍清晰度的 PNG，和报告里的卡片一样宽、一样的字体和配色。
作者词云、作者国籍的样式在 build_report.py 里（报告 1.3 用的就是那张词云卡片），这里借过来单独出图。
评分分布：今年读过的书每一格一本，按星级竖着摞成几列，越高越多。
五星封面 / 四星封面：今年打出这个星级的书的封面拼图。
"""

from __future__ import annotations

import argparse
import csv
import datetime
import importlib.util
import json
import math
import sys
import tempfile
from pathlib import Path

CARD_WIDTH = 1124  # 卡片去掉内边距以后的宽度，和报告里一样
STAR_NAMES = {5: "五星", 4: "四星", 3: "三星"}
ALL_CARDS = ["author", "nation", "rating", "covers", "four"]
# 封面卡片：--cards 里的名字 → (HTML 文件名, 卡片 id, 星级)
COVER_CARDS = {"covers": ("covers", "covers-card", 5), "four": ("four", "four-card", 4)}


def load_report_module():
    """复用 build_report.py 里的样式和工具函数，保证两张卡片和报告里的长得一样。"""
    spec = importlib.util.spec_from_file_location("build_report", Path(__file__).with_name("build_report.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


EXTRA_CSS = """
.rc-body{display:flex;align-items:stretch;gap:48px;margin-top:28px}
.rc-groups{flex:none;display:flex;align-items:flex-end;gap:36px}
.rc-group{display:flex;flex-direction:column;align-items:center;gap:16px}
.rc-cols{display:flex;align-items:flex-end;gap:8px}
.rc-col{display:flex;flex-direction:column;gap:8px}
.rc-cell{display:block;width:34px;height:34px;border-radius:7px;box-shadow:inset 0 0 0 1px rgba(60,45,30,.06)}
.rc-label{margin:0;font-size:13px;line-height:22px;color:var(--muted);white-space:nowrap}
.rc-side{flex:1;min-width:0;display:flex;flex-direction:column;justify-content:space-between;gap:40px;padding:4px 0 38px}
.rc-stats{display:flex;flex-direction:column}
.rc-stat{display:flex;align-items:baseline;gap:18px;padding:16px 0 20px;border-top:1px solid #d8d2c6}
.rc-stat:first-child{padding-top:0;border-top:0}
.rc-stat .nc-big{flex:none;min-width:150px;font-size:50px}
.rc-stat .nc-note{flex:1;min-width:0;margin:0;font-size:13px;line-height:1.7}
.rc-legend{list-style:none;margin:0;padding:0}
.rc-legend li{display:flex;align-items:center;gap:12px;padding:13px 0;border-top:1px solid #e6e1d8;font-size:14px}
.rc-legend li:last-child{border-bottom:1px solid #e6e1d8}
.rc-swatch{flex:none;width:14px;height:14px;border-radius:4px}
.rc-legend b{flex:1;font-size:17px;font-family:var(--serif-bold)}
.rc-count,.rc-pct{font-variant-numeric:tabular-nums}
.rc-pct{width:60px;text-align:right;color:var(--muted)}
.fc-grid{display:flex;flex-wrap:wrap;justify-content:center;gap:14px;margin-top:28px}
.fc-grid .fc-cover{display:block;aspect-ratio:7/10;height:auto;object-fit:cover;border-radius:5px;background:#fff;box-shadow:4px 5px 12px rgba(60,45,30,.22)}
@media (max-width:720px){.rc-body{flex-direction:column}.rc-groups{align-self:center}.rc-side{padding:0}}
"""


def rating_card(br, year: int, books: list[dict], user: str, logo: str) -> str:
    """评分分布：一个方格一本书，同一种星级的竖着摞成几列，从底下往上长，越高越多；右边是数字和图例。"""
    n = len(books)
    groups = [(name, [b for b in books if test(br.rating_of(b))], color) for name, test, color in br.RATING_GROUPS]
    rated = [br.rating_of(b) for b in books if br.rating_of(b)]
    avg = sum(rated) / len(rated) if rated else 0
    # 每列最多放多少格：让最多的那种星级正好占三列，整块方阵就是竖长的
    per_col = max(8, math.ceil(max(len(bs) for _, bs, _ in groups) / 3))
    blocks = []
    for name, bs, color in groups:
        cols = math.ceil(len(bs) / per_col) or 1
        base, extra = divmod(len(bs), cols)
        columns, start = [], 0
        for i in range(cols):
            height = base + (1 if i < extra else 0)  # 均分给各列，多出来的格子给左边
            cells = "".join(f'<span class="rc-cell" style="background:{color}" title="{br.esc(b["书名"])} · {name}"></span>'
                            for b in bs[start:start + height])
            start += height
            columns.append(f'<div class="rc-col">{cells}</div>')
        blocks.append(f'<div class="rc-group"><div class="rc-cols">{"".join(columns)}</div><p class="rc-label">{name}</p></div>')
    legend = "".join(
        f'<li><span class="rc-swatch" style="background:{color}"></span><b>{name}</b>'
        f'<span class="rc-count">{len(bs)} 本</span><span class="rc-pct">{br.share(len(bs), n):.1f}%</span></li>'
        for name, bs, color in groups)
    counts = {name: len(bs) for name, bs, _ in groups}
    hi = counts["五星"] + counts["四星"]
    low_note = f"三星以下 {counts['三星以下']} 本" + (f"，另有 {counts['未评分']} 本没有打分" if counts["未评分"] else "")
    return f"""
<section class="wecard" id="rating-card" aria-labelledby="rating-card-title">
{br.wecard_head("rating-card", "你给出的星星", "今年读过的每一本书，按星级竖着摞起来；每一格是一本，越高越多", year, user, logo)}  <div class="rc-body">
    <div class="rc-groups">{"".join(blocks)}</div>
    <div class="rc-side">
      <div class="rc-stats">
        <div class="rc-stat"><p class="nc-big">{n}<span class="nc-unit">本</span></p>
          <p class="nc-note">今年标记「读过」的书，一格一本。</p></div>
        <div class="rc-stat"><p class="nc-big">{avg:.2f}<span class="nc-unit">星</span></p>
          <p class="nc-note">有评分的 {len(rated)} 本的平均星级。</p></div>
        <div class="rc-stat"><p class="nc-big">{br.share(hi, n):.1f}<span class="nc-unit">%</span></p>
          <p class="nc-note">五星 {counts['五星']} 本、四星 {counts['四星']} 本，合计 {hi} 本所占的比例；{low_note}。</p></div>
      </div>
      <ul class="rc-legend">{legend}</ul>
    </div>
  </div>
</section>
"""


def covers_card(br, year: int, books: list[dict], covers: dict[str, str], user: str, logo: str, card_id: str, stars: int,
                rows: int | None, exclude: set[str] | None = None) -> str:
    """某一级星级的封面：今年打出这个星级的书的封面拼在一起，不带别的文字。exclude 里的书名不放。"""
    exclude = exclude or set()
    picked = [b for b in books if br.rating_of(b) == stars and b["书名"] not in exclude]
    n = len(picked)
    if rows is None:
        rows = math.ceil(n / 7)  # 一行 7 本，封面大小和五星那张一样
    cols = math.ceil(n / rows)
    width = (CARD_WIDTH - (cols - 1) * 14) // cols
    tiles = []
    for b in picked:
        cover = covers.get(b["封面"], "")
        tag = "img" if cover else "span"
        tiles.append(f'<{tag} class="fc-cover" title="{br.esc(b["书名"])}"' + (f' src="{cover}" alt=""' if cover else "")
                     + f' style="width:{width}px"></{tag}>')
    name = STAR_NAMES[stars]
    subtitle = f"今年打出{name}的 {n} 本书，这是它们的封面"
    return f"""
<section class="wecard" id="{card_id}" aria-labelledby="{card_id}-title">
{br.wecard_head(card_id, f"{name}书单", subtitle, year, user, logo)}  <div class="fc-grid">{"".join(tiles)}</div>
</section>
"""


def page(br, title: str, card: str, scripts: str = "") -> str:
    return (f'<!doctype html>\n<html lang="zh-CN"><head><meta charset="utf-8"><title>{br.esc(title)}</title>'
            f'<style>{br.CSS}{EXTRA_CSS}</style></head><body><div class="wrap">{card}</div>{scripts}</body></html>')


def launch_browser(p):
    """Windows 上优先用系统自带的 Edge，没有（或启动不了）就用 Playwright 自带的 Chromium。"""
    try:
        return p.chromium.launch(channel="msedge", headless=True)
    except Exception as edge_error:
        try:
            return p.chromium.launch(headless=True)
        except Exception as chromium_error:
            raise SystemExit("没法启动浏览器来导出 PNG。Windows 上装了 Edge 就能用；其他系统请先运行 playwright install chromium。\n"
                             f"Edge：{edge_error}\nChromium：{chromium_error}")


def export_png(html_dir: Path, items: list[tuple[str, str, Path]]) -> None:
    """把每张卡片截成 2 倍清晰度的 PNG。items 是 (HTML 文件名, 卡片 id, 输出 PNG)。"""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        raise SystemExit("没有安装 Playwright，没法导出 PNG：pip install playwright")
    with sync_playwright() as p:
        browser = launch_browser(p)
        page_ = browser.new_page(viewport={"width": 1440, "height": 1000}, device_scale_factor=2)
        for html_name, card_id, out in items:
            page_.goto((html_dir / html_name).resolve().as_uri())
            page_.evaluate("document.fonts.ready")
            page_.wait_for_timeout(800)
            page_.locator(f"#{card_id}").screenshot(path=str(out))
            print(f"已导出 {out}")
        browser.close()


def main() -> None:
    ap = argparse.ArgumentParser(description="单独生成几张和报告同风格的卡片图片：作者词云、作者国籍、评分分布、五星封面、四星封面")
    ap.add_argument("--csv", default="读书记录.csv")
    ap.add_argument("--year", type=int, default=datetime.date.today().year)
    ap.add_argument("--cards", nargs="+", choices=["author", "nation", "rating", *COVER_CARDS], default=ALL_CARDS,
                    help="author 作者词云，nation 作者国籍，rating 评分分布，covers 五星封面，four 四星封面；默认全部")
    ap.add_argument("--out-dir", type=Path, default=Path("."), help="PNG 放在哪儿，默认当前目录")
    ap.add_argument("--logo", default="logo.png")
    ap.add_argument("--author-info", type=Path, default=Path("作者信息.csv"),
                    help="作者的国籍和出生年份（fetch_author_info.py 生成、人工核对过），作者国籍卡片要用")
    ap.add_argument("--rows", type=int, help="封面拼图一共排几行，默认按本数自动定")
    ap.add_argument("--exclude", action="append", default=[], metavar="书名",
                    help="封面拼图里不放的书，按书名写，可以写多次")
    ap.add_argument("--cover-cache", type=Path, default=Path(tempfile.gettempdir()) / "douban_covers")
    ap.add_argument("--html-dir", type=Path, default=Path(tempfile.gettempdir()) / "douban_cards",
                    help="卡片的 HTML 预览放在哪儿，默认系统临时目录")
    args = ap.parse_args()

    br = load_report_module()
    with Path(args.csv).open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    meta_path = Path(args.csv).with_suffix(".meta.json")
    meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.exists() else {}
    data_until = datetime.date.today()
    if meta.get("抓取日期"):
        data_until = min(data_until, datetime.date.fromisoformat(meta["抓取日期"]))
    books = br.books_in_period(rows, args.year, data_until)
    if not books:
        raise SystemExit(f"没有 {args.year} 年标记的书")
    user = meta.get("用户名") or ""
    logo = br.logo_data_uri(Path(args.logo)) if Path(args.logo).is_file() else ""
    args.html_dir.mkdir(parents=True, exist_ok=True)
    args.out_dir.mkdir(parents=True, exist_ok=True)
    out = args.out_dir

    items = []
    if "author" in args.cards or "nation" in args.cards:
        author_groups = br.group_sorted(books, lambda b: br.first_author(b["作者"]))
        card_authors = [{"name": br.first_author(g[0]["作者"]), "count": len(g),
                         "books": [{"title": b["书名"], "rating": br.rating_of(b), "link": b["链接"]} for b in g]}
                        for g in author_groups]
    if "author" in args.cards:
        by_url = {url: br.cover_data_uri(url, args.cover_cache) for url in {b["封面"] for b in books if b["封面"]}}
        covers = {b["链接"]: by_url[b["封面"]] for b in books if by_url.get(b["封面"])}
        scripts = f"<script>const COVERS = {br.js_json(covers)};const AUTHORS = {br.js_json(card_authors)};{br.CARD_JS}</script>"
        (args.html_dir / "author.html").write_text(page(br, f"{args.year} 作者词云", br.author_card(args.year, user, logo), scripts),
                                                   encoding="utf-8")
        items.append(("author.html", "author-card", out / f"{args.year}读书报告-作者词云.png"))
    if "nation" in args.cards:
        if not args.author_info.is_file():
            raise SystemExit(f"没有找到 {args.author_info}，作者国籍卡片需要它（先运行 fetch_author_info.py）")
        info = br.load_author_info(args.author_info)
        missing = [a["name"] for a in card_authors if a["name"] not in info]
        if missing:
            print(f"作者信息.csv 里还没有这些作者，卡片里算作国籍和出生年份未知：{'、'.join(missing)}")
        ctx = {"year": args.year, "author_info": info, "card_authors": card_authors, "user": user, "logo": logo}
        (args.html_dir / "nation.html").write_text(page(br, f"{args.year} 作者国籍", br.nation_card(ctx)), encoding="utf-8")
        items.append(("nation.html", "nation-card", out / f"{args.year}读书报告-作者国籍.png"))
    if "rating" in args.cards:
        card = rating_card(br, args.year, books, user, logo)
        (args.html_dir / "rating.html").write_text(page(br, f"{args.year} 评分分布", card), encoding="utf-8")
        items.append(("rating.html", "rating-card", out / f"{args.year}读书报告-评分分布.png"))
    titles = {b["书名"] for b in books}
    for title in args.exclude:
        if title not in titles:
            print(f"注意：{args.year} 年没有名叫「{title}」的书，--exclude 没起作用")
    for key in (k for k in args.cards if k in COVER_CARDS):
        html_name, card_id, stars = COVER_CARDS[key]
        picked = [b for b in books if br.rating_of(b) == stars and b["书名"] not in args.exclude]
        covers = {b["封面"]: br.cover_data_uri(b["封面"], args.cover_cache) for b in picked if b["封面"]}
        print(f"{STAR_NAMES[stars]} {len(picked)} 本；封面 {sum(1 for v in covers.values() if v)} / {len(covers)} 张")
        card = covers_card(br, args.year, books, covers, user, logo, card_id, stars, args.rows, set(args.exclude))
        (args.html_dir / f"{html_name}.html").write_text(page(br, f"{args.year} {STAR_NAMES[stars]}书单", card), encoding="utf-8")
        items.append((f"{html_name}.html", card_id, out / f"{args.year}读书报告-{STAR_NAMES[stars]}封面.png"))
    export_png(args.html_dir, items)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    main()
