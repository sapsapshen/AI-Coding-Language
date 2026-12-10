module fixtures::bad_effect

use core::prelude

public effect tick {
  op go() -> Unit;
}

public fn f() -> Unit {
  tick.go()
}
