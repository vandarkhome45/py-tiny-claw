# TinyClaw —— 终端里的微型编程智能体

《AI 智能体开发基础》期中大作业。助教在终端里说一句话，TinyClaw 自己决定读哪些文件、写哪些文件、
执行哪些命令，干完再把结果讲清楚；同一套引擎换个“汇报员”就能搬到飞书里用。

## 1. 它做了什么

- **终端对话**：`python -m cmd.claw.main` 进入循环，每输入一句跑一次智能体，`exit` / `quit` 退出。
- **两阶段 ReAct（慢思考）**：先在没有工具的情况下做规划（Phase 1），拿到计划后再挂上工具
  执行“思考 → 行动 → 观察”循环（Phase 2），直到模型不再请求工具。
- **工具与 Registry**：`read_file`、`write_file`、`edit_file`、`bash` 四个工具注册到 Registry，
  由 Registry 统一提供定义、统一执行，并把工具异常兜底成 `is_error` 的观察结果交回模型。
- **只读并发、涉写串行**：同一轮里多于一个且全是只读工具时用线程池 Fork-Join 并发；
  只要夹带一个写类工具（含 `bash`）就整批按顺序串行。结果按模型给出的原始顺序回填上下文。
- **汇报员解耦**：引擎不 print，只调用 `Reporter` 的 `on_thinking / on_tool_call /
  on_tool_result / on_message`；`TerminalReporter` 打印到终端，`FeishuReporter` 发到飞书。

## 2. 目录结构

```
py-tiny-claw/
├── cmd/claw/main.py            # 入口：装配引擎 + 终端/飞书两种模式
├── internal/
│   ├── schema/message.py       # Message / ToolCall / ToolResult / ToolDefinition
│   ├── provider/
│   │   ├── interface.py        # LLMProvider 抽象接口
│   │   └── openai.py           # DeepSeek（OpenAI 兼容协议）实现
│   ├── tools/                  # registry + 四个工具
│   ├── engine/
│   │   ├── loop.py             # 两阶段 ReAct + Fork-Join 调度
│   │   ├── reporter.py         # 汇报接口
│   │   └── terminal_reporter.py
│   └── feishu/                 # 飞书消息收发和按会话隔离的审批管理器
├── workspace/                  # 场景文件目录；bash 的工作目录，不是沙箱
├── examples/judge/             # 可复制到 workspace/ 的匿名教学样例
├── requirements.txt
└── README.md
```

## 3. 快速开始

```bash
cd py-tiny-claw
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

cp .env.example .env          # 填入 DEEPSEEK_API_KEY
python -m cmd.claw.main       # 终端模式
```

`.env` 里的可选变量：

| 变量 | 作用 | 默认 |
| --- | --- | --- |
| `DEEPSEEK_API_KEY` | 必填，DeepSeek 的 Key | — |
| `DEEPSEEK_MODEL` | 模型名 | `deepseek-flash` |
| `CLAW_RUN_MODE` | `terminal` / `feishu` | `terminal` |
| `CLAW_THINKING` | `1` 开慢思考，`0` 关闭 | `1` |
| `FEISHU_APP_ID` / `FEISHU_APP_SECRET` | 飞书模式必填 | — |
| `FEISHU_APPROVER_OPEN_IDS` | 允许审批的飞书用户 open_id，英文逗号分隔 | 空；需审批的调用一律拒绝 |

> `.env` 已在 `.gitignore` 里，**提交作业前请删除**。

## 4. 跑一遍场景

首次运行先将 `examples/judge/` 的内容复制到空的 `workspace/`（`mkdir -p workspace && cp -R examples/judge/. workspace/`；如已有实验结果，请勿覆盖）。样例包括：三份学生判题日志（`logs/submit_20241118_0{1,2,3}.log`）、
`config.yaml`（判题机配置）、`grades.csv`（成绩表）。

**场景一（并发读 + 写文件）**

```
👤 你: 请读取 logs/submit_20241118_01.log、logs/submit_20241118_02.log、logs/submit_20241118_03.log
这三份学生运行日志（三份互相独立，请在同一轮里一起读），把每位同学的报错原因和批改建议汇总成一份批改说明，
写入 summary.md。
```

期望：Turn 1 三个 `read_file` 并发（日志出现 `⚡ ... Fork`），Turn 2 `write_file` 串行，Turn 3 回读校验。

**场景二（连续写操作）**

```
👤 你: 帮我调整判题机配置 config.yaml：把 request_timeout 从 5 改成 15，把 logging.level 从 DEBUG 改成 INFO。
不要整体重写文件，请用 edit_file 做局部修改；改完再用 bash 的 grep 确认这两处已经生效。
```

期望：Turn 1 三个 `bash` 也被强制串行（`🔒 ... 按顺序串行执行`），随后读、两次 `edit_file`、`grep` 逐轮串行。

## 5. 常见问题

- **`ImportError: Using SOCKS proxy, but the 'socksio' package is not installed`**
  终端里设置了 `ALL_PROXY=socks5://...`，而 httpx 需要 socksio。`pip install socksio`（或
  `pip install "httpx[socks]"`）即可，`requirements.txt` 里已列出。
- **`Error code: 400 - The reasoning_content in the thinking mode must be passed back`**
  `deepseek-flash` 是思考型模型，assistant 消息必须把 `reasoning_content` 原样带回。项目已在
  `Message` 里保留该字段并在 provider 中透传，不要删。
- **飞书模式起不来**：先确认 `FEISHU_APP_ID` / `FEISHU_APP_SECRET` 已配置，然后在飞书开发者后台
  「事件与回调」订阅“接收消息”（长连接方式），并**发布版本**，否则权限和事件都不生效。

## 6. 日志

历史运行的节选见期中报告第 4 章。仓库只提供匿名场景输入，不提交本机运行日志。

## 7. 自动化测试

```bash
python -m unittest discover -s tests -v
```

原有 6 个引擎用例（不需要 API Key）：3 个只读工具确实并发、混合批次退回串行、
只读白名单只有 `read_file`、汇报员能收到 4 类事件、慢思考一个任务只做一次、
工具抛异常时变成 `is_error` 的观察结果而不是把程序带崩。

课程两个实验另有自检脚本，同样不需要 token：

```bash
python test_feishu.py     # 20 项：Reporter 抽象类、引擎 4 个时刻、FeishuBot 解析、FeishuReporter 文案
python test_terminal.py   # 18 项：TerminalReporter 输出格式、run_terminal 循环与异常兜底
```

## 8. 第 10 章：高危工具调用审批

`Registry` 在调用工具前统一执行中间件。仅 `pwd`、无路径的简单 `ls`（可带 `-a/-l/-al/-la`）和简单字面量 `echo` 免审批。递归删除、提权、SQL `DROP`、重定向写入 Python 文件会显示具体原因；其他命令（包括组合命令）一律先确认。`write_file` / `edit_file` 修改 Python 文件也要审批，文件工具访问工作区之外则直接拒绝。这些是教学规则，不构成 shell 沙箱。

启动时可用 `registry.use(...)` 按顺序追加检查；第一项拒绝或报错，后续检查和工具都不会执行。对于 `rm -- "grades demo.CSV"` 这样的直接删除，审批提示会标明“删除 CSV 数据文件”。这项规则只说明风险原因，不扩大免审批范围。

- **终端**：输入 `同意` 只放行屏幕上这一次调用；其他回答均拒绝。
- **飞书**：在 `.env` 设置 `CLAW_RUN_MODE=feishu` 和 `FEISHU_APPROVER_OPEN_IDS`（本应用中审批人的 open_id，多个用英文逗号分隔）。没有审批人时，高危操作直接拒绝。
- **回复**：在原会话发送 `同意 编号` / `拒绝 编号`，或引用原审批消息仅回复 `同意` / `拒绝`。群内按机器人订阅方式 @ 它。每个编号一次有效，300 秒无回复则拒绝。拒绝后本次任务只总结，不再执行工具。
- **共享工作区**：同一机器人进程一次只运行一个普通任务。等待审批期间，其他会话的普通任务也会等待；审批回复不经过任务锁，仍可唤醒当前任务。该锁不协调其他进程或手工操作。
- **安全演示**：请模型用 bash 执行 `echo demo > approval_demo.py`。先拒绝，确认没有创建文件；发起新任务再同意，确认文件内容。不要用真实目录演示删除。

`python -m unittest discover -s tests -p 'test_approval.py' -v` 只跑本章离线测试，不需要模型密钥或飞书账号。

## 9. 第 11 章：会话与记忆

终端使用 `terminal` 会话，飞书按 `chat_id` 区分私聊和群聊。同群成员共享群内上下文，不共享其他群或私聊的历史。会话历史只保存在当前进程内，重启清空。会话隔离不隔离磁盘工作区；历史中的“同意”也不能代替新请求的审批。

每次请求模型时，系统指令之外最多带最近 `CLAW_MEMORY_LIMIT` 条历史消息（默认 20）。工具结果不能脱离对应的调用；若窗口从一批结果中间开始，就略过开头没有对应调用的结果。窗口限制的是消息数，不是 Token 数。

**演示遗忘：** 设置 `CLAW_THINKING=0` 和 `CLAW_MEMORY_LIMIT=6`，重启终端。依次发送“我叫小明”、三个不同的简单加法题，再问“我叫什么？”。在中间回答不复述名字且没有调用工具的情况下，第五问的请求已经不包含第一轮的姓名。换一个飞书会话则从一开始就没有该姓名。

**调用统计：** 日志给出模型请求的耗时以及接口返回的输入、输出 Token。可在 `.env` 同时设置 `CLAW_INPUT_CNY_PER_MILLION` 和 `CLAW_OUTPUT_CNY_PER_MILLION`（元/百万 Token）来估算本次和累计费用。单价留空不报金额；缺失用量不计入合计。累计跨会话、进程重启归零，不是供应商账单。

离线复现：`python -m unittest discover -s tests -p 'test_session.py' -v` 验证模型实际收到的上下文；将文件名换为 `test_tracker.py` 可验证用量和估算。没有新增依赖。
