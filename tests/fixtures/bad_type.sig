module fixtures::bad_type

use core::prelude

public fn f() -> I64 {
  let x: I64 = "s";
  x
}
