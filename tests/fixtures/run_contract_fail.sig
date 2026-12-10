module fixtures::run_contract_fail

use core::prelude

public fn f(x: I64) -> I64
  requires x > 0
  ensures result > x
{
  x
}

public fn main() -> I64 {
  f(1)
}
