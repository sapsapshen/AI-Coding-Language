// 示例 02：带能力沙箱的工具调用 Agent
//
// 演示要点：
//   - 能力 `Cap<K>` 作为仿射参数显式传递；效果行声明可能发生的外部交互；
//   - 无隐式 I/O：没有 fs/net/llm 能力，就无法执行对应效果（编译期 E-CAP-0601）；
//   - `restrict` 单调衰减：把读权限收窄到收件箱目录；
//   - 测试用 `handle` 提供纯 mock，不触达真实世界；
//   - 所有错误是结构化枚举。
//
// 运行（设计示意）：
//   sigil check 05-示例/02-能力沙箱工具调用.sig --json
//   sigil test  05-示例/02-能力沙箱工具调用.sig --json

module examples::tool_agent

use core::prelude
use core::result::{Result, Ok, Err, Option, Some, None}
use core::fs
use core::fs::{Fs, FsMode}
use core::net::{HttpReq, HttpResp, NetErr, Net}
use core::llm::{LlmReq, LlmReply, LlmErr, Llm}
use core::cap::restrict
use core::codec::{decode, decode_dyn, encode, schema_hash}
use core::test::{assert, test_env}

/// LLM 的结构化输出模式（schema 由 Encodable 类型哈希固定）。
@derive(Encodable, Show)
public type Label = { category: Str, urgent: Bool }

@derive(Show)
public type ToolErr =
  | Fs(fs::FsErr)
  | Net(NetErr)
  | Llm(LlmErr)
  | BadData(Str)

@derive(Encodable, Show)
public type Email = { subject: Str, body: Str }

/// 入口记录：字段名与清单授予的名称一一绑定（类型系统 §3.7）。
public type ToolEnv = {
  fs: Cap<Fs>,
  llm: Cap<Llm>,
  net: Cap<Net>,
}

/// 读取邮件 → LLM 分类 → POST 内部 API。
/// 能力来自清单；函数签名显示它可能进行 fs、llm、net 三类外部交互。
public fn triage(
  fs_cap: Cap<Fs>,
  llm_cap: Cap<Llm>,
  net_cap: Cap<Net>,
  path: Str,
) -> Result<Unit, ToolErr>
  effects {fs, llm, net}
{
  match fs.read(path) {
    Err(e) => Err(ToolErr::Fs(e)),
    Ok(bytes) => match decode::<Email>(bytes) {
      Err(_) => Err(ToolErr::BadData("mail decode failed")),
      Ok(mail) => classify_and_post(llm_cap, net_cap, mail),
    },
  }
}

fn classify_and_post(
  llm_cap: Cap<Llm>,
  net_cap: Cap<Net>,
  mail: Email,
) -> Result<Unit, ToolErr>
  effects {llm, net}
{
  let req = LlmReq {
    model: "lfm-3-mini",
    prompt: mail.subject,                       // 简化：真实实现会拼接正文
    schema_hash: schema_hash::<Label>(),        // comptime：模式哈希进入请求
  };
  match llm.complete(req) {
    Err(e) => Err(ToolErr::Llm(e)),
    Ok(reply) => match decode_dyn::<Label>(reply.structured) {
      Err(_) => Err(ToolErr::BadData("label decode failed")),
      Ok(label) => post_result(net_cap, label, reply.text),
    },
  }
}

fn post_result(
  net_cap: Cap<Net>,
  label: Label,
  summary: Str,
) -> Result<Unit, ToolErr>
  effects {net}
{
  let req = HttpReq {
    method: "POST",
    url: "https://api.internal.example/triage",
    body: encode::<Label>(label),
  };
  match net.request(req) {
    Err(e) => Err(ToolErr::Net(e)),
    Ok(resp) => if resp.status == 200 {
      Ok(())
    } else {
      Err(ToolErr::BadData("upstream non-200"))
    },
  }
}

/// 入口：把清单授予的能力进一步收窄后再使用。
/// 即使调用方给了更宽的 Fs 声明，这里也只以只读 + 收件箱目录运行。
public fn triage_restricted(env: ToolEnv, path: Str) -> Result<Unit, ToolErr>
  effects {fs, llm, net}
{
  match restrict(env.fs, Fs { roots: ["/srv/inbox"], mode: FsMode::ReadOnly }) {
    Err(_) => Err(ToolErr::BadData("fs attenuation failed")),
    Ok(fs_ro) => triage(fs_ro, env.llm, env.net, path),
  }
}

// 测试：所有外部效果由处理器替代；不需要真实文件/网络/LLM。
test "LLM 返回不可解码的结构时给出 BadData" {
  let env: ToolEnv = test_env();
  let r = handle triage(env.fs, env.llm, env.net, "/srv/inbox/0001.eml") with {
    return v => v,
    fs.read(path, resume) => resume(Ok(encode::<Email>(Email {
      subject: "季度报告",
      body: "……",
    }))),
    llm.complete(req, resume) => resume(Ok(LlmReply {
      text: "summary",
      structured: Dyn::null(),
    })),
    net.request(req, resume) => resume(Ok(HttpResp { status: 200, body: b"" })),
  };
  assert(r is Err(ToolErr::BadData(_)));
}

// 反例：删掉签名里的 net 效果后，下面的调用会得到
//   E-EFF-0501（未声明效果），并附「在 effects 中加入 net」的修复建议；
// 若进一步删掉 net_cap 参数，则得到 E-CAP-0601（缺少能力）。
// 具体诊断 JSON 见 04-Agent原生特性/01-结构化诊断与自动修复.md §2.2。
