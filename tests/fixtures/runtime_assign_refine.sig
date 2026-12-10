module fixtures::runtime_assign_refine

use core::prelude

public type C = { value: { v: I64 | v >= 0 } }

public fn set(c: &mut C) -> Unit {
  c.value = -1;
}

test "assignment violates refinement" {
  let mut c = C { value: 0 };
  set(&mut c);
}
