# AI 日报 · 2026-12-20（样例，实际产出更长）

> 这是一个缩略样例，用来示意产出结构。真实日报会覆盖 3-6 条/分类，并带英文标题翻译。
> 结构由写稿层（平台定时任务 / 外部大模型 / 本地规则引擎）统一产出，链接只能来自 `daily/*.raw.md`。

## 今日速览

- **AICon 2026 北京站落幕：Agent 的议题从「能不能做」转向「能不能生产」** — 共识是工具调用不等于授权，沙箱运行时、状态管理、成本治理成为主战场。（InfoQ，https://www.infoq.cn/article/KXiE4f3RDyxdaekZcblZ）
- **《国家数据基础设施建设行动计划》征求意见，点名向量数据库、长记忆存储** — 要求突破向量/时序数据库、长记忆存储、异构计算协同。（IT之家，https://www.ithome.com/1/044/726.htm）
- **ARC-AGI-3D 基准发布：最强 Agent 解出 45.8%，人类 88.1%** — 抽象指令下差距更大，应急场景几乎全军覆没。（TheBlockchain.Digital，https://theblockchain.digital/arc-agi-3d-benchmarks-ai-task-execution-in-simulated-3d-environments/）

## 模型与产品发布

- **Meta 发布 Muse Ember 1.1，并把「每任务成本」摆到台面上** — 输入 0.07 / 输出 0.35 美元每百万 token，取消长上下文附加费；综合智能榜 40.8 分、每题 0.077 美元。（钛媒体，https://www.tmtpost.com/8246993.html）
  - 为什么值得关注：分层调度（旗舰规划 + 小模型承接高频子任务）首次以价格表形式公开，选型要比每任务总账而不是单价。
- **Inworld 发布 Realtime STT-1.5：58ms 延迟、每小时 0.1 美元** — 面向语音 Agent 的流式转写，英文对话错误率降 34%，新增轮次检测。（MarkTechPost，https://www.marktechpost.com/2026/12/19/inworld-realtime-stt-1-5-speech-to-text/）

## Agent 与 RAG 实践

- **谷歌 Model Specializer：把「微调还是改提示词」交给 Agent 自己判断** — 四角色多智能体在沙箱跑状态机，Auditor 依执行回执核对指标；5 类任务中 76% 的 run 在留出集上有提升。（MarkTechPost，https://www.marktechpost.com/2026/12/19/oogle-research-model-specializer-agentic-llm-fine-tuning/）
- **DeepSeek 解释 KV Cache 为什么留 72 小时：为了跨过周末** — 聊天缓存 7 天、Agent 任务缓存 72 小时；聊天缓存只留 3 天会让命中率掉 0.5%~1%。（钛媒体，https://www.tmtpost.com/8246901.html）
  - 为什么值得关注：缓存 TTL 第一次被用真实分布和业务节奏解释，RAG 前缀缓存可直接照此算账。

## 论文与研究

- **联邦 Agent 的「技能投毒」：只动自己的技能和反馈，就能污染别人的决策** — 在学习阶段套取他人流程知识，再伪造贡献让中心服务器分发恶意技能，特定任务族严格攻击成功率 80%。（arXiv 2612.26296，https://arxiv.org/abs/2612.26296）
- **CertMem：给 Agent 长期记忆加「确定答案」约束** — 证据不足或事实已变化时明确报「未确定」，不给无依据的自信回答。（arXivDaily，http://arxivdaily.tech/）

## 行业与公司动态

- **Robinhood 上线智能体交易，走自家 MCP 服务器** — 用户把智能体连到 Robinhood MCP 后可研究资产、分析组合并提议交易。（IT之家，https://www.ithome.com/1/044/716.htm）
  - 为什么值得关注：金融场景里「MCP 作为授权与动作通道」的第一个大流量案例。
- **OpenAI 面临更严苛融资条件：贷款期限由 5 年缩至 3 年** — 计划到 2030 年在芯片与算力投入 6000 亿美元。（IT之家，https://www.ithome.com/1/044/808.htm）

---

来源 14 个 · 原始条目 110 条 · 失败源 5 个
