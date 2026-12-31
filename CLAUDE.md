# SRE Agent 全局开发规范

## 1. 文档定位

本文件是仓库级开发约束，适用于所有实现、Review、文档和自动化变更。项目采用 **SDD（Specification-Driven Development，规范驱动开发）**：先定义可验收的规范，再拆解任务，最后实现和验证。

规范文件的职责如下：

| 文档 | 职责 | 维护时机 |
| --- | --- | --- |
| `CLAUDE.md` | 稳定的工程规则、边界和协作约定 | 规则发生变化时 |
| `docs/PRD.md` | 产品目标、需求、约束和验收标准 | 需求或范围发生变化时 |
| `docs/task/implementation.md` | 可执行任务、状态、依赖和验证记录 | 每次任务开始、完成或阻塞时 |
| `README.md` | 面向使用者的运行和能力说明 | 用户可见用法发生变化时 |
| `docs/DEVELOPMENT_GUIDE.md` | 学习型协作节奏和角色分工 | 协作方式发生变化时 |
| `docs/INTERVIEW_GUIDE.md` | 大模型应用开发面试要点、追问和红旗（唯一维护位置） | 出现新的考点或项目现象时 |

需求以 `docs/PRD.md` 为产品层事实来源，任务以 `docs/task/implementation.md` 为执行层事实来源。代码、配置和运行结果必须与两者保持一致。出现冲突时，先记录冲突，再按“用户明确要求 > 已批准需求 > 当前任务验收标准 > 本文件工程规则”的顺序处理。

## 2. SDD 工作流

每个功能按以下闭环推进：

1. **澄清需求**：在 PRD 中写清目标、范围、非目标、约束和验收标准。
2. **拆分任务**：在 implementation 中建立任务 ID、依赖、状态、产出和验证方式。
3. **设计接口**：先确定数据模型、模块边界、输入输出和失败行为。
4. **最小实现**：只实现当前任务所需范围，不提前扩展后续阶段。
5. **验证结果**：执行任务规定的检查；把命令、输出摘要和未验证项记录在任务中。
6. **同步规范**：实现改变需求或接口时，先更新 PRD/任务文档，再继续编码。
7. **关闭任务**：只有验收标准全部满足、风险已记录且文档同步后，才能将状态改为 `DONE`。

## 3. 项目目标与当前边界

本项目构建一个模型无关的 Python SRE Agent：通过受控的 MCP 工具读取本地工作区、Kubernetes 和 Jenkins 的诊断信息，围绕 Incident 状态和证据形成可追踪的只读诊断闭环。

当前边界：

- MCP Server 的工具必须是受控、参数校验、超时有限的操作。
- V0.1 只读诊断；不自动重启 Pod、不修改 Deployment、不重跑 Jenkins、不执行任意 Shell。
- Agent Runtime、LLM Adapter、MCP Client 和诊断闭环按 PRD/implementation 的阶段逐步建设。
- 产品演进按五个阶段推进：大模型调用、Skill/MCP 工具扩展与修复、知识库与历史记忆、OODA 外层循环 + ReAct 内层执行、持续积累和纠偏；阶段验收以 `docs/PRD.md` 为准。
- 所有凭据、Token、密钥、kubeconfig 和敏感文件内容不得进入日志、模型上下文、返回值或提交内容。

## 4. 仓库结构约定

```text
src/bootstrap.py               唯一接线点：构造 Tool/Skill 注册表并交给各入口
src/agent/                     Agent Runtime、模型适配与状态管理
src/tools/                     Tool 注册表（registry.py）、MCP 适配与准入守卫、脱敏管道、只读文件/K8s 摘要工具
src/skills/                    Skill 存储（store.py）、注册表（registry.py）、read_skill 工具（read_skill.py）
src/skills/builtin/            内置 Skill 包：SKILL.md（模型可读）+ meta.json（Harness 字段）+ references 手册
src/config/                    应用配置（LLM / MCP Fail-Closed 配置）
src/database/                  SQLite 数据库与事件仓储
src/model/                     请求、响应、状态、错误与领域模型
src/scripts/                   项目内验证脚本
src/web_app.py                 本地事件工作台入口
.sre-agent-data/               运行期数据（SQLite、团队 Skill 库、本地凭据），不入库
.graphify/                     项目架构关系图、报告与元数据（`cache/` 仅本地保留、不入库）
scripts/graphify_project.py    使用根目录 .graphify 的 Graphify 包装入口
docs/PRD.md                   产品需求规格
docs/task/implementation.md  任务拆解和状态跟踪
README.md                      运行说明和对外能力概览
docs/DEVELOPMENT_GUIDE.md      学习型协作与 Review 约定
docs/INTERVIEW_GUIDE.md        面试要点与追问题库
```

生成目录（如 `.venv`、`node_modules`、`dist`、`__pycache__`）不作为规范或源码修改目标，除非任务明确要求处理构建产物。

项目架构图谱位于仓库根目录 `.graphify/`，这是有意跟踪的项目级产物，不应放到 `src/`。通过 `python scripts/graphify_project.py ...` 执行查询和更新；更新目标为 `src`。

## 5. 协作规则

- 用户负责主要 Python 代码实现、命令执行、实验和最终技术决策。
- 助手负责需求拆解、接口契约、伪代码、架构解释、Review、调试思路和验收建议。
- 用户明确要求“代写代码”“提供补丁”或“直接修改文件”时，才直接修改核心业务代码；规范文档、任务文档和 PRD 可按用户要求直接维护。
- 不跨越当前任务提前实现后续模块。新增范围必须先更新 PRD 和任务跟踪。
- 发现阻塞、需求歧义、工具行为差异或可复用经验时，更新任务文档；符合全局记忆规则的内容同步写入本地记忆目录。
- 用户完成一个小节点并推送到 `main` 后，助手拉取并验证；验证通过后可直接同步 PRD、implementation、README 等驱动文档（用户 2026-11-05 授权）。验证记录必须写明命令、结果摘要和未验证项，未验证的不得标为 `DONE`。

## 6. Python 与实现规范

- Python 版本要求 `>=3.12`，使用类型标注和清晰的数据边界。
- Pydantic 模型用于外部输入、配置和需要校验的结构化数据；枚举值保持稳定、可序列化。
- 阻塞式 subprocess、文件和网络 I/O 不得阻塞事件循环；异步入口使用线程/异步 API，并设置明确超时。
- 外部命令必须使用参数数组调用，禁止把用户输入拼接为 Shell 命令；MCP 工具只暴露 allowlist 内的命令和资源。
- 路径必须限制在 `WORKSPACE_ROOT` 内，并拒绝敏感名称、敏感扩展名、符号链接逃逸和超大文件读取。
- Kubernetes namespace、Pod、容器和 Jenkins Job/Build 参数必须校验；错误信息可帮助排障，但不得泄露凭据。
- 新增工具必须定义输入范围、输出结构、错误行为、超时和副作用，并在 PRD/任务验收标准中登记。

### 包依赖方向

- `tools` 不依赖 `agent`、`skills`。
- `skills` 只依赖 `tools` 的公开接口（如 `ToolSpec`）和 `model`。
- `agent` 不依赖 `bootstrap`；只有 `bootstrap` 可以依赖所有包。
- 包的 `__init__.py` 只导出本包内的类型，不导出会牵出其他包的构造函数；跨包导入优先使用包的公开出口（如 `from tools import ToolRegistry`）。
- 
## 7. 安全与风险边界

- 默认绑定回环地址；对外暴露 MCP Server 时必须置于认证代理或安全隧道之后。
- `.env`、SSH 私钥、kubeconfig、证书、Token、密码等只允许通过本地受控配置使用，不写入文档、日志或工具结果。
- 只读工具不应隐式产生变更；任何未来的 Act 能力必须单独设计权限、人工确认、幂等性、审计和回滚。
- 失败时优先返回可定位的错误和上下文，不吞掉底层 stderr，不用“看起来成功”的降级结果掩盖失败。

## 8. 验证与质量门禁

每个任务至少明确一种可重复验证：静态检查、单元测试、接口冒烟、人工检查或命令输出。验证结果（命令、输出摘要、未验证项）记录在 `docs/task/implementation.md` 对应任务的“验证记录”中。

默认原则：

- 不为没有验收标准的代码扩大修改范围。
- 未经用户要求，不新增或运行与当前任务无关的测试。
- 变更文档时检查链接、目录、状态、代码现状和编码；文本统一使用 UTF-8。
- 任务只有在“实现完成 + 验收通过 + 文档同步”后才标记 `DONE`；未验证标记 `VERIFYING`，遇到外部依赖阻塞标记 `BLOCKED`。

结构重构类任务（移动文件、拆分模块、调整依赖）额外遵守：

- 搬家与改逻辑分开：同一步骤只做其中一类；搬家步骤不得改变任何函数的行为。
- 每步完成后至少执行并记录三项检查：全包导入检查（`python -c "import agent, tools, skills, web_app"`）、依赖方向检查（见 §6）、既有验证脚本（`python -m scripts.verify_runtime`）。
- 搬走的文件不保留空壳或兼容转发，除非任务明确要求过渡期；全仓库搜索确认无残留引用后再关闭步骤。

涉及真实模型的验证脚本额外遵守：

- 断言只覆盖 Harness 自己保证的行为（接线、上下文结构、历史增长、错误类型）；模型的选择（调用了哪些工具、结论内容）只报告，不断言。
- 区分失败来源：接线或断言失败与模型侧失败（网络、密钥、限流、输出格式、超出轮次）使用不同退出码，并在输出中说明。
- 不得在输出中打印密钥或完整请求上下文。

## 9. 变更检查清单

- [ ] PRD 是否说明了目标、范围、非目标和验收标准？
- [ ] implementation 是否有任务 ID、状态、依赖、产出和验证记录？
- [ ] 接口和数据模型是否先于实现明确？
- [ ] 是否保持只读边界和敏感信息保护？
- [ ] 是否设置输入限制、超时和明确错误行为？
- [ ] README 或 DEVELOPMENT_GUIDE 是否需要同步？
- [ ] 是否记录了未验证项、风险和后续任务？

## 10. 状态定义

- `TODO`：尚未开始。
- `IN_PROGRESS`：正在实现或设计。
- `VERIFYING`：实现已完成，等待验收或环境验证。
- `BLOCKED`：存在明确外部阻塞，已记录解除条件。
- `DONE`：验收标准全部满足并完成文档同步。
- `CANCELLED`：经确认不再实施，保留原因。
