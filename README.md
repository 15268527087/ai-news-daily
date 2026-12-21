# ai-news-daily

> 本地优先的 AI 资讯流水线：RSS 抓取存档 → 中文日报 → 周报汇总。
> 零第三方依赖（纯标准库），断网 / 平台挂掉也能出报，Windows 一条命令装好定时任务。

设计上只有两件事重要：**每天一定有一份东西可读**，以及**每条都带得出处链接**。

产出长什么样：见 [`examples/sample-daily.md`](examples/sample-daily.md) 和 [`examples/sample-weekly.md`](examples/sample-weekly.md)。

## 它在做什么

```
RSS 源（18 个，可增删）
      │  ai_news.py fetch
      ▼
daily/2026-12-20.raw.md        原始清单（按四大方向粗分、去重、带原文链接）
daily/data/2026-12-20.json     同名结构化数据（供下游程序读）
      │  写稿层：外部大模型 / 平台定时任务 / 本地规则引擎
      ▼
daily/2026-12-20.md            中文日报（速览 + 四个分类 + 为什么值得关注）
      │  ai_daily_local.py weekly
      ▼
weekly/2026-W51.md             周报（一句话总结 + 主线 + Top 10）
```

三层，互相兜底：

| 部分 | 做什么 | 默认触发 |
| --- | --- | --- |
| `ai_news.py` | 抓 18 个 RSS 源 → 关键词分类去重 → 写原始清单 + JSON + 维护索引 | Windows 计划任务每天 20:15 |
| 写稿层（可选） | 读原始清单 → 写中文日报（速览、分类摘要、点评、英文标题翻译） | 由你选：外部大模型 / 平台定时任务 / 不开 |
| `ai_daily_local.py` | 本地规则引擎：写稿层缺席时自己出一份中文日报 | Windows 计划任务每天 20:40 |
| `ai_daily_local.py weekly` | 周报：汇总本周存档，出主线、Top 10、每日概览 | 可选，每周日 21:00 |

**默认配置不依赖任何平台**：不配大模型、不放 `providers/*.json`，工具就是「抓取 + 本地规则日报 + 周报」，完全离线可用。

## 为什么写稿层是可插拔的

`ai_news.py` 只负责「把事实抓回来」，写稿层只负责「把事实写成文章」，中间用文件约定：写稿层读 `daily/<日期>.raw.md`，写 `daily/<日期>.md`。

好处是平台挂了、模型额度用完、或者你根本没配写稿层，本地规则引擎仍然按同一套结构产出，不会出现「今天没日报」。

## 环境要求

- Python 3.9+（只用标准库）
- Windows 10/11（定时任务部分依赖 PowerShell 的 `ScheduledTasks` 模块；macOS / Linux 见文末）
- 不需要 API Key 也能跑；要大模型写稿才需要

## 快速开始

```powershell
# 1. 先手动跑一次，确认网络和源都通
python ai_news.py fetch

# 2. 出一份本地日报（规则引擎，不需要任何 Key）
python ai_daily_local.py daily

# 3. 注册定时任务（抓取 + 本地兜底），默认前缀 AI资讯日报
python ai_news.py set-time 20:30
python ai_daily_local.py install

# 4. 看状态
python ai_news.py status
python ai_daily_local.py status
```

换时间一条命令，不用碰 cron：

```powershell
python ai_news.py set-time 08:30                # 日报 08:30 → 抓取自动 08:15 → 兜底自动 08:40
python ai_news.py set-time 08:30 --gap 30       # 抓取提前量 30 分钟
python ai_news.py set-time --fetch-only 07:00   # 只调抓取
```

## 命令一览

抓取（`ai_news.py`）：

| 命令 | 作用 |
| --- | --- |
| `fetch [--hours N] [--workers N]` | 抓最近 N 小时（默认取配置的 24），写原始清单 + JSON |
| `feeds` | 列出所有源和分类 |
| `set-time HH:MM [--gap N] [--prefix 名] [--force-rebuild]` | 改时间，同时同步计划任务与兜底任务 |
| `set-time --fetch-only HH:MM` | 只改抓取时间 |
| `status` | 看配置、任务状态、写稿层是否就绪 |

日报 / 周报 / 任务（`ai_daily_local.py`）：

| 命令 | 作用 |
| --- | --- |
| `daily [--date D] [--force] [--engine auto\|llm\|ollama\|rule]` | 出日报；`auto` 顺序是 llm → ollama → rule |
| `backfill [--days N]` | 补最近 N 天缺的日报 |
| `weekly [--week 2026-W51\|this\|last] [--force]` | 出周报；缺周一/周二会自动补上一周 |
| `install [--at HH:MM] [--prefix 名]` / `uninstall` | 注册 / 删除本地兜底任务 |
| `weekly-schedule on\|off [--at HH:MM] [--prefix 名]` | 开 / 关周报任务 |
| `llm [--provider P] [--base-url U] [--model M] [--api-key-env V] [--reset]` | 配置外部大模型写稿（公开参数落 `config.json`） |
| `status` | 看任务、写稿层、大模型配置、最新日报 |

## 目录结构

```
ai-news-daily/
├── ai_news.py                  # 抓取（零依赖）
├── ai_daily_local.py           # 本地日报 / 周报 / 计划任务 / 大模型写稿
├── config.example.json         # 配置样例（复制成 config.json）
├── providers/                  # 写稿层绑定（可选，只提交 *.example.json）
│   ├── doubao.example.json     # 豆包定时任务样例（默认不启用）
│   └── script.example.json     # 自有脚本 / 服务样例
├── examples/
│   ├── sample-daily.md         # 日报产出样例
│   └── sample-weekly.md        # 周报产出样例
├── daily/
│   ├── index.md                # 归档索引（自动维护，入库）
│   ├── 2026-12-20.md           # 中文日报
│   ├── 2026-12-20.raw.md       # 原始清单（按四大方向分组）
│   └── data/2026-12-20.json    # 结构化数据，便于二次处理
├── weekly/
│   ├── index.md
│   └── 2026-W51.md
└── logs/                       # 每次运行的日志
```

`daily/*` 与 `weekly/*` 的实际内容默认不入库（版权归各发布方），只保留两份 `index.md`；样例放在 `examples/`。

## 配置

`config.json`（从 `config.example.json` 复制）：

| 字段 | 含义 |
| --- | --- |
| `report_time` | 日报目标时间（写稿层用） |
| `fetch_time` | 抓取时间 |
| `gap_minutes` | 抓取相对日报的提前量 |
| `window_hours` | 每次抓取回看多少小时 |
| `task_prefix` | 计划任务名前缀，默认 `AI资讯日报` |
| `python_exe` | 计划任务用的解释器，留空自动探测 |
| `llm` | 外部大模型参数（公共层）：`provider` / `base_url` / `model` / `api_key_env` / `timeout` / `temperature` |

### 任务名冲突：`--task-prefix`

Windows 计划任务是全机共享的名字空间，同机装两份、或与别人共用一台机器就会互相顶掉。所以任务名统一加前缀：

```powershell
python ai_news.py set-time 20:30 --task-prefix 我的AI日报
python ai_daily_local.py install --prefix 我的AI日报
python ai_daily_local.py weekly-schedule on --prefix 我的AI日报
```

`--task-prefix` 与 `--prefix` 等价。改名时先注册新任务、再删掉旧名字的任务；前缀里的 `" \ / : * ? < > |` 会被自动清掉，空值回落到 `AI资讯日报`。

## 写稿层：外部大模型（公共层）

任何 OpenAI 兼容的 `/chat/completions` 端点都能用（DeepSeek、通义、Moonshot、vLLM、one-api 等）：

```powershell
python ai_daily_local.py llm --provider openai --base-url https://api.deepseek.com/v1 --model deepseek-chat
$env:AI_NEWS_API_KEY = "sk-..."          # 变量名可用 --api-key-env 改成别的
python ai_daily_local.py daily --engine llm
```

约定：

- **密钥只从环境变量读，不落盘**；`config.json` 里只有变量名 `api_key_env`；
- 大模型输出逐行过链接白名单：出现原始清单里没有的 URL 就整行丢弃，丢完不足 3 条判定失败并自动回退规则引擎——宁可少写，不编链接；
- 文末统计行由脚本按真实数据重算，不采信模型自报的数字；
- `python ai_daily_local.py llm --reset` 关掉，回到纯本地。

## 写稿层：平台定时任务（`providers/`，默认不用）

如果写稿层是某个平台的定时任务（豆包、其他 agent 平台），把绑定信息写成 JSON 放进 `providers/`：

```powershell
copy providers\doubao.example.json providers\doubao.json
```

```json
{
  "writer": "scheduled_task",
  "task_name": "豆包定时任务 · AI资讯日报",
  "sync_hint": "在豆包对话里说一句「把 AI 资讯日报改到 {report_time}」"
}
```

- 只有带 `writer` 字段的 `*.json` 才生效，`*.example.json` 永远只是样例；
- `writer` 为 `scheduled_task` 时，`set-time` 结束后会打印写稿任务的同步提示（`{report_time}` 替换成目标时间）；
- **目录里没有真实 JSON 就等于没有绑定**，工具不会去找任何平台，也不会因为平台缺席而报错；
- `writer` 写成别的值（如 `external_script`）只得到一条通用提示，不触发任何自动化动作。

## 加源 / 减源

编辑 `ai_news.py` 顶部的 `FEEDS`：

```python
{"name": "显示名", "url": "https://example.com/feed", "category": "model",
 "ai_only": False, "max": 10}
```

- `category`：`model` / `agent` / `paper` / `industry`，关键词判不出时的兜底分类
- `ai_only`：`True` 表示泛科技源，标题必须命中 AI 关键词才收录
- `max`：单源单次上限

改完 `python ai_news.py feeds` 确认，再 `fetch` 试跑。

## 断网 / 抓取失败时会发生什么

| 场景 | 行为 | 退出码 |
| --- | --- | --- |
| 联网正常 | 抓取 → 写 raw + json + 索引 | 0 |
| 断网，但当天已有存档 | 本次结果直接丢弃，**不覆盖**已有 raw / json / 索引；`daily` 仍可用存档离线出日报（规则引擎不联网） | fetch 3 ／ daily 0 |
| 断网，且当天没有任何存档 | 只写一份带失败源清单的空 raw 留痕，**不生成空日报** | fetch 3 ／ daily 5 |
| 只抓到个位数、当天已有 ≥20 条 | 判定网络退化，保留原有数据 | 4 |
| 外部大模型连不上 | 自动回退本地规则引擎，日报照出 | 0 |

非 0 退出码会记进计划任务的「上次结果」，`status` 会把它翻成人话，例如「全部源抓取失败（多半断网），当天已有数据未覆盖」。

**结论**：断网不会崩，也不会把已有的好数据冲掉；只要当天或前几天有存档，日报仍然出得来。真正受影响的只有「完全没存档 + 断网」这一天，脚本会明确报失败而不是产出一份空日报。

## 已知限制

- RSS 只有 24 小时窗口，某天没开机就永久缺那一天；周报会如实列出「缺数据日期」，不用空数据充数。
- 部分源不稳定（结构损坏、SSL 中断、403 / 502），失败会记进 `daily/*.raw.md` 的失败源清单，不影响其他源。
- 抓取与定时任务依赖 Windows PowerShell 的 `ScheduledTasks` 模块；抓取和日报生成的逻辑本身跨平台。
- 规则引擎的「要点」是从标题和摘要里抽的句子，不如大模型通顺——它是兜底，不是主力。

## macOS / Linux

抓取和日报生成只用标准库，可以直接跑：

```bash
python3 ai_news.py fetch
python3 ai_daily_local.py daily
```

定时用 cron 或 systemd timer 包一层（脚本里的 `install` / `weekly-schedule` 只支持 Windows）。

## 许可

MIT，见 [LICENSE](LICENSE)。
