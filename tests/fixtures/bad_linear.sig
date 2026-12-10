module fixtures::bad_linear

use core::prelude

linear resource Handle = { id: U64 }

public fn f() -> Unit {
  let h = Handle { id: 1 };
  ()
}
