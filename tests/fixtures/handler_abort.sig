module fixtures::handler_abort

use core::prelude

public effect ask {
  op value() -> I64;
}

public fn f() -> I64 {
  handle ask.value() with {
    return v => v,
    ask.value(resume) => 42,
  }
}

test "handler replaces continuation" {
  assert_eq(f(), 42);
}
