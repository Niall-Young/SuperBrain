# SuperBrain

A skill that runs a two-round, anonymous cross-review consultation across external AI CLIs (Claude, Codex, Kimi) and transparently integrates their revised proposals into the main agent's answer.

一个在两个外部 AI CLI（Claude、Codex、Kimi）之间进行两轮匿名交叉评审，并把修订方案透明整合进主智能体答案的 Skill。

[中文](#中文) | [English](#english)

---

<a id="中文"></a>
## 中文

### 项目简介

SuperBrain 是一个 Agent Skill（默认目录 `superbrain/`）。它由主智能体显式调用（`$superbrain`），把用户的原始问题与经过脱敏的精选材料打包成请求，交给若干独立的外部 AI CLI 进行**两轮匿名评审**，再把各席位的修订方案透明地整合回主智能体的最终答案。

核心原则：**借用外部独立视角，但不放弃主智能体的判断**。主智能体负责基线答案、最终整合、落地执行与面向用户的归因；一个子智能体负责外部评审。评审期间主基线不可见、外部席位彼此匿名，以此保证多样性的来源。

### 核心能力

- **两轮多 CLI 交叉评审**：第一轮各席位独立作答；第二轮在阅读匿名同侪方案后修订自己的答案。
- **身份脱敏**：同侪答案统一重命名为 `Peer A` / `Peer B`，并移除已知的 CLI 标识字符串。
- **基线隔离**：主智能体在评审启动前先冻结基线；外部席位全程看不到主基线。
- **透明整合**：最终答案附 `吸纳记录`，逐条说明采纳了哪个席位、采纳了什么观点、如何改变了结果；被否决的观点也会保留记录。
- **有界可审计**：默认 4 个席位 × 2 轮（至多 8 次模型调用），单次调用 180 秒、总体 480 秒超时，输出 2 MB 上限，产出 `bundle.json` 审计产物。
- **可配置席位**：席位清单由 JSON 配置，无需在配置中放置 API 密钥（复用各 CLI 已有的登录态）。
- **`doctor` 子命令**：不消耗模型调用即可检查各席位 CLI 是否可用。

### 快速开始

#### 环境要求

- Python 3.9+
- 已安装并完成登录的席位 CLI（默认：`claude`、`codex`、`kimi`、`qoderclicn`，至少两个可用）
- 支持 Skill 与子智能体的宿主 Agent（如 Claude Code）

#### 安装

克隆本仓库，并把 `superbrain/` 目录放入宿主 Agent 的 skills 目录：

```sh
# 以 Claude Code 为例
cp -r superbrain ~/.claude/skills/
```

##### 一键交给 AI 安装（复制即用）

把下面整段提示词复制给任意 AI 助手（Claude Code、Cursor、Windsurf 等），它就会自动完成克隆、安装与验证：

```text
请帮我安装 SuperBrain Skill，按以下步骤执行并汇报结果：

1. 进入仓库目录；如果当前不在仓库中，先执行：
   git clone https://github.com/Niall-Young/SuperBrain.git && cd SuperBrain

2. 把 superbrain/ 目录复制到宿主 Agent 的 skills 目录（以 Claude Code 为例）：
   cp -r superbrain ~/.claude/skills/
   若宿主是其他 Agent（Cursor / Windsurf / Codex 等），请放到其对应的 skills 目录。

3. 确认至少有两个外脑 CLI 已安装并完成登录（内置席位：claude、codex、kimi、qoderclicn）。

4. 运行 doctor 验证（不消耗任何模型调用）：
   python3 superbrain/scripts/roundtable.py doctor --json

5. 把 doctor 输出整理成表格汇报：哪些席位可用、哪些缺失。
```

#### 验证

```sh
python3 superbrain/scripts/roundtable.py doctor --json
```

`doctor` 会解析每个配置席位的可执行文件并读取其本地 `--version`，不发起任何模型调用。

### 使用方法

**作为 Skill 使用**：对主智能体显式发起 `$superbrain`（或 `/superbrain`）并附上你的任务。它会提取问题与脱敏素材、派生一个子智能体运行评审、并行冻结主基线，最后整合并在回答中给出 `吸纳记录`。

##### 调用模板（复制即用）

```text
请用 $superbrain 帮我解决这个问题，最后给出吸纳记录。

任务：<你的任务描述>
约束：
- <约束 1>
- <约束 2>
参考材料：
- <材料 1>
- <材料 2>
```

`$superbrain` 与 `/superbrain` 等价。任务、约束与参考材料会先脱敏再发送给外部席位，主智能体草稿不会外泄。

**直接运行 CLI**：

```sh
# 检查席位可用性（不消耗模型调用）
python3 superbrain/scripts/roundtable.py doctor

# 运行一次两轮评审
python3 superbrain/scripts/roundtable.py run --request request.json --output-dir run-dir
```

`request.json` 遵循[协议](superbrain/references/protocol.md)：`question` 必填，`constraints` / `materials` 可选，`main_baseline` 会被拒绝。`run` 在 `complete` / `partial` 时退出码为 0，输入非法或评审 `failed` 时退出码为 2。

### 配置

#### 内置席位（默认支持）

| 席位 | CLI 可执行文件 | 提示词传输 | 输出格式 |
|------|--------------|-----------|---------|
| Claude | `claude` | stdin | `claude-json` |
| Codex | `codex` | stdin | `codex-jsonl` |
| Kimi | `kimi` | argv | `kimi-jsonl` |
| Qoder CN | `qoderclicn` | argv | `claude-json` |

以上 4 个为内置默认席位，至少两个可用即可运行评审；完整的 argv 与解析逻辑见 [references/protocol.md](superbrain/references/protocol.md)。

#### 自定义席位

- 席位清单可用 JSON 文件覆盖（`--config` 或环境变量 `SUPERBRAIN_CONFIG`），覆盖时继承默认超时与完成门槛。
- 必须配置 **2–4 个唯一席位**，保证一次评审永远不会超过 8 次模型调用。
- 每个席位需声明：`id`、`label`、`executable`、`args`（argv 数组，绝不走 shell）、`prompt_transport`（`stdin` / `argv`）、`output_format`（`text` / `claude-json` / `codex-jsonl` / `kimi-jsonl`）。
- `args` 支持占位符 `{prompt}` 与 `{workdir}`。
- 完整 schema 见 [references/protocol.md](superbrain/references/protocol.md)。

### 项目结构

```
superbrain/
  SKILL.md                     # Skill 入口与工作流
  scripts/roundtable.py        # 两轮评审 CLI 引擎
  references/protocol.md       # 请求 / bundle 结构、席位适配、语义
  agents/openai.yaml           # Agent 接口元数据
  tests/test_roundtable.py     # CLI 单元测试
```

### 开发与验证

```sh
python3 -m unittest discover -s superbrain/tests -v
```

[English](#english) · [返回顶部](#superbrain)

---

<a id="english"></a>
## English

### Overview

SuperBrain is an Agent skill (default directory `superbrain/`). It is invoked explicitly by the main agent (`$superbrain`), packages the user's original question together with sanitized material excerpts into a request, hands it to several independent external AI CLIs for a **two-round anonymous review**, then transparently integrates each seat's revised proposal back into the main agent's final answer.

Core principle: **gain independent external perspectives without surrendering the main agent's judgment**. The main agent owns the baseline answer, final synthesis, implementation, and user-facing attribution; one subagent owns the external review. The main baseline is invisible during the review, and external seats stay anonymous to each other — that separation is the source of useful diversity.

### Features

- **Two-round, multi-CLI cross-review**: Round 1 has each seat answer independently; Round 2 has each seat revise its answer after reading the anonymous peer proposals.
- **Identity blinding**: peer answers are relabeled `Peer A` / `Peer B` and known CLI identity strings are removed.
- **Baseline isolation**: the main agent freezes its baseline before the review starts; external seats never see it.
- **Transparent integration**: the final answer includes an attribution log (吸纳记录) naming which seat contributed which idea and how it changed the result; rejected ideas are also recorded.
- **Bounded and auditable**: default 4 seats × 2 rounds (at most 8 model calls), 180-second per-call and 480-second overall timeouts, a 2 MB output capture limit, and a `bundle.json` audit artifact.
- **Configurable seats**: the seat list is defined in a JSON config; no API keys go into config (the CLIs reuse their existing authenticated profiles).
- **`doctor` subcommand**: checks seat CLI availability without spending model calls.

### Quick Start

#### Prerequisites

- Python 3.9+
- Installed and authenticated seat CLIs (default: `claude`, `codex`, `kimi`, `qoderclicn`; at least two available)
- A host agent that supports skills and subagents (e.g., Claude Code)

#### Install

Clone this repository and copy the `superbrain/` directory into your host agent's skills directory:

```sh
# Example for Claude Code
cp -r superbrain ~/.claude/skills/
```

##### One-shot AI install (copy and paste)

Paste the whole block below into any AI assistant (Claude Code, Cursor, Windsurf, etc.) and it will clone, install, and verify for you:

```text
Please install the SuperBrain skill for me. Do the following and report back:

1. Enter the repository directory; if you are not already in it, run:
   git clone https://github.com/Niall-Young/SuperBrain.git && cd SuperBrain

2. Copy the superbrain/ directory into the host agent's skills directory
   (Claude Code example):
   cp -r superbrain ~/.claude/skills/
   For other hosts (Cursor / Windsurf / Codex, etc.), copy it to their
   corresponding skills directory.

3. Make sure at least two external CLI seats are installed and authenticated
   (built-in seats: claude, codex, kimi, qoderclicn).

4. Run doctor to verify availability (it never spends model calls):
   python3 superbrain/scripts/roundtable.py doctor --json

5. Summarize the doctor output as a table: which seats are available and
   which are missing.
```

#### Verify

```sh
python3 superbrain/scripts/roundtable.py doctor --json
```

`doctor` resolves each configured seat's executable and reads its local `--version`; it never submits a prompt.

### Usage

**As a skill**: explicitly invoke `$superbrain` (or `/superbrain`) on the main agent with your task. It extracts the question and sanitized materials, spawns a subagent to run the review, freezes the main baseline in parallel, then integrates and reports an attribution log in the answer.

##### Invocation template (copy and paste)

```text
Please use $superbrain to solve this problem and finish with an attribution log.

Task: <describe your task>
Constraints:
- <constraint 1>
- <constraint 2>
Reference materials:
- <material 1>
- <material 2>
```

`$superbrain` and `/superbrain` are equivalent. Your task, constraints, and reference materials are sanitized before being sent to the external seats; the main agent's draft is never exposed.

**Running the CLI directly**:

```sh
# Inspect seat availability (no model calls)
python3 superbrain/scripts/roundtable.py doctor

# Run one two-round consultation
python3 superbrain/scripts/roundtable.py run --request request.json --output-dir run-dir
```

`request.json` follows the [protocol](superbrain/references/protocol.md): `question` is required, `constraints` / `materials` are optional, and `main_baseline` is rejected. `run` exits 0 for `complete` or `partial`, and 2 for invalid input or a `failed` consultation.

### Configuration

#### Built-in seats (supported by default)

| Seat | CLI executable | Prompt transport | Output format |
|------|---------------|------------------|---------------|
| Claude | `claude` | stdin | `claude-json` |
| Codex | `codex` | stdin | `codex-jsonl` |
| Kimi | `kimi` | argv | `kimi-jsonl` |
| Qoder CN | `qoderclicn` | argv | `claude-json` |

These 4 seats are the built-in defaults; at least two available seats are enough to run a consultation. See [references/protocol.md](superbrain/references/protocol.md) for the full argv and parsing logic.

#### Custom seats

- The seat list can be overridden with a JSON file (`--config` or the `SUPERBRAIN_CONFIG` environment variable); overrides inherit the default timeouts and completion gate.
- Exactly **2–4 unique seats** are required, so a consultation can never exceed 8 model calls.
- Each seat declares: `id`, `label`, `executable`, `args` (an argv array, never a shell command), `prompt_transport` (`stdin` / `argv`), and `output_format` (`text` / `claude-json` / `codex-jsonl` / `kimi-jsonl`).
- `args` supports the `{prompt}` and `{workdir}` placeholders.
- See [references/protocol.md](superbrain/references/protocol.md) for the full schema.

### Project Structure

```
superbrain/
  SKILL.md                     # Skill entrypoint and workflow
  scripts/roundtable.py        # Two-round consultation CLI engine
  references/protocol.md       # Request / bundle schema, seat adapters, semantics
  agents/openai.yaml           # Agent interface metadata
  tests/test_roundtable.py     # CLI unit tests
```

### Development and Verification

```sh
python3 -m unittest discover -s superbrain/tests -v
```

[中文](#中文) · [Back to top](#superbrain)
