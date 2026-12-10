# 示例导读

本目录的 `.sig` 程序是**设计示例**：它们与 [语法 EBNF](../03-语言规范/02-语法-EBNF.md) 和 [类型系统](../03-语言规范/03-类型系统.md) 保持一致，用于验证设计的具体性——每一行都能对应到规范中的规则。编译器尚未实现，命令仅作示意。

## 示例一览

| 文件 | 场景 | 演示的特性 | 关联文档 |
|---|---|---|---|
| [01-可验证的账户操作.sig](01-可验证的账户操作.sig) | 银行业务核心逻辑 | 细化类型、契约、SMT 证明义务、属性测试 | [类型系统](../03-语言规范/03-类型系统.md) §4；[验证框架](../04-Agent原生特性/08-验证框架.md) |
| [02-能力沙箱工具调用.sig](02-能力沙箱工具调用.sig) | 具备工具权限的 Agent | 能力/效果/清单、`restrict` 衰减、mock 处理器、结构化错误 | [效果系统](../03-语言规范/05-效果系统.md)；[能力安全](../04-Agent原生特性/06-能力安全与沙箱.md) |
| [03-多Agent会话协议.sig](03-多Agent会话协议.sig) | 规划者—工作者协作 | 会话类型、对偶、递归协议、结构化并发、跨宿主 rpc | [编排原语](../04-Agent原生特性/07-Agent编排原语.md) |
| [04-可回放的数据管道.sig](04-可回放的数据管道.sig) | 夜间摘要任务 | replayable 效果、确定性回放、注入式随机、预算 | [动态语义](../03-语言规范/04-动态语义与执行模型.md) §6–7 |
| [05-语义补丁演练.md](05-语义补丁演练.md) | 两个 Agent 并行修改 | 语义 diff、spatch、定义级合并、合并义务 | [语义补丁](../04-Agent原生特性/04-语义差异与补丁.md) |
| [06-MVP-可运行程序.sig](06-MVP-可运行程序.sig) | **编译器 MVP 的可执行示例** | 细化类型、契约运行时监控、&mut、match、`main` | [BUILD](../BUILD.md) · [实现说明](../IMPLEMENTATION-NOTES.md) |

## 阅读顺序建议

1. 先看 01：理解"类型 + 契约 + 验证"的表达方式；
2. 再看 02：理解"代码如何请求世界"（能力 + 效果）；
3. 然后 03：理解"Agent 之间如何约定协议"；
4. 最后 04 与 05：理解"运行与变更如何被复现和审计"。

## 设计示意命令

```bash
# 检查（输出 sigil.event/1 JSONL，内嵌结构化诊断）
sigil check 05-示例/01-可验证的账户操作.sig --json

# 验证（SMT 证明义务；strict 模式）
sigil verify 05-示例/01-可验证的账户操作.sig --policy=strict --json

# 测试（含属性测试；确定性种子）
sigil test 05-示例/04-可回放的数据管道.sig --json

# 运行（需清单；示例 04 演示 record/replay）
sigil run examples::nightly --manifest 05-示例/nightly.manifest.json \
  --record=trace.jsonl
sigil run examples::nightly --manifest 05-示例/nightly.manifest.json \
  --replay=trace.jsonl --strict-det
```

## 一个"预期诊断"的例子

把示例 02 的签名 `effects {fs, llm, net}` 改成 `effects {fs, llm}`，会得到类似下面的诊断（完整 Schema 见 [诊断协议](../06-工具链与协议/02-诊断协议.md)）：

```json
{
  "schema": "sigil.diag/1",
  "code": "E-EFF-0501",
  "severity": "error",
  "phase": "check",
  "message": "效果未声明：函数体执行了 net.request，但签名效果行为 { fs, llm }",
  "primary": { "file": "05-示例/02-能力沙箱工具调用.sig", "file_hash": "b3:…",
               "range": { "start": 0, "end": 0 }, "snippet_hash": "b3:…" },
  "expected": { "kind": "effect-row", "contains": ["net"] },
  "actual": { "kind": "effect-row", "contains": ["fs", "llm"] },
  "fixes": [ { "id": "fix-1", "title": "在签名的效果行中加入 net", "kind": "text",
               "confidence": "high", "safety": "type-directed" } ]
}
```

- 本导读中的偏移为占位（示例文本会变化）；真实诊断总是携带可校验的 `file_hash` 与 `snippet_hash`。
- Agent 修复循环见 [结构化诊断与自动修复](../04-Agent原生特性/01-结构化诊断与自动修复.md) §5。

## 编译器 MVP 的示例支持状态

当前 `sigilc` MVP（见 [BUILD](../BUILD.md)）实际支持：

- ✅ `01-可验证的账户操作.sig`：`sigil check` / `sigil test` / `sigil build` 全通过（4 个 unit test + 1 个 property）。
- ✅ `06-MVP-可运行程序.sig`：`sigil run` 返回 `12`。
- ❌ `02/03/04`：依赖宿主效果、`handle`、会话类型或回放运行时（设计 P2/P3），MVP 会给出明确的结构化诊断（`E-PAR-0201` / `E-NAM-0301` 等），不会静默跳过。
- 📄 `05-语义补丁演练.md`：协议演示（spatch 应用未实现）。

## 约定与免责

- 示例中的标准库名称（`fs/net/llm/time/rand/log/test_env` 等）对应设计中的标准库模块；其 API 细节以各规范章节为准。
- 示例模块名（`examples::…`）用于演示逻辑路径；真实项目中模块路径必须与 `src/` 目录结构一致（[模块与包](../03-语言规范/08-模块与包系统.md) §1.1）。
- 示例刻意保持"语法上完全可解析"：如果你发现某行无法用 [EBNF](../03-语言规范/02-语法-EBNF.md) 解析，请把它视为设计缺陷并记录。
