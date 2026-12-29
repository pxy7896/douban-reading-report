# 豆瓣年度读书报告

从你公开的豆瓣「读过」书单出发，一条命令生成一份年度读书报告（网页）和五张可以直接分享的卡片图片：

| 产出 | 内容 |
|---|---|
| `<年份>读书报告.html` | 概览、每月阅读量、出版社、作者词云、评分分布、五星和四星书单、全部图书、统计口径；图表和封面都内嵌，离线可看 |
| `<年份>读书报告-作者词云.png` | 名字越大今年读得越多，最爱的那位作者居中放大 |
| `<年份>读书报告-作者国籍.png` | 作者的国籍和出生年代分布 |
| `<年份>读书报告-评分分布.png` | 一格一本书，按星级竖着摞 |
| `<年份>读书报告-五星封面.png` / `-四星封面.png` | 这两个星级的书的封面拼图 |

所有图片都带着你的豆瓣昵称和一个圆形 logo（logo 可选），风格和微信读书的年度报告卡片类似。

## 安装

需要 Python 3.10 或更新版本，Windows、macOS、Linux 都可以。

```
pip install -r requirements.txt
```

导出图片要用一个浏览器内核：Windows 上会直接用系统自带的 Edge，不用额外安装；macOS 和 Linux 请再运行一次 `python -m playwright install chromium`。

卡片用的是衬线字体，系统里有宋体（Windows 的 SimSun、macOS 的 Songti SC 或 Linux 的 Noto Serif CJK）任意一种就行，没有的话会退回默认字体。

## 使用

1. 复制 `config.example.json` 为 `config.json`，把 `user` 改成你的豆瓣 id，也就是个人页面网址 `https://book.douban.com/people/这一串/` 里的数字。
2. 想在卡片右上角放头像的话，把图片放到 `config.json` 里 `logo` 写的位置（默认 `logo.png`，没有就不显示）。
3. 运行：

```
python run.py
```

第一次运行会抓取你的全部公开记录（每两次请求间隔 2.5 秒，600 多条大约 3 分钟，再加上每本书的条目页，大约再 6 分钟），之后网页和封面都缓存在系统临时目录里，重跑很快。

命令行参数可以覆盖配置文件：

```
python run.py --user 12345678 --year 2026        # 指定用户和年份
python run.py --refetch                           # 重新抓取豆瓣（默认已有 读书记录.csv 时直接用）
python run.py --cards rating covers               # 只导出评分分布和五星封面
python run.py --exclude 某本书                     # 封面拼图里不放某本书，多本就多写几个
python run.py --out-dir output                    # 产出放到别的目录
```

`config.json` 里的 `exclude` 是一个书名列表，作用同 `--exclude`；命令行给了 `--exclude` 就以命令行为准。

## 产出文件

- `读书记录.csv`、`读书记录.meta.json`：全部公开可见的「读过」记录，含书名、链接、评分、短评、作者、出版社、出版年、定价、封面地址。没有对访客显示的记录抓不到，`meta.json` 里会记下它们大致的日期范围。
- `作者信息.csv`：每位第一作者的国籍、出生年份、依据和豆瓣上的作者简介。国籍先按书名前的 `[日]`、`[美]` 标注猜，出生年份先从简介里找，程序查不到的留空。这张表可以手动改：填好后在「依据」列写上「人工」两个字，重跑就不会被覆盖；查不到的就空着，作者国籍卡上会如实写明有几位没查到。
- 报告和五张图片，见上面的表。

## 统计口径

- 「今年」指标记「读过」的日期在这一年内，豆瓣只记录标记日期，没有实际的读完日期。
- 多作者的书只算第一作者；作者名去掉了国别标注和外文原名，繁体统一为简体。
- 评分分四档：五星、四星、三星、三星以下；没打分的书单列为「未评分」，不计入平均分。
- 出版社条形图只列读了 3 本及以上的出版社，这个阈值在 `scripts/build_report.py` 的 `PUBLISHER_MIN`。

## 注意

- **豆瓣的反爬**：请求带了浏览器请求头和 cookie，并保持 2.5 秒的间隔，请勿调低。如果中途出现 403 或验证码页，脚本会停下并说明原因，过几个小时再试。从机房 IP（云服务器）访问大概率被拦，请在自己的电脑上运行。
- **页面结构变了就要改代码**：解析用的是正则表达式，豆瓣改版后需要相应调整 `scripts/fetch_douban.py` 和 `scripts/fetch_author_info.py`。
- **封面有防盗链**：脚本带豆瓣的 Referer 下载，个别封面可能拿不到，缺失的位置会留白。
- **作者国籍卡只有一半是自动的**：国籍大约七成能自动识别，出生年份自动只能拿到一小部分，其余需要自己查了填进 `作者信息.csv`。不想弄这张卡就 `--cards author rating covers four` 跳过它。

## 数据和隐私

`config.json`（含你的豆瓣 id）、`读书记录.csv`、`作者信息.csv`、`logo.png` 和生成的报告、图片都是你的个人数据，`.gitignore` 已经把它们排除在外；如果你把这个工具放进公开仓库，请别手动把它们加进去。

## 第三方组件

`scripts/echarts.min.js` 是 [Apache ECharts](https://echarts.apache.org/) 5.6.0，版权归 Apache Software Foundation 所有，按 [Apache License 2.0](https://www.apache.org/licenses/LICENSE-2.0) 使用；文件头部的许可声明已保留，请勿删改。

## 文件结构

```
run.py                 一键跑完：抓取 → 整理作者信息 → 导出卡片 → 生成报告
config.example.json    配置模板，复制成 config.json 后填上自己的豆瓣 id
requirements.txt
scripts/
  fetch_douban.py        抓取「读过」书单 → 读书记录.csv
  fetch_author_info.py   抓取条目页的作者简介 → 作者信息.csv（草稿）
  build_cards.py         导出五张卡片图片
  build_report.py        生成报告；卡片的样式也在这里
  echarts.min.js         图表库，内嵌进报告，离线可用
```

## 放到个人网站

报告是一个独立的 HTML 文件（大约 4 MB），五张图片是普通 PNG。把它们复制进任何静态网站的目录、提交到 GitHub Pages 或 Vercel 之类的服务就能上线；建议把报告改成英文文件名（比如 `reading-2026.html`），网址会干净一些。

## 说明

数据来自你自己的公开豆瓣记录，只用于个人统计。请求频率已经压得很低，但也请只在需要时重新抓取。
