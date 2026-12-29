"""一条命令跑完整套：抓取豆瓣公开的读书记录 → 整理作者信息 → 导出卡片图片 → 生成读书报告。

用法:
    python run.py                                   # 按 config.json 里的设置跑
    python run.py --user 12345678 --year 2026       # 命令行给的可能覆盖配置文件
    python run.py --refetch                         # 重新抓取豆瓣；默认已有 读书记录.csv 时直接用
    python run.py --cards rating covers --exclude 某本书

命令行里没给的项依次取 config.json、默认值。产出都放在 --out-dir（默认当前目录）：
    读书记录.csv / 读书记录.meta.json   抓取结果
    作者信息.csv                        每位第一作者的国籍和出生年份，可以手动改
    <年份>读书报告-作者词云.png 等 5 张  卡片图片
    <年份>读书报告.html                 报告（内嵌卡片用的评分分布图）
"""

from __future__ import annotations

import argparse
import datetime
import json
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SCRIPTS = ROOT / "scripts"
PY = sys.executable
CARDS = ("author", "nation", "rating", "covers", "four")
CARD_FILES = {"author": "作者词云", "nation": "作者国籍", "rating": "评分分布", "covers": "五星封面", "four": "四星封面"}


def step(name: str, script: str, args: list) -> None:
    cmd = [PY, str(SCRIPTS / script), *map(str, args)]
    print(f"\n=== {name} ===\n> python scripts/{script} {' '.join(cmd[2:])}", flush=True)
    if subprocess.run(cmd, cwd=ROOT).returncode != 0:
        raise SystemExit(f"\n「{name}」这一步失败了，已停止。上面是它的输出，里面有原因。")


def main() -> None:
    ap = argparse.ArgumentParser(description="从豆瓣公开的读书记录生成年度读书报告和几张卡片图片")
    ap.add_argument("--config", type=Path, default=ROOT / "config.json", help="配置文件，默认 run.py 旁边的 config.json")
    ap.add_argument("--user", help="豆瓣用户 id，就是个人页面网址里 /people/ 后面那一串")
    ap.add_argument("--year", type=int, help="统计哪一年，默认配置文件里的，再默认今年")
    ap.add_argument("--out-dir", type=Path, help="产出放在哪儿，默认当前目录")
    ap.add_argument("--logo", help="卡片右上角的 logo 图片；没有就不显示")
    ap.add_argument("--refetch", action="store_true", help="重新抓取豆瓣（默认：已有 读书记录.csv 就直接用）")
    ap.add_argument("--cards", nargs="+", choices=CARDS, help="只导出这几张卡片：author 作者词云、nation 作者国籍、rating 评分分布、covers 五星封面、four 四星封面")
    ap.add_argument("--exclude", nargs="+", metavar="书名", help="封面拼图里不放的书（配置文件里的 exclude 会被覆盖）")
    args = ap.parse_args()

    cfg = json.loads(args.config.read_text(encoding="utf-8")) if args.config.is_file() else {}
    user = args.user or cfg.get("user")
    if not user:
        raise SystemExit("请用 --user 给出豆瓣用户 id（个人页面网址 /people/ 后面那一串），或者写进 config.json。")
    year = args.year or cfg.get("year") or datetime.date.today().year
    # 产出目录按运行时所在的目录算，配置文件和 logo 按这个脚本所在的目录算
    out_dir = Path(args.out_dir or cfg.get("out_dir") or ".").resolve()
    logo = args.logo or cfg.get("logo") or "logo.png"
    exclude = args.exclude if args.exclude is not None else cfg.get("exclude") or []
    cards = args.cards or CARDS
    out_dir.mkdir(parents=True, exist_ok=True)
    # 网页和封面都缓存在系统临时目录里，重跑时不用再下载
    cache = Path(tempfile.gettempdir())
    csv_path = out_dir / "读书记录.csv"
    info_path = out_dir / "作者信息.csv"

    print(f"豆瓣用户 {user}，{year} 年，产出放到 {out_dir.resolve()}")
    if args.refetch or not csv_path.is_file():
        step("抓取读书记录", "fetch_douban.py",
             ["--user", user, "--out", csv_path, "--cache", cache / "douban_pages"])
    else:
        print(f"\n=== 抓取读书记录 ===\n已有 {csv_path}，直接用；要重新抓取请加 --refetch")

    if "nation" in cards:
        step("整理作者信息", "fetch_author_info.py",
             ["--csv", csv_path, "--year", year, "--out", info_path, "--cache", cache / "douban_books"])

    card_args = ["--csv", csv_path, "--year", year, "--out-dir", out_dir, "--logo", logo,
                 "--author-info", info_path, "--cover-cache", cache / "douban_covers", "--cards", *cards]
    for title in exclude:
        card_args += ["--exclude", title]
    step("导出卡片", "build_cards.py", card_args)

    step("生成报告", "build_report.py",
         ["--csv", csv_path, "--year", year, "--out", out_dir / f"{year}读书报告.html", "--logo", logo,
          "--cover-cache", cache / "douban_covers"])

    print(f"\n都做好了，产出在 {out_dir.resolve()}：")
    print(f"  {year}读书报告.html")
    for card in cards:
        print(f"  {year}读书报告-{CARD_FILES[card]}.png")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    main()
