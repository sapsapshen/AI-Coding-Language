module fixtures::bad_borrow

use core::prelude

public fn f() -> Unit {
  let mut x = 1;
  let a = &mut x;
  let b = &x;
  ()
}
