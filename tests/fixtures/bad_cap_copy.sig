module fixtures::cap_copy

use core::prelude

public capability Auth { level: U64 }

public fn f(c: Cap<Auth>) -> Unit {
  let a = c;
  let b = c;
  ()
}
