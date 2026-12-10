module fixtures::bad_move

use core::prelude

linear resource H = { id: U64 }

public fn keep(h: H) -> H { h }

public fn f(h: H) -> H {
  let x = keep(h);
  let y = keep(h);
  x
}
