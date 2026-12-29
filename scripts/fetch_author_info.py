"""抓取今年读过的书的豆瓣条目页，提取「作者简介」，用来整理作者信息（国籍、出生年份）。

用法:
    python fetch_author_info.py --year 2026 --cache <目录>

输出 作者信息.csv，每个第一作者一行：作者、本数、国家或地区、出生年份、依据、简介。
国家或地区和出生年份先由程序按作者名上的国别标注和作者简介猜测，之后可以手工修改，
build_report.py 会直接采用修改后的值。抓取到的条目页缓存在 --cache 目录里，重复运行不用重新抓。
"""

from __future__ import annotations

import argparse
import csv
import datetime
import html
import importlib.util
import random
import re
import sys
import time
import urllib.request
from pathlib import Path

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)
HEADERS = {
    "User-Agent": UA,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    "Referer": "https://book.douban.com/",
    "Cookie": "bid=" + "".join(random.choices("abcdefghijklmnopqrstuvwxyz0123456789", k=11)),
}
COUNTRIES = {
    "日": "日本", "日本": "日本", "美": "美国", "美国": "美国", "英": "英国", "韩": "韩国", "法": "法国", "德": "德国",
    "丹麦": "丹麦", "加": "加拿大", "澳": "澳大利亚", "西": "西班牙", "西班牙": "西班牙", "瑞典": "瑞典", "意": "意大利",
    "印度": "印度",
}
COUNTRY_PREFIX = re.compile(r"^\s*[\[【［(（]\s*([^\]】］)）]{1,4})\s*[\]】］)）]")
YEAR_PATTERNS = [
    re.compile(r"(?:出生於|出生于|生於|生于)\s*(\d{4})"),
    re.compile(r"(\d{4})\s*年\s*(?:\d{1,2}\s*月(?:\d{1,2}\s*日)?)?\s*(?:出生|生於|生于|生(?![涯活年月代]))"),
]
# 简介开头括号里的生卒年，如「费孝通（1910.11～2005.4）」「（1877—1962）」
LIFESPAN = re.compile(
    r"[（(]\s*(\d{4})(?:\s*[.．]\s*\d{1,2}(?:\s*[.．]\s*\d{1,2})?|\s*年\s*\d{1,2}\s*月(?:\s*\d{1,2}\s*日)?)?"
    r"\s*[～~–—－-]\s*(?:\d{4}(?:\s*[.．年]\s*\d{1,2}(?:\s*[.．月]\s*\d{1,2}\s*日?)?)?)?\s*[)）]"
)
FIELDS = ["作者", "本数", "国家或地区", "出生年份", "依据", "简介"]


def load_first_author():
    """复用 build_report.py 里的第一作者归一规则，保证两处的作者名一致。"""
    spec = importlib.util.spec_from_file_location("build_report", Path(__file__).with_name("build_report.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.first_author


def fetch(url: str, cache_file: Path | None) -> str:
    if cache_file and cache_file.exists():
        return cache_file.read_text(encoding="utf-8")
    request = urllib.request.Request(url, headers=HEADERS)
    for attempt in range(1, 5):
        try:
            with urllib.request.urlopen(request, timeout=30) as resp:
                text = resp.read().decode("utf-8")
            if "<title>" not in text or "豆瓣" not in text:
                raise OSError("返回的不是条目页")
            if cache_file:
                cache_file.write_text(text, encoding="utf-8")
            time.sleep(2.5 * random.uniform(0.8, 1.4))
            return text
        except OSError as e:
            print(f"  第 {attempt} 次抓取失败 {url}: {e}", file=sys.stderr, flush=True)
            time.sleep(10 * attempt)
    raise SystemExit(f"抓取失败: {url}")


def author_bio(page: str) -> str:
    """条目页「作者简介」一节的正文；没有这一节时返回空串。"""
    m = re.search(r"<h2>\s*<span>作者简介</span>.*?<div class=\"indent\">(.*?)</h2>", page, flags=re.S)
    if not m:
        return ""
    paragraphs = re.findall(r"<p[^>]*>(.*?)</p>", m.group(1), flags=re.S)
    text = "\n".join(re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", "", p))).strip() for p in paragraphs)
    return text[:1200]


def guess_year(bio: str) -> str:
    """从简介里找出生年份：先看第一段，再看开头的生卒年，最后才看后面的段落（先去掉译者简介）。"""
    paragraphs = bio.split("\n") if bio else [""]
    for text in [paragraphs[0], bio[:60], *paragraphs[1:]]:
        for pattern in YEAR_PATTERNS + [LIFESPAN]:
            m = pattern.search(text.split("译者简介")[0].split("绘者简介")[0])
            if m:
                return m.group(1)
    return ""


def main() -> None:
    ap = argparse.ArgumentParser(description="抓取条目页的作者简介，生成 作者信息.csv")
    ap.add_argument("--csv", default="读书记录.csv")
    ap.add_argument("--year", type=int, default=datetime.date.today().year)
    ap.add_argument("--out", default="作者信息.csv")
    ap.add_argument("--cache", type=Path, help="缓存条目页的目录")
    args = ap.parse_args()
    if args.cache:
        args.cache.mkdir(parents=True, exist_ok=True)

    with Path(args.csv).open(encoding="utf-8-sig", newline="") as f:
        rows = [r for r in csv.DictReader(f) if r["年"] == str(args.year)]
    meta_path = Path(args.csv).with_suffix(".meta.json")
    first_author = load_first_author()

    authors: dict[str, dict] = {}
    for row in rows:
        name = first_author(row["作者"])
        entry = authors.setdefault(name, {"本数": 0, "原始作者": row["作者"], "简介": []})
        entry["本数"] += 1
        if len(entry["简介"]) < 2:
            page = fetch(row["链接"], args.cache / f"s{row['链接'].rstrip('/').rsplit('/', 1)[-1]}.html" if args.cache else None)
            bio = author_bio(page)
            if bio and bio not in entry["简介"]:
                entry["简介"].append(bio)

    existing = {}
    if Path(args.out).exists():
        with Path(args.out).open(encoding="utf-8-sig", newline="") as f:
            existing = {r["作者"]: r for r in csv.DictReader(f)}

    out_rows = []
    for name, entry in authors.items():
        bios = entry["简介"]
        bio = "\n".join(bios)
        tag = COUNTRY_PREFIX.match(entry["原始作者"])
        country = COUNTRIES.get(tag.group(1), tag.group(1)) if tag else ""
        year = guess_year(bio)
        basis = []
        if tag:
            basis.append("书内国别标注")
        if year:
            basis.append("作者简介")
        row = {"作者": name, "本数": entry["本数"], "国家或地区": country, "出生年份": year,
               "依据": "、".join(basis) or "待查", "简介": bio}
        old = existing.get(name)
        if old and "人工" in old.get("依据", ""):
            # 人工核对过的行保留（包括确认过「查不到」的）
            row.update({k: old.get(k, "") for k in ("国家或地区", "出生年份", "依据")})
        out_rows.append(row)

    out_rows.sort(key=lambda r: (-r["本数"], r["作者"]))
    with Path(args.out).open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDS, lineterminator="\n")
        writer.writeheader()
        writer.writerows(out_rows)
    known = sum(1 for r in out_rows if r["出生年份"])
    print(f"已写入 {args.out}：{len(out_rows)} 位作者，其中 {known} 位有出生年份"
          + ("" if known == len(out_rows) else f"，{len(out_rows) - known} 位待查（依据列带「人工」的是核对过的，重跑不会覆盖）"))


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    main()
