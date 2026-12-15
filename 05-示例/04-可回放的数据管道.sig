// 示例 04：可回放的数据管道
//
// 演示要点：
//   - 时间、随机、LLM 都是 replayable 效果：每次真实取值都进入转录；
//   - 给定 (源码, 清单, 转录)，run 可逐事件回放（T-Det）；
//   - 测试用 handle 替换效果，测试确定且不需要网络；
//   - 清单预算约束 token / 网络成本（见文末注释）。
//
// 回放流程（设计示意）：
//   sigil run examples::nightly --manifest nightly.json --record=trace.jsonl
//   sigil run examples::nightly --manifest nightly.json --replay=trace.jsonl --strict-det
//   sigil replay-verify trace.jsonl --expect=artifact:sha256:…

module examples::nightly

use core::prelude
use core::result::{Result, Ok, Err, Option, Some, None}
use core::llm::{LlmReq, LlmReply, LlmErr, Llm}
use core::time
use core::rand
use core::log::{Log, LogLevel}
use core::codec::schema_hash
use core::test::{assert, test_env}

@derive(Show)
public type Digest = { date: Str, highlight: Str, sample: U64 }

@derive(Show)
public type DigestErr = Llm(LlmErr) | BadInput(Str)

/// 入口记录：只声明本任务需要的能力字段。
public type PipelineEnv = {
  llm: Cap<Llm>,
  log: Cap<Log>,
}

/// 从条目列表里用确定性随机源抽样一条。
/// 纯函数：随机值由调用方注入（来自 rand 效果）。
fn sample(rng: U64, entries: List<Str>) -> Result<Str, DigestErr> {
  if entries.len() == 0 {
    Err(DigestErr::BadInput("empty entries"))
  } else {
    match entries.get(rng % entries.len()) {
      None => Err(DigestErr::BadInput("sample out of range")),
      Some(e) => Ok(e),
    }
  }
}

/// 让 LLM 为一条记录写一句亮点。
fn summarize(llm_cap: Cap<Llm>, entry: Str) -> Result<Str, DigestErr> effects {llm} {
  let req = LlmReq {
    model: "lfm-3-mini",
    prompt: entry,
    schema_hash: schema_hash::<Str>(),
  };
  match llm.complete(req) {
    Err(e) => Err(DigestErr::Llm(e)),
    Ok(reply) => Ok(reply.text),
  }
}

/// 每晚摘要。副作用全部在效果行中可见：
///   time（取日期）、rand（抽样）、llm（摘要）、log（观测）。
public fn nightly(
  llm_cap: Cap<Llm>,
  log_cap: Cap<Log>,
  entries: List<Str>,
) -> Result<Digest, DigestErr>
  effects {time, rand, llm, log}
{
  match sample(rand.u64(), entries) {
    Err(e) => Err(e),
    Ok(entry) => match summarize(llm_cap, entry) {
      Err(e) => Err(e),
      Ok(highlight) => {
        let d = Digest {
          date: time.format_date(time.now()),
          highlight: highlight,
          sample: entries.len(),
        };
        log.emit(LogLevel::Info, "nightly ok");
        Ok(d)
      },
    },
  }
}

// ---- 测试：效果被处理器替换，结果确定 ----

test "空列表返回 BadInput" {
  let r = sample(0, []);
  assert(r is Err(DigestErr::BadInput(_)));
}

test "LLM 失败被显式传播" {
  let env: PipelineEnv = test_env();
  let r = handle summarize(env.llm, "一条记录") with {
    return v => v,
    llm.complete(req, resume) => resume(Err(LlmErr::Timeout)),
  };
  assert(r is Err(DigestErr::Llm(_)));
}

// 回放测试：把某次真实运行的转录固定为测试夹具后，nightly 的输出（含日期字符串、
// 抽中的条目、LLM 摘要文本）必须逐字节一致；实现方式：
//   handle nightly(...) with { replay handler 从夹具读取 time/rand/llm 的取值 }
//
// 清单（节选）：
// {
//   "capabilities": [
//     { "name": "llm", "kind": "Llm", "claims": { "models": ["lfm-3-mini"], "max_tokens": 20000 } },
//     { "name": "log", "kind": "Log", "claims": { "sinks": ["stderr"], "max_level": "Info" } }
//   ],
//   "effects": { "allowed": ["time", "rand", "llm", "log"] },
//   "budgets": { "fuel": 500000000, "llm_tokens": 20000, "wall_ms": 120000 },
//   "trace": { "mode": "full" }
// }
