"""抓取豆瓣公开的「读过」书单并解析为 CSV。

用法:
    python fetch_douban.py --user 12345678            # 抓取全部书单，写入 读书记录.csv
    python fetch_douban.py --user 12345678 --cache <目录>   # 缓存原始网页，再次运行时直接解析缓存

豆瓣对非浏览器请求返回 403，所以请求里带了浏览器请求头和一个随机的 bid cookie。
请保持默认的 --delay，请求过快会被封禁。一般不直接运行这个脚本，用根目录的 run.py 就会带上 --user。
"""

from __future__ import annotations

import argparse
import csv
import datetime
import html
import json
import random
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

PER_PAGE = 15
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)
FIELDS = ["标记日期", "年", "月", "书名", "链接", "评分", "短评", "作者", "译者",
          "出版社", "出版年月", "出版年", "定价", "封面", "出版信息"]


def fetch(url: str, cache_file: Path | None) -> tuple[str, bool]:
    if cache_file and cache_file.exists():
        return cache_file.read_text(encoding="utf-8"), True
    headers = {
        "User-Agent": UA,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        "Referer": "https://book.douban.com/",
        "Cookie": "bid=" + "".join(random.choices("abcdefghijklmnopqrstuvwxyz0123456789", k=11)),
    }
    for attempt in range(1, 5):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=30) as resp:
                text = resp.read().decode("utf-8")
            if cache_file:
                cache_file.write_text(text, encoding="utf-8")
            return text, False
        except OSError as e:
            print(f"  第 {attempt} 次抓取失败: {e}", file=sys.stderr, flush=True)
            time.sleep(10 * attempt)
    raise SystemExit(f"抓取失败: {url}")


def clean(fragment: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", fragment))).strip()


def is_pubdate(part: str) -> bool:
    pattern = r"\d{4}(?:\s*[.\-/年]\s*\d{1,2}(?:\s*[.\-/月]\s*\d{1,2}\s*日?)?\s*月?\s*日?)?\.?"
    return re.fullmatch(pattern, part) is not None


def is_price(part: str) -> bool:
    return re.fullmatch(r"[A-Za-z$¥￥£€]*\s*\d+(?:\.\d+)?\s*[A-Za-z元美港币圆]*", part) is not None


def looks_like_publisher(part: str) -> bool:
    return re.search(r"出版|书局|书店|书社|文化|传媒|集团|Books|Press|Publishing", part, re.I) is not None


def split_pub(pub: str) -> dict:
    """拆开「作者 / 译者 / 出版社 / 出版年 / 定价」。译者只在有的时候占一段，所以先定位出版年再往两边取。"""
    parts = [p.strip() for p in pub.split(" / ") if p.strip()]
    out = dict.fromkeys(["作者", "译者", "出版社", "出版年月", "定价"], "")
    if not parts:
        return out
    date_idx = next((i for i in range(len(parts) - 1, -1, -1) if is_pubdate(parts[i])), None)
    if date_idx is not None:
        out["出版年月"] = parts[date_idx]
        if date_idx + 1 < len(parts):
            out["定价"] = " / ".join(parts[date_idx + 1:])
        if date_idx >= 2:
            out["出版社"] = parts[date_idx - 1]
        out["作者"] = parts[0]
        out["译者"] = " / ".join(parts[1:date_idx - 1])
        return out

    # 没有出版年的条目：最右是定价，其次是出版社，剩下的是作者和译者
    rest = parts
    if len(rest) >= 2 and is_price(rest[-1]):
        out["定价"] = rest[-1]
        rest = rest[:-1]
    if len(rest) >= 2:
        out["出版社"] = rest[-1]
        rest = rest[:-1]
    if len(rest) == 1 and looks_like_publisher(rest[0]):
        out["出版社"] = rest[0]
        rest = []
    if rest:
        out["作者"] = rest[0]
        out["译者"] = " / ".join(rest[1:])
    if not out["出版社"] or not out["作者"]:
        print(f"  出版信息缺少字段: {pub}", file=sys.stderr)
    return out


def parse(text: str) -> list[dict]:
    rows = []
    for block in re.findall(r'<li class="subject-item">(.*?)</li>', text, flags=re.S):
        link = re.search(r'<a href="([^"]+)" title="([^"]*)"', block)
        cover = re.search(r'<img src="([^"]+)"', block)
        rating = re.search(r'class="rating(\d)-t"', block)
        date = re.search(r'<span class="date">(.*?)</span>', block, flags=re.S)
        comment = re.search(r'<p class="comment[^"]*"[^>]*>(.*?)</p>', block, flags=re.S)
        pub = re.search(r'<div class="pub">(.*?)</div>', block, flags=re.S)

        pub_fields = split_pub(clean(pub.group(1))) if pub else {}
        date_text = clean(re.sub(r"读过$", "", date.group(1))) if date else ""
        d = re.match(r"(\d{4})(?:-(\d{1,2}))?(?:-(\d{1,2}))?", date_text)
        pub_year = re.match(r"\d{4}", pub_fields.get("出版年月", ""))
        row = {
            "标记日期": date_text,
            "年": d.group(1) if d else "",
            "月": d.group(2) if d and d.group(2) else "",
            "书名": html.unescape(link.group(2)) if link else "",
            "链接": link.group(1) if link else "",
            "评分": rating.group(1) if rating else "",
            "短评": clean(comment.group(1)) if comment else "",
            **pub_fields,
            "出版年": pub_year.group(0) if pub_year else "",
            "封面": cover.group(1) if cover else "",
            "出版信息": clean(pub.group(1)) if pub else "",
        }
        rows.append({k: row.get(k, "") for k in FIELDS})
    return rows


def locate_missing(page_at, short_pages: list[tuple[int, int]], rows: list[dict], total: int) -> list[dict]:
    """没显示出来的条目在列表里仍占着一个位置，所以有的页面只有 14 条。
    对每个这样的页面用二分查找定位缺失的位置，记下它前后那两本（可见的）书的标记日期。
    缺失的条目如果正好压在两页的交界上，相邻两页都会少一条，这里只记一次。"""
    index = {row["链接"]: i for i, row in enumerate(rows)}

    def hidden_before(position: int) -> int:
        """排在 position 之前的未显示条目数。从 position 开始取一页，第一条可见记录在 rows 里的序号
        和它的位置号正好差这个数；越过列表末尾时返回 -1。"""
        page = page_at(position)
        if not page:
            return -1
        if page[0]["链接"] not in index:
            raise SystemExit("定位未显示的条目时书单发生了变化，请重新抓取")
        return position - index[page[0]["链接"]]

    found: list[int] = []
    for start, _visible in short_pages:
        lo, hi = start, start + PER_PAGE  # 要越过了缺失的那一条，计数才会多出来，所以多查一个位置
        while lo < hi:
            mid = (lo + hi) // 2
            if hidden_before(mid) > sum(1 for h in found if h < mid):
                hi = mid
            else:
                lo = mid + 1
        if lo < total and hidden_before(lo) > sum(1 for h in found if h < lo):
            found.append(lo - 1)
            print(f"  start={start} 的页面少了一条，它位于列表的第 {lo - 1} 个位置", flush=True)
    found.sort()
    result = []
    for h in found:
        before = next(p for p in range(h - 1, -1, -1) if p not in found)
        after = next(p for p in range(h + 1, len(rows) + len(found)) if p not in found)
        prev_row = rows[before - sum(1 for x in found if x <= before)]
        next_row = rows[after - sum(1 for x in found if x <= after)]
        if prev_row["标记日期"] == next_row["标记日期"]:
            result.append({"标记日期介于": f"{prev_row['标记日期']} 前后"})
        else:
            result.append({"标记日期介于": f"{prev_row['标记日期']} 和 {next_row['标记日期']} 之间"})
    return result


def main() -> None:
    ap = argparse.ArgumentParser(description="抓取豆瓣公开的「读过」书单，解析为 CSV")
    ap.add_argument("--user", required=True, help="豆瓣用户 id，就是个人页面网址里 /people/ 后面那一串")
    ap.add_argument("--out", default="读书记录.csv", help="输出的 CSV 路径")
    ap.add_argument("--cache", type=Path, help="缓存原始网页的目录")
    ap.add_argument("--delay", type=float, default=2.5, help="两次请求之间的间隔秒数")
    args = ap.parse_args()
    if not args.user.isdigit():
        raise SystemExit("--user 应该是纯数字的豆瓣 id，例如 12345678（个人页面网址 /people/ 后面那一串）")
    if args.cache:
        args.cache.mkdir(parents=True, exist_ok=True)

    base = f"https://book.douban.com/people/{args.user}/collect"

    def page_at(offset: int) -> str:
        url = f"{base}?sort=time&mode=grid&start={offset}&rating=all&filter=all&tags_sort=count"
        cache_file = args.cache / f"p{offset:04d}.html" if args.cache else None
        text, from_cache = fetch(url, cache_file)
        if not from_cache:
            time.sleep(args.delay * random.uniform(0.8, 1.4))
        return text

    rows: list[dict] = []
    seen: set[str] = set()
    short_pages: list[tuple[int, int]] = []
    start, total, name = 0, None, ""
    while True:
        text = page_at(start)
        if total is None:
            title = re.search(r"<title>\s*(.*?)读过的书\((\d+)\)", text)
            name, total = (title.group(1).strip(), int(title.group(2))) if title else ("", None)
            print(f"页面显示共 {total} 本", flush=True)
        page_rows = parse(text)
        fresh = [r for r in page_rows if r["链接"] not in seen]
        seen.update(r["链接"] for r in fresh)
        rows.extend(fresh)
        print(f"  start={start}: 本页 {len(page_rows)} 条，累计 {len(rows)} 条", flush=True)
        if total is not None and start + PER_PAGE < total and len(page_rows) < PER_PAGE:
            short_pages.append((start, len(page_rows)))
        start += len(page_rows)
        if not page_rows or (total is not None and start >= total):
            break

    hidden = locate_missing(lambda offset: parse(page_at(offset)), short_pages, rows, total or 0)

    out = Path(args.out)
    with out.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDS, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    meta = {"用户 id": args.user, "用户名": name, "页面显示总数": total, "公开可见条数": len(rows),
            "抓取日期": datetime.date.today().isoformat(), "未显示的条目": hidden}
    out.with_suffix(".meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"已写入 {out}：{len(rows)} 条")
    if total is not None and len(rows) < total:
        print(f"页面显示共 {total} 本，有 {total - len(rows)} 条没有出现在未登录访客看到的页面里", file=sys.stderr)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    main()
