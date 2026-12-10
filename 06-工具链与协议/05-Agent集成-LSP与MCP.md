# 工具链与协议 · Agent 集成：LSP 与 MCP

> 定位：Agent 通过 **MCP**（工具调用）交互，人类通过 **LSP**（编辑器）交互；两者都建立在同一个[分析协议](01-CLI与编译器架构.md) §4 之上，语义一致。
> 相关：[诊断协议](02-诊断协议.md) · [补丁协议](03-补丁协议.md) · [清单协议](04-清单-回放与审计协议.md)

## 1 原则

1. **一套语义，两个适配层**：CLI、LSP、MCP 都调用同一个查询引擎；不允许"编辑器和服务器的类型检查不一致"。
2. **按定义交互**：查询以 `def_hash` 或限定名为坐标；补丁以定义级操作为主，避免整文件读写。
3. **全部可审计**：通过 MCP 应用的补丁同样产生来源事件与签名（主体 = 调用方 Agent）。
4. **最小暴露**：MCP 服务默认只读工作区 + 显式变更；网络与 `run` 需要清单与策略许可。

## 2 MCP 服务器

### 2.1 启动与传输

```bash
sigil mcp --workspace=/srv/project --transport=stdio
# 或本地 socket：
sigil mcp --workspace=/srv/project --transport=npipe:sigil-acme-kv
```

- stdio（JSON-RPC 逐行）或 Windows 命名管道/Unix socket；默认仅本地，不监听 TCP。
- 客户端身份由宿主注入：连接初始化时提供 `client_info` 与主体签名（`sigil.envelope/1`）；无主体时按只读匿名处理。

### 2.2 工具清单

| 工具 | 输入（要点） | 输出 | 副作用 |
|---|---|---|---|
| `sigil_check` | `paths?`, `max_diags?` | `sigil.diag/1` 数组 + 摘要 | 无 |
| `sigil_query` | `target`（名称/哈希）, `fields[]` | 定义/接口/效果/文档/SIR | 无 |
| `sigil_holes` | `module?` | `sigil.holes/1` | 无 |
| `sigil_explain` | `code` | `sigil.explain/1` | 无 |
| `sigil_fix` | `diag_id`, `fix_id?`, `apply: bool` | `sigil.fix/1`（dry-run 默认） | 应用需 `apply=true` + 主体 |
| `sigil_apply_patch` | `patch`（内联）或 `path` + `patch_hash` | `sigil.patch.result/1` | **写**；需签名与策略 |
| `sigil_diff` | `base`, `head`（根/分支） | `sigil.diff/1` | 无 |
| `sigil_test` | `filter?`, `cases?`, `mutants?` | `sigil.test/1` 摘要 | 执行测试（沙箱） |
| `sigil_verify` | `targets?`, `policy?` | `sigil.po/1` 摘要 | 计算（缓存） |
| `sigil_audit` | `since?` | `sigil.prov/1` 验证摘要 | 无 |
| `sigil_graph` | `scope?` | 邻接表 | 无 |
| `sigil_run_sim` | `manifest`（sim profile） | 转录摘要 | 执行（**仅 sim**，策略限制） |

- 工具结果为 JSON 文本（`content: [{type:"text", text:"<json>"}]`），便于任何 MCP 客户端解析；
- 大结果（文档集、SIR）可分页（`page`/`limit`），按哈希稳定排序。

### 2.3 工具输入示例

```json
{
  "name": "sigil_apply_patch",
  "arguments": {
    "patch": {
      "schema": "sigil.patch/1",
      "intent": { "summary": "修复缺失效果声明", "agent": "agent:repair-bot" },
      "ops": [ { "op": "replace_def", "binding": "examples::tool_agent::triage",
                 "expect": "b3:…", "with": "b3:…" } ],
      "defs": { "b3:…": { "kind": "sir", "value": { "…": "…" } } }
    },
    "sign": true
  }
}
```

- `sign: true` 时服务以当前主体签名（主体私钥在宿主密钥环/本地代理中）；无签名能力则拒绝写入（`E-PRO-1401`）。

## 3 Agent 交互循环（推荐）

```
1. sigil_query(fields=["iface","effects"]) 了解目标定义          # 少 token
2. sigil_check 获取诊断（按 code 过滤；只取 error）
3. sigil_holes 取空洞义务（如允许渐进补全）
4. sigil_fix(dry_run) 查看修复差异 → apply
5. sigil_test(filter=相关模块)
6. sigil_verify(policy) 获取证明状态
7. sigil_apply_patch 提交（带 intent 与证据）
8. sigil_audit 自查来源链
```

- **少读**：优先 `fields` 投影与定义级查询；避免整文件读取（[AST/IR](../04-Agent原生特性/02-规范形式与稳定AST-IR.md) §7）。
- **少写**：补丁只包含受影响定义；不重写未变定义（哈希不变 → 审阅噪声为零）。
- **可并行**：查询类工具幂等，可并发；应用类串行（服务内部排队）。
- **缓存键**：`file_hash`/`def_hash` 可作为客户端缓存键；哈希变化即失效。

## 4 LSP（人类审计侧）

| 能力 | 映射 |
|---|---|
| 诊断 | `publishDiagnostics`（[诊断协议](02-诊断协议.md) §8） |
| 代码操作 | `textDocument/codeAction`：修复、应用 spatch、解释 |
| 悬停 | 类型/效果/契约/保证等级的规范打印 |
| 定义/引用 | 按 def_hash 的图查询 |
| Code Lens | `assurance: verified`、`3 obligations discharged`、`owned by agent:x` |
| 文档 | `sigil.doc/1` 渲染；锚点稳定 |
| 符号 | 模块/定义两级；排序确定 |

- 编辑器中的修改在保存时由 `sigil fmt` 规范化；未规范化的文本不会进入构建（`fmt --check` 门禁）。
- LSP 服务不启用"自动修复保存"，避免绕过策略（P2、P5）。

## 5 安全模型（MCP 特别说明）

- **工作区边界**：服务只能访问 `--workspace` 内路径；越界即拒绝并审计。
- **写操作**：需要主体签名与策略允许；`sigil_fix apply` 与 `sigil_apply_patch` 都会产生来源事件。
- **执行**：`sigil_test`/`sigil_verify` 在受限沙箱执行（无网络、只读工作区快照 + 临时区）；`sigil_run_sim` 只允许 `profile=sim` 清单。
- **秘密**：工具输出遵循 Secret 规则（`<secret:hash>`）；不返回环境变量、转录正文（除非清单 `trace.mode=full` 且策略允许）。
- **审计**：MCP 会话本身记录连接主体、调用工具序列与补丁哈希；拒绝事件同样审计。

## 6 协商与版本

- 初始化交换：`analysis_protocol: ["1"]`、`diag_schema: ["sigil.diag/1"]`、`patch_schema: ["sigil.patch/1"]`、`features: ["holes","spatch","verify"]`。
- 不支持的版本 → 拒绝连接并说明；不静默降级。
- 工具集合只增不改；新增工具必须可选（客户端忽略未知工具）。

## 7 实现要点（非规范）

- MCP 服务 = 分析协议 + 工具包装；禁止在 MCP 层实现第二套检查逻辑。
- 请求去重：相同查询（同哈希、同参数）在 500 ms 内合并；应用请求不合并。
- 输出大小：单次工具结果建议 ≤ 2 MiB；超出分页。
- 崩溃隔离：查询引擎 panic 转为 `E-INT-9900` 并重启服务（连接保持）。

## 相关文档

- [CLI 与编译器架构](01-CLI与编译器架构.md) §4（分析协议）
- [诊断协议](02-诊断协议.md) · [补丁协议](03-补丁协议.md)
- [能力安全与沙箱](../04-Agent原生特性/06-能力安全与沙箱.md)
