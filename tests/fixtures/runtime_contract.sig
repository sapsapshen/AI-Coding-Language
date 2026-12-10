module fixtures::runtime_contract

use core::prelude

public fn f(x: I64) -> I64
  requires x > 0
  ensures result > 0
{
  x - 2
}

test "violates ensures" {
  f(1);
}
