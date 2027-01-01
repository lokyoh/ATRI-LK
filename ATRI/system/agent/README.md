# ATRI Agent

ATRI-LK 项目的智能体（Agent）模块，负责统一管理模型、消息、记忆、工具调用和调度逻辑。它既支持基础文本对话，也可扩展为更复杂的多角色、多模型协作场景。

## 1. 模块定位

`ATRI.system.agent` 是系统级智能体能力层，核心职责包括：

- 统一封装 LLM 与模型能力（通用文本、图片理解、向量、语音、SystemOne 协议），按「使用点」在配置层为每处单独选模型
- 维护模型提供商配置和注册流程
- 管理 Agent 历史对话、记忆、用户资料与任务调度
- 提供函数调用与工具链接入能力
- 对外暴露统一的 `llm_manager` 与插件配置入口

## 2. 目录结构

```text
ATRI/system/agent/
├── __init__.py          # 模块初始化与导出
├── config.py            # Agent 配置与 Provider 加载逻辑
├── service.py           # 插件注册与命令入口
├── agent/               # Agent 实际运行逻辑
│   ├── chat_chain.py    # 对话链路
│   ├── memes.py         # 表情清单：分类描述、随机取图、可用表情
│   ├── function_calling.py      # 功能调用框架：基类、注册表、权限求值入口
│   ├── functions/       # 具体功能实现，按领域分模块
│   │   ├── __init__.py  # FUNCTION_CALLINGS：注册顺序即提示词顺序
│   │   ├── chat.py      # say / say_exact / call / md / face
│   │   ├── relations.py # 好感、关系、情绪、用户资料
│   │   ├── tasks.py     # 定时任务
│   │   ├── services.py  # 系统服务与命令查询
│   │   ├── memory.py    # 联网搜索与记忆读写
│   │   ├── skills.py    # 技能索引与正文
│   │   └── life.py      # 日程 / 穿搭 / 家 / 位置
│   ├── function_permission.py  # 三级权限与作用域求值
│   ├── action_executor.py      # 校验 / 分流 / 并发 / 回填
│   ├── outbox.py        # 聊天输出队列（保序发送）
│   ├── reply_pipeline.py       # 清洗 / 分条 / 去重
│   ├── history.py       # 历史记录管理
│   ├── memory/          # 记忆系统
│   ├── life/            # 固定作息 / 日程 / 位置 / 着装 / 家
│   ├── sender.py        # 消息发送器
│   └── ...
├── brain/               # 思考与表达
│   ├── thinking.py      # 决策循环
│   ├── chat_model.py    # 意图 → 表达（chat 使用点）
│   ├── action_parser.py # DSL 解析与参数校验
│   └── reply_judgment.py
├── llm/                 # 模型定义、Provider、供应商注册表
│   ├── model.py         # ModelType、SLOT_SPECS、LLMManager、LLMResponse
│   ├── provider.py      # ProviderManager 与默认 provider
│   ├── registry.py      # ProviderSpec 注册表（类型下拉与连通性测试）
│   ├── contents.py      # 消息内容封装
│   ├── openai.py        # OpenAI/OpenAI-compatible 接口
│   ├── gemini.py        # Gemini 接口
│   ├── system_one.py    # SystemOne 接口
│   ├── embedding.py     # Embedding 模型
│   ├── tts.py           # TTS 模型（OpenAI 兼容 /audio/speech）
│   ├── edge_voice.py    # 内置 Edge 语音供应商（edge-tts，无需密钥）
│   ├── speech.py        # 朗读文本清洗与截断
│   ├── log.py           # 模型输入输出独立日志
│   └── ...
├── utils.py             # 日志与通用请求封装
└── README.md            # 文档入口
```

## 3. 关键概念

### 3.1 模型能力与使用点

分两层，不要混：

- **能力类型**（`ModelType`）：模型本身会做什么。只有 `general`（通用文本）/ `image`（图片理解）/ `tts`（语音合成）/ `embedding`（向量）/ `sys1`（SystemOne 协议）。一个模型可以同时声明多个能力，比如一个多模态模型同时是 `general` 和 `image`。
- **使用点**（`SLOT_SPECS`）：Agent 内部「谁在用模型」，共 12 个，每个使用点自己声明能接受哪些能力，并在 `AgentConfig` 里有独立的选择字段。

| 使用点 | 配置字段 | 可选能力 | 缺失后果 |
|---|---|---|---|
| `think` 思考 | `model_think` | `general` | **唯一必填**；缺失时 Agent 无法思考，聊天入口直接拒绝 |
| `chat` 聊天 | `model_chat` | `general` | 链路继续，但 `say` / `md` 降级为 intent 直发、`face` 跳过 |
| `judge` 判断 | `model_judge` | `general` | 不主动插话 |
| `memory` 记忆 | `model_memory` | `general` | 不做记忆总结与归并（每日任务跳过）；`remember` / `self_note` 仍可写 |
| `profile` 画像 | `model_profile` | `general` | `profile()` 整体不可用；已存的画像仍随用户信息注入提示词 |
| `schedule` 日程 | `model_schedule` | `general` | `plan(fill)` 不可用；固定作息仍可读 |
| `outfit` 着装 | `model_outfit` | `general` | 提示词显示「今天还没决定穿什么」 |
| `home` 家 | `model_home` | `general` | `home(edit)` / `home(add)` 拒绝改动 |
| `summary` 总结 | `model_summary` | `general` | 转发消息只记 `[转发消息]`，不生成摘要 |
| `vision` 图片理解 | `model_image` | `image` 或 `general` | 图片统一记 `[图片]` |
| `embedding` 向量 | `model_embedding` | `embedding` | 检索退化为关键词匹配，工具仍可用 |
| `tts` 语音 | `model_tts` | `tts` | 只发文字 |

**选型是确定性的**：使用点填了模型名且该模型具备对应能力，就用它；没填则用该能力下**第一个注册**的模型（按 `provider.yml` 顺序）。同一能力注册了多个模型又没指定时，只告警一次，不会随机打散——否则同一使用点每轮可能落到不同模型，风格与缓存都对不上。

`lkpet`、`feed` 等非 Agent 服务仍直接按能力调用 `call_model_by_type(ModelType.GENERAL, ...)`，与上面的使用点选型互不影响。

语音使用点开箱可用：`load_models_from_config()` 在没有用户语音模型时会在内存里补一个**内置 Edge 供应商**（`provider_type: edge-tts`，模型 `edge-tts/晓伊`，走 `zh-CN-XiaoyiNeural`）。它不写 `provider.yml`，若已经存在任何 `tts` 类型模型则不补；想改音色 / 语速，就在 WebUI 里编辑该供应商或模型的「附加配置」（`voice` / `rate` / `pitch` / `volume` / `proxy`），想换成本地服务就换成自己的 `tts` 模型。

edge-tts 7.x 起会**严格校验**音色与语速/音量/音调，写错一个字符就直接 ValueError。附加配置里写的值会先经 `normalize_voice` / `normalize_percent` / `normalize_hz` 收成合法写法（`zh-CN-Xiaoyi` → 补 `Neural`、`-10` → `-10%`、`30` → `+30Hz`），收不回来的改用默认值并只告警一次，所以手填参数不会让整条语音失败。

**版本门槛**：微软已停用 `Sec-MS-GEC` v1 令牌，6.x 连接语音服务一律返回 `403`。`version_is_usable()` 会检查版本，低于 `MIN_EDGE_VERSION`（7.3.1）直接给出「执行 poetry install / 容器 restart」的提示；真的收到 403 时也会翻成「版本过旧 / 系统时间偏差 / 需要 proxy」的可排查说明，而不是只丢原始 wss 地址。

**要不要发语音由模型逐条决定**：`say` / `md` 都多了一个可选参数 `voice`（默认 `false`），提示词里写明只在短句、情绪明显的时刻用（撒娇、道谢、惊呼、轻声提醒）。`say_exact` 是逐字发送，不配语音。配置项「允许语音回复」（`tts_enabled`，默认开）是总闸，关掉后模型的 `voice=true` 一律不生效；「语音字数上限」（`tts_max_chars`，默认 60，0 = 不限）挡住长句——超了就只发文字。语音在后台合成，不阻塞后续消息，`drain()` 会等它收尾。

### 3.2 `LLMManager`

`LLMManager` 是统一的模型调度器，负责：

- 注册模型：`register_model()`（同时记录模型的能力类型）
- 获取模型：`get_model()` / `get_models(能力类型)`
- 按能力调用：`call_model_by_type()`
- 按名称调用：`call_model()`
- 按使用点选型：`set_preferred()` / `get_preferred()` / `model_fits_slot()` / `has_slot()` / `capability_for_slot()` / `model_for_slot()`
- Agent 专用入口：`call_agent(slot, ...)` —— 使用点没有可用模型时抛 `AgentModelMissingError`，不退回别的能力

调用失败的抛出方式分两条：走 `call_agent()` / `call_model_by_type()` 时，异常一律归一成 `ModelRequestError`（该能力下一个模型都没注册时是 `ModelRequestError(NO_MODEL_ERR)`，全部候选模型都失败时是 `ALL_MODEL_RESP_ERR`，`NO_MODEL_ERR` / `ALL_MODEL_RESP_ERR` 都是提示文案常量）；直接调 `call_model()` 则会原样抛出底层的 `httpx` 异常。业务层需要自己捕获。

### 3.3 `LLMContents` / `LLMMessages`

模块提供了结构化消息内容对象，适合构造更复杂的请求（三者都是链式调用，方法返回自身）：

- `LLMContent`：单个内容片段（`type` + `content`，如 `text` / `image` / `audio`）
- `LLMContents`：一组内容片段；`text()` / `image()` / `audio()` 追加片段
- `LLMMessage`：`role` + `LLMContents`
- `LLMMessages`：多轮消息集合；`add_message()` / `add_response()` 追加

这样可以方便组装多角色对话、工具调用上下文、系统提示等信息。

### 3.4 Provider 与配置

模型提供商由 `LLMProvider` 和 `LLMModel` 定义：

- `LLMProvider`：描述 provider，例如 OpenAI-compatible API、Gemini 等
- `LLMModel`：描述某个具体模型实例及其参数
- `ProviderManager`：统一管理 provider 和 model 注册

一个 Provider 只对应一个 `url`。`api_key` 是一个带名称的密钥列表，模型可以按名称选择自己使用的密钥；同一个 Provider 内的密钥名称唯一，未命名时会自动生成 `key-1`、`key-2` 等名称：

```yaml
provider_name: example
provider_type: openai
url: https://api.example.com/v1
api_key:
  - name: main
    key: sk-main
  - name: backup
    key: sk-backup
models:
  - name: example
    model: example-model
    type: [general]
    api_key: backup
  - name: example-multimodal
    model: example-vl
    type: [general, image]
    api_key: all
```

Provider 的 `api_key` 列表项必须是 `name` / `key` 对象。模型上的 `api_key` 支持单个名称或名称列表：

- 留空：使用 Provider 的第一个密钥；
- 填写名称：按名称选择密钥，多个名称会按顺序调用，前一个失败自动切换；
- 填写 `all` 或 `*`：使用 Provider 下的全部密钥；
- 名称未匹配时按密钥原文处理，因此也可以直接在该字段填写模型专属密钥。

旧版 `api_key: "sk-xxx"` 仍可直接加载，会自动转换为名为 `key-1` 的密钥。

在启动或 reload 时，会从 `data/config/system/provider.yml`（`PROVIDER_CONFIG_FILE`）读取配置，并通过 `load_models_from_config()` 注册所有模型；文件不存在时先按代码里的 `default_provider` 写一份。模型声明的 `type` 不在 `MODEL_TYPES` 里时只告警并跳过——一个模型声明多个能力时，会按能力逐个注册。

### 3.5 模型调用日志

模型输入输出使用独立日志系统，直接写入 `data/logs/llm`：

- 每次启动新建 `llm-<启动时间>.log`，滚动保留最近 3 次启动的日志；
- 单个日志文件最大 10MB，溢出后自动轮转；
- 每次调用按文本块记录模型、事件、耗时、Token 用量、完整输入输出与异常；
- 图片/音频只记录类型与长度，不写入 base64；
- 主日志仅保留一行调用摘要，不再输出完整输入输出；
- 重复的长块只写一次：块首次出现原样记录，第二次起改成 `[片段 #fN]` / `[重复 #fN]`，原文落在同目录 `llm-<启动时间>-fragments/fN.txt`；
- 只是变长、前缀没变的块（多轮对话的历史）只记新增：`[续写 #fM ← #fN +K 字]` 后面跟着新增的 K 个字；
- 只出现一次的块只进待定区、不写盘，等第二次出现才占片段预算；预算满时淘汰最久未用的片段（文件保留，日志里已有的引用仍能解析）；
- 多轮 Agent 思考（`LLMMessages`）按轮次增量记录：首轮输出完整输入，之后每轮只输出新增消息与输出，不重复上一轮的提示词、历史和已输出内容。

日志由 `LLMManager.call_model()` 统一写入。

### 3.6 三级权限

权限只有三个账户等级，另有一个只由代码构造的内部伪角色 `system`：

| 等级 | 能力上限 | 能做什么 |
|---|---|---|
| `master` | `bot` | 框架全局：配置、文件、服务查询、跨群 |
| `admin` | `group` | 只限本群；**不能**用任何 `bot` 作用域功能 |
| `user` | `chat` | 正常聊天、她自己的生活/记忆/关系 |
| `system` | `bot` | 主动开口、定时任务等内部链路，不对外开放 |

默认权限由每个功能自己的 `scope` / `scope_by_action` 声明；`AgentConfig.permission` 与 `permission_users` 只记录**覆盖项**，默认表为空。能力上限是代码常量，任何 `allow` 都不能提权。

求值顺序固定、可解释：功能存在 → essential → 全局禁用 → 插件禁用 → 等级（含个人 `downgrade_to`）→ 作用域 → 能力上限 → 个人 deny → 个人 allow → 等级 deny → 等级 allow → 功能默认作用域允许。

个人 `downgrade_to` 对所有「按等级判断」的地方生效：`PermissionResolver.effective_level()` 是唯一口径，定时任务存等级与 `tasks` 的可见范围都用它，不会只在权限求值里降级、在别处仍按原等级放行。

### 3.7 功能调用清单（新名 / 旧名别名）

| 新名 | 旧名 | 说明 |
|---|---|---|
| `say` | `send_message` | 说话（intent → Chat 渲染） |
| `say_exact` | — | 逐字发送，唯一跳过 Chat 渲染 |
| `skip` | — | 明确跳过本轮发送（不发送任何消息，定时任务不重试） |
| `md` | `send_md_message` | 卡片（intent → Chat 排版；只有文字，支持代码块） |
| `md_read` | `read_md_message` | 读回自己发过的 Markdown |
| `face` | `send_face` | 表情（intent → Chat 选表情） |
| `love` | `love_change` | 改好感度 |
| `rel_set` | `relation_set` | 设置对某人的态度 |
| `rel_get` | `relation_query` | 查关系 / 名单 |
| `feel` | — | 表达此刻情绪（影响后续几轮语气） |
| `search` | — | 联网搜索（需 `search.enable` + API Key） |
| `user` | `get_user_info` | 查用户资料 |
| `alias` | `user_alias` | 记 / 删别名 |
| `profile` | `user_profile` | 用户画像 |
| `remind` | `schedule_task` | 定时提醒 |
| `tasks` | `list_tasks` | 任务列表 |
| `untask` | `cancel_task` | 取消任务 |
| `services` | `get_service_list` | 服务列表 |
| `service` | `get_service_info` | 服务详情 |
| `command` | `get_command_info` | 命令详情 |
| `remember` | `memory_change` | 改临时长期记忆 |
| `self_note` | `self_memory` | 记自己的经历 |
| `recall` | `get_memories` | 语义检索记忆 |
| `reinforce` | `access_memory` | 强化一条记忆 |
| `skills` | `list_skills` | 完整技能清单（`prompt_hidden`） |
| `skill` | `get_skill_content` | 读技能正文（章节 / offset） |
| `tree` | `get_dir_tree` | 目录树（`file_ops` rare） |
| `read` | `read_file` | 读文件（`file_ops` rare） |
| `plan` | — | 日程 show / fill / clear |
| `wear` | — | 穿搭 show / generate / set |
| `home` | — | 家 show / edit / add |
| `where` | — | 当前位置 |
| `go` | — | 立即前往 |
| `call` | — | 调用不常用功能 |

> 别名保留一个 minor 版本；提示词、技能文档、WebUI、日志与 telemetry 只用新名。
> **别名只改功能名，不改参数**：`send_message` 仍会归一到 `say`，但它原本的 `msg` 参数已不存在（改用 `intent` / `tone` / `count`），旧调用会被参数校验拒绝并回填原因。

### 3.8 聊天输出流

thinking（`think` 使用点）只决定「表达什么」；所有对外发送都进入 `ChatOutbox`：

```text
thinking 产出 say(intent) / md(intent) / face(intent) / say_exact(text)
  → ActionExecutor 校验后投递 ReplyJob
  → ChatOutbox 单 worker：
       ChatModel（`chat` 使用点）渲染 → `reply_pipeline` 清洗/分条/去重
       → sender 发送 → 写历史 → 语音回复（可选）
```

- 模型决定本轮不发送时调用 `skip(reason=...)`：只结束思考、不触发 forgot-send；定时任务把 `SendOutcome.SKIPPED` 当成明确跳过而非未送达，不再重试。
- `say` / `md` / `face` 必须经 `chat` 使用点的模型渲染；唯一跳过渲染的是 `say_exact`（代码、命令、引用原文）。
- `chat` 使用点没有可用模型时：`say` / `md` 用清洗后的 intent 兜底，`face` 丢弃；不借用别的能力。
- `chat` 渲染上下文包含角色性格与行为模式、状态、对方身份（昵称 + 主人/普通用户）、关系与最近对话；对方身份与 thinking 看到的一致，主动开口等占位用户不渲染身份段。
- 亚托莉的人设、性格与行为模式定义在 `agent/role.py`：thinking 提示词与 `chat` 表达模型共用同一份人设，原著设定（高性能口癖的使用时机、贪吃、家务/做饭笨手笨脚、被叫“萝卜子”会生气等）只在得意、嘴硬或相关场景自然体现，不把口癖当复读机。
- `chat_parallel_render` 打开后 worker 会一次取多条排队任务**并发渲染**，发送仍严格按序；默认关闭。
- 发送顺序与 thinking 调用顺序一致；`drain()` 后 `sent_count`、历史与主动发言记账落定。
- 语音回复由模型逐条决定（`say` / `md` 的 `voice` 参数，默认 false），文字先发、语音后台合成；总闸「允许语音回复」关闭后不生效，清洗后超过 `tts_max_chars` 也只发文字。通道通过 `ChatSender.can_send_record()` 与 `record_message()` 声明并封装语音：OneBot 用 `[CQ:record]`，QQ 官方群聊/C2C 用 `file_audio`（适配器会先上传再以 `msg_type=7` 发送，频道与私信没有音频接口因此不发）。
- 图片同理走通道声明：`ChatSender.can_send_image()` / `image_message()`。OneBot 用 `image` 段；QQ 官方用 `QQMessage.img_msg()`，URL 走 `image` 段、本地文件/bytes 走 `file_image`（同样由适配器上传成 `msg_type=7`）。`face` 要求通道声明支持发图，因此 QQ 官方群聊/C2C 现在也能发表情。
- 历史记录最终发出的内容，不记 intent。
- **聊天历史只装对话**：她说的话与群友说的话进 `chat/`，签到、投喂这类服务消息进 `notice/`，两者不同文件、不同队列。服务消息只在思考提示词里单独占一段「群里刚发生的其他事」，不参与去重，也不进记忆总结——否则她分不清「谁在跟我说话」和「系统发生了什么」。她自己说的话（主动开口、定时任务）仍走 `record_agent_speech` 进聊天历史，因为她确实说了。

### 3.9 生活数据文件

```text
res/data/agent/life/           # 随仓库发布
  routine.md                  # 固定作息（可手改，非模型生成）
  home.default.md             # 家的预设模板

data/plugins/agent/life/      # 运行时
  routine.md                  # 固定作息的用户覆盖（存在时优先于内置）
  schedule/<date>.json        # 当天填入的条目 + 骨架快照（每次 fill 都写一份）
  outfit/<date>.json          # 白天 / 晚上两套
  home.md                     # 家的内容；首次从模板复制
  home_history/               # 每次修改前的备份（最多 20 份）
```

位置不落盘：每次由「固定作息 + 填入层 + 当前时间」实时派生。旧 `ATRI_schedule.json` 用 `scripts/migrate_agent_life.py` 迁移，条目标记 `legacy`。

写入规则：

- `plan(fill)` 默认**逐条**替换：每条只占自己那一段，中间的旧安排原样留着；显式传 `start` / `end` / `truncate_after`（WebUI 走这条）才按窗口整段替换；
- 填入可以落在任意时间：撞上固定作息时优先让骨架退场或挪开（≤60 分钟），挪不动就拆段绕开；每次 `fill` 都会把**当天的骨架快照**一起写进 `schedule/<date>.json`（`routine` 字段），所以之后改 `routine.md` 不会让已经排好的日子错位；`routine.md` 本身永远不被改写；
- 具体规则见 [3.10](#310-日程系统)；
- `home(edit)` / `home(add)` 不是直接落笔：她只给「想怎么改」，由 `home` 使用点的模型按格式重写该节正文后再写入；`add` 是在原有内容后追加；
- 家模型只返回该节正文，其它章节原样保留；产出超过 800 字、房间超过 12 个、容器超过 12 个时拒绝写入（容器内物品不限量）；
- 家模型输出不合格（非 JSON / body 为空 / 违反上面任一条）时，把具体原因回传给它重试，最多 3 次；仍不合格则整次放弃、家保持不变；
- WebUI 的 `set_home(edit/add/replace)` 不经模型，管理员手写的内容直接落盘，只走章节与容器校验；
- `home.md` 固定五节：`## 位置`、`## 房间`、`## 周边`、`## 容器`、`## 习惯`；`## 位置` 与 `## 房间`（至少一个 `###`）缺失时写入被拒；
- `## 容器` 下每个 `###` 是一个容器，物品写成「- 名称：说明」；容器名不可重复，容器下不再分 `####`；
- 提示词只读「位置 + 房间名 + 周边（前 3 条）+ 习惯（前 8 条）」，整段预算 320 字；容器要看内容得 `home(show)`；穿搭生成读 `### 衣柜`。

### 3.10 日程系统

代码在 `agent/life/`（同目录还有 `home.py` / `outfit.py` / `store.py` 管家的内容、穿搭与存档读写），日程本身按职责分成：

| 文件 | 职责 |
| --- | --- |
| `model.py` | 数据结构（`ScheduleEntry` / `DayPlan`）、时间与日期解析、展示格式化 |
| `routine.py` | 读 `routine.md` 成骨架（`Routine`），空档与命中查询 |
| `conflict.py` | 填入与骨架的冲突求解（挪动 / 拆段 / 退场 / 跳过） |
| `schedule_store.py` | 落盘读写、`fill()`、位置派生 `locate()`、`go()`、回填文案 |
| `system.py` | `LifeSystem` 门面（日程 / 穿搭 / 家）与模型 JSON 提取 |

#### 数据

- `ScheduleEntry`：`start` / `end` 是 `datetime.time`；`end_min` 在「结束不晚于开始」时 +1440 分钟，因此 `23:00-01:00` 表示跨零点。
- `kind=stay` 用 `place`；`kind=travel` 用 `from` / `to`（`place` 置空）。`source` 是 `routine` / `fill` / `go`，`note` 是 `carried`（昨天遗留）或 `auto`（自动补的路程）。
- `origin_start` 记跨零点遗留的真实起点；`cross_from` 记跨天副本的来源日期，用于反向撤回。
- 每天一个 `schedule/<date>.json`：`entries`（填入层）+ `routine`（当天骨架快照，只有被挪动/拆分/删段时才非空）。位置不落盘。

#### 时间与日期

- 可填窗口 `00:00 - 24:00`，跨零点最多到次日 `06:00`（`DAY_LAST_END_MIN`）。
- `parse_time` 收 `HH:MM` / `H:MM` / 带日期前缀 / 带秒 / `24:00`（归一成 `00:00`，再由 `end_min` 算成 1440）。
- `parse_date` 收 `YYYY-MM-DD` 与 `今天 / 明天 / 后天 / 大后天`，别的值直接报错，不会偷偷生成一个怪名字的存档。

#### 写入 `fill()`

1. `_validate` 逐条体检：可填范围、结束晚于开始、`travel` 必须有 `from`/`to`、活动 ≤60 字；坏的那条进 `skipped`，其余照常返回。
2. 只有填「今天」才做过去过滤：整段已结束 → 跳过；跨过现在 → 从此刻开始计入。
3. `resolve_conflicts` 逐条落位（见下）；昨天跨零点的尾巴与「正在进行」的骨架不许挪。
4. `_ensure_return`：最后一条还在外面就补一段回家的 `travel`（`TRAVEL_DEFAULT_MINUTES` 15 分钟，夹在 5–45 分钟之间，且不超过下一个回家骨架前的空档）。
5. 落盘：默认**分条**替换——只挖掉每条自己占的 `[start, end)`；显式给了 `start` / `end` / `truncate_after` 才按窗口整段替换。
6. 把当天骨架快照写进 `plan.routine`，再由 `_sync_cross_day` 把跨零点的条目复制到次日（先撤旧副本再写新的）。
7. 返回 `FillResult`：`message` 分「日程已更新 / 注意 / 没排进去 N 条」三段，`skipped` 单独带出原因；**只有一条都排不进去时 `ok` 才是 False**。

#### 冲突规则

按开始时间升序逐条处理：

1. 撞不上骨架、也不撞已放好的条目 → 直接放下。
2. 撞上的骨架被这条**整段覆盖** → 骨架当天退场（照抄三餐也不会出现两条午饭）。
3. 骨架不在「正在进行」里 → 先尝试挪开：候选位置是「这条开始前」和「这条结束后」，位移 ≤60 分钟，且不能压到别的骨架或已放好的条目。
4. 挪不动、且这条是 `stay` → 拆成骨架前 / 后两段绕开（每段 ≥5 分钟）。
5. 还不行 → 整条推迟到骨架结束；超当天或压到已放条目就只跳过这一条。
6. 最后 `_sweep` 兜底：跟骨架或彼此重叠的一律丢掉，保证落盘的东西绝不互相压。

#### 填入的模型输出

`plan(action="fill")` 让 `schedule` 使用点的模型只写「她真想做的几件事」，不排整天：`start`/`end` 只写 `HH:MM`（不带日期，当天结束写 `24:00`），换地点单写一条 `travel`，出门必须有回家那条，不复述固定作息，**不限条数**。提示词给的上下文是：计划日期（今天 / 还有几天 / 已过去）、固定作息、现有安排（2000 字预算）、家的周边、她这次的想法；只有排今天才额外给「现在的位置」。

#### 多日

`plan(date=...)` 可操作任意一天：未来日按整天排、不做过去过滤，过去日按「补记」处理；每天独立存档、独立骨架快照，互不影响。

#### 位置与临时前往

- `locate()` 依次看：填入层（`go` 允许压过骨架）→ 昨天跨零点的尾巴 → 当天骨架 → 都没有就「在家、空闲，预计到下一个骨架」。
- `go(place)`：从此刻截断当前段，插入 `travel`（≤45 分钟）+ 目的地 `stay` 到当前段结束。

#### 展示

- 一条日程统一渲染成 `09:00-10:00 在图书馆：看书` / `10:00-10:20 从家前往图书馆`（`entry_line`）；结束正好到当天末显示 `24:00`。
- `describe_day` 按字数预算截断，截断时追加「用 plan(action="show") 查看」。
- `display_entries` 会隐藏被填入层完全覆盖的骨架段，避免 show 里出现重复条目。

#### 周边接口

WebUI 的 `/agent/fill_life_plan`（同一套 `fill()`，坏条目跳过）、`/remove_life_plan_entry`、`/clear_life_plan`、`/get_life_snapshot`；枚举与颜色来自 `model.py` 的 `ENTRY_*` 字典，前端不写死。

## 4. 配置项

`ATRI.system.agent.config` 中提供了 Agent 运行参数：

```python
class AgentConfig(PluginConfig):
    model_think = Field(str, "", "思考模型", required=True)  # 唯一必填
    model_chat = Field(str, "", "聊天模型")
    ...  # 其余 10 个使用点，字段名见 3.1 的表
    max_history = Field(int, 30, ...)
    max_service_notices = Field(int, 6, ...)
    max_thinking_times = Field(int, 20, ...)
    search = Field(
        dict,
        "搜索API配置",
        children={
            "enable": Field(bool, False, "启用联网搜索"),
            "provider": Field(str, "tavily", "搜索服务"),
            "api_key": Field(str, "", "搜索 API 密钥"),
        },
    )
```

配置分 8 组：`models`（12 个使用点）/ `context` / `proactive` / `search` / `capabilities` / `permission` / `telemetry` / `advanced`（设备标识）。

含义：

- `model_think`：唯一必填；只填它也能跑，其余使用点缺失只影响对应功能
- `max_history`：最大历史消息数，控制上下文窗口大小（只算对话，服务消息不占额度）
- `max_service_notices`：思考提示词里最多带几条服务消息（签到、投喂等，默认 6，设 0 不注入）。这些不进聊天历史，只作为「群里刚发生的其他事」旁注
- `max_thinking_times`：Agent 的最大思考轮数
- `max_side_effects_per_turn`：单回合副作用上限（默认 5）
- `reply_max_chars` / `reply_inter_message_delay`：单条上限与分条间隔
- `chat_parallel_render` / `max_parallel_render`：并行渲染开关与上限（默认关闭 / 2）
- `skill_prompt_budget`：技能目录 + 内嵌正文总预算（默认 10000 字）
- `tts_enabled` / `tts_max_chars`：允许语音回复（默认开，只是总闸）+ 语音字数上限（默认 60，0 = 不限）
- `outfit_night_hour`：晚间穿搭切换点（默认 20:00）；起床（06:00）前沿用前一天的晚间穿搭。早间计划不在这里，在 `proactive_start` 的每个群里用 `morning_plan` / `morning_hour` 单独配
- `search.enable` / `search.api_key`：联网搜索开关与密钥；`search.provider` 是预留字段，代码目前固定走 Tavily，改它不生效

## 5. 快速开始

### 5.1 聊天模型调用

```python
from ATRI.system.agent.llm import ModelType, llm_manager

resp = await llm_manager.call_model_by_type(ModelType.GENERAL, "你好!")
print(resp.content)
```

Agent 内部不给模型传「用途」，只传使用点；使用点决定用哪个模型。缓存标识与此无关——它只由「设备标识 + 调用方标识」组成（`atri-{设备}-{调用方}`），调用处通过 `app_id` 自己声明：

```python
resp = await llm_manager.call_agent("chat", "你好!", "主Agent聊天", app_id="chat")
```

### 5.2 复杂消息构造

```python
from ATRI.system.agent.llm import LLMContents

content = LLMContents().text("你好！请用中文回复我。")
```

```python
from ATRI.system.agent.llm import LLMMessage, LLMMessages, LLMContents

messages = LLMMessages().add_message(
    LLMMessage(role="user", content=LLMContents().text("你好!"))
)
```

### 5.3 指定模型调用

```python
from ATRI.system.agent.llm import llm_manager

model = llm_manager.get_model("siliconflow/DeepSeek-V4-Flash")
resp = await llm_manager.call_model(model, "请总结一下机器学习的核心思想。")
print(resp.content)
```

## 6. 默认 Provider 与供应商注册表

供应商的「类型」不再写死在代码里：每种供应商在自己的模块里调用 `register_provider(ProviderSpec(...))` 声明显示名、默认地址、连通性探测内容与缓存字段，WebUI 的类型下拉和「测试连通性」都从注册表读，新增供应商只需加一个模块。

默认 provider 在 `ATRI.system.agent.llm.provider` 中定义，示例为 `siliconflow`，使用 OpenAI 兼容接口：

```python
default_provider = LLMProvider(
    provider_name="siliconflow",
    provider_type="openai",
    url="https://api.siliconflow.cn/v1",
    models=[
        LLMModel(
            name="siliconflow/DeepSeek-V4-Flash",
            model="deepseek-ai/DeepSeek-V4-Flash",
            temperature=0.7,
            type=["general"],
        ),
    ],
)
```

`type` 写的是**能力**，可以是一个字符串或能力列表；写成 `chat` / `tool` 之类旧名字会在加载时被跳过并告警。

`load_models_from_config()` 会读取 provider 配置并把模型注册到 `llm_manager` 中，从而实现统一调用。

## 7. Agent 运行流程

ATRI Agent 的典型生命周期大致如下：

1. 启动插件时执行 `service.py` 的 `on_startup` 钩子，依次：初始化 LLM 日志 → `load_models_from_config()` 加载 provider 与模型 → 注册功能调用 → 应用运行时配置（含模型偏好与健康检查）→ 初始化生活数据 → 注册主动开口巡检 → 恢复持久化的定时任务
2. 两个每日任务（记忆总结 / 清理）在 `daily_task.py` 被导入时就由 `@daily_update` 注册；`daily_task.init()` 只额外确保生活数据就绪（`home.md` 存在、清理过期文件）
3. 对话链路通过 `ATRIAgent` / `ChatHistoryManager` / `MemoryManager` 获取上下文
4. thinking 通过 `ActionExecutor` 分派功能调用；数据调用可并发，副作用进 `ChatOutbox`
5. 聊天输出由 `ChatModel`（`chat` 使用点）渲染后经单 worker 发送
6. 对处理结果进行返回、记忆落库或进一步调度

## 8. 记忆、历史与生活

`agent` 子模块中包含：

- `ChatHistoryManager`：管理聊天历史
- `MemoryManager`：记忆存储与总结
- `UserProfile`：用户资料与偏好
- `FaceManager`：表情分类描述、按分类取图与可用表情清单
- `LifeSystem`：固定作息 + 填入式日程、位置、穿搭与家（`agent/life/`）
- `ChatOutbox` / `ChatModel` / `reply_pipeline`：聊天输出的渲染、清洗、保序发送

这让 Agent 不只是单轮生成器，而是具备一定长期交互状态的智能体。

## 9. 扩展建议

如果需要扩展 Agent 能力，可以考虑以下几个点：

- 新增 provider：新建一个模块并调用 `register_provider(ProviderSpec(...))`，WebUI 的类型下拉与连通性测试会自动出现它；`_template.py` 是现成的模板
- 新增模型：在 `data/config/system/provider.yml` 的 `models` 里加一项，`type` 写能力（`general` / `image` / `tts` / `embedding`），可写多个
- 新增使用点：在 `llm/model.py` 的 `SLOT_SPECS` 加一条，再在 `config.py` 加对应字段，`model_health.py` 的 `GROUP_BY_SLOT` 决定它出现在哪个分组
- 追加工具调用：在 `agent/functions/` 对应领域模块里写功能类，声明 `scope` / `returns_data` / `parallel_safe`，再把类加进 `functions/__init__.py` 的 `FUNCTION_CALLINGS`（顺序决定提示词顺序）
- 新增聊天输出类型：扩展 `brain/chat_model.py` 与 `reply_pipeline.py`
- 增加记忆策略：调整 `agent/memory/` 模块逻辑
- 增加生活能力：扩展 `agent/life/`，在 `agent/functions/life.py` 暴露新函数

## 10. 常见异常

- `AgentModelMissingError`：某个使用点没有可用模型（`think` 缺失时聊天入口直接拒绝）
- `ModelRequestError`：模型调用失败，通常是网络、鉴权或 API 返回异常；`call_model_by_type()` 会对每个候选模型重试 3 次，全失败后统一抛 `ALL_MODEL_RESP_ERR`（同样是 `ModelRequestError`）
- `ValueError`：`call_model()` 传入的名字未注册，或请求方法不受支持
- `NO_MODEL_ERR`：该能力下一个模型都没注册时的提示文案（包在 `ModelRequestError` 里抛）
- `FunctionCallingUnavailableError`：功能存在但当前不可用（权限 / 开关 / 环境）

`call_agent()` 已经在内部做过重试与多密钥/多模型切换，业务层**不需要再套一层重试**；按功能降级处理（例如 `say` 走 intent 直发、`face` 丢弃）即可。

## 11. 说明

该模块适合在 ATRI-LK 中作为系统级 Agent 能力底座使用。它的设计目标是：

- 统一抽象不同厂商的 LLM 接口
- 模型只按能力分类，用途由使用点声明，配置与健康检查都按使用点走
- 简化 Agent 的消息、记忆和工具调用开发过程
- 让业务层更容易使用可靠的智能体能力

如果你正在开发 ATRI-LK 的聊天机器人、自动任务处理或多模型协作流程，这个模块是核心入口之一。
