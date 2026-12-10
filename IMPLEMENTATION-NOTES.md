# 实现说明：sigilc MVP（P1 子集）

> 配套阅读：[BUILD.md](BUILD.md)（构建/运行/验收）· [README](README.md) · 语言规范：[03-语言规范](03-语言规范/)。
> 本文档记录**实现范围、对设计文档的自行决策、偏差、已知限制与后续 TODO**。

## 1 目标与结论

本轮把设计包中 P1「sigilc MVP」的可执行核心真正落地为 **Python 3.12 零依赖参考实现**：

- 前端：词法 → 递归下降解析（AST）→ 名称解析 → 类型检查 → 效果行/能力门控 → copy/affine/linear 使用检查 → 基础词法借用检查；
- 诊断：稳定错误码 + `sigil.diag/1` JSON（用官方 JSON Schema 做过校验）+ 机器可应用修复 + `sigil fix`（前置哈希、原子写回、复检增量）；
- 执行：参考解释器（契约/细化=运行时监控），示例 01 的 4 个 test + 1 个 property 全通过；新增示例 06 的 `main()` 返回 12；
- CLI：`check / build / run / test / fix / explain / version`，JSONL 事件流与设计文档一致的退出码；
- 测试：57 项 unittest 全通过（Windows 11，Python 3.12.10）。

**没有做**：SMT/形式化证明（P2）、宿主效果处理器（P2/P3）、会话类型与多 Agent 运行时（P3）、接口/方法派发/完整泛型、spatch/内容寻址存储/规范格式化/LSP/MCP（后续 P1 项）。见 §6。

## 2 代码结构

```
sigilc/
  lexer.py        # 词法；注释跳过；字符串/raw/bytes/char；关键字按规范词表
  parser.py       # 递归下降；模块/use/type/resource/capability/effect/fn/test/property/const
  ast.py          # AST 节点（含 Span）
  typesys.py      # 类型、Usage(copy/affine/linear)、兼容性、别名/细化擦除
  stdlib.py       # 最小标准库表面（Result/Option/List、FsErr…、标准效果、内建函数名）
  checker.py      # 名称解析 + 类型/效果/能力/线性/借用 + 契约谓词类型检查 + 修复生成
  diagnostics.py  # SourceFile/Span/Diagnostic/Fix/DiagBag；字节偏移↔字符索引映射
  interp.py       # 参考解释器（契约/细化监控、模式匹配、测试与属性执行）
  hashing.py      # 确定性 JSON 与哈希（BLAKE2b 代替 BLAKE3，见 §4.2）
  cli.py          # CLI、JSONL 事件、构建工件、fix 应用
sigil.py / sigil.cmd / sigil   # 启动器
tests/                         # unittest + 正反例 fixtures
```

## 3 已实现的语义（按验收点）

### 3.1 解析

- 支持示例 01/06 及 fixtures 使用的语法：模块、`use`、记录/变体/别名/资源、`capability`、`effect`（含 `requires/replayable/audited`）、函数（参数、返回、`requires/ensures`、`effects`）、`test/property`、`const`、属性（解析并存档）。
- 表达式：字面量、变量/限定名、调用、记录构造、字段访问、`let/assign`、`if/else`、`match`、块、列表/元组、借用 `&`/`&mut`、一元/二元运算、`is`、`implies`、`|>`（仅单参数普通函数）、空洞 `?`。
- 模式：`_`、字面量、`mut x`、变量/构造子（位置/记录字段）、元组（MVP 仅 `()`）。
- 解析失败产生 `E-PAR-0201`（或 `E-PAR-0202`），停止该文件后续解析（无复杂恢复；见 §5）。

### 3.2 类型检查

- 名义类型（记录/变体/别名/资源）、基础类型、`Cap<K>`、`&T`/`&mut T`、`Result/Option/List`、细化类型（擦除后做基础兼容，监控在运行时）。
- 双向式检查（check/infer）：字面量适配期望类型；构造子（`Ok/Err/Some/None` 与用户构造子）在期望类型已知时推导载荷；`if/match/块` 的合流做基础兼容。
- 无隐式数值转换；整数默认 I64、浮点 F64；`Unit/Bool/Str/Bytes/Char`。
- 排他性检查：变体 `match` 穷尽（含一层嵌套载荷）、记录字段缺失/多余、未知类型/名称（带近似名建议修复）。
- 泛型：类型构造器做元数检查；类型参数擦除为 Unknown；**不做实例化/单态化**。

### 3.3 效果与能力

- 解析并注册用户效果（`requires Cap<K>`、操作签名）。
- 函数调用/直接操作均检查：效果必须在当前函数的 `effects` 行中（或测试上下文允许），否则 `E-EFF-0501` 并生成“在效果行中加入 X”的文本修复（定位到现有 effects 子句或函数体前）。
- 能力门控：效果操作要求对应 `Cap<K>` 在词法作用域；否则 `E-CAP-0601` 并生成“增加能力参数”的文本修复。
- 效果声明 `requires` 必须是 `Cap<K>`；操作参数/返回不允许运行时能力（MVP 未做此检查的完整版）。
- **不执行宿主效果**：解释器遇到效果操作报 `E-EFF-0502`，不会静默 I/O。

### 3.4 资源/所有权（基础）

- Usage 推导：基础/`Str`/`Bytes`/`Box` 等 copy；`&`/`Task`/`Cap`/`Budget`/`Dyn` affine；`Chan`/`Secret`/`linear resource` linear；记录/变体取字段最大值；`Result/Option/List` 按元素。
- 使用检查：
  - 非 copy 值按值使用（传参、返回、赋值右侧）即移动；移动后再用 `E-LIN-0701`。
  - 线性局部/参数在作用域结束未被移动 → `E-LIN-0702`。
  - 线性值作为临时表达式被丢弃 → `E-LIN-0703`。
  - `Cap` 复制（使用已移动的 Cap）由同一套规则拦截（`E-LIN-0701`）。
- 借用：`&`/`&mut` 产生引用类型；`&mut` 要求位置可变；局部借用变量参与冲突检测；借用期间修改被借用位置 → `E-REG-0802`。
- **未实现**：字段级部分移动、跨语句借用逃逸、NLL、借用分裂、区域参数/逃逸分析（仅保留语法/类型结构中的 `@r` 解析）。

### 3.5 契约与细化（运行时监控）

- `requires/ensures`：函数入口/正常返回时求值；`old(e)` 使用入口参数快照；`result` 绑定返回值；失败 → 运行时陷阱 `E-RUN-1603`（测试中记为失败用例）。
- 细化类型：参数、记录字段（构造/赋值）、返回值在运行时检查谓词；失败 `E-RUN-1603`。
- 谓词子集：算术/比较/布尔、字段访问、`is`、`implies`、`old`、函数调用（内建/用户纯函数在运行时可调用）。契约谓词类型检查为 Bool；`old` 仅 `ensures`、`result` 仅 `ensures`（`E-VER-1102`）。
- **没有 SMT/证明义务/保证等级**：设计中的 `verified/proven` 计算未实现；本实现等价于 `verify=monitor`。`admit/assume` 未提供。

### 3.6 执行与测试

- 解释器：严格从左到右；`match` 首个匹配；记录/变体结构值；`&mut` 通过环境单元格实现真实可变引用；深拷贝快照供 `old`。
- 单元测试：`test` 声明；断言失败 → `E-TST-1701`（CLI test 退出 10）。
- 属性测试：确定性种子（`test_id` 哈希；`@seed` 可覆盖）；对参数类型/细化生成候选（rejection sampling，整数来自固定小集合）；失败报 `E-TST-1702` + 种子 + 反例（`repr`）。无 shrink。
- 运行时整数为 Python 任意精度：**没有 I64 溢出陷阱**；除法为向零截断，除零报 `E-RUN-1602`。循环有 1,000,000 次迭代上限模拟燃料（`E-RUN-1605`）。

## 4 对设计文档的自行决策与偏差

### 4.1 解析层面

1. **可选分隔符**：设计包中的示例在 `module/use/type/contracts` 后省略了 `;`，而 EBNF 要求 `;`。为真正跑通示例，解析器接受这些位置省略 `;`；语句/表达式内仍按规则要求 `;`。建议后续统一设计文档与 EBNF。
2. **`core::test` 模块名与关键字 `test` 冲突**：在 `use` 路径段中允许关键字 `test`。
3. **单构造子变体的歧义**：`type X = Name` 解析为类型别名（无法与单构造子变体区分）。示例 06 的 `CounterErr` 因此改为两个构造子；建议语法上要求单构造子变体带前导 `|`。
4. **记录字面量与块歧义**：在 `if/while/for/match` 的头部、`requires/ensures`、`return` 前的表达式中禁止裸记录字面量（与 Rust 类似的限制）。
5. **范围外构造**（session/handle/interface/impl/foreign/comptime/await/scope/spawn/cancel/for）产生 `E-PAR-0201` 并附注计划阶段（P2/P3），不进行部分解析。
6. **路径一致性**：设计规定 `module a::b` 必须对应 `src/a/b.sig`；MVP 放宽（示例不在 src 下）。实现笔记记录此偏差。

### 4.2 哈希与协议

- **BLAKE3 → BLAKE2b-256 替代**：零依赖环境下未实现 BLAKE3；`hashing.py` 用 `hashlib.blake2b(digest_size=32)` 生成 `b3:` 前缀摘要，并在构建工件中标注 `hash_algo = "blake2b-256-mvp"`。这与设计协议**字节不兼容**，仅保证确定性；接入真实 BLAKE3 是 TODO。
- **诊断**：字段、错误码、排序、ID 公式、修复结构按 `sigil.diag/1` 实现，并用官方 Schema 校验通过；但 `file_hash/snippet_hash` 使用上述替代哈希。
- 诊断 `docs.url` 用 `sigil-doc://codes/<code>`；`provenance.tool` 为 `sigilc 0.1.0-mvp`。
- 诊断修复目前只有 `text`（效果行/能力参数/近似名称）；`spatch/manifest` 修复仅存在于协议类型中，不会生成。
- `sigil fix`：dry-run 默认；`--apply` 时校验文件哈希与每段 `expect_snippet_hash`，按区间降序原子写回（同目录临时文件 + `os.replace`），原文件备份到 `.sigil/fix-backup/`；随后复检并报告 `resolved/introduced` 诊断 ID。前置失败退出 5（`E-SPC-1301` 语义）。

### 4.3 构建

- `build` 产出一个确定性 **接口/元数据工件** `sigil.build/1`（模块、声明、签名、def/iface 哈希、诊断计数、`hash_algo`），写入 `.sigil/build/<project_hash>.json`；两次构建逐字节相同。
- `def_hash` = 声明源码片段哈希；`iface_hash` = 简化签名哈希；**不是**设计中的规范 SIR 哈希。未实现 SIR lowering、对象存储、动作缓存、远程缓存。
- 工件不含时间戳/绝对路径；模块按名称排序，声明按（kind,name,hash）排序。

### 4.4 名称与模块

- MVP 使用**单一全局短名命名空间**：多文件一起检查时类型/函数/效果名必须全局唯一；`use` 只校验模块存在（标准模块名单），不做导入可见性/别名绑定。跨模块同名需后续完善。
- 标准库为最小表面：`Result/Option/List`、`FsErr/NetErr/LlmErr/LogLevel/HttpReq/HttpResp/LlmReq/LlmReply/Instant/File/Budget`、标准效果（fs/net/llm/log/time/rand/sysenv/rpc/agent/proc/ffi/abort）及 `assert/assert_eq/len`。仅为检查与类型演示，不代表完整 stdlib。
- 能力种类：`Fs/Net/EnvVars/Log/Llm/Rpc/Proc/Ffi/Orchestrator/Declassify`（检查层面仅名字；claims/清单/Env 注入未实现）。

### 4.5 其它语义选择

- `@derive(...)` 解析后忽略：运行时 `assert_eq` 使用内置结构相等；无派生代码生成。
- 入口：MVP `run` 仅接受无参数 `main()`；返回 I64 时打印值（不映射进程退出码），返回 Unit 打印 `()`。设计中的 `Exit`/Env/清单注入属 P3。
- 退出码：成功 0；检查/构建错误 2；修复失败/拒绝 5；运行时失败 6；用法/路径 7；内部 8；测试失败 10（与设计基本一致；内部错误不使用独立 8 以外码）。
- 测试上下文允许任意标准效果名（避免在 test 中因效果行报错），但仍受能力门控；无宿主处理器时运行会失败。

## 5 已知限制与缺陷（诚实清单）

1. 解析错误不做多错误恢复；每个文件通常只报第一个解析错误。
2. 类型检查是局部/单向的，存在保守/宽松之处：`Unknown` 通配可能掩盖后续错误；`assert_eq` 不做参数类型一致性检查；分支移动状态不做并流分析。
3. 无接口/类型类/方法调用/泛型实例化；示例 02–04（工具调用、会话、回放）超出 MVP，会得到解析/名称错误，不是“静默跳过”。
4. 无字段级移动/借用、无跨函数借用、无区域推断；线性消费只能通过“移动给函数/返回”，没有标准 `dispose`。
5. 运行时整数无位宽/溢出检查；浮点语义未严格锁定；无燃料计量（除循环上限）。
6. `ensures` 只在正常返回时检查；`abort`/陷阱路径不检查（无 abort 运行时）。
7. 属性生成器非常简化：小固定整数池、结构化字段递归；细化谓词 rejection sampling 最多 100 次，失败退回默认值；无 shrink/覆盖统计/mutation。
8. `sigil fix` 一次只应用一个修复；修复后若引入新错误会报告但不自动回滚（备份保留）。
9. `sigil build` 不产出可执行机器码/字节码，`run` 直接解释源码；二者未通过工件衔接。
10. 无 sandbox/能力运行时：**不要用本 MVP 运行不可信代码**。解释器以当前用户权限执行。
11. 诊断修复的定位依赖当前文件哈希；编辑器/Agent 在应用前必须按协议校验。
12. 属性测试/单元测试运行在解释器内，异常（Python 级）未完全隔离；内部错误会以 E-INT-9900/退出 8 报告。

## 6 与设计路线图的差距（TODO）

- **P1 剩余**：SIR 规范化与真实的 def/iface 哈希、内容寻址存储与 GC、`fmt`（规范格式）、golden 诊断测试集、`holes` 命令、spatch 定义级/节点级应用、BLAKE3、wasm32 后端、LSP/MCP 服务。
- **P2**：细化/契约 VC 生成、SMT（cvc5/z3 双轨）、证明工件、保证等级、属性测试 shrink/覆盖率/变异、`handle` 处理器与能力运行时、`Secure`/IFC。
- **P3**：会话类型 + 会话状态机、`rpc`/`agentd`、清单/Env/预算/回放/检查点、跨宿主协议校验。
- **长期**：接口/方法/泛型实例化、借用/区域增强、真实执行器与沙箱、错误码文档站点、供应链审计。

## 7 扩展指引

- 新语法：`lexer.KEYWORDS` 与 `parser` 对应产生式；同步更新失败路径与 `tests/`。
- 新错误码：先加设计注册表（`03-语言规范/07-错误模型.md`）再加实现；保证 golden 测试与 Schema 校验。
- 新修复：在 `checker` 构造 `Fix`（带文件哈希与编辑区间），`sigil fix` 会自动校验/应用/复检。
- 新标准库名称：`stdlib.py` 注册 TypeInfo/CtorInfo/EffectInfo；类型解析与用法推导会自动生效。
- 新运行时语义：`interp.py` 与 `checker` 的类型规则需同时演进，避免“检查通过、运行崩溃”。

## 8 验收记录

| 项目 | 结果 |
|---|---|
| `python -m unittest discover -s tests -t . -v` | **57 tests OK**（Windows 11 / CPython 3.12.10） |
| 示例 01 `check` | 0 errors / 0 warnings |
| 示例 01 `test` | 5/5 通过（4 test + 1 property） |
| 示例 06 `run` | 返回 12 |
| 构建复现 | 两次 `build` 工件逐字节一致 |
| 诊断 Schema | 官方 `diag.schema.json` 校验通过（jsonschema 可用时） |
| 修复闭环 | `bad_effect`/`bad_cap` 修复后复检通过；CLI fix 已测 |
