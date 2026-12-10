module fixtures::ok_minimal

use core::prelude
use core::result::{Result, Ok, Err}

public type Pair = { a: I64, b: I64 }

public fn sum(p: Pair) -> I64 {
  p.a + p.b
}

test "sum works" {
  assert_eq(sum(Pair { a: 1, b: 2 }), 3);
}
