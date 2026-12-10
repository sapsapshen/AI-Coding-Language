module fixtures::runtime_refine

use core::prelude

public fn f(x: { v: I64 | v > 0 }) -> I64 { x }

test "negative argument" {
  f(-1);
}
