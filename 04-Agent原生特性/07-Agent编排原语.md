# Agent 原生特性 · Agent 编排原语

> 定位：多 Agent 协作不是"框架层的消息总线"，而是**类型化的协议 + 结构化的并发 + 可审计的委托**。
> 基础语义：[动态语义](../03-语言规范/04-动态语义与执行模型.md) §5–§6 · 会话类型语法：[EBNF](../03-语言规范/02-语法-EBNF.md) §3.10
> 相关：[能力安全](06-能力安全与沙箱.md) · [效果系统](../03-语言规范/05-效果系统.md) · [示例 03](../05-示例/03-多Agent会话协议.sig)

## 1 设计立场

1. **协议是类型，不是提示词**：Agent 之间的协作步骤由会话类型静态校验；"双方对协议的理解不一致"在编译期暴露。
2. **并发是结构化的**：任务有词法父子关系；不存在"孤儿任务"；取消/失败沿作用域传播。
3. **委托是显式的**：子 Agent 拿到的是**子清单**（能力/预算的子集），不是父 Agent 的全部权威。
4. **编排可回放**：spawn 顺序、会话消息、预算扣减全部可转录；多 Agent 社会可以确定性模拟测试。
5. **语言只管协议与权限，传输交给运行时**：本地通道与跨宿主 `rpc` 共享同一套会话类型。

## 2 原语速览

| 原语 | 签名（语义） | 说明 |
|---|---|---|
| `scope { … }` | 表达式 | 创建任务组；退出时收敛（join/取消）；失败传播 |
| `spawn e` | `Task<T>` | 在子任务求值 `e`；资源与能力的移动规则适用 |
| `await(t)` | `T` | 消费任务，等待结果；失败重抛 |
| `cancel(t)` | `Unit` | 消费任务，请求协作式取消 |
| `chan_pair::<S>()` | `(Chan<S>, Chan<dual S>)` | 创建本地会话端点对（纯操作） |
| `connect<P>(addr)` | `Chan<P>` effects `{rpc}` | 跨宿主连接（需要 `Cap<Rpc>`） |
| `accept<P>(listener)` | `Chan<dual P>` effects `{rpc}` | 服务端接受 |
| `send/recv/choose/offer/close` | 按会话状态推进 | 线性端点；`close` 消费 |
| `agent.spawn_agent(m)` | `AgentHandle` effects `{agent}` | 派生独立 Agent（子清单） |
| `agent.save(state)` | `Unit` effects `{agent}` | 检查点（`@portable` 状态） |

规则回顾：通道操作是**本地并发原语**（不产生 I/O 效果）；跨宿主时 `connect/accept` 与消息传输由 `rpc` 效果承载，但**语言层的类型完全相同**——这是"协议跨网络仍可静态校验"的关键。

## 3 会话类型实战

### 3.1 协议声明

```sigil
public type Task = { id: U64, goal: Str }
public type Report = { id: U64, ok: Bool, note: Str }

/// 规划者视角的协议：发任务、收报告，然后选择结束或再来一轮。
public type WorkerProto = session {
  send Task;
  recv Report;
  choose {
    Done: end,
    More(Task): recv Report; AfterFirst
  }
}

/// More 之后的循环状态：继续选择，而不是重新开始整个协议。
public type AfterFirst = session {
  choose {
    Done: end,
    More(Task): recv Report; AfterFirst
  }
}
```

### 3.2 双方实现（本地）

```sigil
fn work(t: Task) -> Report {
  Report { id: t.id, ok: true, note: t.goal }
}

fn serve(ch: Chan<dual WorkerProto>) -> Unit {
  let t = recv(ch);
  send(ch, work(t));
  match offer(ch) {
    Done => close(ch),
    More(t2) => {
      send(ch, work(t2));
      serve_after(ch)      // 状态推进到 dual AfterFirst
    }
  }
}

fn serve_after(ch: Chan<dual AfterFirst>) -> Unit {
  match offer(ch) {
    Done => close(ch),
    More(t2) => {
      send(ch, work(t2));
      serve_after(ch)
    }
  }
}

fn orchestrate() -> Unit {
  scope {
    let (mine, theirs) = chan_pair::<WorkerProto>();
    let worker = spawn(serve(theirs));
    send(mine, Task { id: 1, goal: "分析日志" });
    let _ = recv(mine);
    choose(mine, More(Task { id: 2, goal: "生成摘要" }));
    let _ = recv(mine);
    choose(mine, Done);
    close(mine);
    await(worker);
  }
}
```

- 检查器在 `send/recv/choose/offer` 处推进 `Chan` 的状态；状态不符（如 `Done` 后又 `send`）→ `E-EFF-0503`。
- `serve` 递归调用时传入同一条 `ch`：线性所有权随状态推进保留，类型相符，合法。
- 双方**不需要**交换运行时 schema；协议哈希内嵌于会话类型（§3.4）。

### 3.3 跨宿主（rpc）

```sigil
fn remote_worker(rpc_cap: Cap<Rpc>, peer: Str) -> Unit effects {rpc} {
  let ch = connect::<WorkerProto>(peer);
  send(ch, Task { id: 1, goal: "远程任务" });
  let _ = recv(ch);
  choose(ch, Done);
  close(ch);
}
```

- `connect` 需要 `Cap<Rpc>` 且 peer 在声明白名单内；协议类型 `WorkerProto` 的哈希发送给对端，对端不匹配 → `E-RUN-1607`。
- 传输失败/对端消失 → 会话进入 broken 状态；未完成的消息以 `E-RUN-1607` 报告；端点仍须被消费（`close` 或错误路径处置），线性检查强制清理。

### 3.4 协议演进

- 协议的接口哈希 = 会话类型定义的 `iface_hash`（[模块与包](../03-语言规范/08-模块与包系统.md) §2.3）。
- 跨宿主握手校验协议哈希；**任何协议变更都是新协议**（旧端点无法与新端点通信）。
- 兼容演进（路线图）：可选分支/版本协商尚未进入 v1；v1 的策略是"发布新协议名或显式协商层"。
- 生产建议：协议与实现同包发布，会话端点只接收**协议哈希**校验后的连接。

## 4 多 Agent 模式库

| 模式 | 结构 | 关键点 |
|---|---|---|
| 规划者/执行者 | 一对一会话循环（§3） | 协议状态机限制重试次数（预算/燃料） |
| 批评者/修订者 | 双会话（任务→草案→批评→修订） | 批评输出是结构化数据，不是自由文本 |
| 扇出/归并 | `scope` 内 N 个 `spawn` + 每个任务独立预算片 | 结果聚合用 `List<Result<…>>`，失败策略显式 |
| 服务化黑板 | 一个"状态所有者" Agent + 会话接口 | 无共享内存；状态变更经协议与审计 |
| 主管/监督 | 父任务组 + `collect` 策略 | 失败聚合与取消清理可回放 |

模式库以**标准库模块**（`core::agent::patterns`）提供骨架；语言不内置"角色"概念，避免魔法。

## 5 委托：能力与预算的子集

### 5.1 子清单委托

```sigil
fn delegate(_task: Task) -> Result<AgentHandle, AgentErr> effects {agent} {
  let child = manifest()
    .capability("fs", Fs { roots: ["/srv/work"], mode: FsMode::ReadWrite })
    .capability("llm", Llm { models: ["lfm-3-mini"], max_tokens: 20000 })
    .budget_llm_tokens(20000)
    .budget_fuel(500000000)
    .budget_net_calls(10)
    .require_reason("子任务委托");
  // 子清单必须是当前清单的子集；运行时校验并审计
  Ok(agent.spawn_agent(child))
}
```

- **单调性**：子清单的每项能力声明必须是父声明的子集（roots 更窄、hosts 更少、预算更小）；放大 → `E-CAP-0603`。
- 子 Agent 的清单哈希、父子关系、预算拆分进入审计；父可随时吊销。

### 5.2 预算切分

```sigil
let b = env.budget;                 // Budget 仿射令牌（来自清单；不可复制）
let parts = split(b, 3);            // 守恒切分：总和 ≤ 原预算
spawn(worker(caps, parts[0]));
spawn(worker(caps, parts[1]));
spawn(worker(caps, parts[2]));
```

- `split` 只能减少总量（守恒 + 可截断余量）；子任务耗尽 → `E-RUN-1606`，父可观测并决策。
- 燃料与预算分离（[动态语义](../03-语言规范/04-动态语义与执行模型.md) §7.3）：燃料管终止，预算管成本。

## 6 失败、取消与监督

- 默认 `fail_fast`：任一子任务失败 → 作用域取消其余任务并向上传播；取消顺序 LIFO，可回放。
- `collect`：包装 API 把每个子任务的结果（成功值或结构化失败）聚合为 `List<Result<T, Failure>>`；这是显式的库级策略（[动态语义](../03-语言规范/04-动态语义与执行模型.md) §5.4）。
- 超时：用 `time.sleep` 与 `select` 风格组合子（库级），或清单 `wall_ms` 由宿主看门狗执行；语言层不引入隐式超时。
- 重启（路线图）：`restart_with_replay` 基于转录重放子任务；v1 只提供手动重新 `spawn`。

## 7 检查点与确定性模拟（多 Agent 社会）

- `agent.save(state)`：任务边界保存（`@portable` 状态 + 预算/燃料余量 + 转录前缀哈希）；恢复 = 重建 + 回放（[动态语义](../03-语言规范/04-动态语义与执行模型.md) §9）。
- `sim` 配置：世界为确定性模拟（虚拟时钟、种子随机、mock LLM、模拟网络延迟分布固定种子）；多 Agent 社会可日跑千次回归。
- 断言：模拟中的会话消息序列、预算曲线、失败路径都是可比对工件；`E-TST-1703` 快照保护关键协议轨迹。

## 8 与外部编排系统的边界

- `agentd`（宿主）负责：进程/容器生命周期、传输、认证、工具桥接；语言负责协议、权限、证据。
- 外部工具（MCP 工具等）映射为**效果操作**：工具 schema → Sigil 类型 + `schema_hash`；调用经过清单与审计（[集成文档](../06-工具链与协议/05-Agent集成-LSP与MCP.md)）。
- 其他语言实现的 Agent 可以通过 `rpc` 参与，但只能使用协商好的协议与清单授予的能力；语言外的工具桥接必须声明为效果（不存在"绕过语言"的隐式 I/O 路径——宿主 API 面也按此设计）。

## 9 反模式

| 反模式 | 后果 | 替代 |
|---|---|---|
| 无会话类型的"自由聊天协议" | 双方语义漂移无法静态发现 | 定义协议类型；文本只作为载荷 |
| 全局共享内存/单例客户端 | 数据竞争、不可回放、权限集中 | 状态所有者 + 会话接口 |
| 无限扇出/无预算子任务 | 成本爆炸、宿主过载 | `split` 预算 + 燃料上限 |
| 子 Agent 继承全部能力 | 注入攻击面放大 | 子清单最小化 + 路径/域名收窄 |
| 用日志传递控制消息 | 顺序/可靠性假设错误 | 会话通道；日志只作观测 |

## 相关文档

- [动态语义与执行模型](../03-语言规范/04-动态语义与执行模型.md) · [效果系统](../03-语言规范/05-效果系统.md)
- [能力安全与沙箱](06-能力安全与沙箱.md) · [清单/回放协议](../06-工具链与协议/04-清单-回放与审计协议.md)
- [示例 03：多 Agent 会话协议](../05-示例/03-多Agent会话协议.sig)
