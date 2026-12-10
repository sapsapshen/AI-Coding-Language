# 语言规范 · 语法（EBNF）

> 规范状态：v0.1 草案。本文档的语法是**封闭**的：v1 不提供用户自定义宏，因此不存在"语法在编译期被扩展"的情况（P1）。
> 记号约定见 [词法与记号](01-词法与记号.md)。语义约束（EBNF 无法表达的部分）见 §4 与 [类型系统](03-类型系统.md)。

## 1 记法

采用 ISO/IEC 14977 风格的 EBNF，并作如下简化约定：

- `= ` 定义；`|` 选择；`{ X }` 重复 0 次或多次；`[ X ]` 可选；`( X )` 分组；`"..."` 终结符；`ident` 等小写名称为非终结符引用。
- `,` 表示连接。为可读性，本文档在连接处省略逗号，按"并置即连接"理解。
- 注释 `(* ... *)` 不属于语法。
- 终结符匹配遵循 [词法](01-词法与记号.md) 的最长匹配；关键字以 `KW:` 前缀标注（强调它们是保留记号而非标识符文本）。

## 2 顶层结构

```ebnf
program        = { attribute } module_decl { use_decl } { top_decl } EOF ;

module_decl    = KW:module mod_path ";" ;
mod_path       = ident { "::" ident } ;

use_decl       = KW:use use_path [ KW:as ident ] ";" ;
use_path       = mod_path [ "::" "{" ident_list "}" ] ;
ident_list     = ident { "," ident } [ "," ] ;

top_decl       = { attribute } visibility decl ;
visibility     = [ KW:public ] ;
attribute      = "@" ident [ "(" [ attr_args ] ")" ] ;
attr_args      = attr_arg { "," attr_arg } [ "," ] ;
attr_arg       = [ ident ":" ] expr ;

decl           = type_decl | resource_decl | capability_decl | effect_decl
               | fn_decl | interface_decl | impl_decl
               | test_decl | property_decl | const_decl
               | foreign_decl | comptime_decl ;
```

说明：

- 一个文件恰好一个模块；`module` 声明必须位于第一个非注释记号（其前可有模块级属性，如 `@ffi`）。
- `public` 是唯一的可见性修饰符；默认私有。`impl` 内的方法继承接口的可见性。
- 属性名是受限词表（见 §3.12）；未知属性报 `E-PAR-0203`。

## 3 声明

### 3.1 类型与资源

```ebnf
type_decl      = KW:type ident [ type_params ] "=" type_body ";" ;
type_body      = record_body | variant_body | type_expr ;

record_body    = "{" [ field_defs ] "}" ;
field_defs     = field_def { "," field_def } [ "," ] ;
field_def      = ident ":" type_expr ;

variant_body   = [ "|" ] variant { "|" variant } ;
variant        = ident [ "(" [ type_list ] ")" | "{" [ field_defs ] "}" ] ;
type_list      = type_expr { "," type_expr } ;

resource_decl  = [ KW:linear ] KW:resource ident [ type_params ] "=" record_body ";" ;

capability_decl = KW:capability ident "{" [ field_defs ] "}" ";" ;
```

- `type` 声明引入名义类型：记录（`{ ... }`）、变体（`A | B(T)`）或别名/函数/细化类型。
- `resource` 声明仿射类型（至多消费一次）；`linear resource` 声明线性类型（恰好消费一次）。字段定义同时描述**声明**（claims）/资源载荷的结构。
- `capability` 声明能力种类及其声明（claims）字段；能力值的类型写作 `Cap<Kind>`。

### 3.2 效果

```ebnf
effect_decl    = KW:effect ident [ ":" effect_attrib { "," effect_attrib } ]
                 "{" { effect_op } "}" ";" ;
effect_attrib  = KW:requires type_expr
               | KW:replayable
               | KW:audited ;
effect_op      = KW:op ident [ type_params ] "(" [ param_list ] ")" "->" type_expr ";" ;
```

- `requires` 可重复出现（多个能力种类都必须就绪）；`replayable` 表示该效果的所有操作**必须**被转录并可在回放中重放；`audited` 表示每次操作额外写入审计日志。
- 效果名在包内唯一；跨包引用使用 `qual_ident`（§3.13 中的 `path_ref`）。

### 3.3 函数

```ebnf
fn_decl        = KW:fn ident [ type_params ] "(" [ param_list ] ")"
                 [ "->" type_expr ] { contract_clause } [ effects_clause ] block ;

param_list     = param { "," param } [ "," ] ;
param          = ident ":" type_expr ;

type_params    = "<" type_param { "," type_param } [ "," ] ">" ;
type_param     = ident [ ":" type_bound ] ;
type_bound     = path_ref [ "<" type_list ">" ] | KW:row | KW:region ;

contract_clause = ( KW:requires | KW:ensures ) expr ";" ;

effects_clause = KW:effects "{" [ effect_items ] [ "|" ident ] "}" ;
effect_items   = path_ref { "," path_ref } ;

path_ref       = ident { "::" ident } ;
```

- 子句顺序固定为：参数 → 返回类型 → 全部 `requires` → 全部 `ensures` → `effects` → 函数体。`requires`/`ensures` 可出现多次（合取语义，见示例中的两条 `ensures`）。违反顺序报 `E-PAR-0201` 并附重排修复。
- 无 `->` 视为返回 `Unit`。
- 省略 `effects` 等价于 `effects { }`（纯函数）。
- `effect_items` 中的 `path_ref` 解析为效果声明；`| ρ` 是效果行残差变量（效果多态，见 [效果系统](05-效果系统.md) §3）。

### 3.4 接口与实现

```ebnf
interface_decl = KW:interface ident [ type_params ] "{" { fn_sig } "}" ;
fn_sig         = KW:fn ident [ type_params ] "(" [ param_list ] ")"
                 [ "->" type_expr ] { contract_clause } [ effects_clause ] ";" ;

impl_decl      = KW:impl type_expr "{" { impl_fn } "}" ;
impl_fn        = { attribute } KW:fn ident [ type_params ] "(" [ param_list ] ")"
                 [ "->" type_expr ] { contract_clause } [ effects_clause ] block ;
```

- `impl` 后的 `type_expr` 必须是接口应用（如 `Show<User>`）；接口实例的**唯一性**与孤儿规则见 [类型系统](03-类型系统.md) §6。
- 接口方法可以有默认实现（`fn_sig` 后接 `block` 的形式在 v1 不支持；默认实现放到标准库组合子中，保持语法简单）。

### 3.5 测试与属性

```ebnf
test_decl      = KW:test str_lit block ;
property_decl  = KW:property str_lit "(" [ param_list ] ")" block ;
```

- 可前置属性：`@seed(int_lit)` 固定随机种子；`@tags(str_lit, ...)` 选择器；`@timeout(int_lit)` 毫秒上限。
- 测试标识 `test_id = B3(module_path || name || param_types)`，种子默认由 `test_id` 派生（见 [验证框架](../04-Agent原生特性/08-验证框架.md) §5）。

### 3.6 常量

```ebnf
const_decl     = KW:const ident ":" type_expr "=" expr ";" ;
```

常量表达式必须可在编译期纯求值（允许 comptime 调用；不允许效果、不允许空洞）。

### 3.7 外部函数

```ebnf
foreign_decl   = KW:foreign str_lit "{" { foreign_fn } "}" ";" ;
foreign_fn     = KW:fn ident "(" [ param_list ] ")" "->" type_expr ";" ;
```

- 外部函数只能出现在标记 `@ffi` 的模块中（模块级属性），且运行时必须持有 `Cap<Ffi>`；策略通常禁止发布物包含 foreign（P3、P6）。指针类型 `Ptr<T>` 是不透明句柄，仅在 foreign 边界与显式包装 API 中使用。

### 3.8 编译期函数

```ebnf
comptime_decl  = KW:comptime KW:fn ident [ type_params ] "(" [ param_list ] ")"
                 [ "->" type_expr ] block ;
```

- `comptime fn` 必须纯、总（结构递归检查）、燃料受限；可在类型/常量/派生展开中调用。生成物携带 `generated_by` 来源（见 [规范形式](../04-Agent原生特性/02-规范形式与稳定AST-IR.md) §6）。

### 3.9 类型表达式

```ebnf
type_expr      = KW:fn "(" [ type_list ] ")" [ "->" type_expr ] [ effects_clause ]
               | "&" [ KW:mut ] type_expr [ "@" ident ]
               | refinement
               | tuple_type
               | session_type
               | KW:dual "(" path_ref ")"
               | type_app
               | "(" type_expr ")"
               | hole ;

type_app       = path_ref [ "<" type_list ">" ] ;
tuple_type     = "(" type_expr "," type_list ")" ;
refinement     = "{" ident ":" type_expr "|" expr "}" ;
hole           = "?" [ ident ] ;
```

歧义消解（对实现者是强制的）：

- `type` 别名的右端起首为 `{` 时，按 `record_body` 解析（记录）；细化类型只能出现在**非声明右端**的类型位置（字段、参数、返回、泛型实参、`&` 之后等）。这一限制避免了 `{` 的归约歧义，又保留了 `type Pos = { v: I64 | v > 0 };` 的写法——解析器在 `type Name =` 之后先尝试记录，若在第一个字段后遇到 `|` 则回退为细化类型（LL(2) 可判定）。
- `&T@r`：`@r` 是区域标注，`r` 必须是当前泛型中的区域变量。
- `session` 只能出现在类型位置（含别名右端、`Chan<...>` 实参）；会话类型**不允许**作为运行时值类型直接出现——运行时的会话句柄是 `Chan<S>`（线性）。

### 3.10 会话类型

```ebnf
session_type   = KW:session "{" [ session_steps ] "}" ;
session_steps  = session_step { ";" session_step } [ ";" ] ;
session_step   = KW:send type_expr
               | KW:recv type_expr
               | KW:choose "{" choice_branches "}"
               | KW:offer "{" choice_branches "}"
               | KW:end
               | path_ref ;
choice_branches = choice_branch { "," choice_branch } [ "," ] ;
choice_branch  = ident [ "(" [ type_list ] ")" ] ":" session_steps ;
```

- 递归通过 `path_ref` 引用具名会话类型（别名）表达；`dual(P)` 计算对偶。
- 最后一个 `session_step` 是 `end` 或递归引用；`end` 之后的步骤报 `E-PAR-0201`。
- `choose` 与 `offer` 必须成对出现在通信双方的对偶类型中（对偶性由检查器验证，见 [编排原语](../04-Agent原生特性/07-Agent编排原语.md) §4）。

### 3.11 模式与表达式

```ebnf
pattern        = "_"
               | literal
               | KW:mut ident
               | ident
               | path_ref [ "(" [ pattern_list ] ")" | "{" [ pattern_fields ] "}" ]
               | "(" [ pattern_list ] ")" ;
pattern_list   = pattern { "," pattern } [ "," ] ;
pattern_fields = pattern_field { "," pattern_field } [ "," ] ;
pattern_field  = ident [ ":" pattern ] ;

expr           = implies_expr ;
implies_expr   = pipe_expr [ KW:implies implies_expr ] ;
pipe_expr      = or_expr { "|>" or_expr } ;
or_expr        = and_expr { "||" and_expr } ;
and_expr       = eq_expr { "&&" eq_expr } ;
eq_expr        = cmp_expr { ( "==" | "!=" ) cmp_expr } ;
cmp_expr       = add_expr { ( "<" | "<=" | ">" | ">=" ) add_expr
                          | KW:is pattern } ;
add_expr       = mul_expr { ( "+" | "-" ) mul_expr } ;
mul_expr       = unary { ( "*" | "/" | "%" ) unary } ;
unary          = ( "!" | "-" ) unary | "&" [ KW:mut ] unary | postfix ;

postfix        = primary { "." ident
                         | "::<" type_list ">"
                         | "(" [ arg_list ] ")" } ;
arg_list       = expr { "," expr } [ "," ] ;

primary        = literal
               | path_ref
               | record_expr
               | list_expr
               | "(" [ expr ] ")"
               | "(" expr "," [ arg_list ] ")"
               | block
               | if_expr
               | match_expr
               | handle_expr
               | scope_expr
               | KW:spawn expr
               | KW:await "(" expr ")"
               | KW:cancel "(" expr ")"
               | hole ;

record_expr    = path_ref "{" [ field_inits ] "}" ;
field_inits    = field_init { "," field_init } [ "," ] ;
field_init     = ident [ ":" expr ] ;

list_expr      = "[" [ expr { "," expr } [ "," ] ] "]" ;

literal        = int_lit | float_lit | str_lit | raw_str | bytes_lit
               | char_lit | KW:true | KW:false ;

block          = "{" { statement } [ expr ] "}" ;
statement      = let_stmt | assign_stmt | while_stmt | for_stmt
               | return_stmt | expr_stmt ;
let_stmt       = KW:let [ KW:mut ] pattern [ ":" type_expr ] "=" expr ";" ;
assign_stmt    = place "=" expr ";" ;
place          = path_ref { "." ident } ;
while_stmt     = KW:while expr [ KW:invariant expr ] block ;
for_stmt       = KW:for pattern KW:in expr block ;
return_stmt    = KW:return [ expr ] ";" ;
expr_stmt      = expr ";" ;

if_expr        = KW:if expr block [ KW:else ( if_expr | block ) ] ;
match_expr     = KW:match expr "{" { match_arm } "}" ;
match_arm      = pattern [ KW:if expr ] "=>" expr [ "," ] ;

handle_expr    = KW:handle expr KW:with "{"
                   KW:return ident "=>" expr ","
                   { handler_clause "," }
                 "}" ;
handler_clause = path_ref "." ident "(" [ handler_params ] ")" "=>" expr ;
handler_params = ident { "," ident } ;
```

要点：

- `;` 是语句终结符；块内最后一个表达式**不带** `;`，其值即块值。
- `let` 默认不可变；`let mut` 引入可变局部绑定。无 `++/--`、无用户运算符。
- `for` 依赖 `Iter` 接口（`next` 返回 `Option<T>`）；`while` 是唯一的基本循环。
- `resume` 在处理器子句中**不是**关键字，而是被约定的绑定名：检查器要求最后一个参数名为 `resume`，类型为操作结果类型的函数（仿射使用一次，见 [效果系统](05-效果系统.md) §4）。
- `spawn expr` 返回 `Task<T>`；`scope_expr = "scope" block`（见 §3.11 末）。
- `choose(ch, Label(payload))`、`send(ch, v)` 等是普通函数调用语法；其特殊性由类型系统（`Chan<S>`）裁决。

补充产生式（上文 `scope_expr`）：

```ebnf
scope_expr     = KW:scope block ;
```

### 3.12 属性词表（v1）

| 属性 | 应用于 | 含义 |
|---|---|---|
| `@derive(Encodable, Eq, Ord, Show)` | type | 生成对应接口实现（comptime 生成，带来源标记） |
| `@portable` | type | 允许值进入检查点/快照，要求全部字段 `Encodable` 且无能力/引用 |
| `@total` | fn | 声明终止性检查（结构递归/度量） |
| `@ghost` | fn | 规格专用函数；只能在契约/细化谓词中调用，必须纯且 `@total` |
| `@intent(...)` | 任意顶层声明 | 结构化意图注解（见 [来源记录与审计](../04-Agent原生特性/05-来源记录与审计.md) §4） |
| `@deprecated(reason?, fix?)` | 任意顶层声明 | 弃用标记；`fix` 可为 `spatch` 片段 |
| `@ffi` | 模块（文件首行属性） | 标记包含 foreign 声明的模块 |
| `@seed(n)` / `@tags(...)` / `@timeout(ms)` | test/property | 测试控制 |
| `@complexity(expr)` | fn | 复杂度契约（尽力而为检查，见路线图） |
| `@trusted` | type/fn | 声明该定义允许 `admit/assume`（策略默认禁止） |

未知属性、属性作用于错误目标、参数个数/类型不符 → `E-PAR-0203`。

### 3.13 词法非终结符引用

`ident`、`literal` 各子类、`int_lit`、`float_lit`、`str_lit`、`raw_str`、`bytes_lit`、`char_lit` 的定义见 [词法与记号](01-词法与记号.md) §2–§4。

## 4 EBNF 之外的静态约束

以下规则由检查器而非解析器强制，按错误码列出（完整注册表见 [错误模型](07-错误模型.md)）：

1. **模块路径一致性**：`module a::b` 必须对应 `src/a/b.sig`（`E-MOD-0901`）。
2. **契约谓词纯净性**：`requires/ensures` 与细化谓词只能使用规格子集（纯表达式、`@ghost` 函数、`old`/`result` 仅限 `ensures`）；越界报 `E-VER-1102`（不是语法错误）。
3. **会话对偶性**：`send/recv`、`choose/offer` 在两端必须对偶；`end` 必须收尾（§3.10）。
4. **处理器子句**：`path_ref.op` 必须属于被 `handle` 的效果集合；`resume` 只能出现一次且必须被使用（否则 `E-EFF-0504`）。
5. **空洞**：`?`/`?name` 可出现在任意类型/表达式位置；空洞在目标位置上的期望类型由检查器计算（`E-TYP-0450`，或在 `--allow-holes` 下产出空洞报告）。
6. **属性目标**：见 §3.12。
7. **可见性**：私有定义只能在定义模块内被引用（`E-NAM-0303`）。
8. **保留字**：见 [词法](01-词法与记号.md) §3.2。
9. **泛型参数种类**：`row`/`region` 是仅有的内建参数种类；其余为接口约束（`E-TYP-0408`）。
10. **`linear resource` 的 `dispose`**：每个线性资源类型必须在同模块提供 `fn consume(...)` 或接口 `Dispose<T>` 实现（`E-LIN-0702` 在无消费路径时触发）。

## 5 完整示例（语法形态的锚点）

```sigil
module examples::demo

use core::prelude
use core::result::{Result, Ok, Err, Option, Some, None}

/// 一个带细化的账户。
public type Account = { id: U64, balance: I64 }

public type BankErr = NoFunds | Overflow

@intent(summary: "演示契约与细化类型", model: "none")
public fn withdraw(acct: &mut Account, amt: {v: I64 | v > 0}) -> Result<Unit, BankErr>
  requires amt <= acct.balance
  ensures result is Ok(_) implies acct.balance == old(acct.balance) - amt
{
  acct.balance = acct.balance - amt;
  Ok(())
}

test "取款成功" {
  let mut a = Account { id: 1, balance: 100 };
  let r = withdraw(&mut a, 40);
  assert_eq(r, Ok(()));
  assert_eq(a.balance, 60);
}
```

（`assert_eq` 与 `implies` 均为标准库/规格语言的一部分；见 [验证框架](../04-Agent原生特性/08-验证框架.md)。）

## 6 语法演进与稳定性

- 语法随 **edition** 演进（首个 edition 为 `2027`）。同一 edition 内**不得**引入新的关键字或改变产生式优先级；可以增加属性与保留字使用面。
- 新增语法必须在下一 edition 引入，并通过 `sigilc --edition` 兼容旧代码；旧 edition 的解析结果保持逐字节稳定（P10、T-Build）。
- 发布物附带本文档的机器可读版本（`sigil.grammar/1`，EBNF 的 JSON 编码），供外部工具生成解析器与模糊测试语料。

## 相关文档

- [词法与记号](01-词法与记号.md) · [类型系统](03-类型系统.md) · [动态语义](04-动态语义与执行模型.md)
- [效果系统](05-效果系统.md) · [资源、所有权与内存](06-资源-所有权-内存.md)
- [Agent 编排原语](../04-Agent原生特性/07-Agent编排原语.md)（会话类型的使用侧）
- [规范形式与稳定 AST/IR](../04-Agent原生特性/02-规范形式与稳定AST-IR.md)
