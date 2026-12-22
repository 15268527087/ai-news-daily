#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""AI 资讯「本地兜底」日报工具

定位：豆包定时任务失效（没触发、没生成、网络到不了云端）时，本机自己把当天的
AI 日报跑出来。全程只依赖 Python 标准库 + RSS 源，不调用豆包、不调用任何大模型。

它能做三件事：
  1. 自己抓（18 个 RSS 源并发拉取、去重、按四大方向归类）；
  2. 自己写（规则引擎挑条目、写中文标题与要点，英文源保留原标题并加中文主题标签）；
  3. 自己定时（注册 Windows 计划任务，默认在日报时间之后 10 分钟检查并兜底）。

常用命令：
    python ai_daily_local.py daily              # 生成今天的日报（豆包版已存在则跳过）
    python ai_daily_local.py daily --force      # 强制用本地版覆盖今天的日报
    python ai_daily_local.py install            # 注册本地兜底计划任务（日报时间 +10 分钟）
    python ai_daily_local.py install --at 21:40 # 指定兜底时间
    python ai_daily_local.py status             # 看配置、任务状态、今天的产出情况
    python ai_daily_local.py uninstall          # 删除本地兜底计划任务

关于英文条目：本地没有翻译能力，英文源的标题保持原文，但会补一个中文主题标签
（如【开源 / 模型】）和中文分类、中文统计，保证能快速扫读。想要翻译好的版本，
仍然走豆包那条线；本地版的作用是「有总比没有强」。
"""

from __future__ import annotations

import argparse
import html
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

# 计划任务改用 pythonw.exe 后没有控制台，sys.stdout/stderr 会是 None，print 会抛异常；
# 这里把它们接到空设备，真正的产出与日志仍由 logs/ 与文件体现。
if sys.stdout is None:
    sys.stdout = open(os.devnull, "w", encoding="utf-8")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w", encoding="utf-8")

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def gui_python(path: str | None) -> str:
    """把 python.exe 换成同目录的 pythonw.exe，避免计划任务弹出黑色控制台窗口。"""
    if not path:
        return ""
    p = Path(path)
    if p.name.lower() == "pythonw.exe":
        return str(p)
    cand = p.with_name("pythonw.exe")
    if cand.exists():
        return str(cand)
    return str(p)

BASE_DIR = Path(__file__).resolve().parent
DAILY_DIR = BASE_DIR / "daily"
DATA_DIR = DAILY_DIR / "data"
WEEKLY_DIR = BASE_DIR / "weekly"
LOG_DIR = BASE_DIR / "logs"
CONFIG_PATH = BASE_DIR / "config.json"
PROVIDER_DIR = BASE_DIR / "providers"

TASK_PREFIX_DEFAULT = "AI资讯日报"
TASK_NAME = f"{TASK_PREFIX_DEFAULT}-本地兜底"   # 兼容旧代码；实际取 local_task_name(cfg)
WEEKLY_TASK = f"{TASK_PREFIX_DEFAULT}-周报"
GRACE_MINUTES = 10          # 兜底任务比日报时间晚多少分钟（给写稿层留出写稿时间）
MARKER = "本地兜底版"        # 本地版文件标记，用于判断某天日报是不是自己写的
MIN_ITEMS = 20              # 当日数据少于这个数就重新抓

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/122.0 Safari/537.36")

CATEGORIES = {
    "model": "模型与产品发布",
    "agent": "Agent 与 RAG 实践",
    "paper": "论文与研究",
    "industry": "行业与公司动态",
}
CATEGORY_ORDER = ["model", "agent", "paper", "industry"]

# 兼容别处生成的 JSON：有的版本用 group 存中文分组名，没有 category 字段
GROUP_TO_KEY = {
    "模型与产品发布": "model", "模型与产品": "model",
    "Agent / RAG 技术实践": "agent", "Agent 与 RAG 实践": "agent", "Agent/RAG": "agent",
    "论文与研究进展": "paper", "论文与研究": "paper",
    "行业与公司动态": "industry", "行业动态": "industry",
}


def item_category(item: dict) -> str:
    cat = item.get("category")
    if cat in CATEGORY_ORDER:
        return cat
    group = item.get("group")
    if isinstance(group, str):
        if group in GROUP_TO_KEY:
            return GROUP_TO_KEY[group]
        for cn, key in GROUP_TO_KEY.items():
            if cn and cn in group:
                return key
    return "industry"


def normalize_payload(payload: dict) -> dict:
    """补齐 category 字段，保证从别处拷来的 JSON 也能被规则引擎读懂。"""
    for item in payload.get("items", []) or []:
        item["category"] = item_category(item)
    return payload

DEFAULT_CONFIG = {"report_time": "20:30", "fetch_time": "20:15",
                  "gap_minutes": 15, "window_hours": 24,
                  "weekly_enabled": False, "weekly_time": "21:00", "weekly_weekday": "Sunday",
                  "task_prefix": TASK_PREFIX_DEFAULT,
                  "llm": {"provider": "none", "base_url": "", "model": "",
                          "api_key_env": "AI_NEWS_API_KEY", "timeout": 120, "temperature": 0.3}}

# ---------------------------------------------------------------- 复用主脚本
# ai_news.py 与本文件同目录。能导入就用它的源表 / 抓取管道 / 输出逻辑，
# 保证两边口径一致；导入失败（文件被改坏、被删）时退回到本文件内置的精简管线。
try:
    sys.path.insert(0, str(BASE_DIR))
    import ai_news as core  # noqa: E402
    HAS_CORE = True
    CORE_ERROR = ""
except Exception as exc:  # noqa: BLE001
    core = None
    HAS_CORE = False
    CORE_ERROR = f"{type(exc).__name__}: {exc}"

# 精简管线用的源：全部是 AI 垂直源，不需要关键词过滤
EMBEDDED_FEEDS = [
    {"name": "量子位", "url": "https://www.qbitai.com/feed", "category": "model", "max": 20},
    {"name": "InfoQ 中文", "url": "https://www.infoq.cn/feed/ai", "category": "agent", "max": 16},
    {"name": "MarkTechPost", "url": "https://www.marktechpost.com/feed/", "category": "model", "max": 10},
    {"name": "TechCrunch AI", "url": "https://techcrunch.com/category/artificial-intelligence/feed/", "category": "industry", "max": 12},
    {"name": "The Verge AI", "url": "https://www.theverge.com/rss/ai-artificial-intelligence/index.xml", "category": "industry", "max": 12},
    {"name": "OpenAI News", "url": "https://openai.com/news/rss.xml", "category": "model", "max": 8},
    {"name": "Google AI Blog", "url": "https://blog.google/technology/ai/rss/", "category": "model", "max": 8},
    {"name": "arXiv cs.AI", "url": "https://rss.arxiv.org/rss/cs.AI", "category": "paper", "max": 20},
]


# ---------------------------------------------------------------- 基础工具
CN_RE = re.compile(r"[\u4e00-\u9fff]")


def now_local() -> datetime:
    return datetime.now().astimezone()


def today_str() -> str:
    return now_local().strftime("%Y-%m-%d")


def info(msg: str) -> None:
    line = f"[{now_local().strftime('%H:%M:%S')}] {msg}"
    print(line)
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        with (LOG_DIR / f"{today_str()}.log").open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except Exception:  # noqa: BLE001
        pass


def has_cn(text: str) -> bool:
    return bool(CN_RE.search(text or ""))


def load_config() -> dict:
    cfg = dict(DEFAULT_CONFIG)
    if CONFIG_PATH.exists():
        try:
            cfg.update(json.loads(CONFIG_PATH.read_text(encoding="utf-8")))
        except Exception as exc:  # noqa: BLE001
            print(f"⚠ config.json 读取失败，使用默认配置：{exc}")
    if not isinstance(cfg.get("llm"), dict):
        cfg["llm"] = dict(DEFAULT_CONFIG["llm"])
    return cfg


def task_prefix(cfg: dict | None = None) -> str:
    cfg = cfg if cfg is not None else load_config()
    raw = str(cfg.get("task_prefix") or TASK_PREFIX_DEFAULT)
    cleaned = re.sub(r'["\'\\\\/:*?<>|]', "", raw).strip()
    return cleaned or TASK_PREFIX_DEFAULT


def local_task_name(cfg: dict | None = None) -> str:
    return f"{task_prefix(cfg)}-本地兜底"


def weekly_task_name(cfg: dict | None = None) -> str:
    return f"{task_prefix(cfg)}-周报"


def load_provider() -> dict:
    """可选的外部写稿层绑定（如 providers/doubao.json）；默认没有，纯本地。"""
    if not PROVIDER_DIR.is_dir():
        return {}
    for path in sorted(PROVIDER_DIR.glob("*.json")):
        if path.name.endswith(".example.json"):
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            continue
        if isinstance(data, dict) and data.get("writer"):
            data["_file"] = str(path)
            return data
    return {}


def normalize_hhmm(value: str) -> str:
    m = re.fullmatch(r"(\d{1,2})[:：](\d{1,2})", (value or "").strip())
    if not m:
        raise ValueError(f"时间格式应为 HH:MM，收到：{value}")
    h, mi = int(m.group(1)), int(m.group(2))
    if not (0 <= h <= 23 and 0 <= mi <= 59):
        raise ValueError(f"时间超出范围：{value}")
    return f"{h:02d}:{mi:02d}"


def shift_minutes(hhmm: str, delta: int) -> str:
    base = datetime(2000, 1, 1, int(hhmm[:2]), int(hhmm[3:])) + timedelta(minutes=delta)
    return base.strftime("%H:%M")


def save_config_keys(updates: dict) -> None:
    """只改指定字段，保留 config.json 里其他内容（避免抹掉 ai_news.py 的时间配置）。"""
    cfg = {}
    if CONFIG_PATH.exists():
        try:
            cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            cfg = {}
    cfg.update(updates)
    CONFIG_PATH.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


# ---------------------------------------------------------------- 精简抓取管线
def strip_html(text: str) -> str:
    text = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", text or "")
    text = re.sub(r"(?s)<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", html.unescape(text)).strip()


def node_text(el) -> str:
    return "" if el is None else strip_html("".join(el.itertext()))


def find_child(el, *names):
    if el is None:
        return None
    wanted = {n.lower() for n in names}
    for child in el:
        if child.tag.split("}")[-1].lower() in wanted:
            return child
    return None


def parse_date(raw: str):
    raw = (raw or "").strip()
    if not raw:
        return None
    try:
        dt = parsedate_to_datetime(raw)
        return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)
    except Exception:  # noqa: BLE001
        pass
    for fmt in ("%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%dT%H:%M:%S",
                "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            dt = datetime.strptime(raw.replace("Z", "+0000") if fmt.endswith("%z") else raw, fmt)
            return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)
        except Exception:  # noqa: BLE001
            continue
    return None


def sanitize_xml(payload: bytes) -> bytes:
    text = payload.decode("utf-8", errors="replace").lstrip("\ufeff")
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", text)
    text = re.sub(r"&(?!(amp|lt|gt|quot|apos|#\d+|#x[0-9a-fA-F]+);)", "&amp;", text)
    return text.encode("utf-8")


def http_get(url: str, timeout: int = 20) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Encoding": "identity"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def clean_summary(text: str, source: str) -> str:
    text = strip_html(text)
    text = re.sub(r"^\s*arXiv:\d+\.\d+v?\d*\s*Announce Type:\s*\w+\s*Abstract:\s*", "", text, flags=re.I)
    text = re.sub(r"^(点击查看原文|阅读原文|查看全文)[>》\s]*", "", text)
    if source.startswith("Hacker News"):
        pts = re.search(r"Points:\s*(\d+)", text)
        cmt = re.search(r"#\s*Comments:\s*(\d+)", text)
        parts = []
        if pts:
            parts.append(f"{pts.group(1)} 分")
        if cmt:
            parts.append(f"{cmt.group(1)} 条评论")
        return "HN 讨论热度：" + " · ".join(parts) if parts else ""
    return text


def parse_feed(payload: bytes):
    root = ET.fromstring(sanitize_xml(payload))
    out = []
    for node in root.iter():
        if node.tag.split("}")[-1].lower() not in ("item", "entry"):
            continue
        title = node_text(find_child(node, "title")).strip()
        link = ""
        for child in node:
            if child.tag.split("}")[-1].lower() == "link":
                link = (child.get("href") or node_text(child) or "").strip()
                if link:
                    break
        summary = node_text(find_child(node, "description", "summary", "content"))
        published = parse_date(node_text(find_child(node, "pubdate", "published", "updated", "date")))
        if title and link:
            out.append((title, link, summary, published))
    return out


def simple_classify(title: str, default: str) -> str:
    low = (title or "").lower()
    if re.search(r"arxiv|论文|paper|研究|benchmark|sota", low):
        return "paper"
    if re.search(r"融资|估值|收购|并购|财报|营收|上市|监管|政策|起诉|诉讼|裁员|芯片|算力", title or ""):
        return "industry"
    if re.search(r"agent|智能体|rag|检索增强|mcp|langgraph|编排|工具调用", low):
        return "agent"
    return default


def embedded_grab(feed: dict, hours: int):
    cutoff = datetime.now(timezone.utc) - timedelta(hours=hours)
    last_err = None
    for attempt in range(2):
        try:
            entries = parse_feed(http_get(feed["url"]))
            break
        except Exception as exc:  # noqa: BLE001
            last_err = f"{type(exc).__name__}: {exc}"
            if attempt == 0:
                time.sleep(1.5)
    else:
        return [], last_err
    items = []
    for title, link, summary, published in entries:
        if len(items) >= feed["max"]:
            break
        if published and published < cutoff:
            continue
        items.append({
            "title": title.strip(),
            "link": link.strip(),
            "summary": clean_summary(summary, feed["name"])[:400],
            "published": published.isoformat() if published else None,
            "source": feed["name"],
            "category": simple_classify(title, feed["category"]),
        })
    return items, None


def embedded_collect(hours: int, workers: int = 6):
    results, errors = [], []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(embedded_grab, feed, hours): feed for feed in EMBEDDED_FEEDS}
        for future, feed in futures.items():
            items, err = future.result()
            results.extend(items)
            if err:
                errors.append({"source": feed["name"], "url": feed["url"], "error": err})
    return results, errors


def title_key(title: str) -> str:
    return re.sub(r"[\W_]+", "", (title or "").lower())[:80]


def dedupe(items: list[dict]) -> list[dict]:
    seen_t, seen_l, kept = set(), set(), []
    for item in items:
        key, link = title_key(item["title"]), item["link"].split("?")[0].rstrip("/")
        if (key and key in seen_t) or (link and link in seen_l):
            continue
        seen_t.add(key)
        seen_l.add(link)
        kept.append(item)
    return kept


def write_raw(items: list[dict], errors: list[dict], hours: int, day: str) -> None:
    DAILY_DIR.mkdir(parents=True, exist_ok=True)
    lines = [
        f"# AI 资讯原始清单 · {day}", "",
        f"> 抓取时间 {now_local().strftime('%Y-%m-%d %H:%M')} ｜ 时间窗口最近 {hours} 小时 ｜ "
        f"源 {len(EMBEDDED_FEEDS)} 个 ｜ 去重后 {len(items)} 条 ｜ 本地兜底管线", "",
    ]
    for cat in CATEGORY_ORDER:
        group = [i for i in items if i["category"] == cat]
        lines += [f"## {CATEGORIES[cat]}（{len(group)}）", ""]
        if not group:
            lines += ["（本窗口暂无新条目）", ""]
            continue
        for item in group:
            when = item["published"][:16].replace("T", " ") if item["published"] else "时间未知"
            lines.append(f"- [{item['title']}]({item['link']}) — {item['source']} · {when}")
            if item["summary"]:
                lines.append(f"  {item['summary'][:240]}")
        lines.append("")
    if errors:
        lines += ["## 抓取失败", ""] + [f"- {e['source']}：{e['error'][:160]}" for e in errors] + [""]
    (DAILY_DIR / f"{day}.raw.md").write_text("\n".join(lines), encoding="utf-8")


def fetch_now(hours: int, day: str, workers: int = 8) -> dict:
    """抓取并落盘，返回与 ai_news 一致结构的 payload。"""
    cross = 0
    if HAS_CORE:
        info(f"抓取 {len(core.FEEDS)} 个源（最近 {hours} 小时，主脚本管线）")
        items, errors = core.collect(hours, workers)
        items = core.dedupe(items)
        # 和主脚本一致：窗口内已在前几天收录过的条目不再重复进清单
        items, cross = core.drop_seen(items, int(load_config().get("dedupe_days", 2)))
    else:
        info(f"抓取 {len(EMBEDDED_FEEDS)} 个源（最近 {hours} 小时，内置精简管线）")
        items, errors = embedded_collect(hours, workers)
        items = dedupe(items)

    items.sort(key=lambda i: i.get("published") or "", reverse=True)
    items.sort(key=lambda i: CATEGORY_ORDER.index(i["category"]) if i["category"] in CATEGORY_ORDER else 9)

    payload = {
        "date": day,
        "generated_at": now_local().isoformat(timespec="seconds"),
        "window_hours": hours,
        "feed_count": len(core.FEEDS) if HAS_CORE else len(EMBEDDED_FEEDS),
        "item_count": len(items),
        "counts_by_category": {c: sum(1 for i in items if i["category"] == c) for c in CATEGORY_ORDER},
        "errors": errors,
        "items": items,
        "pipeline": "ai_news" if HAS_CORE else "embedded",
    }
    if cross:
        payload["cross_day_dedup"] = cross
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    (DATA_DIR / f"{day}.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    if HAS_CORE:
        core.update_index(day, len(items), payload["counts_by_category"])
    else:
        write_raw(items, errors, hours, day)
    info(f"去重后 {len(items)} 条，失败 {len(errors)} 个源")
    for err in errors:
        info(f"  失败源：{err['source']} — {err['error'][:120]}")
    return payload


# ---------------------------------------------------------------- 排序与摘句
SOURCE_WEIGHT = {
    "量子位": 12, "InfoQ 中文": 12, "36氪": 9, "IT之家": 9, "雷锋网": 9, "钛媒体": 7,
    "OpenAI News": 11, "Google AI Blog": 11, "TechCrunch AI": 10, "MarkTechPost": 9,
    "arXiv cs.AI": 11, "arXiv cs.LG": 9, "Simon Willison": 9, "Latent Space": 8,
    "The Verge AI": 8, "Ars Technica AI": 7, "MIT Tech Review": 8, "Hacker News (AI)": 5,
}

HOT_WORDS = {
    "开源": 14, "open-source": 12, "发布": 9, "上线": 7, "推出": 7,
    "融资": 13, "估值": 11, "收购": 11, "并购": 9,
    "监管": 11, "起诉": 13, "诉讼": 10, "漏洞": 11, "攻击": 10,
    "agent": 8, "智能体": 8, "rag": 10, "mcp": 10, "检索增强": 10, "编排": 7,
    "基准": 7, "评测": 7, "benchmark": 7, "sota": 8, "arxiv": 6, "论文": 6,
    "芯片": 8, "算力": 8, "推理": 6, "多模态": 7, "本地部署": 8,
}

TOPIC_TAGS = [
    ("open-source", "开源"), ("open source", "开源"), ("release", "发布"), ("launch", "发布"),
    ("raises", "融资"), ("funding", "融资"), ("valuation", "估值"), ("acquisition", "收购"),
    ("lawsuit", "诉讼"), ("regulat", "监管"), ("benchmark", "基准"), ("eval", "评测"),
    ("agent", "Agent"), ("rag", "RAG"), ("mcp", "MCP"), ("retrieval", "检索"),
    ("security", "安全"), ("attack", "安全"), ("chip", "芯片"), ("gpu", "算力"),
    ("paper", "论文"), ("model", "模型"), ("inference", "推理"),
]

WHY_RULES = [
    (("开源", "open-source", "open source", "开放权重"),
     "开源/开放权重意味着能自己部署、本地评测，比只看发布说明更有参考价值"),
    (("mcp",), "MCP 正从协议标准变成准入层，做 Agent 集成的人要提前排期"),
    (("融资", "估值", "raises", "funding"), "资本流向反映赛道热度，可对照自己在做的方向"),
    (("arxiv", "论文", "paper"), "论文的工程价值往往在复盘时才显现，建议先存链接"),
    (("攻击", "漏洞", "security", "attack"), "Agent 供应链是新攻击面，值得回头看自己的配置读取路径"),
    (("监管", "起诉", "诉讼", "lawsuit"), "监管从讨论进入实操，会直接影响可用的模型与数据"),
    (("基准", "评测", "benchmark", "eval"), "基准变化会改变模型选型结论"),
    (("芯片", "算力", "gpu", "chip"), "算力供给直接影响推理成本与部署方案"),
]


def hit(text: str, keys) -> bool:
    """关键词命中：CJK 直接子串，拉丁词加词边界（避免 fragments 命中 rag）。"""
    for key in keys:
        if key.isascii():
            if re.search(r"\b" + re.escape(key) + r"\b", text):
                return True
        elif key in text:
            return True
    return False


def score_item(item: dict) -> float:
    score = 40.0
    published = item.get("published")
    if published:
        try:
            age = (datetime.now(timezone.utc) - datetime.fromisoformat(published)).total_seconds() / 3600
            score -= min(40.0, age)
        except Exception:  # noqa: BLE001
            pass
    score += SOURCE_WEIGHT.get(item.get("source", ""), 8)
    text = f"{item.get('title', '')} {item.get('summary', '')}".lower()
    score += min(25, sum(w for k, w in HOT_WORDS.items() if hit(text, [k])))
    score += 4 if item.get("summary") else -6
    if len(item.get("title", "")) < 6:
        score -= 10
    return score


VERSION_ONLY = re.compile(r"^[A-Za-z0-9_.\-]+\s+v?\d+\.\d+[A-Za-z0-9.]*$")


def pick(items: list[dict], limit: int, per_source: int = 2) -> list[dict]:
    ranked = sorted(items, key=score_item, reverse=True)
    chosen, used = [], {}
    for item in ranked:
        title = item.get("title", "").strip()
        # 版本号发布（如 "xxx 0.1a0"）几乎没有信息量，跳过
        if VERSION_ONLY.match(title) or (len(title) < 30 and re.search(r"\b\d+\.\d+[ab]?\d*\b", title)):
            continue
        src = item.get("source", "")
        if used.get(src, 0) >= per_source:
            continue
        used[src] = used.get(src, 0) + 1
        chosen.append(item)
        if len(chosen) >= limit:
            break
    return chosen


SENT_END_CN = "。！？!?"
SENT_END_ALL = "。！？!?."

# 中文媒体摘要里的固定噪音：署名、站点标签、"XX 12 月 16 日消息"
SCRUB_RULES = [
    (r"(作者|撰文|文)\s*[丨|｜|]\s*[^。！？]{0,30}?(编辑|责编|校对)\s*[丨|｜|]\s*[^。！？]{0,20}", " "),
    (r"^(IT之家|快科技|新浪科技|36氪|量子位|雷锋网|钛媒体|爱范儿)\s*\d{1,2}\s*月\s*\d{1,2}\s*日(消息|报道|讯)[，,]?\s*", ""),
    (r"^【[^】]{1,12}】\s*", ""),
    (r"\s*【[^】]{1,12}】\s*", " "),
    (r"^(硬氪|智东西)(独家)?[丨|｜]\s*", ""),
]


def scrub_text(text: str) -> str:
    text = (text or "").strip()
    for pattern, repl in SCRUB_RULES:
        text = re.sub(pattern, repl, text)
    text = re.sub(r"([。！？])\s*[。！？]+", r"\1", text)
    return re.sub(r"\s{2,}", " ", text).strip()


def first_sentences(text: str, limit: int = 110, cn: bool = True) -> str:
    text = scrub_text(text)
    if not text:
        return ""
    enders = SENT_END_CN if cn else SENT_END_ALL
    out = ""
    for ch in text:
        out += ch
        if ch in enders and len(out) >= 40:
            break
    if len(out) > limit:
        out = out[:limit].rstrip("，,、；;  ") + "…"
    return out


def topic_tags(item: dict) -> str:
    text = f"{item.get('title', '')} {item.get('summary', '')}".lower()
    tags = []
    for key, tag in TOPIC_TAGS:
        if tag not in tags and hit(text, [key]):
            tags.append(tag)
        if len(tags) >= 2:
            break
    return " / ".join(tags)


def render_item(item: dict, brief_limit: int | None = None) -> str:
    title = item["title"].strip()
    cn = has_cn(title) or has_cn(item.get("summary", ""))
    limit = brief_limit or (120 if cn else 170)
    brief = first_sentences(item.get("summary", ""), limit, cn=cn)
    head = f"- **{title}**"
    tags = topic_tags(item)
    if not brief:
        brief = "原文未提供摘要，点链接看正文"
        if tags:
            head += f"（{tags}）"
    elif not cn and tags:
        head += f"（{tags}）"
    return f"{head} — {brief} — （{item['source']}，{item['link']}）"


def why_note(item: dict) -> str | None:
    text = f"{item.get('title', '')} {item.get('summary', '')}".lower()
    if item.get("category") == "paper" or item.get("source", "").startswith("arXiv"):
        return "论文的工程价值往往在复盘时才显现，建议先存链接、做方案时再翻"
    for keys, reason in WHY_RULES:
        if hit(text, keys):
            return reason
    return None


# ---------------------------------------------------------------- 写日报
def pick_overview(items: list[dict]) -> list[dict]:
    """速览：每个方向挑 1 条最强的，且跨条目不重复来源；这些条目在分类正文里不再重复出现。"""
    chosen, links, sources = [], set(), set()
    for cat in CATEGORY_ORDER:
        group = [i for i in items if i["category"] == cat]
        if not group:
            continue
        cn = [i for i in group if has_cn(i.get("title", ""))]
        for cand in pick(cn or group, 3, per_source=1):
            if cand["link"] in links or cand.get("source") in sources:
                continue
            chosen.append(cand)
            links.add(cand["link"])
            sources.add(cand.get("source"))
            break
    if len(chosen) < 5:
        for cand in pick(items, 12, per_source=1):
            if cand["link"] in links:
                continue
            chosen.append(cand)
            links.add(cand["link"])
            if len(chosen) >= 5:
                break
    return chosen[:5]


def build_report(payload: dict, day: str, backfill_note: str | None = None) -> str:
    items = payload["items"]
    errors = payload.get("errors", [])
    hours = payload.get("window_hours", 24)

    # 速览走"每个方向一条"，分类正文会剔除这些条目，避免同一段话读两遍
    overview = pick_overview(items)
    in_overview = {i["link"] for i in overview}
    head_lines = [f"> ⚙️ **{MARKER}**：由 `ai_daily_local.py` 规则引擎在本机离线生成，未经大模型挑选与翻译。"]
    if backfill_note:
        head_lines.insert(0, f"> 🔁 {backfill_note}")
    head_lines.append(
        f"> 抓取时间 {payload.get('generated_at', '')[:16].replace('T', ' ') or now_local().strftime('%Y-%m-%d %H:%M')}"
        f" ｜ 时间窗口最近 {hours} 小时 ｜ 源 {payload.get('feed_count', 0)} 个 ｜ 去重后 {len(items)} 条")
    lines = [f"# AI 日报 · {day}", ""] + head_lines + [
        "",
        "## 今日速览",
        "",
    ]
    if not overview:
        lines += ["（本窗口暂无有效条目）", ""]
    for idx, item in enumerate(overview):
        lines.append(render_item(item, brief_limit=85))
        if idx == 0:
            note = why_note(item)
            if note:
                lines.append(f"  - 为什么值得关注：{note}")
    lines.append("")

    for cat in CATEGORY_ORDER:
        group = [i for i in items if i["category"] == cat and i["link"] not in in_overview]
        lines += [f"## {CATEGORIES[cat]}", ""]
        if not group:
            lines += ["（本窗口暂无新条目）", ""]
            continue
        chosen = pick(group, 6, per_source=4 if cat == "paper" else 2)
        for idx, item in enumerate(chosen):
            lines.append(render_item(item))
            if idx == 0:
                note = why_note(item)
                if note:
                    lines.append(f"  - 为什么值得关注：{note}")
        lines.append("")

    failed = "、".join(f"{e['source']}（{failure_hint(e.get('error', ''))}）" for e in errors)
    stat = (f"来源 {payload.get('feed_count', 0)} 个 · 原始条目 {len(items)} 条 · "
            f"失败源 {len(errors)} 个")
    lines += ["---", "", stat + (f"（{failed}）" if failed else ""), ""]
    return "\n".join(lines)


def failure_hint(err: str) -> str:
    err = err or ""
    m = re.search(r"\b(4\d{2}|5\d{2})\b", err)
    if m:
        return f"HTTP {m.group(1)}"
    if re.search(r"time[sd]?\s?out|timeout", err, re.I):
        return "超时"
    return "抓取失败"


def set_index_row(day: str, payload: dict) -> None:
    index_path = DAILY_DIR / "index.md"
    header = ["| 日期 | 条目 | 模型产品 | Agent/RAG | 论文 | 行业 | 文件 |",
              "| --- | --- | --- | --- | --- | --- | --- |"]
    rows: dict[str, str] = {}
    if index_path.exists():
        for line in index_path.read_text(encoding="utf-8").splitlines():
            m = re.match(r"^\|\s*(\d{4}-\d{2}-\d{2})\s*\|", line)
            if m:
                rows[m.group(1)] = line
    counts = payload.get("counts_by_category", {})
    rows[day] = (f"| {day} | {payload.get('item_count', 0)} | {counts.get('model', 0)} | "
                 f"{counts.get('agent', 0)} | {counts.get('paper', 0)} | "
                 f"{counts.get('industry', 0)} | [日报]({day}.md) · [原始清单]({day}.raw.md) |")
    DAILY_DIR.mkdir(parents=True, exist_ok=True)
    index_path.write_text("\n".join(["# AI 资讯归档索引", ""] + header +
                                    [rows[d] for d in sorted(rows, reverse=True)] + [""]),
                          encoding="utf-8")


def looks_like_doubao_report(path: Path) -> bool:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        return False
    return MARKER not in text and text.count("- **") >= 8


def backfill_reports(days: int = 2, force: bool = False) -> list[dict]:
    """补齐最近几天缺失的日报。只用当天已存档的数据；没有存档就如实跳过，不编造。"""
    results: list[dict] = []
    if days <= 0:
        return results
    today = now_local().date()
    for back in range(1, days + 1):
        day = (today - timedelta(days=back)).isoformat()
        md = DAILY_DIR / f"{day}.md"
        if md.exists() and not force:
            results.append({"day": day, "action": "skip", "reason": "已有日报"})
            continue
        payload = load_day_payload(day)
        count = int((payload or {}).get("item_count", 0) or 0)
        if not payload or count < 5:
            results.append({"day": day, "action": "skip", "reason": "当天没有存档数据，RSS 补不回来"})
            continue
        note = (f"补跑：{day} 当天的日报没有生成，这里用当天 {count} 条存档"
                f"（抓取于 {str(payload.get('generated_at', ''))[:16].replace('T', ' ') or '未知时间'}）补出。")
        md.write_text(build_report(payload, day, backfill_note=note), encoding="utf-8")
        set_index_row(day, payload)
        results.append({"day": day, "action": "created", "items": count})
    return results


# ---------------------------------------------------------------- 周报
THEMES = [
    ("开源模型", ["开源", "open-source", "open source", "开放权重", "open weight"]),
    ("Agent 与编排", ["agent", "智能体", "编排", "orchestrat", "workflow", "工作流"]),
    ("RAG 与检索", ["rag", "检索增强", "检索", "retrieval", "embedding", "向量"]),
    ("MCP 与工具调用", ["mcp", "工具调用", "function calling", "tool use", "tool-use"]),
    ("评测与基准", ["评测", "基准", "benchmark", "eval", "sota"]),
    ("融资与估值", ["融资", "估值", "领投", "raises", "funding", "valuation", "ipo"]),
    ("监管与合规", ["监管", "合规", "起诉", "诉讼", "政策", "lawsuit", "regulat"]),
    ("芯片与算力", ["芯片", "算力", "gpu", "chip", "nvidia", "英伟达", "昇腾"]),
    ("多模态与生成", ["多模态", "视频生成", "文生图", "文生视频", "multimodal", "diffusion"]),
    ("机器人与具身", ["机器人", "具身", "robot", "embodied"]),
    ("推理与部署", ["推理优化", "部署", "推理", "inference", "token/s"]),
    ("安全与对齐", ["安全", "对齐", "越狱", "alignment", "safety", "攻击", "漏洞"]),
]

WEEKDAY_ALIASES = {
    "monday": "Monday", "周一": "Monday", "星期一": "Monday", "礼拜一": "Monday",
    "tuesday": "Tuesday", "周二": "Tuesday", "星期二": "Tuesday",
    "wednesday": "Wednesday", "周三": "Wednesday", "星期三": "Wednesday",
    "thursday": "Thursday", "周四": "Thursday", "星期四": "Thursday",
    "friday": "Friday", "周五": "Friday", "星期五": "Friday",
    "saturday": "Saturday", "周六": "Saturday", "星期六": "Saturday",
    "sunday": "Sunday", "周日": "Sunday", "周天": "Sunday", "星期日": "Sunday",
    "星期天": "Sunday", "星期七": "Sunday",
}
WEEKDAY_CN = {"Monday": "周一", "Tuesday": "周二", "Wednesday": "周三", "Thursday": "周四",
              "Friday": "周五", "Saturday": "周六", "Sunday": "周日"}


def normalize_weekday(value: str) -> str:
    key = (value or "").strip().lower()
    if key in WEEKDAY_ALIASES:
        return WEEKDAY_ALIASES[key]
    raise ValueError(f"星期写法无法识别：{value}（可用 周日/星期天/Sunday）")


def week_range(day_str: str, offset: int = 0) -> tuple[Any, Any]:
    d = datetime.strptime(day_str, "%Y-%m-%d").date()
    monday = d - timedelta(days=d.isoweekday() - 1) + timedelta(weeks=offset)
    return monday, monday + timedelta(days=6)


def load_day_payload(day_iso: str) -> dict | None:
    path = DATA_DIR / f"{day_iso}.json"
    if not path.exists():
        return None
    try:
        return normalize_payload(json.loads(path.read_text(encoding="utf-8")))
    except Exception:  # noqa: BLE001
        return None


def collect_week(start, end) -> dict:
    rows, days_data, missing, err_count = [], [], [], {}
    total_raw = 0
    cursor = start
    while cursor <= end:
        iso = cursor.isoformat()
        payload = load_day_payload(iso)
        if payload is None:
            missing.append(iso)
        else:
            days_data.append((iso, payload))
            total_raw += int(payload.get("item_count", 0) or 0)
            for err in payload.get("errors", []):
                err_count[err.get("source", "?")] = err_count.get(err.get("source", "?"), 0) + 1
            for item in payload.get("items", []):
                rows.append({**item, "date": iso})
        cursor += timedelta(days=1)

    merged: dict[str, dict] = {}
    for row in rows:
        key = (row.get("link") or "").split("?")[0].rstrip("/") or title_key(row.get("title", ""))
        score = score_item(row)
        cur = merged.get(key)
        if cur is None:
            merged[key] = {**row, "dates": [row["date"]], "best": score}
        else:
            cur["dates"].append(row["date"])
            cur["best"] = max(cur["best"], score)

    for item in merged.values():
        item["dates"] = sorted(set(item["dates"]))
        item["wscore"] = item["best"] + 6 * (len(item["dates"]) - 1)

    items = sorted(merged.values(), key=lambda i: i["wscore"], reverse=True)
    return {"items": items, "days_data": days_data, "missing": missing,
            "errors": err_count, "total_raw": total_raw}


def shorten(text: str, limit: int) -> str:
    text = (text or "").strip()
    return text if len(text) <= limit else text[:limit].rstrip("，,、；; ") + "…"


def week_topic_counts(items: list[dict]) -> list[tuple[str, list[dict]]]:
    out = []
    for label, keys in THEMES:
        hits = [i for i in items
                if hit(f"{i.get('title', '')} {i.get('summary', '')}".lower(), keys)]
        if hits:
            out.append((label, hits))
    out.sort(key=lambda pair: len(pair[1]), reverse=True)
    return out


def week_id_for(day_str: str, offset: int = 0) -> tuple[str, str, Path]:
    """给定基准日与周偏移，返回 (周编号, 区间文字, 目标文件路径)。"""
    start, end = week_range(day_str, offset)
    year, wn, _ = start.isocalendar()
    week_id = f"{year}-W{wn:02d}"
    return week_id, f"{start.isoformat()} ~ {end.isoformat()}", WEEKLY_DIR / f"{week_id}.md"


def build_weekly(day_str: str, offset: int = 0, force: bool = False) -> tuple[str, Path, dict]:
    start, end = week_range(day_str, offset)
    year, wn, _ = start.isocalendar()
    week_id = f"{year}-W{wn:02d}"
    out_path = WEEKLY_DIR / f"{week_id}.md"
    # 只补不覆盖：已有该周周报时跳过；但空壳（没条目）视为占位，允许重写
    if out_path.exists() and not force:
        try:
            existing = out_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            existing = ""
        if existing.count("- **") >= 3:
            return week_id, out_path, {"skipped": True, "items": 0, "raw": 0, "days": 0, "missing": 0}

    week = collect_week(start, end)
    items = week["items"]
    days_data = week["days_data"]
    missing = week["missing"]
    prev_start, prev_end = week_range(day_str, offset - 1)
    prev = collect_week(prev_start, prev_end)
    prev_count = len(prev["items"])

    span = f"{start.isoformat()} ~ {end.isoformat()}"
    cover_days = len(days_data)

    lines = [
        f"# AI 周报 · {span}",
        "",
        f"> 本周第 {wn} 周 ｜ 数据来自本地 7 天存档：{cover_days}/7 天有数据 ｜ "
        f"原始条目 {week['total_raw']} 条 ｜ 去重后 {len(items)} 条 ｜ 生成 {now_local().strftime('%Y-%m-%d %H:%M')}",
    ]
    if missing:
        lines.append(f"> 缺数据日期：{'、'.join(m[5:] for m in missing)}（当天没开机或没抓取，非抓取失败）")
    lines.append("")

    # 本周概况
    cat_counts = {c: sum(1 for i in items if i.get("category") == c) for c in CATEGORY_ORDER}
    dist = " / ".join(f"{CATEGORIES[c]} {cat_counts[c]}" for c in CATEGORY_ORDER)
    avg = round(len(items) / cover_days, 1) if cover_days else 0
    lines += ["## 本周概况", ""]
    lines.append(f"- 覆盖 {cover_days} 天，去重后 {len(items)} 条，日均 {avg} 条；{dist}")
    if prev_count:
        delta = len(items) - prev_count
        pct = f"{delta / prev_count * 100:+.0f}%" if prev_count else "—"
        lines.append(f"- 与上周（{prev_count} 条）相比 {delta:+d} 条（{pct}）")
    if week["errors"]:
        top_err = sorted(week["errors"].items(), key=lambda kv: kv[1], reverse=True)
        lines.append("- 抓取失败：" + "、".join(f"{k} {v} 次" for k, v in top_err[:4]))
    lines.append("")

    # 本周主线
    topics = week_topic_counts(items)
    lines += ["## 本周主线", ""]
    if topics:
        used_links: set[str] = set()
        for label, hits in topics[:3]:
            picks = []
            for h in hits:
                link = h.get("link", "")
                if link in used_links:
                    continue
                picks.append(h)
                used_links.add(link)
                if len(picks) >= 2:
                    break
            if not picks:
                continue
            titles = "；".join(shorten(h.get("title", ""), 30) for h in picks)
            lines.append(f"- **{label}**（{len(hits)} 条）：{titles}")
    else:
        lines.append("（本周无足够条目归纳主线）")
    lines.append("")

    # 重点条目
    lines += ["## 本周重点（Top 10）", ""]
    if items:
        chosen, used = [], {}
        for item in items:
            src = item.get("source", "")
            if used.get(src, 0) >= 3:
                continue
            used[src] = used.get(src, 0) + 1
            chosen.append(item)
            if len(chosen) >= 10:
                break
        for idx, item in enumerate(chosen):
            when = item["dates"][0][5:]
            cn = has_cn(item.get("title", ""))
            brief = first_sentences(item.get("summary", ""), 100, cn=cn) or "原文未提供摘要，点链接看正文"
            lines.append(f"- **{item['title'].strip()}** — {brief} — "
                         f"（{item['source']} · {when}，{item['link']}）")
            if idx == 0:
                note = why_note(item)
                if note:
                    lines.append(f"  - 为什么值得关注：{note}")
    else:
        lines.append("（本周没有可用条目）")
    lines.append("")

    # 高频主题
    lines += ["## 高频主题", ""]
    if topics:
        lines.append(" · ".join(f"{label} {len(hits)}" for label, hits in topics[:10]))
    else:
        lines.append("（暂无）")
    lines.append("")

    # 每日概览
    lines += ["## 每日概览", ""]
    if days_data:
        for iso, payload in days_data:
            day_items = payload.get("items", [])
            best = pick([i for i in day_items], 1, per_source=1) if day_items else []
            lead = best[0]["title"].strip() if best else "—"
            lead_link = f"（[链接]({best[0]['link']})）" if best else ""
            weekday = WEEKDAY_CN.get(
                ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"][
                    datetime.strptime(iso, "%Y-%m-%d").weekday()], "")
            lines.append(f"- **{iso[5:]}（{weekday}）** {len(day_items)} 条 — 最值得看：{lead}{lead_link}")
    else:
        lines.append("（本周没有存档数据）")
    lines.append(f"- 无数据：{'、'.join(m[5:] for m in missing)}" if missing else "")
    lines.append("")

    # 论文精选
    papers = [i for i in items if i.get("category") == "paper"]
    lines += ["## 论文精选", ""]
    if papers:
        for item in papers[:5]:
            lines.append(render_item(item, brief_limit=110))
    else:
        lines.append("（本周没有抓到论文条目）")
    lines.append("")

    lines += ["---", "",
              f"数据来源 {cover_days} 天本地存档 · 原始 {week['total_raw']} 条 · "
              f"去重 {len(items)} 条 · 失败源 {len(week['errors'])} 个", ""]

    WEEKLY_DIR.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(lines), encoding="utf-8")
    set_weekly_index(week_id, span, items, cat_counts)
    return week_id, out_path, {"items": len(items), "raw": week["total_raw"],
                              "days": cover_days, "missing": len(missing)}


def set_weekly_index(week_id: str, span: str, items: list[dict], cat_counts: dict) -> None:
    index_path = WEEKLY_DIR / "index.md"
    header = ["| 周 | 区间 | 条目 | 模型产品 | Agent/RAG | 论文 | 行业 | 文件 |",
              "| --- | --- | --- | --- | --- | --- | --- | --- |"]
    rows: dict[str, str] = {}
    if index_path.exists():
        for line in index_path.read_text(encoding="utf-8").splitlines():
            m = re.match(r"^\|\s*(\d{4}-W\d{2})\s*\|", line)
            if m:
                rows[m.group(1)] = line
    rows[week_id] = (f"| {week_id} | {span} | {len(items)} | {cat_counts.get('model', 0)} | "
                     f"{cat_counts.get('agent', 0)} | {cat_counts.get('paper', 0)} | "
                     f"{cat_counts.get('industry', 0)} | [周报]({week_id}.md) |")
    index_path.write_text("\n".join(["# AI 周报归档索引", ""] + header +
                                    [rows[k] for k in sorted(rows, reverse=True)] + [""]),
                          encoding="utf-8")


# ---------------------------------------------------------------- 可选：本地模型
def ollama_models(timeout: float = 2.0) -> list[str]:
    try:
        with urllib.request.urlopen("http://127.0.0.1:11434/api/tags", timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return [m.get("name") for m in data.get("models", []) if m.get("name")]
    except Exception:  # noqa: BLE001
        return []


OLLAMA_PROMPT = """你是 AI 资讯编辑。下面是今天抓到的条目，编号、来源、标题、摘要、链接。
请写一份简体中文日报，结构固定：
# AI 日报 · {day}
## 今日速览（3-5 条，每条一句话 + 链接）
## 模型与产品发布
## Agent 与 RAG 实践
## 论文与研究
## 行业与公司动态
每类挑 3-6 条，单条格式：- **中文标题** — 1-2 句中文要点 — （来源，链接）
英文标题请译成中文并保留原文标题。
硬性要求：链接只能原样复制下面给出的链接，禁止编造或修改；信息不足时宁可少写。
面向读者：AI 应用开发工程师（关注 RAG、Agent 编排、模型能力与工程落地）。

条目：
{items}
"""


def ollama_report(payload: dict, day: str, model: str) -> str | None:
    items = sorted(payload["items"], key=score_item, reverse=True)[:70]
    allow = {i["link"] for i in payload["items"]}
    listing = "\n".join(
        f"[{n}] {i['source']} | {i['title']} | {(i.get('summary') or '')[:150]} | {i['link']}"
        for n, i in enumerate(items, 1))
    body = json.dumps({
        "model": model,
        "prompt": OLLAMA_PROMPT.format(day=day, items=listing),
        "stream": False,
        "options": {"temperature": 0.3, "num_ctx": 8192},
    }).encode("utf-8")
    req = urllib.request.Request("http://127.0.0.1:11434/api/generate", data=body,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=600) as resp:
            text = json.loads(resp.read().decode("utf-8")).get("response", "").strip()
    except Exception as exc:  # noqa: BLE001
        info(f"本地模型生成失败（{type(exc).__name__}: {exc}），回退规则引擎")
        return None
    if "## 今日速览" not in text:
        info("本地模型输出结构不符合预期，回退规则引擎")
        return None
    return _finalize_llm_text(text, payload, "本地模型", allow)


# ---------------------------------------------------------------- 可选：外部大模型（公共层）
LLM_PROMPT = OLLAMA_PROMPT


def _norm_url(url: str) -> str:
    """去掉查询串、锚点和末尾斜杠，用于宽松比对（模型常把 ?utm_... 抹掉）。"""
    base = (url or "").split("#", 1)[0].split("?", 1)[0].rstrip("/")
    return base.lower()


def _finalize_llm_text(text: str, payload: dict, label: str, allow: set[str]) -> str | None:
    """结构校验 + 链接白名单：出现未在原始条目里的 URL 就整行丢弃，避免编造链接。"""
    if "## 今日速览" not in text:
        info(f"{label}输出结构不符合预期，回退规则引擎")
        return None
    allow_norm = {_norm_url(u) for u in allow}
    kept, dropped = [], 0
    for line in text.splitlines():
        # 模型自己写的统计行丢掉，统一由脚本按真实数据重算，避免出现两份口径
        if re.match(r"\s*(统计[:：]|来源\s*\d+\s*个\s*·)", line):
            continue
        urls = re.findall(r"https?://[^\s）)\]]+", line)
        bad = [u for u in urls
               if u.rstrip(".,") not in allow and _norm_url(u.rstrip(".,")) not in allow_norm]
        if bad:
            dropped += 1
            continue
        kept.append(line)
    if dropped:
        info(f"{label}输出里有 {dropped} 行链接不在原始条目中，已剔除")
    text = "\n".join(kept).strip()
    if text.count("- **") < 3:
        info(f"{label}输出剔除后条目过少，回退规则引擎")
        return None
    items = payload.get("items", [])
    sources = (payload.get("feed_count") or payload.get("source_count")
               or len({i.get("source", "") for i in items}))
    failed = payload.get("failed_sources", len(payload.get("errors", [])))
    if isinstance(failed, list):
        failed = len(failed)
    text = text.rstrip("-\n ").rstrip()
    stat = f"\n\n---\n\n来源 {sources} 个 · 原始条目 {len(items)} 条 · 失败源 {failed} 个\n"
    return text + stat


def llm_ready(cfg: dict) -> tuple[bool, str]:
    """外部大模型是否可用；返回 (可用, 不可用原因)。密钥只从环境变量读。"""
    llm = cfg.get("llm") or {}
    provider = str(llm.get("provider") or "none").strip().lower()
    if provider in ("", "none"):
        return False, "未配置外部大模型（llm.provider=none）"
    if provider in ("openai", "openai-compatible", "compatible", "custom"):
        if not llm.get("base_url") or not llm.get("model"):
            return False, "llm.base_url 或 llm.model 没填"
        env = llm.get("api_key_env") or "AI_NEWS_API_KEY"
        if not (os.environ.get(env) or "").strip():
            return False, f"环境变量 {env} 未设置"
        return True, ""
    if provider == "ollama":
        models = ollama_models()
        return (True, "") if models else (False, "本地 Ollama 没起来")
    return False, f"不认识的 llm.provider：{provider}"


def llm_report(payload: dict, day: str, cfg: dict, model: str | None = None) -> str | None:
    llm = cfg.get("llm") or {}
    base = str(llm.get("base_url") or "").rstrip("/")
    model = model or llm.get("model")
    env = llm.get("api_key_env") or "AI_NEWS_API_KEY"
    key = (os.environ.get(env) or "").strip()
    items = sorted(payload["items"], key=score_item, reverse=True)[:70]
    allow = {i["link"] for i in payload["items"]}
    listing = "\n".join(
        f"[{n}] {i['source']} | {i['title']} | {(i.get('summary') or '')[:150]} | {i['link']}"
        for n, i in enumerate(items, 1))
    body = json.dumps({
        "model": model,
        "temperature": float(llm.get("temperature", 0.3)),
        "messages": [{"role": "user", "content": LLM_PROMPT.format(day=day, items=listing)}],
    }).encode("utf-8")
    req = urllib.request.Request(
        f"{base}/chat/completions", data=body,
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"})
    try:
        with urllib.request.urlopen(req, timeout=float(llm.get("timeout", 120))) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        text = (data.get("choices") or [{}])[0].get("message", {}).get("content", "").strip()
    except Exception as exc:  # noqa: BLE001
        info(f"大模型写稿失败（{type(exc).__name__}: {exc}），回退规则引擎")
        return None
    if not text:
        info("大模型返回空内容，回退规则引擎")
        return None
    return _finalize_llm_text(text, payload, "大模型", allow)


# ---------------------------------------------------------------- 计划任务
def _ps_exe() -> str:
    """找 PowerShell 可执行文件。计划任务里的 PATH 可能很干净，不能只依赖 'powershell'。"""
    for cand in (shutil.which("powershell"), shutil.which("pwsh"),
                 r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"):
        if cand and Path(cand).exists():
            return str(cand)
    return "powershell"


def run_powershell(script: str, timeout: int = 90) -> tuple[int, str]:
    with tempfile.NamedTemporaryFile("w", suffix=".ps1", delete=False, encoding="utf-8-sig") as fh:
        fh.write("$ErrorActionPreference='Stop'\n[Console]::OutputEncoding=[Text.Encoding]::UTF8\n")
        fh.write(script)
        ps_path = fh.name
    try:
        proc = subprocess.run(
            [_ps_exe(), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", ps_path],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
            creationflags=CREATE_NO_WINDOW)
        return proc.returncode, ((proc.stdout or "") + (proc.stderr or "")).strip()
    finally:
        Path(ps_path).unlink(missing_ok=True)


def task_snapshot(cfg: dict | None = None) -> dict:
    name = local_task_name(cfg)
    code, out = run_powershell(
        f"$t = Get-ScheduledTask -TaskName '{name}' -ErrorAction SilentlyContinue\n"
        "if (-not $t) { 'STATE=MISSING'; exit 0 }\n"
        f"$i = Get-ScheduledTaskInfo -TaskName '{name}'\n"
        "'STATE=' + $t.State\n"
        "'NEXT=' + $(if ($i.NextRunTime) { $i.NextRunTime.ToString('yyyy-MM-dd HH:mm') } else { '-' })\n"
        "'LAST=' + $(if ($i.LastRunTime.Year -gt 2000) { $i.LastRunTime.ToString('yyyy-MM-dd HH:mm') } else { '-' })\n"
        "'RESULT=' + $i.LastTaskResult\n"
        "if ($t.Actions.Count -gt 0) { 'EXE=' + $t.Actions[0].Execute }\n")
    snap = {}
    for line in out.splitlines():
        if "=" in line:
            key, _, val = line.partition("=")
            snap[key.strip()] = val.strip()
    if code != 0:
        snap.setdefault("STATE", "UNKNOWN")
        snap["ERROR"] = out[:200]
    return snap


def exe_usable(path: str | None) -> bool:
    if not path:
        return False
    low = path.lower()
    if "sandbox_runtime" in low or "\\windowsapps\\" in low:
        return False
    return Path(path).exists()


def pick_python(cfg: dict, task_exe: str | None = None) -> str:
    candidates = [task_exe, cfg.get("python_exe"),
                  sys.executable, shutil.which("python"), shutil.which("python3")]
    for cand in candidates:
        if exe_usable(cand):
            return str(cand)
    return sys.executable


def ensure_task(hhmm: str, py_exe: str, force: bool = False, cfg: dict | None = None) -> tuple[bool, str]:
    script_path = Path(__file__).resolve()
    name = local_task_name(cfg)
    snap = task_snapshot(cfg)
    if not force and snap.get("STATE") not in (None, "", "MISSING"):
        code, _ = run_powershell(
            f"$trigger = New-ScheduledTaskTrigger -Daily -At '{hhmm}'\n"
            f"Set-ScheduledTask -TaskName '{name}' -Trigger $trigger | Out-Null\n'OK'\n")
        if code == 0 and exe_usable(snap.get("EXE")):
            return True, f"已把现有兜底任务「{name}」的触发时间改为每天 {hhmm}"

    run_exe = gui_python(py_exe) or py_exe
    code, out = run_powershell(
        f"$action = New-ScheduledTaskAction -Execute '{run_exe}' "
        f"-Argument '\"{script_path}\" daily' -WorkingDirectory '{BASE_DIR}'\n"
        f"$trigger = New-ScheduledTaskTrigger -Daily -At '{hhmm}'\n"
        # 兜底任务不补跑：机器开着才兜底，错过的日子用 backfill / daily --backfill 补
        "$settings = New-ScheduledTaskSettingsSet "
        "-ExecutionTimeLimit (New-TimeSpan -Minutes 30) -MultipleInstances IgnoreNew\n"
        f"Register-ScheduledTask -TaskName '{name}' -Action $action -Trigger $trigger "
        "-Settings $settings -Description 'AI日报本地兜底：外部写稿层没产出时本机自行抓取并出日报' -Force | Out-Null\n"
        "'OK'\n")
    if code == 0:
        return True, f"已创建兜底计划任务「{name}」（每天 {hhmm}，解释器 {run_exe}）"
    return False, out[:300]


def delete_task(cfg: dict | None = None, name: str | None = None) -> tuple[bool, str]:
    name = name or local_task_name(cfg)
    code, out = run_powershell(
        f"Unregister-ScheduledTask -TaskName '{name}' -Confirm:$false -ErrorAction Stop\n'OK'\n")
    return code == 0, (f"已删除兜底计划任务「{name}」" if code == 0 else out[:300])


# ---------------------------------------------------------------- 周报任务
def weekly_task_snapshot(cfg: dict | None = None) -> dict:
    name = weekly_task_name(cfg)
    code, out = run_powershell(
        f"$t = Get-ScheduledTask -TaskName '{name}' -ErrorAction SilentlyContinue\n"
        "if (-not $t) { 'STATE=MISSING'; exit 0 }\n"
        f"$i = Get-ScheduledTaskInfo -TaskName '{name}'\n"
        "'STATE=' + $t.State\n"
        "'NEXT=' + $(if ($i.NextRunTime) { $i.NextRunTime.ToString('yyyy-MM-dd HH:mm') } else { '-' })\n"
        "'LAST=' + $(if ($i.LastRunTime.Year -gt 2000) { $i.LastRunTime.ToString('yyyy-MM-dd HH:mm') } else { '-' })\n"
        "'RESULT=' + $i.LastTaskResult\n"
        "if ($t.Actions.Count -gt 0) { 'EXE=' + $t.Actions[0].Execute }\n")
    snap = {}
    for line in out.splitlines():
        if "=" in line:
            key, _, val = line.partition("=")
            snap[key.strip()] = val.strip()
    if code != 0:
        snap.setdefault("STATE", "UNKNOWN")
        snap["ERROR"] = out[:200]
    return snap


def ensure_weekly_task(weekday: str, hhmm: str, py_exe: str, force: bool = False,
                       cfg: dict | None = None) -> tuple[bool, str]:
    script_path = Path(__file__).resolve()
    name = weekly_task_name(cfg)
    snap = weekly_task_snapshot(cfg)
    if not force and snap.get("STATE") not in (None, "", "MISSING") and exe_usable(snap.get("EXE")):
        code, _ = run_powershell(
            f"$trigger = New-ScheduledTaskTrigger -Weekly -DaysOfWeek {weekday} -At '{hhmm}'\n"
            f"Set-ScheduledTask -TaskName '{name}' -Trigger $trigger | Out-Null\n'OK'\n")
        if code == 0:
            return True, f"已把周报任务「{name}」改为每{WEEKDAY_CN.get(weekday, weekday)} {hhmm}"

    run_exe = gui_python(py_exe) or py_exe
    code, out = run_powershell(
        f"$action = New-ScheduledTaskAction -Execute '{run_exe}' "
        f"-Argument '\"{script_path}\" weekly' -WorkingDirectory '{BASE_DIR}'\n"
        f"$trigger = New-ScheduledTaskTrigger -Weekly -DaysOfWeek {weekday} -At '{hhmm}'\n"
        # 允许补跑：脚本里带了守卫——只在周一/周二补上一周，且已有文件不覆盖
        "$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable "
        "-ExecutionTimeLimit (New-TimeSpan -Minutes 30) -MultipleInstances IgnoreNew\n"
        f"Register-ScheduledTask -TaskName '{name}' -Action $action -Trigger $trigger "
        "-Settings $settings -Description 'AI资讯周报：周日汇总本周，周一/周二自动补上周' -Force | Out-Null\n"
        "'OK'\n")
    if code == 0:
        return True, f"已创建周报任务「{name}」（每{WEEKDAY_CN.get(weekday, weekday)} {hhmm}，解释器 {run_exe}）"
    return False, out[:300]


def delete_weekly_task(cfg: dict | None = None) -> tuple[bool, str]:
    name = weekly_task_name(cfg)
    code, out = run_powershell(
        f"Unregister-ScheduledTask -TaskName '{name}' -Confirm:$false -ErrorAction Stop\n'OK'\n")
    return code == 0, (f"已关闭周报定时（删除计划任务「{name}」）" if code == 0 else out[:300])


# ---------------------------------------------------------------- 命令
def cmd_daily(args) -> int:
    day = args.date or today_str()
    cfg = load_config()
    hours = args.hours or int(cfg.get("window_hours", 24))
    info(f"=== 本地兜底日报 {day} 开始（核心管线：{'ai_news.py' if HAS_CORE else '内置'}）===")
    if not HAS_CORE:
        info(f"提示：未能导入 ai_news.py（{CORE_ERROR}），改用内置精简管线与 {len(EMBEDDED_FEEDS)} 个源")

    # 先看前几天有没有缺档：缺了就用长窗口回补存档，否则 backfill 也没数据可用
    if HAS_CORE and not getattr(args, "no_catchup", False):
        try:
            res = core.catchup_archives(2, quiet=True)
            for d, n in res.get("filled", []):
                info(f"补抓 {d} 存档：{n} 条（供补跑日报使用）")
            if res.get("targets") and not res.get("filled"):
                info("前几日存档异常，但这次没补到该日期的条目：" +
                     "；".join(f"{d} {r}" for d, r in res["targets"]))
        except Exception as exc:  # noqa: BLE001
            info(f"补抓检查跳过（{type(exc).__name__}: {exc}）")

    # 先补前几天漏掉的日报（豆包定时任务超时/没跑时，这里把窟窿填上）
    for res in backfill_reports(getattr(args, "backfill", 2)):
        if res["action"] == "created":
            info(f"补跑 {res['day']}：用当天 {res['items']} 条存档生成日报")
        elif res["reason"] != "已有日报":
            info(f"补跑 {res['day']} 跳过：{res['reason']}")

    data_path = DATA_DIR / f"{day}.json"
    payload = None
    if data_path.exists():
        try:
            payload = normalize_payload(json.loads(data_path.read_text(encoding="utf-8")))
        except Exception as exc:  # noqa: BLE001
            info(f"当日数据读取失败，将重新抓取：{exc}")

    if payload is None or int(payload.get("item_count", 0)) < MIN_ITEMS:
        info(f"当日数据缺失或条目偏少（{(payload or {}).get('item_count', 0)} 条），本地重新抓取…")
        payload = fetch_now(hours, day, args.workers)
    else:
        info(f"复用当日已抓取的 {payload.get('item_count', 0)} 条数据")

    target = DAILY_DIR / f"{day}.md"
    # 断网时抓取会返回 0 条：宁可不写，也不要产出一份空日报冒充"今天有产出"
    if not payload.get("items"):
        info(f"没拿到任何条目（失败源 {len(payload.get('errors') or [])} 个，多半是断网），"
             f"不生成空日报；已有文件保持原样")
        print(f"未生成：{target}")
        print("  网络恢复后重跑：python ai_daily_local.py daily --force")
        return 5
    if target.exists() and not args.force and looks_like_doubao_report(target):
        info("今天的日报已由外部写稿层生成，本地兜底跳过（要强制覆盖加 --force）")
        print(f"跳过：{target} 已存在且看起来是外部写稿层的产出。")
        return 0

    engine = args.engine
    if engine == "auto":
        ready, why = llm_ready(cfg)
        if ready:
            engine = "llm"
        elif ollama_models():
            engine = "ollama"
        else:
            engine = "rule"
        info(f"引擎自动选择：{engine}" + ("" if ready or engine != "rule" else f"（{why}）"))
    text = None
    if engine == "llm":
        ok, why = llm_ready(cfg)
        if not ok:
            info(f"{why}，回退规则引擎")
        else:
            info(f"用 {cfg.get('llm', {}).get('provider')} 写稿（模型 {args.model or cfg.get('llm', {}).get('model')}）…")
            text = llm_report(payload, day, cfg, args.model)
    elif engine == "ollama":
        models = ollama_models()
        if not models:
            info("没有检测到本地 Ollama，回退规则引擎")
        else:
            model = args.model or models[0]
            info(f"用本地模型 {model} 生成日报…")
            text = ollama_report(payload, day, model)
    if not text:
        text = build_report(payload, day)

    target.write_text(text, encoding="utf-8")
    set_index_row(day, payload)
    info(f"已写入 {target}")

    bullets = text.count("- **")
    print(f"完成：{target}")
    print(f"  条目 {bullets} 条 ｜ 原始 {len(payload.get('items', []))} 条 ｜ "
          f"失败源 {len(payload.get('errors', []))} 个 ｜ 引擎 {engine}")
    return 0


def cmd_backfill(args) -> int:
    results = backfill_reports(args.days, args.force)
    created = [r for r in results if r["action"] == "created"]
    skipped = [r for r in results if r["action"] != "created"]
    for r in created:
        print(f"✅ {r['day']}：用 {r['items']} 条存档补出日报")
    for r in skipped:
        print(f"—  {r['day']}：跳过（{r['reason']}）")
    if not results:
        print("没有需要检查的日期")
    print(f"\n补出 {len(created)} 份，跳过 {len(skipped)} 天")
    return 0


def cmd_install(args) -> int:
    cfg = load_config()
    try:
        at = normalize_hhmm(args.at) if args.at else shift_minutes(
            normalize_hhmm(cfg.get("report_time", "20:30")), GRACE_MINUTES)
    except ValueError as exc:
        print(f"❌ {exc}")
        return 2
    old_name = local_task_name(cfg)
    if getattr(args, "prefix", None):
        cfg["task_prefix"] = task_prefix({"task_prefix": args.prefix})
        save_config_keys({"task_prefix": cfg["task_prefix"]})
    py_exe = pick_python(cfg)
    ok, msg = ensure_task(at, py_exe, force=args.force, cfg=cfg)
    print(("[1/2] " if ok else "❌ ") + msg)
    if not ok:
        return 1
    new_name = local_task_name(cfg)
    if new_name != old_name:
        gone, gone_msg = delete_task(name=old_name)
        print(f"      {gone_msg}" if gone else f"      旧任务没删掉（可手动删）：{gone_msg}")
    snap = task_snapshot(cfg)
    print(f"[2/2] 任务状态 {snap.get('STATE', '?')} ｜ 下次运行 {snap.get('NEXT', '-')} ｜ "
          f"上次 {snap.get('LAST', '-')}（结果 {snap.get('RESULT', '-')}）")
    print("")
    print(f"兜底机制：每天 {at} 检查当天日报，写稿层没产出就自己抓、自己写。")
    print("改日报时间后，记得再跑一次：python ai_daily_local.py install")
    return 0


def cmd_uninstall(_args) -> int:
    ok, msg = delete_task()
    print(("✅ " if ok else "❌ ") + msg)
    return 0 if ok else 1


def cmd_llm(args) -> int:
    cfg = load_config()
    llm = dict(cfg.get("llm") or {})
    if getattr(args, "reset", False):
        llm = dict(DEFAULT_CONFIG["llm"])
    changed = any([args.provider, args.base_url, args.model, args.api_key_env])
    if changed:
        if args.provider:
            llm["provider"] = args.provider
        if args.base_url:
            llm["base_url"] = args.base_url.rstrip("/")
        if args.model:
            llm["model"] = args.model
        if args.api_key_env:
            llm["api_key_env"] = args.api_key_env
        save_config_keys({"llm": llm})
        print("✅ 已写入 config.json 的 llm 段（密钥本身不落盘，只记环境变量名）")

    cfg["llm"] = llm
    ready, why = llm_ready(cfg)
    print("外部大模型（公共层）")
    print(f"  provider    {llm.get('provider', 'none')}")
    print(f"  base_url    {llm.get('base_url') or '-'}")
    print(f"  model       {llm.get('model') or '-'}")
    addr = llm.get('api_key_env') or 'AI_NEWS_API_KEY'
    print(f"  密钥环境变量 {addr}（{'已设置' if (os.environ.get(addr) or '').strip() else '未设置'}）")
    print(f"  状态        {'可用，daily 会自动走大模型写稿' if ready else '不可用：' + why}")
    if changed and llm.get("provider") not in (None, "", "none"):
        print("")
        print(f"下一步：设置环境变量后跑一次  python ai_daily_local.py daily --engine llm --force")
    return 0


def cmd_weekly(args) -> int:
    day = args.date or today_str()
    explicit = getattr(args, "week", None)          # None = 定时任务自动调用
    force = bool(getattr(args, "force", False))
    week = explicit or "this"
    offset = -1 if week == "last" else 0

    if explicit is None and not force:
        wd = now_local().weekday()                  # 周一=0，周日=6
        if wd in (0, 1):
            # 周日没跑成：周一/周二开机时补上一周，只补不覆盖
            last_id, _, last_path = week_id_for(day, -1)
            if not last_path.exists():
                offset = -1
                info(f"周日周报缺失，自动补上一周（{last_id}）")
            else:
                info(f"上周周报已存在（{last_id}），本次无需生成")
                return 0
        elif wd != 6:
            info("周报按周日出；今天不是周日、也不是周一/周二，跳过以免产出半周文件（要看就 weekly --week this --force）")
            return 0

    start, end = week_range(day, offset)
    info(f"=== 汇总周报 {start} ~ {end} ===")
    week_id, path, stats = build_weekly(day, offset, force=force)
    if stats.get("skipped"):
        info(f"{week_id} 已存在，跳过（要重写加 --force）")
        print(f"跳过：{path} 已存在")
        return 0
    info(f"已写入 {path}")
    print(f"完成：{path}")
    print(f"  区间 {start} ~ {end}（{stats['days']}/7 天有数据）｜ 去重 {stats['items']} 条 ｜ "
          f"原始 {stats['raw']} 条" + (f" ｜ 缺 {stats['missing']} 天" if stats["missing"] else ""))
    return 0


def cmd_weekly_schedule(args) -> int:
    cfg = load_config()
    action = args.action
    if action == "status":
        snap = weekly_task_snapshot(cfg)
        print("周报定时")
        print(f"  开关        {'开' if cfg.get('weekly_enabled') else '关'}")
        print(f"  计划时间    每{WEEKDAY_CN.get(cfg.get('weekly_weekday', 'Sunday'), cfg.get('weekly_weekday'))} "
              f"{cfg.get('weekly_time', '21:00')}")
        print(f"  任务状态    {snap.get('STATE', '未知')}")
        print(f"  下次运行    {snap.get('NEXT', '-')}")
        print(f"  上次运行    {snap.get('LAST', '-')}（结果码 {snap.get('RESULT', '-')}）")
        if snap.get("ERROR"):
            print(f"  异常        {snap.get('ERROR')}")
        if WEEKLY_DIR.exists():
            files = sorted(WEEKLY_DIR.glob("*.md"))
            files = [f for f in files if re.fullmatch(r"\d{4}-W\d{2}\.md", f.name)]
            print(f"  已有周报    {len(files)} 份" + (f"，最新 {files[-1].stem}" if files else ""))
        return 0

    if action == "off":
        cfg_now = dict(cfg)
        cfg_now["weekly_enabled"] = False
        save_config_keys({"weekly_enabled": False})
        ok, msg = delete_weekly_task(cfg)
        print(("✅ " if ok else "⚠ ") + msg)
        print("周报定时已关。手动生成随时可用：python ai_daily_local.py weekly")
        return 0

    # on
    try:
        weekday = normalize_weekday(args.day or cfg.get("weekly_weekday", "Sunday"))
        when = normalize_hhmm(args.at or cfg.get("weekly_time", "21:00"))
    except ValueError as exc:
        print(f"❌ {exc}")
        return 2
    old_name = weekly_task_name(cfg)
    if getattr(args, "prefix", None):
        cfg["task_prefix"] = task_prefix({"task_prefix": args.prefix})
        save_config_keys({"task_prefix": cfg["task_prefix"]})
    ok, msg = ensure_weekly_task(weekday, when, pick_python(cfg, weekly_task_snapshot(cfg).get("EXE")),
                                force=args.force, cfg=cfg)
    if not ok:
        print(f"❌ {msg}")
        return 1
    if weekly_task_name(cfg) != old_name:
        run_powershell(f"Unregister-ScheduledTask -TaskName '{old_name}' -Confirm:$false "
                       "-ErrorAction SilentlyContinue\n'OK'\n")
    save_config_keys({"weekly_enabled": True, "weekly_weekday": weekday, "weekly_time": when})
    snap = weekly_task_snapshot(cfg)
    print(f"✅ {msg}")
    print(f"   任务状态 {snap.get('STATE', '?')} ｜ 下次运行 {snap.get('NEXT', '-')}")
    print(f"   到点会汇总本周（周一至周日）的存档，写到 weekly/YYYY-Www.md")
    return 0


RESULT_HINTS = {
    "0": "",
    "267009": "任务正在运行",
    "267011": "从未运行过",
    "267014": "上次运行被手动终止",
    "3": "全部源抓取失败（多半断网），当天已有数据未覆盖",
    "4": "抓取条目异常偏少，判定为网络退化，保留了原有数据",
    "5": "没有可写的数据（断网），未生成日报",
}


def result_hint(code) -> str:
    return RESULT_HINTS.get(str(code or "").strip(), "非 0 结果码，执行可能失败")


def cmd_status(_args) -> int:
    cfg = load_config()
    snap = task_snapshot(cfg)
    day = today_str()
    print("配置（config.json）")
    print(f"  日报时间    {cfg.get('report_time')}   ← 写稿层目标时间（可选）")
    print(f"  抓取时间    {cfg.get('fetch_time')}   ← 本地 Windows 计划任务")
    print(f"  时间窗口    {cfg.get('window_hours')} 小时")
    print(f"  任务前缀    {task_prefix(cfg)}   ← 兜底「{local_task_name(cfg)}」/ 周报「{weekly_task_name(cfg)}」")
    provider = load_provider()
    if provider.get("writer") == "scheduled_task":
        print(f"  写稿层      {provider.get('task_name') or '外部定时任务'}（scheduled_task，绑定文件 {Path(provider.get('_file','')).name}）")
    else:
        print("  写稿层      未绑定外部定时任务（providers/ 为空）")
    print("")
    print("本地兜底任务")
    print(f"  名称        {local_task_name(cfg)}")
    print(f"  状态        {snap.get('STATE', '未知')}")
    print(f"  下次运行    {snap.get('NEXT', '-')}")
    print(f"  上次运行    {snap.get('LAST', '-')}（结果码 {snap.get('RESULT', '-')}"
          + (f"，{result_hint(snap.get('RESULT'))}" if result_hint(snap.get('RESULT')) else "")
          + "）")
    if snap.get("EXE"):
        print(f"  解释器      {snap.get('EXE')}")
    if snap.get("ERROR"):
        print(f"  异常        {snap.get('ERROR')}")
    print("")
    ws = weekly_task_snapshot(cfg)
    print("周报定时")
    print(f"  开关        {'开' if cfg.get('weekly_enabled') else '关'}"
          f"   ← 每{WEEKDAY_CN.get(cfg.get('weekly_weekday', 'Sunday'), cfg.get('weekly_weekday'))} "
          f"{cfg.get('weekly_time', '21:00')}")
    print(f"  任务状态    {ws.get('STATE', '未知')}")
    print(f"  下次运行    {ws.get('NEXT', '-')}")
    if ws.get("ERROR"):
        print(f"  异常        {ws.get('ERROR')}")
    print("")
    print("能力")
    print(f"  主脚本管线  {'可用（ai_news.py）' if HAS_CORE else '不可用 → 内置精简管线'}")
    llm = cfg.get("llm") or {}
    ready, why = llm_ready(cfg)
    if str(llm.get("provider") or "none").lower() not in ("", "none"):
        print(f"  外部大模型  {llm.get('provider')} / {llm.get('model') or '未指定模型'}"
              f"（{'可用' if ready else why}）")
    else:
        print("  外部大模型  未配置（llm.provider=none，用 python ai_daily_local.py llm 配置）")
    models = ollama_models()
    print(f"  本地大模型  {'Ollama 已就绪：' + ', '.join(models[:3]) if models else '未检测到'}")
    print("")
    data_path, md_path = DATA_DIR / f"{day}.json", DAILY_DIR / f"{day}.md"
    print(f"今天（{day}）")
    print(f"  数据        {'有，' + str(json.loads(data_path.read_text(encoding='utf-8')).get('item_count')) + ' 条' if data_path.exists() else '无'}")
    if md_path.exists():
        text = md_path.read_text(encoding="utf-8", errors="replace")
        kind = "本地兜底版" if MARKER in text else "外部写稿层版"
        print(f"  日报        {kind}，{text.count('- **')} 条")
    else:
        print("  日报        无（等写稿层，或手动跑 daily）")
    wid = sorted(WEEKLY_DIR.glob("*.md")) if WEEKLY_DIR.exists() else []
    wid = [p for p in wid if re.fullmatch(r"\d{4}-W\d{2}\.md", p.name)]
    print(f"  周报        {len(wid)} 份" + (f"，最新 {wid[-1].stem}" if wid else ""))
    fixable, gone = [], []
    for back in range(1, 8):
        ds = (now_local().date() - timedelta(days=back)).isoformat()
        if (DAILY_DIR / f"{ds}.md").exists():
            continue
        (fixable if (DATA_DIR / f"{ds}.json").exists() else gone).append(ds[5:])
    if not fixable and not gone:
        print("  近 7 天缺报 0 天，完整")
    else:
        bits = []
        if fixable:
            bits.append(f"可补 {'、'.join(fixable)}")
        if gone:
            bits.append(f"无存档 {'、'.join(gone)}")
        print(f"  近 7 天缺报 {len(fixable) + len(gone)} 天：" + "；".join(bits))
        if fixable:
            print("              运行 python ai_daily_local.py backfill 即可补出")
    return 0


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="AI 资讯本地兜底日报工具（零依赖、可离线）")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_daily = sub.add_parser("daily", help="生成当日日报（外部写稿层已产出则跳过）")
    p_daily.add_argument("--force", action="store_true", help="强制用本地版覆盖")
    p_daily.add_argument("--hours", type=int, default=None, help="时间窗口，默认取 config.json")
    p_daily.add_argument("--workers", type=int, default=8, help="抓取并发数")
    p_daily.add_argument("--date", default=None, help="指定日期，如 2026-12-15，默认今天")
    p_daily.add_argument("--engine", choices=["auto", "rule", "llm", "ollama"], default="auto",
                         help="auto=外部大模型 > Ollama > 规则引擎；llm=用 config.json 的 llm 段")
    p_daily.add_argument("--model", default=None, help="模型名，默认取 llm.model 或 Ollama 第一个")
    p_daily.add_argument("--backfill", type=int, default=2,
                         help="生成今天之前，先补最近几天漏掉的日报（默认 2 天，0=不补）")
    p_daily.add_argument("--no-catchup", dest="no_catchup", action="store_true",
                         help="跳过补跑前的缺档补抓检查")
    p_daily.set_defaults(func=cmd_daily)

    p_back = sub.add_parser("backfill", help="补齐最近几天缺失的日报（只用本地存档）")
    p_back.add_argument("--days", type=int, default=7, help="往回检查几天，默认 7")
    p_back.add_argument("--force", action="store_true", help="已有日报也重写")
    p_back.set_defaults(func=cmd_backfill)

    p_install = sub.add_parser("install", help="注册本地兜底计划任务")
    p_install.add_argument("--at", default=None, help="兜底时间，默认日报时间 +10 分钟")
    p_install.add_argument("--force", action="store_true", help="重建任务（换解释器时用）")
    p_install.add_argument("--prefix", "--task-prefix", dest="prefix", default=None,
                           help="任务名前缀，默认 AI资讯日报；改后新建任务并删掉旧的任务")
    p_install.set_defaults(func=cmd_install)

    p_uninstall = sub.add_parser("uninstall", help="删除本地兜底计划任务")
    p_uninstall.set_defaults(func=cmd_uninstall)

    p_llm = sub.add_parser("llm", help="配置外部大模型写稿（公共层，密钥只走环境变量）")
    p_llm.add_argument("--provider", default=None,
                       help="openai=任意 OpenAI 兼容接口（DeepSeek/通义/Moonshot/vLLM…）| ollama | none")
    p_llm.add_argument("--base-url", dest="base_url", default=None,
                       help="接口根地址，如 https://api.deepseek.com/v1（自动拼 /chat/completions）")
    p_llm.add_argument("--model", default=None, help="模型名，如 deepseek-chat")
    p_llm.add_argument("--api-key-env", dest="api_key_env", default=None,
                       help="存放 API Key 的环境变量名，默认 AI_NEWS_API_KEY")
    p_llm.add_argument("--reset", action="store_true", help="清空 llm 段，回到纯本地规则引擎")
    p_llm.set_defaults(func=cmd_llm)

    p_weekly = sub.add_parser("weekly", help="生成本周汇总周报")
    p_weekly.add_argument("--week", choices=["this", "last"], default=None,
                          help="this=本周（周一起算），last=上一周；不填时按日期自动判断")
    p_weekly.add_argument("--date", default=None, help="以哪天为基准，默认今天")
    p_weekly.add_argument("--force", action="store_true", help="目标周报已存在也重写")
    p_weekly.set_defaults(func=cmd_weekly)

    p_ws = sub.add_parser("weekly-schedule", help="周报定时开关：on / off / status")
    p_ws.add_argument("action", choices=["on", "off", "status"], help="on=开启定时，off=关闭，status=查看")
    p_ws.add_argument("--at", default=None, help="触发时间，如 21:00")
    p_ws.add_argument("--day", default=None, help="星期几，如 周日 / Sunday，默认周日")
    p_ws.add_argument("--force", action="store_true", help="重建任务")
    p_ws.add_argument("--prefix", "--task-prefix", dest="prefix", default=None, help="任务名前缀，默认同 config.json 的 task_prefix")
    p_ws.set_defaults(func=cmd_weekly_schedule)

    p_status = sub.add_parser("status", help="查看配置、任务与今日产出")
    p_status.set_defaults(func=cmd_status)

    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
