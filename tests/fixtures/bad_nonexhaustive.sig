module fixtures::bad_nonexhaustive

use core::prelude

public type Color = Red | Green | Blue

public fn f(c: Color) -> I64 {
  match c {
    Red => 1,
    Green => 2,
  }
}
