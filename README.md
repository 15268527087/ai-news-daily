# AI 资讯日报工具

每天自动抓取 AI 相关资讯，整理成 Markdown 存档。三层，互相兜底：

| 部分 | 做什么 | 触发方式 |
| --- | --- | --- |
| `ai_news.py` | 抓 18 个 RSS 源 → 归类去重 → 写原始清单 + 结构化 JSON | Windows 计划任务每天 20:15，也可手动跑 |
| 豆包定时任务 | 读原始清单 → 写中文日报（速览 + 分类摘要 + 点评 + 英文翻译） | 每天 20:30（本机执行） |
| `ai_daily_local.py` | **本地兜底**：豆包没出日报时，自己抓、自己写一份中文日报 | Windows 计划任务每天 20:40 |
| `ai_daily_local.py weekly` | **周报**：汇总本周（周一至周日）的存档，出主线、Top 10、高频主题、每日概览 | 可选：Windows 计划任务每周日 21:00（周日没跑，周一/周二自动补上一周） |

设计原则：抓取永远在本地（不依赖云端），写稿先让豆包写（质量高、会翻译英文），豆包缺席时本地规则引擎补位，保证每天都有东西看；周报纯本地聚合，不依赖豆包。时间窗口是滚动 28 小时（留重叠防漏），重叠部分靠跨天去重消化，前两天的缺档会自动回补。

## 目录结构

```
ai-news/
├── ai_news.py              # 抓取脚本（只用标准库，零依赖）
├── ai_daily_local.py       # 本地兜底日报（规则引擎，零依赖、可完全离线）
├── config.json             # 时间配置唯一源
├── README.md
├── logs/                   # 兜底任务每次运行的日志
├── weekly/                 # 周报
│   ├── index.md            # 周报索引
│   └── 2026-W51.md         # 某一周的周报（ISO 周编号）
└── daily/
    ├── index.md            # 归档索引（脚本自动维护）
    ├── 2026-12-16.md       # 中文日报（豆包版优先，缺失时是本地兜底版）
    ├── 2026-12-16.raw.md   # 原始清单（按四大方向分组）
    └── data/2026-12-16.json # 结构化数据，方便二次处理
```

## 手动用法

```powershell
cd <你的目录>\ai-news

python ai_news.py fetch                 # 抓最近 28 小时（窗口取 config.json）
python ai_news.py fetch --hours 48      # 覆盖两天
python ai_news.py catchup               # 检查最近两天，缺档时用长窗口回补
python ai_news.py catchup --dry-run     # 只看要不要补，不抓取
python ai_news.py feeds                 # 查看所有源
```

同一天重复运行会覆盖当天文件，不会产生重复条目。

### 为什么窗口是 28 小时，而不是 24

窗口是"每次运行现场往前推 N 小时"，不是按自然日切。所以：

- 今晚 21:00 发的稿，今天的窗口已经过去了，会落进明天的窗口 —— **不会漏**；
- 窗口比 24 小时宽 4 小时，是为了在"某天跑早了/跑晚了"的时候留出重叠，不撕出时间缝；
- 重叠部分靠**跨天去重**消化：`fetch` 会读最近 `dedupe_days`（默认 2 天）的 `data/*.json`，已经收过的链接不再进今天的清单，所以同一条新闻不会连着两天进日报。

### 缺档补抓：`catchup`

某天没开机、断网、抓取全挂，那一天的窗口第二天就跳过去了。`fetch` 结束时会自动检查最近两天：

| 情况 | 判定 |
| --- | --- |
| 没有 `data/日期.json` | 缺档 |
| 条目 < 20 条 | 条目异常偏少 |
| 失败源 > 2 个 | 抓取质量太差 |
| 数据里带 `🔁 补抓` 备注 | 视为已处理，不再反复重试 |

命中就按缺口天数拉一个更长窗口（约 26～48 小时），只把**发布于那一天**的条目写回那天的 `raw.md` / `json`，不动已经正常的日期、也不覆盖已有条目。补回存档后，`python ai_daily_local.py backfill` 就能把那天缺的日报补出来。

```powershell
python ai_news.py catchup --days 2      # 手动补最近两天
python ai_news.py fetch --no-catchup    # 本次抓取不做补抓检查
```

注意：单源有 `max` 上限，回补窗口越长，勤更的源越容易被上限截断，所以补抓只擅长补"最近一两天"。

## 本地兜底：豆包不可用时自己出日报

```powershell
python ai_daily_local.py daily              # 出今天的日报（豆包版已存在则自动跳过）
python ai_daily_local.py daily --force      # 强制用本地版覆盖
python ai_daily_local.py daily --date 2026-12-15   # 补某一天
python ai_daily_local.py install            # 注册/更新兜底计划任务（日报时间 +10 分钟）
python ai_daily_local.py install --at 21:40 # 指定兜底时间
python ai_daily_local.py status             # 看任务状态、今日是否已有日报
python ai_daily_local.py uninstall          # 删掉兜底任务
```

`daily` 的执行逻辑：

1. 当天 `data/*.json` 不存在或不足 20 条 → 现场重新抓一次（等于把抓取层也兜住了）；
2. 当天 `daily/*.md` 已存在且不是本地版（`- **` 条目 ≥ 8）→ 判定豆包已经写完，直接跳过，不覆盖；
3. 否则用规则引擎生成日报：按「时效 + 源权重 + 关键词热度」打分，分类各挑 3-6 条，给出中文要点，文末补来源统计。

**自动补跑**：`daily` 每次运行前会先做两件事——① 检查最近两天有没有缺档，缺了先 `catchup` 回补存档；② 检查「有存档但没有日报」的日子，先补一份，文件开头标 `🔁 补跑`。所以豆包定时任务超时、没跑、电脑晚开机，都不必手动去救——20:40 的兜底任务会把窟窿填上。

前提是当天的抓取存档（`daily/data/日期.json`）还在。两天以内的缺口能靠 `catchup` 回补；更早的 RSS 已经滚不到了，会如实跳过。

```powershell
python ai_daily_local.py backfill            # 手动往回查 7 天，能补的全补
python ai_daily_local.py backfill --days 14  # 查 14 天
python ai_daily_local.py daily --backfill 0  # 本次不补，只出今天的
```

**关于英文条目**：本地没有翻译能力，英文标题保留原文，前面补中文主题标签（如`（开源 / Agent）`），分类和统计都是中文。要读通顺的译文版仍走豆包那条线，本地版的价值是"有总比没有强"。

**如果想用本地大模型写**：装了 Ollama 的话 `--engine auto` 会自动识别并改用它生成（默认取第一个模型），生成后会校验输出里每个链接都必须在原始条目中，出现编造链接的行整行丢弃；模型不可用或输出不合格自动退回规则引擎。指定模型：`--model qwen3:8b`。

**日志**：每次运行写 `logs/YYYY-MM-DD.log`，包含抓了多少条、哪些源失败、跳过还是生成。

## 周报：每周日汇总这周

```powershell
python ai_daily_local.py weekly                 # 本周周报（周一起算）——周日自动跑的就是这条
python ai_daily_local.py weekly --week this --force  # 本周已存在也重写（人工改过想重生成时用）
python ai_daily_local.py weekly --week last     # 补上一周的

python ai_daily_local.py weekly-schedule on     # 开启定时：每周日 21:00
python ai_daily_local.py weekly-schedule on --day 周日 --at 20:00   # 自定义星期与时间
python ai_daily_local.py weekly-schedule off    # 关掉定时（手动生成不受影响）
python ai_daily_local.py weekly-schedule status # 看开关、下次运行、已有周报
```

**已生成的周报不会被覆盖**：`weekly` 发现目标周的 `.md` 已存在就直接跳过（除非加 `--force`），所以人工精修过的周报不会被定时任务冲掉；只有 0 条目的空壳文件会被当作占位重写。

周报完全由本地存档聚合，不调用豆包也不要网络（用的都是 `daily/data/*.json`）。内容结构：

- **本周概况**：覆盖几天、去重条目数、日均、四方向分布，以及与上周的增减
- **本周主线**：统计各主题（开源模型 / Agent 编排 / RAG / MCP / 融资 / 监管 / 芯片…）命中条目数，取前三，各给 2 个代表标题
- **本周重点 Top 10**：跨天重要性打分（单条最高分 + 每多出现一天加权），单源最多 3 条防刷屏
- **高频主题**：Top 10 主题的词频
- **每日概览**：每天几条 + 当天最值得看的一条
- **论文精选**：本周 arXiv 里挑 5 篇

周一至周日为一个区间，文件按 ISO 周编号命名（如 `2026-W51.md`），落在 `weekly/`，索引在 `weekly/index.md`。

**缺天怎么办**：某天没开机、没抓取，周报会在开头如实列出「缺数据日期」，不会拿空数据充数。RSS 只有 24 小时窗口，历史抓不回来，所以周报质量取决于日常抓取是否稳定。

**周日没开机？周一/周二自动补**：周报任务开着「错过就补跑」，但脚本里的守卫会拦掉误触发——只有周一、周二运行时才会去补上一周，而且上一周的 `.md` 已存在就只记一条日志、不覆盖；周三到周六运行一律跳过（免得产出一份只有两三天的半周文件），想知道本周进展就手动 `weekly --week this --force`。

## 改执行时间

一条命令，不用碰 cron 语法：

```powershell
python ai_news.py set-time 08:30          # 日报 08:30，抓取自动 08:15，兜底自动 08:40
python ai_news.py set-time 08:30 --gap 30 # 抓取提前量改成 30 分钟（→ 08:00）
python ai_news.py set-time --fetch-only 07:00  # 只调抓取时间，不动日报
python ai_news.py status                  # 看当前配置、下次运行时间、上次结果
```

`set-time` 会做四件事：改 `config.json` → 更新 Windows 计划任务 `AI资讯日报-抓取` 的触发时间 → 同步兜底任务 `AI资讯日报-本地兜底` 到「日报时间 +10 分钟」→ 校验解释器路径（指向沙箱临时 Python 时自动纠正，并统一换成同目录的 `pythonw.exe` 以免弹黑框）。

**注意**：豆包里的「AI资讯日报」任务（写日报那一层）时间不由脚本控制，改完后在对话里说一句"把 AI 资讯日报改到 08:30"即可同步。

## 配置文件

`config.json` 是唯一时间源：

| 字段 | 含义 |
| --- | --- |
| `report_time` | AI 日报目标时间，需与豆包定时任务一致 |
| `fetch_time` | 本地抓取时间，由 `set-time` 自动写入计划任务 |
| `gap_minutes` | 抓取相对日报的提前量 |
| `window_hours` | 每次抓取回看多少小时，默认 28（比一天宽，留重叠防漏） |
| `dedupe_days` | 跨天去重天数，默认 2：最近 2 天已收录的链接不再进今天的清单（0 = 关闭） |
| `python_exe` | 计划任务使用的解释器，留空自动探测 |
| `task_prefix` | 计划任务名前缀，默认 `AI资讯日报`，改了就变成 `<前缀>-抓取` / `<前缀>-本地兜底` / `<前缀>-周报` |
| `llm` | 外部大模型写稿参数（公共层，和豆包无关）：`provider` / `base_url` / `model` / `api_key_env` / `timeout` / `temperature` |

## 任务前缀：不和别人的任务重名

计划任务是全机共享的名字空间，同一台机器装两份就会互相顶掉。所以任务名统一加前缀：

```powershell
python ai_news.py set-time 20:30 --prefix 我的AI日报     # 抓取任务改名为「我的AI日报-抓取」，旧名任务自动删掉
python ai_daily_local.py install --prefix 我的AI日报      # 兜底任务改名
python ai_daily_local.py weekly-schedule on --prefix 我的AI日报   # 周报任务改名
python ai_news.py status                                 # 看当前前缀与任务名
```

只想改前缀、不动时间也行（`set-time` 不带时间会提示补时间，所以直接写一遍当前时间最省事）。`--task-prefix` 是 `--prefix` 的同义写法。前缀里的 `" \ / : * ? < > |` 会被自动清掉，空值回落到 `AI资讯日报`。

## 外部大模型写稿（公共层）

写稿层不绑定任何一家，可选的几条路都走同一份产出规范（标题 + 要点 + 来源链接，链接必须在原始清单里）：

| 写稿层 | 怎么开 | 说明 |
| --- | --- | --- |
| 本地规则引擎 | 默认 | 零依赖、完全离线，`daily` 的最后一道兜底 |
| 外部大模型（OpenAI 兼容接口） | `llm` 子命令填参数 | 支持 DeepSeek / 通义 / Moonshot / vLLM / Ollama 的兼容端点 |
| 本地 Ollama | `--engine ollama` | 不联网，但要有模型和显存 |
| 平台定时任务（如豆包） | `providers/*.json` | 见下一节，默认不启用 |

```powershell
# 配一次，参数落在 config.json 的 llm 段；密钥只从环境变量读，不写进文件
python ai_daily_local.py llm --provider openai --base-url https://api.deepseek.com/v1 --model deepseek-chat
$env:AI_NEWS_API_KEY = "sk-..."        # 变量名可用 --api-key-env 改成别的
python ai_daily_local.py llm           # 只看当前状态（是否可用、密钥有没有设）
python ai_daily_local.py llm --reset   # 关掉外部大模型，回到纯本地

python ai_daily_local.py daily --engine llm     # 指定用大模型写；自动顺序是 llm → ollama → rule
```

大模型返回的每一行都会过链接白名单：出现原始条目里没有的 URL 就整行丢弃；丢完不足 3 条就当这次没写成，自动回退规则引擎——不会为了好看编链接。

## 写稿层绑定：providers/（可选）

`providers/` 放「写稿层是谁、任务叫什么、怎么同步时间」这类绑定信息，一个 JSON 一个写稿层。**目录为空就是没有写稿层绑定，工具只跑抓取 + 本地兜底，不依赖豆包。**

```powershell
copy providers\doubao.example.json providers\doubao.json   # 想用豆包时手动复制一份
```

`*.example.json` 只是样例，永远不生效；真正生效的是同目录下的 `*.json`（按文件名排序取第一个带 `writer` 字段的）。样例里的 `{report_time}` 会被替换成当前日报时间，`set-time` 结束后直接打印同步提示。

字段：

| 字段 | 含义 |
| --- | --- |
| `writer` | `scheduled_task` 表示写稿靠某个平台定时任务（如豆包）；不写这个字段的文件会被忽略 |
| `task_name` | 这个写稿任务的显示名，只用于提示文案 |
| `sync_hint` | 改完时间后打印的同步指引，支持 `{report_time}` 占位 |

## 资讯来源（18 个）

- **中文**：量子位、InfoQ 中文、雷锋网、36氪、IT之家、钛媒体
- **英文**：OpenAI News、Google AI Blog、The Verge AI、TechCrunch AI、Ars Technica AI、MarkTechPost、MIT Tech Review、Simon Willison、Latent Space、Hacker News（AI 话题，≥80 分）
- **论文**：arXiv cs.AI、arXiv cs.LG

分类规则：先看强行业信号（融资/收购/监管/诉讼…）归「行业动态」，arxiv 源固定归「论文」，其余按关键词打分落到「模型与产品」「Agent/RAG」「行业动态」。

`ai_daily_local.py` 正常会直接调用 `ai_news.py` 的源表和抓取管道，口径一致；只有 `ai_news.py` 不存在或被改坏时，才退回它内置的 8 个 AI 垂直源（量子位、InfoQ、MarkTechPost、TechCrunch AI、The Verge AI、OpenAI、Google AI、arXiv cs.AI）。

## 加源 / 改源

编辑 `ai_news.py` 顶部的 `FEEDS` 列表：

```python
{"name": "显示名", "url": "https://example.com/feed", "category": "model",
 "ai_only": False, "max": 10}
```

- `category`：`model` / `agent` / `paper` / `industry`，关键词判断不出时的兜底分类
- `ai_only`：`True` 表示这是综合科技源，标题必须命中 AI 关键词才收录（防止手机、汽车新闻混进来）
- `max`：单源单次最多收录条数

改完先 `python ai_news.py feeds` 确认列表，再 `fetch` 试跑。

## 定时任务

- **抓取**：Windows 计划任务 `AI资讯日报-抓取`，每天 20:15 执行 `ai_news.py fetch`（窗口和去重天数都从 `config.json` 读，改配置即生效，不用重建任务）。改时间用 `set-time`，别手改任务属性。
- **兜底**：Windows 计划任务 `AI资讯日报-本地兜底`，每天 20:40 执行 `ai_daily_local.py daily`。改时间用 `ai_daily_local.py install --at HH:MM`（或直接 `set-time`，会自动跟着走）。
- **周报**：Windows 计划任务 `AI资讯日报-周报`，每周日 21:00 执行 `ai_daily_local.py weekly`；开着补跑，脚本守卫保证只在周一/周二补上一周、且不覆盖已有文件。用 `weekly-schedule on/off/--at` 开、关、改时间，配置记在 `config.json` 的 `weekly_*` 字段。
- **日报**：豆包定时任务，每天 20:30 读原始清单写 `daily/YYYY-MM-DD.md`。需要电脑开机且豆包客户端在线——它不在时，20:40 的本地兜底会补上。

查看任务：`schtasks /Query /TN "AI资讯日报-抓取"`、`schtasks /Query /TN "AI资讯日报-本地兜底"`、`schtasks /Query /TN "AI资讯日报-周报"`

### 不弹黑框、也不在开机时三个一起冲

两个约定，脚本已经内置，重建任务时自动生效：

| 约定 | 做法 | 原因 |
| --- | --- | --- |
| 不弹控制台窗口 | 任务的动作是 `pythonw.exe`（同目录，无 console），脚本自己写 `logs/` | 用 `python.exe` 时任务会弹一个可见的黑框，容易被误关（关闭 = 任务被 Ctrl+C 终止，结果码 `0xC000013A`） |
| 抓取、周报允许补跑，兜底不补 | `AI资讯日报-抓取`、`AI资讯日报-周报` 保留 `StartWhenAvailable`；`AI资讯日报-本地兜底` 关掉 | 三个都开补跑时，晚上开机那一下 Windows 会把错过的触发一起放出来：抓取拉两遍 RSS、兜底读到半份数据。抓取补跑无副作用；周报靠脚本守卫限定「只在周一/周二补上一周、已有文件不覆盖」，所以也安全；兜底错过就错过，第二天 `daily` 会自动 backfill 前两天的日报 |

所以正确的使用姿势是：**20:15 抓取错过就补，20:40 兜底只按点跑，周报错过周日在周一/周二自动补**；其余漏掉的日子用补跑命令救——

```powershell
python ai_daily_local.py status                 # 近 7 天缺报：可补 xxx / 无存档 xxx
python ai_daily_local.py backfill               # 有存档的日子补出日报
python ai_daily_local.py weekly --week last     # 上周周报没出，手动补
```


## 断网 / 抓取失败时会发生什么

| 场景 | 行为 | 退出码 |
| --- | --- | --- |
| 联网正常 | 抓取 → 写 raw + json + 索引 | 0 |
| 断网，但当天已有存档 | 本次结果直接丢弃，**不覆盖**已有 raw / json / 索引；`daily` 仍可用存档离线出日报（规则引擎不联网） | fetch 3 ／ daily 0 |
| 断网，且当天没有任何存档 | 只写一份带失败源清单的空 raw 留痕，**不生成空日报** | fetch 3 ／ daily 5 |
| 只抓到个位数、当天已有 ≥20 条 | 判定网络退化，保留原有数据 | 4 |
| 昨天缺档 / 条目过少 / 失败源过多 | `fetch` 结束后自动用长窗口回补那一天的存档；补不到就如实留空 | 0（主流程不受影响） |
| 外部大模型连不上 | 自动回退本地规则引擎，日报照出 | 0 |

非 0 退出码会记进计划任务的「上次结果」，`ai_news.py status` 和 `ai_daily_local.py status` 会把它翻成人话，例如「全部源抓取失败（多半断网），当天已有数据未覆盖」。

**结论**：断网不会崩，也不会把已有的好数据冲掉；只要当天或前几天有存档，日报仍然出得来。真正受影响的只有「完全没存档 + 断网」这一天，脚本会明确报失败而不是产出一份空日报。

## 常见问题

- **某个源失败**：脚本顶部会打印失败源和原因，raw.md 末尾也有「抓取失败」小节，其余源照常产出。Hacker News（hnrss）和 arXiv 偶发 502/超时，属已知现象。
- **条目变少/为空**：RSS 源更新有延迟，可 `--hours 48` 放宽窗口。
- **感觉漏了晚上的稿**：先看那天的 `raw.md` 有没有；没有就 `python ai_news.py catchup --days 2` 回补。窗口是滚动 28 小时，正常不会漏；真漏通常是单源 `max` 上限截断（勤更源）或那天的抓取整个失败了。
- **同一条新闻连着两天出现**：默认 2 天跨天去重应该拦住；如果还出现，多半是链接带不同跟踪参数或标题被改写，可在 `config.json` 把 `dedupe_days` 调到 3。
- **只想看某类**：直接打开 `daily/YYYY-MM-DD.raw.md`，按 `##` 分节浏览；或读 `data/*.json` 按 `category` 字段过滤。
- **改了时间没生效**：先 `python ai_news.py status` 看「下次运行」是否已变；若状态不是 Ready，说明任务被系统禁用或找不到，重跑一次 `set-time` 会自建。
- **日报比抓取还早**：说明两层时间错位，`set-time` 只改本地，豆包任务要另外同步一句。
- **豆包没出日报 / 豆包打不开**：不用管，20:40 的本地兜底会自己生成；想立刻要就 `python ai_daily_local.py daily --force`。生成的日报开头会标「本地兜底版」，第二天豆包恢复后，豆包版会覆盖同名文件。
- **兜底任务没跑**：看 `logs/日期.log` 有没有记录，再用 `ai_daily_local.py status` 确认状态；任务结果码非 0 时多半是解释器路径问题，`install --force` 重建即可。
- **周报条目太少 / 提示缺数据**：说明那几天没抓成功或没开机。两天以内的缺口能靠 `catchup` 回补，更早的 RSS 已滚不到；先保证日常抓取稳定，下周报自然就厚了。
- **某天日报丢了**：`python ai_daily_local.py backfill`，有存档的会自动补；`status` 里「近 7 天缺报」也会标出哪天可补、哪天没存档。
- **不想自动出周报**：`python ai_daily_local.py weekly-schedule off`，之后想手动看随时 `weekly`。
- **晚上开机弹了三个 python 黑框**：老版本任务用 `python.exe` 且三个任务都开着「错过就补跑」，晚上开机那一下会把当天错过的触发一起放出来。现在已改为 `pythonw.exe`（无窗口），兜底关掉补跑；如果还看到黑框，说明任务没重建，跑一次 `python ai_daily_local.py install --force`、`python ai_daily_local.py weekly-schedule on --force` 和 `python ai_news.py set-time 20:30`。
- **兜底/周报不补跑，那我晚上才开电脑怎么办**：20:15 的抓取会补跑；20:40 的兜底按点跑（那时你已开机就会执行），错过的话第二天的 `daily` 会自动把前两天缺的日报补出来。周报现在也会自己补：周日没开机，周一或周二开机后任务补触发，脚本只补上一周、且已有文件不覆盖；周三以后不会再补（避免半周文件），要手动补就 `weekly --week last`。
- **任务结果码 `0xC000013A`**：进程被 Ctrl+C 或关闭窗口终止（多见于黑框被手动关掉）。改 `pythonw.exe` 后不会再出现；若仍见，检查是否有人手动了任务。
