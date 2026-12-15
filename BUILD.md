# 构建、运行与验收（sigilc MVP）

> 这是 Sigil 编译器 MVP（P1 子集）的构建与使用说明。设计与范围见 [IMPLEMENTATION-NOTES.md](IMPLEMENTATION-NOTES.md)。

## 1 环境

- Windows 10/11（本机验收：Windows 11 10.0.26300，Python 3.12.10）
- Python 3.10+（推荐 3.12）
- **零第三方运行时依赖**（仅标准库）
- 测试可选 `jsonschema`：若已安装，会额外用官方 `sigil.diag/1` JSON Schema 校验诊断（未安装时该用例自动 skip，不影响其余测试）

无需编译扩展、无需 npm/cargo。源码即运行。

## 2 运行方式

在仓库根目录 `D:\AI-Coding-Language`：

```bash
# 方式 A：Python 启动器（跨 shell 最稳）
python sigil.py version

# 方式 B：Windows cmd
sigil.cmd check 05-示例\01-可验证的账户操作.sig

# 方式 C：Git Bash / WSL
./sigil check 05-示例/01-可验证的账户操作.sig

# 方式 D：模块方式
python -m sigilc check 05-示例/01-可验证的账户操作.sig
```

> `sigil.cmd` / `sigil` 只是 `python sigil.py %*` 的薄包装；若 `python` 不在 PATH，请用 `py -3` 或完整解释器路径。

## 3 验收命令（可直接复制）

```bash
# 1) 语法/类型/效果/资源/能力检查
python sigil.py check "05-示例/01-可验证的账户操作.sig"
# 期望：ok: 0 error(s), 0 warning(s), 1 module(s)；退出码 0

# 2) 运行全部示例测试（4 个 test + 1 个 property + 02/03/04 测试）
python sigil.py test 05-示例 --cases=20
# 期望：9 passed, 0 failed；退出码 0

# 3) 运行可执行示例 main()
python sigil.py run "05-示例/06-MVP-可运行程序.sig"
# 期望输出：=> 12；退出码 0

# 4) 确定性构建（工件内容不含时间戳/绝对路径）
python sigil.py build "05-示例/01-可验证的账户操作.sig" --out .sigil/build_demo
# 期望：artifact: .sigil/build_demo/<project_hash>.json

# 5) 机器可执行修复（默认 dry-run，不改文件）
python sigil.py fix tests/fixtures/bad_effect.sig
# 应用时请在副本上操作，避免改动测试夹具：
cp tests/fixtures/bad_effect.sig /tmp/fix-demo.sig
python sigil.py fix /tmp/fix-demo.sig --apply
python sigil.py check /tmp/fix-demo.sig
# 期望：修复后 check 通过；退出码 0

# 6) 结构化诊断 JSON（事件流 + sigil.diag/1）
python sigil.py check tests/fixtures/bad_type.sig --json

# 7) 错误码解释
python sigil.py explain E-EFF-0501 --json

# 8) 全量测试
python -m unittest discover -s tests -t . -v
```

## 4 当前测试基线

- **69 个测试全部通过**（`unittest`；Windows 11 / Python 3.12.10）
- 覆盖：
  - 词法（关键字、转义、raw string、数字、未闭合字符串）
  - 解析（示例 01、效果声明、变体/记录模式、可选分号、解析错误）
  - 检查器（类型、效果、能力、线性、借用、穷尽性、空洞、效果声明约束）
  - 诊断（字节偏移/行号、片段哈希、ID 确定性、排序、官方 JSON Schema 校验）
  - 修复（前置条件、dry-run 不写盘、应用后复检）
  - 解释器（示例 01 全测试、属性、契约/细化运行时失败、main 返回值）
  - CLI（退出码 0/2/5/6/7/10、JSONL 事件、构建可复现）

## 5 MVP 支持矩阵（与“未实现项”）

| 能力 | 状态 |
|---|---|
| 词法 / 解析 / AST / 模块与 use | ✅（支持示例所需子集；`;` 在 module/use/type/contracts 中可省略） |
| 记录 / 变体 / 类型别名 / 细化类型 | ✅（细化=运行时监控） |
| 函数 / 递归 / `&` `&mut` / match / if / let / assign | ✅ |
| 效果声明、效果行、能力门控 | ✅ 静态检查（含修复建议） |
| copy/affine/linear 使用检查 | ✅ 基础（局部变量/参数/移动/消费；无字段级部分移动） |
| 词法借用冲突检查 | ✅ 基础（局部借用作用域与赋值冲突） |
| 契约 `requires/ensures`（含 `old`/`result`/`is`/`implies`） | ✅ 运行时监控（**无 SMT**，P2） |
| `test` / `property`（确定性种子、简单生成器） | ✅ |
| 参考解释器 / `run` | ✅（无参数 `main()`；返回 I64/Unit） |
| 标准库运行时桩（test_env/编码/方法） | ✅ |
| 示例 01–04 测试 / 示例 06 `main` | ✅（9 个测试通过；`run` 返回 12） |
| `check/test/build/fix/explain/version` | ✅ |
| 确定性构建工件（签名/哈希元数据） | ✅（内容寻址元数据工件；非原生机器码） |
| `sigil.diag/1` + 官方 Schema 校验 | ✅ |
| 宿主效果执行（fs/net/llm…） | ❌ 运行时报 `E-EFF-0502`（P3） |
| 效果处理器 `handle` | ✅ 直接式处理器（resume 一次；非局部续延变换受限） |
| 会话类型 / 本地结构化并发 | ✅ send/recv/choose/close 状态推进；offer 分支状态降级为 unknown |
| 跨宿主 rpc / 多 Agent 宿主 | ❌ P3 |
| 自定义接口 / impl / 方法派发 | ❌ P2/P3（内置 List/Str/Bytes 方法可用） |
| 泛型实例化 | ❌ 仅保留语法与元数检查 |
| SMT / 证明义务 / 保证等级 | ❌ P2 |
| spatch / 内容寻址存储 / fmt / LSP / MCP | ❌ 后续（本轮为 P1 核心子集） |

## 6 目录

```
sigilc/              编译器（lexer/parser/ast/checker/typesys/stdlib/interp/diagnostics/cli）
tests/               unittest 测试与 fixtures（正例/反例）
05-示例/01–04...sig  库 + 测试示例（可 check/test/build；共 9 个测试）
05-示例/06...sig     MVP 可执行示例（可 run）
sigil.py / sigil.cmd / sigil
.sigil/              build 工件与 fix 备份（自动生成，已 gitignore）
```

## 7 常见问题

- **中文输出乱码**：CLI 会把 stdout 重配为 UTF-8；若终端仍异常，设置 `chcp 65001` 或使用 `--json`。
- **`python` 不是 3.12**：用 `py -3.12 sigil.py ...`。
- **`jsonschema` 未安装**：官方 Schema 校验用例自动 skip；其余测试照常通过。
- **修复后仍有其他错误**：`sigil fix` 只应用一个诊断的第一个修复；重复运行可逐个修复（每次都会重新检查）。
- **`run` 报 `E-NAM-0301` 找不到 main**：MVP 只执行无参数 `main()`；示例 01 是库+测试，请用 `sigil test`。
