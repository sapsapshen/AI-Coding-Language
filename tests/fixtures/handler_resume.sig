module fixtures::handler_resume

use core::prelude

public effect ask {
  op value() -> I64;
}

public fn f() -> I64 {
  handle (ask.value() + 1) with {
    return v => v,
    ask.value(resume) => resume(10),
  }
}

test "handler supplies value" {
  assert_eq(f(), 11);
}
