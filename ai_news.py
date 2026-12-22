#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""AI 资讯抓取器（零第三方依赖）

抓取一批 AI 相关 RSS/Atom 源的最新条目，按四大方向归类去重，输出：
  daily/data/YYYY-MM-DD.json   结构化数据（给后续摘要/分析用）
  daily/YYYY-MM-DD.raw.md      原始清单（人可读，按分类分组）
  daily/index.md               归档索引（自动追加/更新）

用法：
  python ai_news.py fetch                     # 抓最近 24 小时
  python ai_news.py fetch --hours 48          # 抓最近 48 小时
  python ai_news.py fetch --max-per-feed 30    # 每个源最多 30 条
  python ai_news.py feeds                     # 查看源列表
  python ai_news.py status                    # 看当前定时配置与任务状态
  python ai_news.py set-time 08:30            # 日报改到 08:30，抓取自动提前 15 分钟
  python ai_news.py set-time 08:30 --gap 30   # 抓取提前 30 分钟
  python ai_news.py set-time --fetch-only 07:00  # 只调抓取时间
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
# 这里把它们接到空设备，真正的产出与日志仍由文件和返回值体现。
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
CONFIG_PATH = BASE_DIR / "config.json"
PROVIDER_DIR = BASE_DIR / "providers"
TASK_PREFIX_DEFAULT = "AI资讯日报"
TASK_NAME = f"{TASK_PREFIX_DEFAULT}-抓取"     # 兼容旧代码；实际取 task_name(cfg)
DEFAULT_CONFIG = {
    "report_time": "21:30",
    "fetch_time": "21:15",
    "gap_minutes": 15,
    # 窗口比 24 小时略宽：留出重叠，避免"某天跑晚了/跑早了"在时间轴上撕出缝
    "window_hours": 28,
    # 跨天去重：最近 N 天已收录的链接不再进今天的清单（重叠窗口靠它消化）
    "dedupe_days": 2,
    "task_prefix": TASK_PREFIX_DEFAULT,
}


UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/122.0 Safari/537.36"
)

CATEGORIES = {
    "model": "模型与产品发布",
    "agent": "Agent / RAG 技术实践",
    "paper": "论文与研究进展",
    "industry": "行业与公司动态",
}
CATEGORY_ORDER = ["model", "agent", "paper", "industry"]

# name, url, 默认分类, 是否要求命中 AI 关键词(泛科技源用), 单源上限
# 上限按"一天最多可能发多少条"留量：窗口比 24h 宽，上限太紧会先砍掉昨晚刚发的那批
FEEDS = [
    # ---- 中文 ----
    {"name": "量子位", "url": "https://www.qbitai.com/feed", "category": "model", "ai_only": False, "max": 20},
    {"name": "InfoQ 中文", "url": "https://www.infoq.cn/feed/ai", "category": "agent", "ai_only": False, "max": 16},
    {"name": "雷锋网", "url": "https://www.leiphone.com/feed", "category": "industry", "ai_only": True, "max": 14},
    {"name": "36氪", "url": "https://www.36kr.com/feed", "category": "industry", "ai_only": True, "max": 10},
    {"name": "IT之家", "url": "https://www.ithome.com/rss/", "category": "industry", "ai_only": True, "max": 12},
    {"name": "钛媒体", "url": "https://www.tmtpost.com/rss.xml", "category": "industry", "ai_only": True, "max": 12},

    # ---- 英文 ----
    {"name": "OpenAI News", "url": "https://openai.com/news/rss.xml", "category": "model", "ai_only": False, "max": 8},
    {"name": "Google AI Blog", "url": "https://blog.google/technology/ai/rss/", "category": "model", "ai_only": False, "max": 8},
    {"name": "The Verge AI", "url": "https://www.theverge.com/rss/ai-artificial-intelligence/index.xml", "category": "industry", "ai_only": False, "max": 12},
    {"name": "TechCrunch AI", "url": "https://techcrunch.com/category/artificial-intelligence/feed/", "category": "industry", "ai_only": False, "max": 12},
    {"name": "Ars Technica AI", "url": "https://arstechnica.com/ai/feed/", "category": "industry", "ai_only": False, "max": 10},
    {"name": "Simon Willison", "url": "https://simonwillison.net/atom/everything/", "category": "agent", "ai_only": False, "max": 10},
    {"name": "Latent Space", "url": "https://www.latent.space/feed", "category": "agent", "ai_only": False, "max": 8},
    {"name": "MarkTechPost", "url": "https://www.marktechpost.com/feed/", "category": "model", "ai_only": False, "max": 10},
    {"name": "MIT Tech Review", "url": "https://www.technologyreview.com/feed/", "category": "industry", "ai_only": True, "max": 8},
    {"name": "Hacker News (AI)", "url": "https://hnrss.org/newest?q=AI+OR+LLM&points=80", "category": "agent", "ai_only": False, "max": 14},

    # ---- 论文 ----
    {"name": "arXiv cs.AI", "url": "https://rss.arxiv.org/rss/cs.AI", "category": "paper", "ai_only": False, "max": 24},
    {"name": "arXiv cs.LG", "url": "https://rss.arxiv.org/rss/cs.LG", "category": "paper", "ai_only": False, "max": 16},
]

# 泛科技源过滤：标题/摘要命中这些强 AI 词才保留（英文用词边界，避免 "Blackmagic" 之类误命中）
AI_HINTS_CN = [
    "人工智能", "大模型", "大语言模型", "语言模型", "生成式", "多模态", "智能体", "具身智能",
    "机器学习", "深度学习", "神经网络", "算力", "芯片", "世界模型", "扩散模型", "自动驾驶",
    "无人驾驶", "智驾", "机器人", "文生图", "文生视频", "视频生成", "模型训练", "推理模型",
    "通义", "豆包", "文心", "混元", "提示词", "微调", "开源模型", "大模型",
]
AI_HINTS_EN = [
    "ai", "llm", "llms", "gpt", "chatgpt", "claude", "gemini", "llama", "qwen", "kimi",
    "deepseek", "agent", "agents", "agentic", "rag", "mcp", "aigc", "sora", "suno",
    "midjourney", "copilot", "openai", "anthropic", "huggingface", "hugging face",
    "transformer", "transformers", "diffusion", "embedding", "embeddings", "nvidia",
    "chatbot", "fine-tuning", "inference", "multimodal", "machine learning",
    "deep learning", "neural network",
]
AI_HINTS_RE = re.compile(
    r"\b(" + "|".join(re.escape(w) for w in sorted(AI_HINTS_EN, key=len, reverse=True)) + r")\b",
    re.IGNORECASE,
)

# 强行业信号：命中即归入行业动态
STRONG_INDUSTRY = [
    "融资", "领投", "跟投", "估值", "收购", "并购", "财报", "营收", "上市", "ipo",
    "监管", "政策", "裁员", "反垄断", "出口管制", "禁令", "获刑", "判决", "起诉", "侵权", "合规",
]

KEYWORDS = {
    "model": [
        "发布", "上线", "开源", "新模型", "模型", "多模态", "语音", "视频生成", "图像生成", "文生图",
        "文生视频", "gpt", "claude", "gemini", "llama", "qwen", "通义", "豆包", "kimi", "deepseek",
        "文心", "混元", "sora", "grok", "mistral", "o1", "o3", "o4", "opus", "sonnet", "haiku",
        "api", "chatgpt", "copilot", "产品", "功能", "上线", "beta", "app", "端侧",
        "model", "release", "releases", "open-weight", "open weight", "open-source",
    ],
    "agent": [
        "agent", "智能体", "rag", "检索增强", "mcp", "langchain", "langgraph", "crewai", "autogen",
        "workflow", "工作流", "工具调用", "function calling", "工具链", "编排", "上下文工程",
        "prompt", "提示词", "记忆", "memory", "评测", "benchmark", "eval", "ragas", "微调",
        "fine-tun", "蒸馏", "推理优化", "部署", "工程实践", "落地", "cursor", "claude code",
        "coding agent", "vibe coding",
    ],
    "paper": [
        "arxiv", "论文", "paper", "研究", "综述", "实验", "sota", "数据集", "dataset", "理论",
        "证明", "预印本", "researchers", "study", "model card", "benchmark",
    ],
    "industry": [
        "融资", "投资", "估值", "上市", "ipo", "收购", "并购", "营收", "财报", "政策", "监管",
        "法规", "芯片", "gpu", "英伟达", "nvidia", "算力", "数据中心", "裁员", "合作", "战略",
        "反垄断", "诉讼", "版权", "安全", "治理", "欧盟", "白宫", "禁令", "出口管制",
    ],
}


# ----------------------------- 基础工具 -----------------------------

def strip_html(text: str) -> str:
    text = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", text)
    text = re.sub(r"(?s)<[^>]+>", " ", text)
    text = html.unescape(text)
    return re.sub(r"\s+", " ", text).strip()


def node_text(el) -> str:
    if el is None:
        return ""
    return strip_html("".join(el.itertext()))


def find_child(el, *names):
    """按本地名查找子节点，兼容 RSS / Atom / 带命名空间。"""
    if el is None:
        return None
    wanted = {n.lower() for n in names}
    for child in el:
        tag = child.tag.split("}")[-1].lower()
        if tag in wanted:
            return child
    return None


def parse_date(raw: str):
    if not raw:
        return None
    raw = raw.strip()
    try:
        dt = parsedate_to_datetime(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        pass
    for fmt in ("%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%dT%H:%M:%S",
                "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            dt = datetime.strptime(raw.replace("Z", "+0000") if fmt.endswith("%z") else raw, fmt)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.astimezone(timezone.utc)
        except Exception:
            continue
    return None


def fetch(url: str, timeout: int = 20) -> bytes:
    req = urllib.request.Request(url, headers={
        "User-Agent": UA,
        "Accept": "application/rss+xml, application/atom+xml, application/xml, text/xml, */*",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    })
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def sanitize_xml(payload: bytes) -> bytes:
    """清理非法 XML 字符与裸 &，兼容部分不规范源（如机器之心）。"""
    text = payload.decode("utf-8", errors="replace")
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", text)
    text = re.sub(r"&(?!(?:[a-zA-Z][a-zA-Z0-9]{1,10}|#\d{1,6}|#x[0-9a-fA-F]{1,5});)", "&amp;", text)
    return text.encode("utf-8")


def clean_summary(summary: str, source: str) -> str:
    summary = summary.strip()
    if not summary or summary in {"点击查看原文>", "点击查看原文", "阅读全文"}:
        return ""
    if source.startswith("arXiv"):
        summary = re.sub(r"^arXiv:\S+\s+Announce Type:\s*\w+\s+Abstract:\s*", "", summary)
        summary = re.sub(r"^Abstract:\s*", "", summary)
    if source.startswith("Hacker News"):
        points = re.search(r"Points:\s*(\d+)", summary)
        comments = re.search(r"#\s*Comments:\s*(\d+)", summary)
        bits = []
        if points:
            bits.append(f"{points.group(1)} 分")
        if comments:
            bits.append(f"{comments.group(1)} 条评论")
        return "HN 讨论热度：" + " · ".join(bits) if bits else ""
    return summary


def parse_feed(payload: bytes):
    """返回 [(title, link, summary, published_dt)]"""
    try:
        root = ET.fromstring(payload)
    except ET.ParseError:
        root = ET.fromstring(sanitize_xml(payload))
    entries = [el for el in root.iter() if el.tag.split("}")[-1].lower() in ("item", "entry")]
    out = []
    for entry in entries:
        title = node_text(find_child(entry, "title"))
        link_el = find_child(entry, "link")
        link = ""
        if link_el is not None:
            link = (link_el.get("href") or node_text(link_el) or "").strip()
        if not link:
            guid = find_child(entry, "guid", "id")
            link = node_text(guid)
        summary = node_text(find_child(entry, "description", "summary", "content", "encoded"))
        date_el = find_child(entry, "pubdate", "published", "updated", "date", "issued")
        published = parse_date(node_text(date_el))
        if title:
            out.append((title, link, summary, published))
    return out


# AI4Science 信号：模型/发布类消息命中这些词时，归到「模型与产品发布」而不是泛 Agent
SCIENCE_WORDS = [
    "分子", "蛋白", "核酸", "药物", "制药", "化合物", "材料", "化学", "生物",
    "基因", "气象", "地球科学", "科学计算", "仿真", "物理", "药物设计",
]

# 发布/产品信号：和 SCIENCE_WORDS 同时出现，说明是"某个领域的模型发布"
RELEASE_WORDS = ["发布", "开源", "新模型", "开放权重", "上线", "推出", "模型"]


def classify(title: str, summary: str, default: str) -> str:
    text = f"{title} {summary}".lower()
    head = (title or "").lower()
    if any(w in text for w in STRONG_INDUSTRY):
        return "industry"
    # 标题权重加倍：长摘要里堆"部署/评测/落地"这类泛工程词，不该压过标题说的事
    scores = {}
    for cat, words in KEYWORDS.items():
        in_title = sum(1 for w in words if w in head)
        in_summary = sum(1 for w in words if w in text)
        scores[cat] = in_title * 2 + min(in_summary, 4)
    if any(w in text for w in SCIENCE_WORDS) and any(w in text for w in RELEASE_WORDS):
        scores["model"] += 3
    if not any(scores.values()):
        return default
    # 论文源优先保留 paper 归属
    if default == "paper":
        return "paper"
    best = max(scores.values())
    if scores.get(default) == best:      # 同分时留在该源的默认分类
        return default
    for cat in ("model", "agent", "paper", "industry"):
        if scores[cat] == best:
            return cat
    return default


def looks_ai(title: str, summary: str) -> bool:
    blob = f"{title} {summary}"
    if any(h in blob for h in AI_HINTS_CN):
        return True
    return bool(AI_HINTS_RE.search(blob))


def title_key(title: str) -> str:
    return re.sub(r"[\W_]+", "", title.lower())[:80]


# ----------------------------- 抓取主流程 -----------------------------

def grab(feed: dict, hours: int) -> tuple[list[dict], str | None]:
    entries, last_err = None, None
    for attempt in range(2):  # 网络抖动重试一次
        try:
            entries = parse_feed(fetch(feed["url"]))
            break
        except Exception as exc:  # noqa: BLE001
            last_err = f"{type(exc).__name__}: {exc}"
            if attempt == 0:
                time.sleep(1.5)
    if entries is None:
        return [], last_err

    cutoff = datetime.now(timezone.utc) - timedelta(hours=hours)
    items = []
    for title, link, summary, published in entries:
        if len(items) >= feed["max"]:
            break
        if feed.get("ai_only") and not looks_ai(title, ""):  # 泛科技源只认标题，避免正文蹭词
            continue
        if published and published < cutoff:
            continue
        items.append({
            "title": title.strip(),
            "link": link.strip(),
            "summary": clean_summary(summary, feed["name"])[:400],
            "published": published.isoformat() if published else None,
            "source": feed["name"],
            "category": classify(title, summary, feed["category"]),
        })
    return items, None


def collect(hours: int, workers: int = 8):
    results, errors = [], []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(grab, feed, hours): feed for feed in FEEDS}
        for future, feed in futures.items():
            items, err = future.result()
            results.extend(items)
            if err:
                errors.append({"source": feed["name"], "url": feed["url"], "error": err})
    return results, errors


def dedupe(items: list[dict]) -> list[dict]:
    seen_keys, seen_links, kept = set(), set(), []
    for item in items:
        key = title_key(item["title"])
        link = item["link"].split("?")[0].rstrip("/")
        if (key and key in seen_keys) or (link and link in seen_links):
            continue
        seen_keys.add(key)
        seen_links.add(link)
        kept.append(item)
    return kept


# ----------------------------- 跨天去重 / 补抓 -----------------------------

def norm_link(link: str) -> str:
    """比较链接用的归一化：去协议差异、查询串、尾部斜杠。"""
    text = (link or "").strip()
    text = re.sub(r"^https?://", "", text, flags=re.I)
    return text.split("?")[0].split("#")[0].rstrip("/").lower()


def seen_links(days: int = 2) -> dict[str, str]:
    """最近 N 天（不含今天）已收录的链接 → 首次收录日期。"""
    out: dict[str, str] = {}
    if days <= 0 or not DATA_DIR.is_dir():
        return out
    today = datetime.now().astimezone().date()
    for back in range(1, days + 1):
        day = (today - timedelta(days=back)).strftime("%Y-%m-%d")
        path = DATA_DIR / f"{day}.json"
        if not path.exists():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            continue
        for item in data.get("items") or []:
            key = norm_link(item.get("link", ""))
            if key:
                out.setdefault(key, day)
    return out


def drop_seen(items: list[dict], days: int = 2) -> tuple[list[dict], int]:
    """丢掉最近 N 天已经收过的条目，返回 (保留条目, 被丢掉的数量)。"""
    seen = seen_links(days)
    if not seen:
        return items, 0
    kept = [i for i in items if norm_link(i["link"]) not in seen]
    return kept, len(items) - len(kept)


def archive_health(day: str) -> tuple[bool, str]:
    """判断某天存档是否健康：缺档 / 条目过少 / 失败源过多都算异常。"""
    path = DATA_DIR / f"{day}.json"
    if not path.exists():
        return False, "缺档"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return False, "数据文件损坏"
    count = len(data.get("items") or [])
    fails = len(data.get("errors") or [])
    # 已经补抓过的日期不再反复重试：那天可能本来就只发了几条
    if "补抓" in str(data.get("note") or ""):
        return True, f"{count} 条（已补抓）"
    if count < 20:
        return False, f"仅 {count} 条"
    if fails > 2:
        return False, f"失败源 {fails} 个"
    return True, f"{count} 条"


def day_bounds(day: str) -> tuple[datetime, datetime]:
    """某天在本地时区的时间范围 [当天 00:00, 次日 00:00)。"""
    tz = datetime.now().astimezone().tzinfo
    start = datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=tz)
    return start, start + timedelta(days=1)


def items_in_day(items: list[dict], day: str) -> list[dict]:
    lo, hi = day_bounds(day)
    picked = []
    for item in items:
        iso = item.get("published")
        if not iso:
            continue
        try:
            when = datetime.fromisoformat(iso).astimezone(lo.tzinfo)
        except Exception:  # noqa: BLE001
            continue
        if lo <= when < hi:
            picked.append(item)
    return picked


def merge_items(old: list[dict], new: list[dict]) -> list[dict]:
    """按链接合并，保留旧条目的分类与摘要，新条目补在后面。"""
    keys = {norm_link(i.get("link", "")) for i in old}
    merged = list(old)
    for item in new:
        key = norm_link(item.get("link", ""))
        if key and key not in keys:
            keys.add(key)
            merged.append(item)
    return merged


def catchup_archives(days: int = 2, dry_run: bool = False, quiet: bool = False) -> dict:
    """前几天存档缺档/异常时，用更长的窗口补抓，把缺口写回对应日期的 raw + json。

    只补"发布于那一天"的条目，不动已经正常的日期，也不覆盖已有条目。
    """
    result = {"checked": [], "targets": [], "filled": [], "skipped": True, "error": None}
    today = datetime.now().astimezone().date()
    for back in range(1, days + 1):
        day = (today - timedelta(days=back)).strftime("%Y-%m-%d")
        ok, note = archive_health(day)
        result["checked"].append((day, ok, note))
        if not ok:
            result["targets"].append((day, note))
    if not result["targets"]:
        return result
    result["skipped"] = False

    oldest = datetime.strptime(result["targets"][-1][0], "%Y-%m-%d").replace(
        tzinfo=datetime.now().astimezone().tzinfo)
    span = datetime.now().astimezone() - oldest
    hours = min(int(span.total_seconds() // 3600) + 2, days * 24 + 30)
    if hours < 26:
        hours = 26
    if not quiet:
        print(f"补抓：{len(result['targets'])} 天记录异常，回补 {hours} 小时窗口…")
    try:
        items, errors = collect(hours)
    except Exception as exc:  # noqa: BLE001
        result["error"] = f"{type(exc).__name__}: {exc}"
        return result
    items = dedupe(items)

    for day, reason in result["targets"]:
        part = items_in_day(items, day)
        path = DATA_DIR / f"{day}.json"
        old_items = []
        if path.exists():
            try:
                old_items = json.loads(path.read_text(encoding="utf-8")).get("items") or []
            except Exception:  # noqa: BLE001
                old_items = []
        part = merge_items(old_items, part)
        if not part:
            if not quiet:
                print(f"  {day}：{reason}，这次也没补到该日期的条目")
            continue
        if dry_run:
            if not quiet:
                print(f"  {day}：{reason} →（演练）可补成 {len(part)} 条")
            continue
        write_outputs(part, errors, hours, day,
                      note=f"补抓 {day}（原记录：{reason}）；窗口 {hours} 小时")
        result["filled"].append((day, len(part)))
        if not quiet:
            print(f"  {day}：{reason} → 已补成 {len(part)} 条")
    if not result["filled"] and not result["error"]:
        result["error"] = "补抓未产生新条目"
    return result


def local_dt(iso: str | None, fmt: str) -> str:
    if not iso:
        return "时间未知"
    try:
        return datetime.fromisoformat(iso).astimezone().strftime(fmt)
    except Exception:
        return "时间未知"


# ----------------------------- 输出 -----------------------------

def write_outputs(items: list[dict], errors: list[dict], hours: int, day: str,
                  note: str = "", cross_dedup: int | None = None) -> Path:
    DAILY_DIR.mkdir(parents=True, exist_ok=True)
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    now_local = datetime.now().astimezone()

    payload = {
        "date": day,
        "generated_at": now_local.isoformat(timespec="seconds"),
        "window_hours": hours,
        "feed_count": len(FEEDS),
        "item_count": len(items),
        "counts_by_category": {
            cat: sum(1 for i in items if i["category"] == cat) for cat in CATEGORY_ORDER
        },
        "errors": errors,
        "items": items,
    }
    if cross_dedup is not None:
        payload["cross_day_dedup"] = cross_dedup
    if note:
        payload["note"] = note
    json_path = DATA_DIR / f"{day}.json"
    json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = [
        f"# AI 资讯原始清单 · {day}",
        "",
        f"> 抓取时间 {now_local.strftime('%Y-%m-%d %H:%M')} ｜ 时间窗口最近 {hours} 小时 ｜ "
        f"源 {len(FEEDS)} 个 ｜ 去重后 {len(items)} 条",
    ]
    if cross_dedup:
        lines.append(f"> 跨天去重：剔除最近 {load_config().get('dedupe_days', 2)} 天已收录的 {cross_dedup} 条")
    if note:
        lines.append(f"> 🔁 {note}")
    lines.append("")
    for cat in CATEGORY_ORDER:
        group = [i for i in items if i["category"] == cat]
        lines.append(f"## {CATEGORIES[cat]}（{len(group)}）")
        lines.append("")
        if not group:
            lines.extend(["（本窗口暂无新条目）", ""])
            continue
        for item in group:
            when = local_dt(item["published"], "%m-%d %H:%M")
            lines.append(f"- [{item['title']}]({item['link']}) — {item['source']} · {when}")
            if item["summary"]:
                lines.append(f"  {item['summary'][:240]}")
        lines.append("")
    if errors:
        lines.extend(["## 抓取失败", ""])
        for err in errors:
            lines.append(f"- {err['source']}：{err['error'][:160]}")
        lines.append("")

    raw_path = DAILY_DIR / f"{day}.raw.md"
    raw_path.write_text("\n".join(lines), encoding="utf-8")
    update_index(day, len(items), payload["counts_by_category"])
    return raw_path


LINK_RE = re.compile(r"\[([^\]]+)\]\(([^)]+)\)")


def update_index(day: str, total: int, counts: dict) -> None:
    index_path = DAILY_DIR / "index.md"
    header = ["| 日期 | 条目 | 模型产品 | Agent/RAG | 论文 | 行业 | 文件 |", "| --- | --- | --- | --- | --- | --- | --- |"]
    rows: dict[str, str] = {}
    if index_path.exists():
        for line in index_path.read_text(encoding="utf-8").splitlines():
            m = re.match(r"^\|\s*(\d{4}-\d{2}-\d{2})\s*\|", line)
            if m:
                rows[m.group(1)] = line

    # 保留这一行原有的「文件」列链接（日报 / 规则版 / 旧版…），只把原始清单补上
    old_cell = ""
    if day in rows:
        cells = [c.strip() for c in rows[day].strip().strip("|").split("|")]
        old_cell = cells[-1] if cells else ""
    links = {name: target for name, target in LINK_RE.findall(old_cell)}
    links["原始清单"] = f"{day}.raw.md"
    order = [name for name, _ in LINK_RE.findall(old_cell)]
    for name in links:
        if name not in order:
            order.append(name)
    if "日报" in order:
        order.remove("日报")
        order.insert(0, "日报")
    cell = " · ".join(f"[{name}]({links[name]})" for name in order)

    rows[day] = (
        f"| {day} | {total} | {counts.get('model', 0)} | {counts.get('agent', 0)} | "
        f"{counts.get('paper', 0)} | {counts.get('industry', 0)} | {cell} |"
    )
    body = [rows[d] for d in sorted(rows, reverse=True)]
    index_path.write_text("\n".join(["# AI 资讯归档索引", ""] + header + body + [""]), encoding="utf-8")


# ----------------------------- 定时配置 -----------------------------

def load_config() -> dict:
    cfg = dict(DEFAULT_CONFIG)
    if CONFIG_PATH.exists():
        try:
            cfg.update(json.loads(CONFIG_PATH.read_text(encoding="utf-8")))
        except Exception as exc:  # noqa: BLE001
            print(f"⚠ config.json 读取失败，使用默认配置：{exc}")
    return cfg


def save_config(cfg: dict) -> None:
    # 先读现有文件，保留 ai_daily_local.py 写入的周报等配置，避免被覆盖掉
    payload = {}
    if CONFIG_PATH.exists():
        try:
            payload = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            payload = {}
    payload.update({
        "report_time": cfg["report_time"],
        "fetch_time": cfg["fetch_time"],
        "gap_minutes": cfg.get("gap_minutes", 15),
        "window_hours": cfg.get("window_hours", 28),
        "dedupe_days": cfg.get("dedupe_days", 2),
        "python_exe": cfg.get("python_exe", ""),
        "task_prefix": task_prefix(cfg),
        "note": "report_time 为日报的目标时间（若你有外部写稿层，如定时任务或自建脚本，保持与它一致）；"
                "fetch_time 为本地抓取时间，由改时间命令自动写入 Windows 计划任务；"
                "python_exe 为计划任务使用的解释器，留空则自动探测；"
                "task_prefix 为计划任务名前缀，避免和别人装的任务重名。"
                "llm 段为外部大模型写稿参数（密钥走环境变量，不写进文件）。",
    })
    if "llm" in cfg:
        payload["llm"] = cfg["llm"]
    CONFIG_PATH.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def task_prefix(cfg: dict | None = None) -> str:
    """计划任务名前缀，可在 config.json 里改，避免和别人装的任务重名。"""
    cfg = cfg if cfg is not None else load_config()
    raw = str(cfg.get("task_prefix") or TASK_PREFIX_DEFAULT)
    cleaned = re.sub(r'["\'\\\\/:*?<>|]', "", raw).strip()
    return cleaned or TASK_PREFIX_DEFAULT


def task_name(cfg: dict | None = None) -> str:
    return f"{task_prefix(cfg)}-抓取"


def load_provider() -> dict:
    """读取可选的外部写稿层绑定（providers/doubao.json 之类），没有就返回空。"""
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
    m = re.fullmatch(r"(\d{1,2})[:：](\d{1,2})", value.strip())
    if not m:
        raise ValueError(f"时间格式应为 HH:MM，例如 08:30，收到：{value}")
    hour, minute = int(m.group(1)), int(m.group(2))
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError(f"时间超出范围：{value}")
    return f"{hour:02d}:{minute:02d}"


def shift_minutes(hhmm: str, delta: int) -> str:
    base = datetime(2000, 1, 1, int(hhmm[:2]), int(hhmm[3:])) + timedelta(minutes=delta)
    return base.strftime("%H:%M")


def _ps_exe() -> str:
    """找 PowerShell 可执行文件。计划任务里的 PATH 可能很干净，不能只依赖 'powershell'。"""
    for cand in (shutil.which("powershell"), shutil.which("pwsh"),
                 r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"):
        if cand and Path(cand).exists():
            return str(cand)
    return "powershell"


def run_powershell(script: str, timeout: int = 90) -> tuple[int, str]:
    """执行 PowerShell 片段，返回 (returncode, stdout)。"""
    with tempfile.NamedTemporaryFile("w", suffix=".ps1", delete=False, encoding="utf-8-sig") as fh:
        fh.write("$ErrorActionPreference='Stop'\n[Console]::OutputEncoding=[Text.Encoding]::UTF8\n")
        fh.write(script)
        ps_path = fh.name
    try:
        proc = subprocess.run(
            [_ps_exe(), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", ps_path],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
            creationflags=CREATE_NO_WINDOW,
        )
        return proc.returncode, ((proc.stdout or "") + (proc.stderr or "")).strip()
    finally:
        Path(ps_path).unlink(missing_ok=True)


def task_snapshot(cfg: dict | None = None) -> dict:
    name = task_name(cfg)
    code, out = run_powershell(
        f"$t = Get-ScheduledTask -TaskName '{name}' -ErrorAction SilentlyContinue\n"
        "if (-not $t) { 'STATE=MISSING'; exit 0 }\n"
        f"$i = Get-ScheduledTaskInfo -TaskName '{name}'\n"
        "'STATE=' + $t.State\n"
        "'NEXT=' + $(if ($i.NextRunTime) { $i.NextRunTime.ToString('yyyy-MM-dd HH:mm') } else { '-' })\n"
        "'LAST=' + $(if ($i.LastRunTime.Year -gt 2000) { $i.LastRunTime.ToString('yyyy-MM-dd HH:mm') } else { '-' })\n"
        "'RESULT=' + $i.LastTaskResult\n"
        "if ($t.Actions.Count -gt 0) { 'EXE=' + $t.Actions[0].Execute }\n"
    )
    info = {}
    for line in out.splitlines():
        if "=" in line:
            key, _, val = line.partition("=")
            info[key.strip()] = val.strip()
    if code != 0:
        info["STATE"] = info.get("STATE") or "UNKNOWN"
        info["ERROR"] = out[:200]
    return info


def exe_usable(path: str | None) -> bool:
    """计划任务里的解释器是否长期可靠（排除沙箱/系统商店别名）。"""
    if not path:
        return False
    if "sandbox_runtime" in path.lower() or "\\windowsapps\\" in path.lower():
        return False
    return Path(path).exists()


def pick_python(task_exe: str | None, cfg: dict) -> str:
    """挑一个稳定的解释器给计划任务用，避免把沙箱/临时解释器写进任务。"""
    for candidate in (task_exe, cfg.get("python_exe"), sys.executable, shutil.which("python")):
        if exe_usable(candidate):
            return str(candidate)
    return sys.executable


def ensure_task(hhmm: str, window_hours: int, cfg: dict, force_rebuild: bool = False) -> tuple[bool, str]:
    """把抓取任务设置到指定时间：优先改触发器（保留原任务），任务不存在则重建。"""
    name = task_name(cfg)
    snap = task_snapshot(cfg)
    script_path = Path(__file__).resolve()

    if not force_rebuild and snap.get("STATE") not in (None, "", "MISSING"):
        code, _ = run_powershell(
            f"$trigger = New-ScheduledTaskTrigger -Daily -At '{hhmm}'\n"
            f"Set-ScheduledTask -TaskName '{name}' -Trigger $trigger | Out-Null\n"
            "'OK'\n"
        )
        if code == 0:
            return True, f"已更新现有计划任务「{name}」的触发时间"

    py_exe = gui_python(pick_python(None if force_rebuild else snap.get("EXE"), cfg))
    code, out = run_powershell(
        f"$action = New-ScheduledTaskAction -Execute '{py_exe}' "
        f"-Argument '\"{script_path}\" fetch' -WorkingDirectory '{BASE_DIR}'\n"
        f"$trigger = New-ScheduledTaskTrigger -Daily -At '{hhmm}'\n"
        "$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable "
        "-ExecutionTimeLimit (New-TimeSpan -Minutes 20) -MultipleInstances IgnoreNew\n"
        f"Register-ScheduledTask -TaskName '{name}' -Action $action -Trigger $trigger "
        "-Settings $settings -Description '每天抓取AI资讯，写入 ai-news/daily' -Force | Out-Null\n"
        "'OK'\n"
    )
    if code == 0:
        return True, f"已重建计划任务「{name}」（解释器 {py_exe}）"
    return False, out[:300]


def delete_named_task(name: str) -> tuple[bool, str]:
    code, out = run_powershell(
        f"Unregister-ScheduledTask -TaskName '{name}' -Confirm:$false -ErrorAction Stop\n'OK'\n")
    return code == 0, (f"已删除旧任务「{name}」" if code == 0 else out[:300])


def cmd_set_time(args) -> int:
    cfg = load_config()
    try:
        if args.fetch_only:
            fetch_time = normalize_hhmm(args.fetch_only)
            report_time = cfg["report_time"]
            gap = None
        else:
            if not args.time:
                print("请给出目标时间，例如：python ai_news.py set-time 08:30")
                return 2
            report_time = normalize_hhmm(args.time)
            gap = args.gap if args.gap is not None else int(cfg.get("gap_minutes", 15))
            fetch_time = shift_minutes(report_time, -gap)
    except ValueError as exc:
        print(f"❌ {exc}")
        return 2

    print(f"[1/3] 目标：日报 {report_time} ｜ 本地抓取 {fetch_time}")

    old_prefix = task_prefix(cfg)
    old_name = f"{old_prefix}-抓取"
    if getattr(args, "prefix", None):
        cfg["task_prefix"] = task_prefix({"task_prefix": args.prefix})
    new_name = task_name(cfg)
    if new_name != old_name:
        print(f"[改名] 计划任务：{old_name} → {new_name}")

    ok, msg = ensure_task(fetch_time, int(cfg.get("window_hours", 24)), cfg, force_rebuild=args.force_rebuild)
    print(f"[2/3] 计划任务：{msg}")
    if not ok:
        print("      修改失败，请检查是否被组策略限制，或手动执行 ai_news.py status 查看。")
        return 1
    if new_name != old_name:
        gone, gone_msg = delete_named_task(old_name)
        print(f"      {gone_msg}" if gone else f"      旧任务没删掉（可手动删）：{gone_msg}")
    snap = task_snapshot(cfg)

    # 任务里的解释器指向沙箱时会失效，顺手纠正为稳定解释器
    if snap.get("STATE") not in (None, "", "MISSING") and not exe_usable(snap.get("EXE")):
        fixed, fix_msg = ensure_task(fetch_time, int(cfg.get("window_hours", 24)), cfg, force_rebuild=True)
        if fixed:
            print(f"      顺带修正了解释器：{fix_msg}")
        snap = task_snapshot(cfg)

    cfg["fetch_time"] = fetch_time
    cfg["report_time"] = report_time
    if gap is not None:
        cfg["gap_minutes"] = gap
    if snap.get("EXE"):
        cfg["python_exe"] = snap["EXE"]
    save_config(cfg)

    # 本地兜底任务的时间跟随日报时间（兜底工具存在时自动同步，失败不影响主流程）
    fallback_time = None
    try:
        import ai_daily_local as fallback
        fallback_time = shift_minutes(report_time, fallback.GRACE_MINUTES)
        ok_fb, msg_fb = fallback.ensure_task(
            fallback_time, fallback.pick_python(cfg, snap.get("EXE")))
        print(f"[兜底] {fallback_time} 本地兜底任务：{msg_fb}")
    except Exception as exc:  # noqa: BLE001
        print(f"[兜底] 未同步本地兜底任务（{type(exc).__name__}: {exc}），不影响主流程")

    print(f"[3/3] 已保存 config.json ｜ 计划任务状态 {snap.get('STATE', '?')} ｜ 下次抓取 {snap.get('NEXT', '-')}")

    if not args.fetch_only:
        provider = load_provider()
        print("")
        if provider.get("writer") == "scheduled_task":
            task_label = provider.get("task_name") or "外部写稿任务"
            print(f"还剩一步：写稿层「{task_label}」的时间要同步到 {report_time}")
            hint = str(provider.get("sync_hint") or "").replace("{report_time}", report_time)
            if hint:
                print(f"  {hint}")
        else:
            print(f"写稿层（可选）：接了外部写稿（大模型 / 脚本 / 人）就同步到 {report_time}；")
            print("  本地兜底任务排在它之后，写稿层缺席时自动补一份。")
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
    print("当前配置（config.json）")
    print(f"  日报时间    {cfg.get('report_time')}   ← 写稿层目标时间（可选）")
    print(f"  抓取时间    {cfg.get('fetch_time')}   ← 本地 Windows 计划任务")
    print(f"  提前量      {cfg.get('gap_minutes')} 分钟")
    print(f"  时间窗口    {cfg.get('window_hours')} 小时（比 24 小时略宽，留重叠防漏）")
    print(f"  跨天去重    {cfg.get('dedupe_days', 2)} 天（重叠窗口里已收录的条目不再进清单）")
    print(f"  任务前缀    {task_prefix(cfg)}   ← 任务名：「{task_name(cfg)}」等")
    provider = load_provider()
    llm = cfg.get("llm") or {}
    if provider.get("writer") == "scheduled_task":
        print(f"  写稿层      {provider.get('task_name') or '外部定时任务'}（scheduled_task）")
    elif llm.get("provider") not in (None, "", "none"):
        key_env = llm.get("api_key_env") or ""
        has_key = bool(os.environ.get(key_env)) if key_env else False
        print(f"  写稿层      大模型 {llm.get('provider')} / {llm.get('model') or '未指定模型'}"
              f"（密钥{'已设置' if has_key else '未设置：' + key_env}）")
    else:
        print("  写稿层      未配置（只跑抓取 + 本地规则兜底）")
    print("")
    print("本地抓取任务")
    print(f"  状态        {snap.get('STATE', '未知')}")
    print(f"  下次运行    {snap.get('NEXT', '-')}")
    print(f"  上次运行    {snap.get('LAST', '-')}（结果码 {snap.get('RESULT', '-')}"
          + (f"，{result_hint(snap.get('RESULT'))}" if result_hint(snap.get('RESULT')) else "")
          + "）")
    if snap.get("EXE"):
        print(f"  解释器      {snap.get('EXE')}")
    if snap.get("ERROR"):
        print(f"  异常        {snap.get('ERROR')}")
    reports = sorted(DAILY_DIR.glob("*.md")) if DAILY_DIR.exists() else []
    reports = [p for p in reports if re.fullmatch(r"\d{4}-\d{2}-\d{2}\.md", p.name)]
    print("")
    print(f"已有日报    {len(reports)} 份" + (f"，最新 {reports[-1].stem}" if reports else ""))
    return 0


# ----------------------------- CLI -----------------------------

def existing_item_count(day: str) -> int:
    """当天已有 JSON 的条目数；读不到就算 0。断网时用它判断该不该覆盖。"""
    path = DATA_DIR / f"{day}.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return len(data.get("items") or [])
    except Exception:  # noqa: BLE001
        return 0


def cmd_fetch(args) -> int:
    cfg = load_config()
    day = datetime.now().astimezone().strftime("%Y-%m-%d")
    hours = args.hours if args.hours is not None else int(cfg.get("window_hours", 28))
    dedupe_days = args.dedupe_days if args.dedupe_days is not None else int(cfg.get("dedupe_days", 2))
    print(f"[1/4] 抓取 {len(FEEDS)} 个源（最近 {hours} 小时）...")
    items, errors = collect(hours, args.workers)
    items = dedupe(items)
    fetched = len(items)          # 跨天去重前的条数，用来判断"是不是断网/退化"
    # 分类升序 + 组内时间降序（稳定排序两步走）
    items.sort(key=lambda i: i["published"] or "", reverse=True)
    items.sort(key=lambda i: CATEGORY_ORDER.index(i["category"]))

    # 断网 / 大面积失败时，不要用空文件把当天已有的好数据盖掉
    prev = existing_item_count(day)
    if not fetched and prev:
        print(f"[2/4] ❌ {len(errors)}/{len(FEEDS)} 个源全部失败，当天已有 {prev} 条存档，"
              f"本次结果丢弃，保留原文件不动")
        print("      （断网时属正常：等网络恢复后再跑 fetch，或直接跑 ai_daily_local.py daily 补）")
        return 3
    if fetched and prev >= 20 and fetched < 10:
        print(f"[2/4] ⚠ 本次只抓到 {fetched} 条，当天已有 {prev} 条，判定为网络退化，"
              f"保留已有数据不动")
        return 4

    # 跨天去重：窗口比一天宽，重叠部分靠这里消化，避免同一条新闻连着两天进日报
    cross = 0
    if dedupe_days > 0:
        items, cross = drop_seen(items, dedupe_days)

    raw_path = write_outputs(items, errors, hours, day, cross_dedup=cross)
    print(f"[2/4] 去重后 {len(items)} 条"
          + (f"（跨天去重 {cross} 条）" if cross else "")
          + f"，失败 {len(errors)} 个源")
    if errors:
        for err in errors:
            print(f"      - {err['source']}: {err['error'][:100]}")
    print(f"[3/4] 已写入 {raw_path}")
    if not fetched:
        print(f"      ⚠ 本次 0 条（失败 {len(errors)}/{len(FEEDS)} 个源），多半是断网，网络恢复后重跑 fetch")
        return 3

    # 补抓：前几天缺档/条目异常时，用更长窗口回填，免得那一整天永久空掉
    if getattr(args, "no_catchup", False):
        print("[4/4] 补抓：已跳过（--no-catchup）")
    else:
        try:
            res = catchup_archives(max(dedupe_days, 1), quiet=True)
            if res["filled"]:
                print("[4/4] 补抓：" + "，".join(f"{d} 补回 {n} 条" for d, n in res["filled"]))
            elif res["skipped"]:
                print("[4/4] 补抓检查：最近两日存档正常")
            else:
                detail = "；".join(f"{d} {r}" for d, r in res["targets"])
                print(f"[4/4] 补抓：{detail}，本次没补到新条目"
                      + (f"（{res['error']}）" if res.get("error") else ""))
        except Exception as exc:  # noqa: BLE001
            print(f"[4/4] 补抓失败（不影响主流程）：{type(exc).__name__}: {exc}")
    return 0


def cmd_catchup(args) -> int:
    days = args.days
    res = catchup_archives(days, dry_run=args.dry_run)
    if res["skipped"]:
        print(f"补抓检查：最近 {days} 天存档正常，不需要补抓")
        for day, _ok, note in res["checked"]:
            print(f"  {day}  {note}")
        return 0
    print("检查结果：")
    for day, ok, note in res["checked"]:
        print(f"  {day}  {'正常' if ok else '异常：' + note}")
    if args.dry_run:
        print("（演练模式，未抓取、未写文件）")
        return 0
    if res["filled"]:
        print("已补抓：" + "，".join(f"{d} {n} 条" for d, n in res["filled"]))
        print("补出日报：python ai_daily_local.py backfill --days " + str(days))
        return 0
    print("没补到可用条目" + (f"：{res['error']}" if res.get("error") else ""))
    return 3


def cmd_feeds(_args) -> int:
    for feed in FEEDS:
        print(f"{feed['name']:<16} {CATEGORIES[feed['category']]:<14} {feed['url']}")
    return 0


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="AI 资讯抓取器（RSS 聚合 → Markdown）")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_fetch = sub.add_parser("fetch", help="抓取并生成当日清单")
    p_fetch.add_argument("--hours", type=int, default=None, help="时间窗口，默认取 config.json（默认 28 小时）")
    p_fetch.add_argument("--workers", type=int, default=8, help="并发数，默认 8")
    p_fetch.add_argument("--dedupe-days", dest="dedupe_days", type=int, default=None,
                         help="跨天去重天数，默认取 config.json（2 天，0 表示关闭）")
    p_fetch.add_argument("--no-catchup", dest="no_catchup", action="store_true",
                         help="跳过抓取后的补抓检查（检查前几天是否缺档）")
    p_fetch.set_defaults(func=cmd_fetch)
    p_catch = sub.add_parser("catchup", help="检查前几天存档，缺档/异常时用更长窗口补抓")
    p_catch.add_argument("--days", type=int, default=2, help="检查最近几天，默认 2")
    p_catch.add_argument("--dry-run", dest="dry_run", action="store_true", help="只检查不抓取")
    p_catch.set_defaults(func=cmd_catchup)
    p_feeds = sub.add_parser("feeds", help="查看源列表")
    p_feeds.set_defaults(func=cmd_feeds)
    p_time = sub.add_parser("set-time", help="修改每日执行时间（自动同步本地抓取任务）")
    p_time.add_argument("time", nargs="?", help="日报时间，如 08:30")
    p_time.add_argument("--gap", type=int, default=None, help="抓取提前量（分钟），默认取 config.json")
    p_time.add_argument("--fetch-only", dest="fetch_only", default=None, help="只改抓取时间，如 --fetch-only 07:00")
    p_time.add_argument("--prefix", "--task-prefix", dest="prefix", default=None,
                        help="计划任务名前缀，默认 AI资讯日报；改名会重建任务并删掉旧名任务")
    p_time.add_argument("--force-rebuild", dest="force_rebuild", action="store_true",
                        help="强制重建任务（换解释器 / 修任务设置时用）")
    p_time.set_defaults(func=cmd_set_time)
    p_status = sub.add_parser("status", help="查看定时配置与任务状态")
    p_status.set_defaults(func=cmd_status)
    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
