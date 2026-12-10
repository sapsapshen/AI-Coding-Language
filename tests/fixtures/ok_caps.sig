module fixtures::ok_caps

use core::prelude

public capability Audit { level: U64 }

public effect audit_log : requires Cap<Audit> {
  op note(msg: Str) -> Unit;
}

public fn f(cap: Cap<Audit>, msg: Str) -> Unit effects {audit_log} {
  audit_log.note(msg)
}
