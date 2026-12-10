# 工具链与协议 · CLI 与编译器架构

> 定位：工具链是 Agent 的"操作系统接口"：**非交互、全 JSON、确定性、可脚本化**。人类可用性是次要的（但 LSP 提供）。
> 相关：[诊断协议](02-诊断协议.md) · [补丁协议](03-补丁协议.md) · [确定性构建](../04-Agent原生特性/03-确定性编译与可复现构建.md)

## 1 设计原则

1. **非交互**：任何命令都不得等待标准输入（除显式的 `--stdin`）；不得弹出 TUI。
2. **双形态输出**：默认人读文本；`--json` 输出 `sigil.event/1` 事件流（JSONL）。机器不解析人读文本。
3. **确定性**：相同输入 → 相同事件流（除耗时字段外；耗时字段在 `--json` 中以 `metrics` 命名空间隔离，且不进入任何哈希）。
4. **退出码语义稳定**：[错误模型](../03-语言规范/07-错误模型.md) §7。
5. **无隐式网络**：除 `fetch/add/update/publish` 外，命令不触网；离线模式显式（`--offline`）。
6. **工具链自身可复现**：编译器发布物带哈希与签名；自举构建双验证（[路线图](../07-权衡-风险-路线图.md) §4）。

## 2 命令一览

| 命令 | 作用 | 主要 JSON 事件 |
|---|---|---|
| `sigil init` | 初始化项目（清单/锁/策略骨架） | `init_done` |
| `sigil add/remove` | 依赖变更（生成新的锁与来源事件） | `dep_change` |
| `sigil fetch` | 按锁取对象 | `fetch` |
| `sigil check` | 解析 + 名称 + 类型/效果/能力/线性/区域 + 策略（快速） | `diag`, `check_done` |
| `sigil build` | 构建（含代码生成/链接；`--repro-check`） | `build_step`, `artifact`, `build_done` |
| `sigil run` | 在清单下运行（含 `--record/--replay/--strict-det`） | `run_start`, `audit`, `run_done` |
| `sigil test` | 单元/属性/文档/诊断 golden 测试 | `test_case`, `test_done` |
| `sigil verify` | 证明义务生成与求解（strict/monitor） | `obligation`, `verify_done` |
| `sigil fmt` | 规范格式化（`--check/--stdout`） | `fmt_diff`, `fmt_done` |
| `sigil fix` | 按诊断应用修复（原子、可回滚；`--apply-all`） | `fix_applied`, `fix_report` |
| `sigil diff` | 语义差异（哈希/接口/等级/级联） | `diff` |
| `sigil patch` | 应用/检查/签名语义补丁 | `patch_applied`, `patch_rejected` |
| `sigil merge` | 定义级三方合并（输出合并义务） | `merge`, `obligation` |
| `sigil query` | 定义级查询（类型/效果/引用/文档/SIR） | `query_result` |
| `sigil explain` | 错误码/规则解释（离线文档） | `explain` |
| `sigil holes` | 空洞报告 | `holes` |
| `sigil audit` | 来源链验证/增量审计 | `audit_event`, `audit_done` |
| `sigil why` | 定义时间线（谁/何时/为何/证据） | `why` |
| `sigil attest` | 生成/验证证明陈述 | `attest` |
| `sigil replay` | 转录回放 | `replay_event`, `replay_done` |
| `sigil replay-verify` | 回放并逐事件比对（CI/审计） | `replay_event`, `replay_done` |
| `sigil replay-build` | 由 `build_input` 重建并比对产物 | `build_step`, `build_done` |
| `sigil migrate` | edition 迁移（生成语义补丁） | `patch_applied` |
| `sigil git-merge-driver` | 作为 Git 合并驱动调用 `sigil merge` | `merge` |
| `sigil queryd` | 长驻查询服务（分析协议） | 分析协议响应 |
| `sigil version` | 工具链/协议/Unicode 版本信息 | `version` |
| `sigil compat` | 接口兼容性裁决 | `compat` |
| `sigil doc` | 文档模型导出/检查 | `doc` |
| `sigil graph` | 定义图导出（邻接表） | `graph` |
| `sigil lsp` | LSP 服务器（stdio） | LSP |
| `sigil mcp` | MCP 服务器（stdio/本地 socket） | MCP |
| `sigil agentd` | 本地 Agent 运行时守护（可选） | 审计/会话协议 |
| `sigil gc/clean` | 存储回收（审计留痕） | `gc_report` |

所有命令支持：`--json`、`--offline`、`--workspace=<dir>`、`--toolchain=<hash>`（受策略限制）、`--max-diags=N`、`--jobs=N`。

## 3 事件流（`sigil.event/1`）

### 3.1 结构

```json
{"schema":"sigil.event/1","seq":0,"kind":"run_start","payload":{...}}
{"schema":"sigil.event/1","seq":1,"kind":"diag","payload":{ "schema":"sigil.diag/1", "…":"…" }}
{"schema":"sigil.event/1","seq":2,"kind":"check_done","status":"error","exit_code":2,
 "payload":{"errors":1,"warnings":2,"duration_ms":42}}
```

- `seq` 单调递增；事件按发生顺序输出，但**语义结果**（诊断）在结束时已排序（[诊断协议](02-诊断协议.md) §4）。
- `kind` 是稳定枚举；新增 kind 属于协议演进（只加不改）。
- `status`/`exit_code` 与进程退出码一致；`done` 事件必为最后一条。
- `duration_ms` 等度量字段仅用于观测，命令可选择 `--no-metrics` 完全移除，保证"逐字节可比"。

### 3.2 流式与背压

- 事件流按行 flush；消费者可逐行处理。
- 大项目检查时，`diag` 事件在排序后**批量**输出（避免消费者在错误风暴中反复重启决策）；`--stream-diags` 可逐条提前输出（标注 `partial: true`，顺序不保证）。

## 4 分析协议（查询服务）

除一次性命令外，工具链提供长驻分析服务（`sigil queryd`，或 `sigil mcp` 内部复用）：

```
request  = { "schema":"sigil.analysis/1", "id": "…", "method": "…", "params": {…} }
response = { "schema":"sigil.analysis/1", "id": "…", "result": {…} } | { "error": {…} }
```

| 方法 | 说明 |
|---|---|
| `check` | 增量检查（可选等待索引就绪） |
| `diagnostics` | 按文件/定义取当前诊断 |
| `def` | 按名称/哈希取定义（源码/SIR/接口/文档） |
| `type_at` | 位置查询类型（字节偏移） |
| `effects_of` | 定义的效果行与能力需求 |
| `refs` | 反向引用（按 def_hash） |
| `holes` | 空洞义务 |
| `apply_patch` | 应用 spatch（校验前置，原子） |
| `verify` / `test` | 触发验证/测试（可指定范围） |
| `graph` | 定义图邻接 |
| `explain` | 错误码解释 |
| `audit`/`why` | 来源查询 |

- 传输：stdio（JSONL）或本地 Unix socket/Windows 命名管道；默认仅本地。

示例（请求与响应）：

```json
{"schema":"sigil.analysis/1","id":"q1","method":"def",
 "params":{"target":"acme::kv::get","fields":["iface","effects"]}}
{"schema":"sigil.analysis/1","id":"q1","result":{
  "name":"acme::kv::get","def_hash":"b3:…","iface_hash":"b3:…",
  "effects":["fs"],"iface":{"params":[["key","Str"]],"ret":"Result<Option<Bytes>, kv::KvErr>"}}}
```
- 幂等：查询类请求可并行；变更类请求串行化（`apply_patch` 按项目根排队）。
- 服务是**只读缓存 + 显式变更**：不监视文件系统也能工作；watch 模式是增量优化（`--watch`），语义不变。

## 5 编译器架构（参考实现）

```
sigilc/
  drivers/        # CLI、事件流、退出码
  lexer/parser/   # 手写递归下降 + 错误恢复；产出 AST + trivia
  resolve/        # 名称/模块/锁；命名空间映射
  check/          # 类型、效果行、能力、线性、借用/区域、会话状态机
  refine/         # VC 生成 + SMT 编码；证明工件
  sir/            # 降级、规范化、哈希（def/iface/module）
  store/          # 内容寻址存储、动作缓存、GC
  verify/         # 求解器编排、缓存、双求解器比对
  codegen/        # 目标后端（v1: 参考解释器 + wasm32）
  protocols/      # diag/patch/event/manifest/trace/audit 序列化（单一实现）
  tests/          # golden 诊断、双构建、回放、模糊测试
```

- 所有协议序列化集中在一个 crate，禁止"每处各写一遍"（[AST/IR](../04-Agent原生特性/02-规范形式与稳定AST-IR.md) §9）。
- 查询引擎（类 Salsa）：键为内容哈希，见 [确定性构建](../04-Agent原生特性/03-确定性编译与可复现构建.md) §3.3。
- 参考运行时（解释器）与编译器共享 SIR 解释语义；后端必须通过同一套语义测试（差分测试）。

## 6 性能目标（重申）

| 场景 | 目标 |
|---|---|
| 单定义增量 check（热） | p50 < 100 ms |
| 100 万行 `fmt --check` | < 2 s |
| 10 万定义全量 check（冷） | < 60 s |
| 查询服务单请求 | < 20 ms（热 < 5 ms） |
| 单定义文档/SIR 导出 | < 20 ms |

不作为发布阻断，但作为体验契约跟踪；回归超过 20% 需说明。

## 7 配置与优先级

1. 命令行参数（最高）；
2. 环境变量白名单（`SOURCE_DATE_EPOCH`、`SIGIL_STORE`、`SIGIL_TOOLCHAIN`、`SIGIL_LOG`）；
3. 项目 `sigil.toml`；
4. 用户配置（`~/.config/sigil/config.toml`，仅影响人读输出与默认值，不影响语义）；
5. 工具链默认值。

任何影响语义的配置（验证策略、edition、目标）必须出现在清单或命令行，并进入 `build_input`；用户配置不得影响构建结果。

## 8 工具链安全

- 发布物：按平台签名（Ed25519）+ 哈希清单；安装器校验；
- 自举：编译器用上一稳定版本构建自身，CI 双构建比对（[路线图](../07-权衡-风险-路线图.md) §4）；
- 供应链：工具链哈希进入 `build_input` 与证明陈述；`W-BLD-1251` 检测漂移；
- 最小权限：`sigil` 不读取项目外文件（除显式 `--store`/依赖路径）；不自动执行构建脚本（Sigil 无构建脚本——comptime 受燃料与效果限制）。

## 9 示例：一个完整的 Agent 会话

```bash
sigil check --json | jq -c 'select(.kind=="diag")'          # 取诊断
sigil holes --json                                           # 取空洞义务
sigil fix --diag D-8c1e0a3f9b2d --fix fix-1 --json           # 应用修复
sigil test --json | jq -c 'select(.kind=="test_case")'       # 测试
sigil verify --policy=strict --json                          # 严格验证
sigil patch apply my.spatch --as agent:me --sign             # 提交变更
sigil audit --json                                           # 验证来源链
```

## 相关文档

- [诊断协议](02-诊断协议.md) · [补丁协议](03-补丁协议.md) · [清单/回放/审计协议](04-清单-回放与审计协议.md)
- [Agent 集成：LSP 与 MCP](05-Agent集成-LSP与MCP.md)
- [确定性构建](../04-Agent原生特性/03-确定性编译与可复现构建.md)
