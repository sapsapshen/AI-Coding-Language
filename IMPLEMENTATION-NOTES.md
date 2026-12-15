# 实现说明：sigilc MVP（扩展版）

> 配套阅读：[BUILD.md](BUILD.md)（构建/运行/验收）· [README](README.md) · 语言规范：[03-语言规范](03-语言规范/)。
> 本文档记录**实现范围、对设计文档的自行决策、偏差、已知限制与后续 TODO**。

## 1 目标与结论

当前实现是一个 **Python 3.12、零运行时依赖** 的参考编译器/解释器，覆盖设计包 P1 的核心子集，并在本轮扩展了 Agent 关键运行时能力：

- 前端：词法 → 递归下降解析（AST）→ 名称解析 → 类型检查 → 效果行/能力门控 → copy/affine/linear 使用检查 → 基础词法借用检查；
- 语义：记录/变体/别名/资源/细化、方法（List/Str/Bytes）、效果处理器、会话类型与本地结构化并发；
- 诊断：稳定错误码 + `sigil.diag/1` JSON（官方 Schema 校验通过）+ 机器可应用修复 + `sigil fix`（前置哈希、原子写回、复检增量）；
- 执行：参考解释器；示例 01–04 的测试全部通过，示例 06 的 `main()` 返回 12；`sigil test 05-示例` 一次跑通 9 个测试；
- CLI：`check / build / run / test / fix / explain / version`，JSONL 事件流与退出码；
- 测试：69 项 unittest 全通过（Windows 11，Python 3.12.10）。

**没有做**：SMT/形式化证明与保证等级（P2）、宿主效果执行与清单/预算/沙箱（P3）、跨宿主 `rpc`/多 Agent 宿主（P3）、真实模块命名空间、接口/泛型实例化、spatch/内容存储/`fmt`/LSP/MCP（后续 P1/P2）。见 §5–§6。

## 2 代码结构

```
sigilc/
  lexer.py        # 词法；注释跳过；字符串/raw/bytes/char；关键字按规范词表
  parser.py       # 递归下降；模块/use/type/resource/capability/effect/fn/test/property/const；
                  # handle、scope/spawn/await/cancel、session/dual 语法
  ast.py          # AST 节点（含 Span）；EHandle/SessionStep/EScope 等
  typesys.py      # 类型、Usage、TChan/会话结构、兼容性、别名/细化擦除
  stdlib.py       # 标准库表面：Result/Option/List、FsErr…、标准效果、内建函数
  checker.py      # 名称解析 + 类型/效果/能力/线性/借用 + 处理器 + 会话状态 + 修复
  diagnostics.py  # SourceFile/Span/Diagnostic/Fix/DiagBag；字节偏移↔字符索引
  interp.py       # 直接式解释器：契约/细化监控、handler、通道/任务、方法、编码桩
  hashing.py      # 确定性 JSON 与哈希（BLAKE2b 代替 BLAKE3，见 §4.3）
  cli.py          # CLI、JSONL 事件、构建工件、fix 应用
sigil.py / sigil.cmd / sigil
tests/            # unittest + 正反例 fixtures
```

## 3 已实现的语义

### 3.1 解析

- 支持示例使用的语法：模块、`use`、记录/变体/别名/资源、`capability`、`effect`、函数、`test/property`、`const`、属性；
- 表达式：字面量、变量/限定名、调用、记录、字段、`let/assign`、`if/else`、`match`、块、列表/元组、借用、运算、`is/implies`、空洞；
- **本轮新增**：`handle … with { return …, effect.op(args, resume) => … }`；
- **本轮新增**：`session { send/recv/choose/offer/end/ref }` 与 `dual P`；
- **本轮新增**：`scope { … }`、`spawn expr`、`await(expr)`、`cancel(expr)`；
- 解析失败产生 `E-PAR-0201/0202`，停止该文件后续解析（无多错误恢复）。

### 3.2 类型检查

- 名义类型、基础类型、`Cap<K>`、`&T`/`&mut T`、`Result/Option/List`、细化类型（擦除后做基础兼容，监控在运行时）；
- 双向式检查（check/infer）：字面量适配、构造子载荷、`if/match/块` 合流；
- **本轮新增**：函数值调用（用于 `resume`）、List/Str/Bytes 方法、`Dyn`、Task 内部类型；
- **本轮新增**：会话类型 `Chan<S>`、`dual`、send/recv/choose/close 的状态推进；offer 后分支状态降级为 Unknown（见 §5）；
- 泛型：类型构造器做元数检查；类型参数擦除为 Unknown；**不做实例化/单态化**；
- 排他性检查：变体 match 穷尽、记录字段缺失/多余、未知名称建议。

### 3.3 效果、能力与处理器

- 效果声明、效果行、能力 `requires` 与词法权威集；缺少效果/能力时生成修复；
- **本轮新增**：直接式效果处理器：
  - 支持 mock/恢复常见模式：`fs.read(path, resume) => resume(Ok(...))`；`resume` 至多一次；
  - 子句不调用 `resume` 时，整个 handle 表达式返回子句结果（放弃续延）；
  - 限制：resume 后的“后续变换”无法真正捕获续延；不是完整的代数效应语义（见 §5）；
- 展示处理器后，宿主效果仍然**不执行**：没有默认宿主处理器时抛 `E-EFF-0502`；
- 能力值：静态门控 + 运行时 `CapV` 桩；清单/claims/预算/沙箱未实现。

### 3.4 标准库运行时桩

- `test_env()` 返回带能力字段的 Env 记录；`restrict` 返回 Ok/Err；
- `encode/decode/decode_dyn/schema_hash` 使用确定性 JSON/占位哈希（非完整标准库）；
- `List.len/get`、`Str/Bytes.len`、`Str.trim/lower`；
- `Dyn::null()`；`Fs/FsMode` claims 类型；
- 这是示例与测试所需的最小表面，不是完整标准库。

### 3.5 会话与本地并发

- **本轮新增**：`chan_pair::<P>()` 生成双端通道；`send/recv/choose/offer/close` 阻塞式本地实现；
- **本轮新增**：`scope` 任务组、`spawn` 子任务（Python 线程）、`await` 收敛、`cancel` 标记；
- 会话静态检查：`chan_pair`、`connect`、`send/recv/choose/close` 的状态推进；对偶 `dual`；
- 示例协议已修正为两段式 `WorkerProto` + `AfterFirst`（原示例的 `WorkerProto` 循环与客户端序列不自洽）；
- 限制：`offer` 分支后状态为 Unknown（不验证各分支后续操作的精确协议）；`rpc/connect` 仅检查，不执行跨宿主。

### 3.6 资源与契约

- copy/affine/linear 推导；移动/使用后移动/线性未消费/丢弃；基础局部借用冲突；
- `requires/ensures` 与细化类型运行时监控（入口/返回/字段构造/赋值）；`old`、`result`、`is`、`implies`；
- **没有 SMT/证明义务/保证等级**：等价 `verify=monitor`；`admit/assume` 未提供。

### 3.7 执行与测试

- 解释器：严格从左到右，记录/变体结构值，`&mut` 环境单元格，深拷贝快照供 `old`；
- `test` / `property`：确定性种子、简单生成器、反例；无 shrink/覆盖率/变异；
- 运行时整数为 Python 任意精度（无 I64 溢出陷阱）；除零 `E-RUN-1602`；循环 1,000,000 次上限模拟燃料；
- 属性/单元测试在同一解释器内（子任务异常会传给 await）。

## 4 关键决策与偏差

1. **示例省略分号**：`module/use/type/contracts` 后接受可选 `;`（与设计 EBNF 的差异，为跑通示例）。
2. **模块名 `core::test`**：`use` 路径允许关键字 `test`。
3. **单构造子变体歧义**：`type X = Name` 解析为别名；示例 06 用两个构造子。
4. **记录字面量歧义**：`if/while/for/match` 头部与合约中的裸记录字面量受限；调用参数/括号内允许。
5. **用户类型遮蔽内建 `Task`**：示例 03 的 `Task` 记录优先；spawn 的 Task 使用内部 `__task__` 类型，避免冲突。
6. **会话协议修正**：原示例 `WorkerProto` 的 More 分支回到“send Task”，与客户端示例序列不一致；改为 `WorkerProto` + `AfterFirst` 两段式，测试与设计文档同步。
7. **单全局命名空间**：多模块同名仍不支持；为让 5 个示例一起检查，示例 Env 改名为 `ToolEnv`/`PipelineEnv`。真正的模块导入/可见性仍是 TODO。
8. **处理器语义**：直接式实现，覆盖 mock/恢复；无真正续延捕获、无多 shot resume；`resume` 多次运行时 `E-EFF-0504`。
9. **会话分支状态**：`offer` 后降级为 Unknown，避免错误合并分支状态；核心 send/recv/choose/close 状态仍检查。
10. **BLAKE3 → BLAKE2b-256**：零依赖替代，`b3:` 形状兼容但摘要不互通；构建工件标注 `hash_algo`。
11. **构建工件是元数据**（模块/声明/签名/哈希），不是 SIR/原生机器码；`run` 直接解释源码。
12. **修复**：仅 text 修复（效果行、能力参数、近似名称）；`spatch/manifest` 修复未生成；应用校验 file/snippet 哈希并原子写回。

## 5 已知限制与缺陷

1. **无真实模块系统**：单全局短名命名空间，`use` 只校验模块存在；无跨模块同名、可见性、别名解析。
2. **无用户泛型实例化**：泛型参数擦除为 Unknown；可能掩盖类型错误。
3. **无自定义接口/impl/方法派发**：只有内置 List/Str/Bytes 方法。
4. **处理器不是完整代数效应**：不捕获续延；resume 后变换被忽略；无多 shot；无 handler 语法内动态 effect 行推导。
5. **会话静态检查不完整**：offer 分支后 Unknown；rpc/connect 仅检查不执行；无远端协议握手。
6. **无宿主效果执行**：fs/net/llm/time/rand/log 运行需要 handler mock；无清单/预算/沙箱。
7. **无 SMT/保证等级**：契约只在运行时监控；无证明工件。
8. **无 spatch/内容寻址存储/fmt/holes/LSP/MCP/wasm**；构建工件不可执行。
9. **解析单错误恢复**；类型检查非完整流敏感；分支移动状态不并流。
10. **无字段级移动/借用、区域推断**；线性消费仅靠移动/返回。
11. **整数无位宽/溢出检查**；浮点语义未严格锁定；`ensures` 仅正常返回路径。
12. **无 sandbox**：不要用该 MVP 运行不可信代码；解释器以当前用户权限执行。

## 6 TODO / 与路线图的差距

- **P1 剩余**：真实模块/包命名空间与可见性、SIR、内容寻址存储、spatch、`fmt`、`holes`、BLAKE3、wasm 后端、LSP/MCP、golden 诊断集。
- **P2**：细化/契约 VC、SMT（cvc5/z3）、保证等级、proof artifact、属性 shrink/变异、完整 handler 续延、IFC。
- **P3**：宿主效果与清单/预算/沙箱、`rpc`/`agentd`、跨宿主会话、回放/检查点、完整多 Agent 运行时。
- **长期**：接口/类型类/泛型实例化、字段借用/区域、真实执行器、供应链审计、错误码文档站点。

## 7 扩展指引

- 新语法：`lexer.KEYWORDS` + `parser` 产生式 + AST + checker/interp + 回归测试。
- 新错误码：先加设计注册表（`03-语言规范/07-错误模型.md`）再加实现与 golden 测试。
- 新修复：在 checker 构造 `Fix`（带文件哈希与编辑区间），`sigil fix` 自动校验/应用/复检。
- 新标准库：`stdlib.py` 注册类型/构造子/效果；需要运行时的再补 interp 内建。
- 处理器/会话扩展必须同步静态规则与运行时，避免“检查通过、运行失败”。

## 8 验收记录

| 项目 | 结果 |
|---|---|
| `python -m unittest discover -s tests -t . -v` | **69 tests OK**（Windows 11 / CPython 3.12.10） |
| `sigil check 05-示例` | 0 errors / 0 warnings, 5 modules |
| `sigil test 05-示例` | **9 passed**（01–04 的测试 + property） |
| `sigil run 05-示例/06-MVP-可运行程序.sig` | 返回 12 |
| 构建复现 | 两次 `build` 工件逐字节一致（单模块/全示例） |
| 诊断 Schema | 官方 `diag.schema.json` 校验通过（jsonschema 可用时） |
| 修复闭环 | 效果/能力修复后复检通过；CLI fix 已测 |
| 会话稳定性 | 示例 03 测试重复 12 次通过 |
