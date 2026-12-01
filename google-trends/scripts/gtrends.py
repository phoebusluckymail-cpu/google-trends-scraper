"""Google Trends 抓取 CLI —— 关键词搜索热度时间序列。

Google 没有正式 API，这里直接调 trends.google.com 网页端使用的两个端点：
    GET /trends/api/explore           -> 取 TIMESERIES widget 的 token + request
    GET /trends/api/widgetdata/multiline -> 取时间序列
调用前必须先访问一次首页拿 cookie，否则稳定返回 429。

用法
----
    # 单/多个词，打印概要
    python gtrends.py "cat ears" "golf head covers"

    # 指定站点与窗口，存原始 JSON（可断点续跑）
    python gtrends.py --geo GB --time "today 5-y" --out ./data kw1 kw2

    # 从文件读词（一行一个），并导出扁平 CSV
    python gtrends.py --keywords-file kws.txt --csv trends.csv

    # 输出机器可读 JSON
    python gtrends.py --json "cat ears"

    # 关掉代理（能直连时）
    python gtrends.py --no-proxy "cat ears"

代理：默认读环境变量 GOOGLE_TRENDS_PROXY，没有则 127.0.0.1:7897。
中国大陆网络直连多半 429/超时，需要本机代理。

退出码：0 全部成功；1 有词失败；2 参数/环境错误。
"""

from __future__ import annotations

import argparse
import http.cookiejar
import json
import os
import random
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

BASE = "https://trends.google.com"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")
DEFAULT_PROXY = os.environ.get("GOOGLE_TRENDS_PROXY", "http://127.0.0.1:7897")


# ---------------------------------------------------------------- http 层

def build_opener(proxy: str | None) -> urllib.request.OpenerDirector:
    cj = http.cookiejar.CookieJar()
    handlers = [urllib.request.HTTPCookieProcessor(cj)]
    if proxy:
        handlers.append(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    else:
        handlers.append(urllib.request.ProxyHandler({}))       # 显式清空，强制直连
    return urllib.request.build_opener(*handlers)


def strip_prefix(txt: str) -> str:
    """Google 在 JSON 前塞了 ")]}'" 防止 JSON 劫持，解析前必须剥掉。"""
    if txt.startswith(")]}'"):
        txt = txt[4:]
        nl = txt.find("\n")
        txt = txt[nl + 1:] if nl >= 0 else txt
    return txt.strip()


def get(op, url: str, tries: int = 4, timeout: int = 30) -> str:
    last = None
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={
                "User-Agent": UA,
                "Accept-Language": "en-US,en;q=0.9",
                "Referer": BASE + "/trends/explore",
            })
            with op.open(req, timeout=timeout) as r:
                return r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            last = "HTTP %s" % e.code
            if e.code in (429, 500, 502, 503):
                # 429 = 限流：指数退避，别把配额烧光
                time.sleep(min(30, 6 * (i + 1)) + random.uniform(0, 2))
                continue
            raise RuntimeError(last)
        except Exception as e:                                  # 网络抖动
            last = "%s: %s" % (type(e).__name__, e)
            time.sleep(2 * (i + 1))
    raise RuntimeError("请求失败(重试%d次): %s" % (tries, last))


def warm_up(op, geo: str) -> None:
    """访问首页取 cookie，否则 explore 直接 429。失败不致命，继续尝试。"""
    try:
        get(op, "%s/?geo=%s" % (BASE, geo), tries=2)
    except Exception:                                            # noqa: BLE001
        pass


# ---------------------------------------------------------------- 解析

def _to_iso_day(ts) -> str | None:
    """timelineData.time 是「字符串形式的 unix 秒」，不是数字。"""
    try:
        return datetime.fromtimestamp(int(ts), timezone.utc).strftime("%Y-%m-%d")
    except (TypeError, ValueError, OSError):
        return None


def _parse_fallback_date(txt: str) -> str:
    txt = (txt or "").replace("\u2009", " ").replace("–", "-")
    head = txt.split(" - ")[0].strip()
    for fmt in ("%b %d, %Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(head, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return head


def fetch_series(op, keyword: str, geo: str, timeframe: str,
                 hl: str = "en-US", tz: str = "-480") -> list[list]:
    """返回 [[YYYY-MM-DD, 热度0~100], ...]；heat 可能为 0（谷歌对该周取整为 0）。"""
    req = {"comparisonItem": [{"keyword": keyword, "geo": geo, "time": timeframe}],
           "category": 0, "property": ""}
    q = urllib.parse.urlencode({"hl": hl, "tz": tz,
                                "req": json.dumps(req, separators=(",", ":"))})
    data = json.loads(strip_prefix(get(op, "%s/trends/api/explore?%s" % (BASE, q))))

    widget = next((w for w in data.get("widgets", []) if w.get("id") == "TIMESERIES"), None)
    if not widget:
        return []

    q2 = urllib.parse.urlencode({
        "hl": hl, "tz": tz,
        "req": json.dumps(widget["request"], separators=(",", ":")),
        "token": widget["token"],
    })
    d = json.loads(strip_prefix(get(op, "%s/trends/api/widgetdata/multiline?%s" % (BASE, q2))))
    pts = (d.get("default") or {}).get("timelineData") or []

    out = []
    for p in pts:
        day = _to_iso_day(p.get("time"))
        if not day:
            day = _parse_fallback_date(p.get("formattedAxisTime") or p.get("formattedTime"))
        val = (p.get("value") or [None])[0]
        out.append([day, val])
    return out


def fetch_compare(op, keywords: list[str], geo: str, timeframe: str,
                  hl: str = "en-US", tz: str = "-480") -> dict[str, list[list]]:
    """多个词放进同一次 comparisonItem 查询 —— 只有这样才能互相比较大小。

    Google 单次最多 5 个词；返回的 timelineData[].value 是与 keywords 顺序对应的数组。
    """
    req = {"comparisonItem": [{"keyword": k, "geo": geo, "time": timeframe} for k in keywords],
           "category": 0, "property": ""}
    q = urllib.parse.urlencode({"hl": hl, "tz": tz,
                                "req": json.dumps(req, separators=(",", ":"))})
    data = json.loads(strip_prefix(get(op, "%s/trends/api/explore?%s" % (BASE, q))))
    widget = next((w for w in data.get("widgets", []) if w.get("id") == "TIMESERIES"), None)
    if not widget:
        return {}

    q2 = urllib.parse.urlencode({
        "hl": hl, "tz": tz,
        "req": json.dumps(widget["request"], separators=(",", ":")),
        "token": widget["token"],
    })
    d = json.loads(strip_prefix(get(op, "%s/trends/api/widgetdata/multiline?%s" % (BASE, q2))))
    pts = (d.get("default") or {}).get("timelineData") or []

    out: dict[str, list[list]] = {k: [] for k in keywords}
    for p in pts:
        day = _to_iso_day(p.get("time"))
        if not day:
            day = _parse_fallback_date(p.get("formattedAxisTime") or p.get("formattedTime"))
        vals = p.get("value") or []
        for idx, k in enumerate(keywords):
            out[k].append([day, vals[idx] if idx < len(vals) else None])
    return out


# ---------------------------------------------------------------- 输出

def safe_name(s: str) -> str:
    return "".join(c if (c.isalnum() or c in "-_") else "_" for c in s)[:80]


def main() -> int:
    ap = argparse.ArgumentParser(
        description="抓取 Google Trends 关键词搜索热度（0~100 相对指数）")
    ap.add_argument("keywords", nargs="*", help="关键词；不给则从 --keywords-file 读")
    ap.add_argument("--keywords-file", help="一行一个关键词的文件，- 表示 stdin")
    ap.add_argument("--geo", default="GB", help="地区代码，如 GB/US/DE/JP；空串=全球")
    ap.add_argument("--time", default="today 5-y",
                    help="窗口，如 'today 5-y' / 'today 12-m' / 'now 7-d' / '2024-01-01 2024-12-31'")
    ap.add_argument("--hl", default="en-US", help="界面语言")
    ap.add_argument("--tz", default="-480", help="时区偏移（分钟）")
    ap.add_argument("--proxy", default=DEFAULT_PROXY, help="http 代理地址")
    ap.add_argument("--no-proxy", action="store_true", help="强制直连")
    ap.add_argument("--out", help="按关键词保存原始 JSON 的目录（断点续跑）")
    ap.add_argument("--csv", help="导出扁平 CSV（keyword,date,heat）")
    ap.add_argument("--json", action="store_true", help="stdout 输出 JSON")
    ap.add_argument("--compare", action="store_true",
                    help="多个词放进同一次查询，指数可互相比较（谷歌单次上限 5 个，自动分批）")
    ap.add_argument("--pause", type=float, default=2.5, help="词间间隔秒数，默认 2.5")
    args = ap.parse_args()

    kws: list[str] = list(args.keywords)
    if args.keywords_file:
        if args.keywords_file == "-":
            kws += [ln.strip() for ln in sys.stdin if ln.strip()]
        else:
            with open(args.keywords_file, encoding="utf-8-sig") as f:
                kws += [ln.strip() for ln in f if ln.strip()]
    # 去重保序
    seen, ordered = set(), []
    for k in kws:
        if k.lower() not in seen:
            seen.add(k.lower())
            ordered.append(k)
    if not ordered:
        ap.error("没有关键词：给位置参数或 --keywords-file")

    if args.out:
        os.makedirs(args.out, exist_ok=True)

    proxy = None if args.no_proxy else (args.proxy or None)
    op = build_opener(proxy)
    warm_up(op, args.geo)

    results, failed = {}, []

    if args.compare and len(ordered) > 1:
        # 同一次查询内查询，指数彼此可比
        for i in range(0, len(ordered), 5):
            chunk = ordered[i:i + 5]
            try:
                got = fetch_compare(op, chunk, args.geo, args.time, args.hl, args.tz)
            except Exception as e:                               # noqa: BLE001
                failed.extend(chunk)
                print("  批次失败 %s: %s" % (chunk, str(e)[:120]), file=sys.stderr)
                continue
            for kw in chunk:
                ser = got.get(kw) or []
                if not ser:
                    failed.append(kw)
                    continue
                results[kw] = ser
                if args.out:
                    with open(os.path.join(args.out, "%s.json" % safe_name(kw)),
                              "w", encoding="utf-8") as f:
                        json.dump({"keyword": kw, "geo": args.geo, "timeframe": args.time,
                                   "compare_group": chunk,
                                   "fetched_at": datetime.now().isoformat(timespec="seconds"),
                                   "series": ser}, f, ensure_ascii=False)
                vals = [v for _, v in ser if v is not None]
                print("  %-32s %3d 点  峰值 %s  近期均值 %s"
                      % (kw, len(ser), max(vals) if vals else "-",
                         round(sum(vals[-4:]) / 4, 1) if vals else "-"))
            if i + 5 < len(ordered):
                time.sleep(args.pause + random.uniform(0, 1.0))

    # 逐个查询（--compare 模式已在上面处理完，这里列表为空）
    for i, kw in enumerate([] if (args.compare and len(ordered) > 1) else ordered, 1):
        cache = os.path.join(args.out, "%s.json" % safe_name(kw)) if args.out else None
        if cache and os.path.exists(cache):
            try:
                obj = json.load(open(cache, encoding="utf-8"))
                if obj.get("series"):
                    results[kw] = obj["series"]
                    if not args.json:
                        print("  %3d %-32s 命中缓存 %d 点" % (i, kw, len(obj["series"])))
                    continue
            except Exception:                                    # noqa: BLE001
                pass
        try:
            ser = fetch_series(op, kw, args.geo, args.time, args.hl, args.tz)
            if not ser:
                raise RuntimeError("返回为空（该词在该地区/窗口无数据）")
            results[kw] = ser
            if cache:
                with open(cache, "w", encoding="utf-8") as f:
                    json.dump({"keyword": kw, "geo": args.geo, "timeframe": args.time,
                               "fetched_at": datetime.now().isoformat(timespec="seconds"),
                               "series": ser}, f, ensure_ascii=False)
            if not args.json:
                vals = [v for _, v in ser if v is not None]
                nz = sum(1 for v in vals if v)
                print("  %3d %-32s %3d 点  非零 %3d  峰值 %s  近期均值 %s"
                      % (i, kw, len(ser), nz, max(vals) if vals else "-",
                         round(sum(vals[-4:]) / 4, 1) if vals else "-"))
        except Exception as e:                                   # noqa: BLE001
            failed.append(kw)
            print("  %3d %-32s 失败: %s" % (i, kw, str(e)[:120]), file=sys.stderr)
        if i < len(ordered):
            time.sleep(args.pause + random.uniform(0, 1.0))

    if args.csv and results:
        with open(args.csv, "w", encoding="utf-8-sig", newline="") as f:
            f.write("keyword,date,heat\n")
            for kw, ser in results.items():
                for day, v in ser:
                    f.write('"%s",%s,%s\n' % (kw.replace('"', '""'), day, "" if v is None else v))

    if args.json:
        json.dump({"geo": args.geo, "timeframe": args.time, "data": results,
                   "failed": failed}, sys.stdout, ensure_ascii=False)

    print("\n成功 %d / %d%s" % (len(results), len(ordered),
                                ("，失败: %s" % ", ".join(failed)) if failed else ""),
          file=sys.stderr)
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())