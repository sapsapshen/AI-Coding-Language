// 示例 03：多 Agent 会话协议（会话类型 + 结构化并发）
//
// 演示要点：
//   - 协议是类型：send/recv/choose/offer 的合法性由会话类型静态推进；
//   - 双端对偶：服务端类型 `Chan<dual WorkerProto>` 由连接/通道对构造时自动获得；
//   - 递归协议：More 分支回到 WorkerProto，线性端点随递归移动；
//   - 跨宿主：rpc 连接复用同一协议类型，握手校验协议哈希。
//
// 说明：本地通道操作是纯并发原语（不产生 I/O 效果）；
//       跨宿主连接由 rpc 效果承载，但类型完全一致。

module examples::orchestra

use core::prelude
use core::result::{Result, Ok, Err}
use core::agent::Rpc
use core::test::{assert_eq}

public type Task = { id: U64, goal: Str }
public type Report = { id: U64, ok: Bool, note: Str }

/// 规划者视角的协议：
///   发任务 → 收报告 → 选择结束，或再发一轮（携带新任务）。
public type WorkerProto = session {
  send Task;
  recv Report;
  choose {
    Done: end,
    More(Task): recv Report; AfterFirst
  }
}

/// More 之后的循环状态：只做 choose，不再重新发任务。
public type AfterFirst = session {
  choose {
    Done: end,
    More(Task): recv Report; AfterFirst
  }
}

fn work(t: Task) -> Report {
  Report { id: t.id, ok: true, note: t.goal }
}

/// 服务端：类型是协议的对偶。状态机由检查器保证：
///   recv → send → offer →（Done 结束 | More 后再 send 并递归）
fn serve(ch: Chan<dual WorkerProto>) -> Unit {
  let t = recv(ch);
  send(ch, work(t));
  match offer(ch) {
    Done => close(ch),
    More(t2) => {
      send(ch, work(t2));
      serve_after(ch)        // 状态推进到 dual AfterFirst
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

/// 规划者：在结构化作用域内派生一个工作者并完成两轮任务。
public fn orchestrate() -> Unit {
  scope {
    let (mine, theirs) = chan_pair::<WorkerProto>();
    let worker = spawn(serve(theirs));   // 端点移动进子任务（线性所有权转移）

    send(mine, Task { id: 1, goal: "分析日志" });
    let _ = recv(mine);

    choose(mine, More(Task { id: 2, goal: "生成摘要" }));
    let _ = recv(mine);

    choose(mine, Done);
    close(mine);                          // 协议必须以 end 收尾；close 消费端点
    await(worker);                        // 结构化收敛
  }
}

/// 跨宿主：rpc 连接需要 Cap<Rpc>，协议哈希在握手时校验；
/// 对端协议不一致或断连 → E-RUN-1607（会话意外中断）。
public fn remote_ping(rpc_cap: Cap<Rpc>, peer: Str) -> Unit effects {rpc} {
  let ch = connect::<WorkerProto>(peer);
  send(ch, Task { id: 1, goal: "ping" });
  let _ = recv(ch);
  choose(ch, Done);
  close(ch);
}

test "服务端按协议应答" {
  scope {
    let (mine, theirs) = chan_pair::<WorkerProto>();
    let worker = spawn(serve(theirs));
    send(mine, Task { id: 7, goal: "t" });
    let r = recv(mine);
    assert_eq(r.id, 7);
    choose(mine, Done);
    close(mine);
    await(worker);
  }
}

// 状态机反例（编译期 E-EFF-0503）：
//   choose(mine, Done);  // 状态 = end
//   send(mine, Task { … });  // 非法：end 之后不能 send
