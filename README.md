# google-trends-scraper

> 免官方 API 的 Google Trends 客户端：直接调用网页端使用的端点，取关键词的搜索热度时间序列（0–100 相对指数）。
> 纯标准库，零第三方依赖，Python 3.10+。

## 为什么写这个

Google 没有开放 Trends API（官方只给有限的 alpha 权限）。但网页端本身要发请求，端点是可以复用的——这个脚本就是把那两条端点封装成 CLI，不需要 key、不需要 OAuth。

适合：判断需求的季节性与峰值周（备货、投放节奏）、验证长尾词是否真有海外搜索、与站内搜索量数据做趋势交叉验证。

不适合：要绝对搜索量（Trends 只给 0–100 相对值，要绝对值用别的数据源）。

## 快速开始

```bash
# 单词查
python scripts/gtrends.py "cat ears"

# 多词对比
python scripts/gtrends.py --compare "cat ears" "cat ears and tail" "golf head covers"

# 指定地区和窗口，输出 JSON
python scripts/gtrends.py --geo US --time "today 12-m" --json "santa costume"

# 批量：关键词文件 → 落盘 JSON + 汇总 CSV
python scripts/gtrends.py --keywords-file kws.txt --out ./data --csv trends.csv
```

## 输出

- 默认打印时间序列（日期 + 0–100 指数）
- `--json` 输出结构化结果
- `--csv` 把多关键词汇总成一张表，方便透视

## 目录

```
scripts/gtrends.py     # 全部逻辑，纯标准库
SKILL.md               # 原始说明（含使用边界与踩坑）
```

## 已知限制

- 返回的是**相对指数**，不是绝对搜索量
- 有节流，批量跑需要控制频率（脚本内置间隔）
- 端点属于网页端内部接口，Google 改版时需要跟着调整

## 免责

本仓库为个人技术沉淀，已移除全部公司数据、账号与凭证。仅用于公开数据的获取方法演示。

## License

MIT
