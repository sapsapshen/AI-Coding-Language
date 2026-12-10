# Agent 原生特性 · 规范形式与稳定 AST/IR

> 定位：所有机器消费的工件都必须有**唯一确定的序列化**（P1）。这是诊断、补丁、缓存、审计能够互操作的地基。
> 相关：[模块与包](../03-语言规范/08-模块与包系统.md) §2 · [补丁协议](../06-工具链与协议/03-补丁协议.md) · [诊断协议](../06-工具链与协议/02-诊断协议.md)

## 1 工件层次

```
源码字节 ──source_hash──▶ 规范 AST ──ast_hash──▶ 类型化 SIR ──def_hash──▶ 定义图 ──project_root──▶ 构建产物
   │                          │                       │
   │                          └── doc_hash（文档模型）  └── iface_hash（公开接口）
   └── 规范格式化器保证：同一 AST ⇔ 唯一源码形态
```

| 工件 | Schema/算法 | 是否进入语义哈希 |
|---|---|---|
| 源码 | 规范格式（§2） | 否（source_hash 仅用于锚定） |
| AST | `sigil.ast/1` | `ast_hash`（格式不敏感） |
| 文档 | `sigil.doc/1` | `doc_hash`（独立） |
| SIR | `sigil.sir/1` | **是**（`def_hash`） |
| 接口 | `sigil.iface/1`（嵌入于 SIR） | `iface_hash` |
| 值编码 | SCE（§5） | 用于转录/快照/测试的确定性 |

## 2 规范格式化（`sigil fmt`）

### 2.1 契约

1. **全函数**：任何可解析程序都有唯一输出；
2. **幂等**：`fmt(fmt(x)) = fmt(x)`；
3. **保语义**：`parse(fmt(x)) ≡ parse(x)`（AST 同构；注释按附着规则保留）；
4. **确定性**：与平台、区域设置、并行度无关；
5. **可检查**：`sigil fmt --check` 以退出码表示差异，不写文件。

### 2.2 规则摘要（v1）

| 项目 | 规则 |
|---|---|
| 缩进 | 2 空格/级；禁止 TAB |
| 行宽 | 100 列（超宽处按"逗号优先换行"策略） |
| 换行 | LF；文件末尾单换行 |
| 语句 | 每条语句一行；块首尾花括号独立成行（`K&R` 风格的括号不采用） |
| 导入 | 按（包别名, 模块路径）字典序；组间空行 |
| 空行 | 顶层声明之间 1 空行；逻辑段落至多 1 空行；连续空行折叠 |
| 运算符空格 | 二元运算两侧一空格；一元无；`::`/`.` 无 |
| 逗号 | 多行结构尾随逗号；单行无尾随逗号 |
| 注释 | 行注释保持行尾 1 空格；文档注释原样内容（仅去行尾空白） |
| 数字 | 保持字面量原文表示（十六进制不转十进制；下划线位置规范化） |

- 格式化**不**重命名、不排序声明、不改变语义属性顺序（属性按源码顺序打印，稳定）。
- 注释附着：前导注释附着到下一个声明/字段；同行注释附着到本行；孤立注释随最近前导声明；无法附着时置顶于块首（规则在工具文档中逐条固定，golden 测试覆盖）。

### 2.3 为什么"唯一格式"对 Agent 重要

- 生成与重写的 diff 噪声趋近于零：语义未变 → 字节未变（P1 的直接收益）；
- 补丁前置哈希稳定：不存在"重新格式化导致补丁全部失效"；
- 训练/生成分布收敛：模型只需要学一种排版。

## 3 AST：`sigil.ast/1`

### 3.1 结构

- 节点 = `{ "kind": "FnDecl", "id": <结构路径哈希>, "fields": {…}, "children": {…} }`。
- 所有节点 kind 是稳定枚举（见 `sigil.grammar/1`）；未知 kind 的消费者必须拒绝而非猜测。
- 字段顺序：按规范 JSON 规则（键字典序）；数组顺序即源码顺序（对语义有影响的结构不排序）。
- `span` 字段存在但**不进入 ast_hash**；`doc` 指向 `sigil.doc/1`。

### 3.2 规范 JSON 规则（所有协议共用）

- UTF-8；字符串 NFC；键按 Unicode 码点排序；无重复键；
- 只允许整数（协议中**禁止**浮点；数值以十进制字符串表示超界值）；
- 最小转义（`"`、`\`、控制字符）；其余原样；
- 数组保持语义顺序；映射/集合类结构必须显式排序（规则由字段定义给出）；
- 无尾部空白；文件末尾单换行；哈希计算对上述字节进行（B3）。

### 3.3 `ast_hash` 与结构路径

```
ast_hash = B3("sigil.ast/1\n" || canonical_json(ast_without_spans_and_docs))
```

- `ast_hash` 对格式与注释不敏感，对名称敏感（名称是语法的一部分）；因此"重命名"改变 `ast_hash` 但**不改变** `def_hash`（§4.3）。
- 结构路径：从定义根出发的子索引序列（`[2, 0, 1]`），用于补丁的节点级定位；路径仅在**该定义的当前 def_hash** 内有意义（前置条件保证）。

### 3.4 文档模型 `sigil.doc/1`

```json
{
  "schema": "sigil.doc/1",
  "definition": "b3:defhash…",
  "interface": "b3:ifacehash-at-extraction…",
  "summary": "从账户取出金额。",
  "tags": { "param": {"amt": "必须为正…"}, "throws": ["E-RUN-1603"] },
  "examples": [ { "lang": "sigil", "code": "…", "doctest": true } ],
  "see": ["examples::bank::deposit"]
}
```

- 提取时记录当时的 `iface_hash`；当接口变化而文档未更新 → `W-DOC-2051`（文档漂移）。
- doctest 示例在 `sigil test --doc` 中执行；失败 `W-DOC-2052`。
- 文档模型是**检索语料**：`sigil doc --json` 输出全项目文档集，Agent 可直接索引（token 效率见 §7）。

## 4 SIR：`sigil.sir/1`

### 4.1 设计

SIR 是类型检查后的显式中间表示：SSA 值 + 基本块 + 显式效果操作 + 显式资源操作。它是 `def_hash` 的输入，因此必须**无歧义、无实现自由度**。

- 值：`%0: T`、`%1: U`……按定义顺序确定编号；
- 块：`b0(%param: T):`，以确定的 AST 遍历顺序创建；
- 指令：纯操作 + 效果操作（`perform`）+ 资源操作（`move`/`borrow`/`consume`）+ 并发操作（`spawn`/`await`/`send`/`recv`/`choose`/`offer`/`close`）；
- 终结符：`return v`、`br b`、`cond_br c b1 b2`、`abort e`、`trap(code)`；
- 处理器：`handle h { body }` 作为结构化指令，`h` 为处理器定义（函数或内联块）的哈希；
- 每个效果操作显式标注 `(effect_def_hash, op_name)`，调用目标显式标注目标 `def_hash` 或内建 intrinsic 名。

### 4.2 指令表（v1）

| 指令 | 说明 |
|---|---|
| `const c` | 常量（数值、字符串、单元） |
| `call f(args…)` | 调用（`f` 为目标 def_hash 或 intrinsic） |
| `alloc region T` / `load p` / `store p v` | 区域分配与引用访问 |
| `borrow p shared|unique` | 借用创建（生命周期在检查期已消解） |
| `move v` / `consume v` | 所有权移动/线性消费（审计可见） |
| `make_record R(f: v…)` / `make_variant C(v\|ε)` | 构造 |
| `project v f` | 字段投影 |
| `match v [C_i → b_i]` | 模式分派（穷尽性已检查） |
| `refine_check T p v` | 残余细化监控（若存在） |
| `perform E.op(args…)` | 效果操作 |
| `handle handler_hash { b }` / `resume v` | 处理器与恢复 |
| `spawn closure` / `await t` / `cancel t` | 并发 |
| `send/recv/choose/offer/close` | 会话操作 |
| `trap E-RUN-…` | 显式陷阱点（数值/边界检查插入点） |

### 4.3 确定性规则

- 指令顺序 = AST 求值顺序（[动态语义](../03-语言规范/04-动态语义与执行模型.md) §2.3），不做任何依赖优化的重排；
- SSA 编号、块顺序、常量池排序全部确定；
- 类型打印使用规范形式（限定名 + 泛型实参排序）；
- 同一源码在任意平台 lower 出逐字节相同的 SIR（T-Build）。

### 4.4 示例

```sir
def b3:9f2c… : fn(&mut Account, {v: I64 | v > 0}) -> Result<Unit, BankErr> effects {}
  b0(%acct: &mut Account, %amt: {v: I64|v>0}):
    %0 = load %acct.balance
    %1 = refine_check I64 {v: I64| v <= %0} %amt
    %2 = sub %0 %1
    store %acct.balance %2
    %3 = make_variant Ok(())
    return %3
```

- `refine_check` 的存在与验证策略有关：`verify=strict` 且义务被证明时，该指令不出现（或标记为 `proved`），这会改变 `def_hash`——**验证策略参与语义哈希**的设计是有意的：不同保证等级的定义在语义上本就不同（P3）。规范要求清单声明验证策略，构建可复现。

## 5 值的规范编码（SCE）

用于转录、检查点、测试快照、消息（[资源与内存](../03-语言规范/06-资源-所有权-内存.md) §7.2）。

- 编码格式：确定性 CBOR 子集（`sigil.sce/1`）：
  - 确定长度编码；最短整数编码；映射键按编码字节排序；
  - 文本 NFC；只允许 UTF-8 文本、字节串、整数（含负数）、数组、映射、布尔、null（仅 `None`）；
  - **禁止浮点**（`F32/F64` 不实现 `Encodable`，见 [类型系统](../03-语言规范/03-类型系统.md) §2.4）；
  - 禁止标签、禁止不定长、禁止重复键。
- 模式哈希：

```
schema_hash = B3("sigil.schema/1\n" || canonical_sir(type_definition_without_name))
```

编码值必须携带（或由上下文确定）`schema_hash`；解码时校验，防止"用错模式解码"。

- 编码/解码是纯函数（无效果）；`decode<T>` 返回 `Result<T, DecodeErr>`，错误包含偏移与 schema 信息。

## 6 生成代码与派生

- `@derive(Encodable)` 等属性由 comptime 展开为**独立定义**（如 `impl Encodable for User`），携带：

```json
{ "generated_by": { "generator": "b3:derive-encodable…", "input": "b3:type-def…", "toolchain": "b3:…" } }
```

- 生成物参与 `def_hash`（元数据进入哈希）；因此"生成器版本变化 → 生成物哈希变化"是可见且可审计的（`W-GEN-1851` 检查生成物与当前生成器输入一致）。
- `comptime` 函数输出同样带 `generated_by`；构建时校验可复现（相同输入 → 相同输出），否则 `E-BLD-1201`。
- v1 **没有**用户宏/语法扩展（[前沿评估](../02-前沿概念与技术评估.md) §2.4）；语法是封闭的（[EBNF](../03-语言规范/02-语法-EBNF.md) §1）。

## 7 面向 Agent 的查询与 token 效率

- `sigil query`（[CLI 架构](../06-工具链与协议/01-CLI与编译器架构.md) §4）支持按 **def_hash** 或名称取：
  - 定义源码（规范格式）、SIR、接口、效果行、契约、文档、引用列表；
  - 只返回所请求字段（`--fields=iface,effects`），避免整文件读取。
- `sigil doc --json` 输出 `sigil.doc/1` 集合，可增量索引；文档锚点是稳定字符串（`def_hash#section`）。
- `sigil graph --json` 输出定义图的邻接表（按哈希排序），Agent 可做影响分析与并行任务划分。

## 8 版本与演进

- 所有 Schema 的演进规则：**只加不改**；新增字段必须可选；消费者必须忽略未知字段；删除/重命名字段 = 新 Schema 版本（`/2`）。
- `sigil.grammar/1`：EBNF 的机器可读编码，随工具链发布；语法变化只在 edition 边界发生。
- 哈希算法/规范化规则的变化视为**工具链不兼容变更**：必须双版本共存期 + 迁移工具（重新计算并审计旧工件）。

## 9 实现要点（非规范）

- 规范化 JSON/CBOR 与哈希计算必须只有一个实现（共享 crate），禁止"打印一套、哈希另一套"。
- AST→SIR 的 lower 必须确定性：无 HashMap 迭代；所有映射按显式键排序。
- 基准目标：100 万行项目、10 万定义的 `sigil doc --json` < 2 s；单定义查询 < 20 ms（增量热态）。

## 相关文档

- [模块与包系统](../03-语言规范/08-模块与包系统.md) · [确定性编译](03-确定性编译与可复现构建.md)
- [语义差异与补丁](04-语义差异与补丁.md) · [诊断协议](../06-工具链与协议/02-诊断协议.md)
- [补丁协议](../06-工具链与协议/03-补丁协议.md) · [CLI 架构](../06-工具链与协议/01-CLI与编译器架构.md)
