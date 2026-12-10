module fixtures::bad_effect_call

use core::prelude

public effect tick {
  op go() -> Unit;
}

public fn g() -> Unit effects {tick} {
  tick.go()
}

public fn f() -> Unit {
  g()
}
