module fixtures::bad_cap

use core::prelude

public capability Auth { level: U64 }

public effect secure : requires Cap<Auth> {
  op open() -> Unit;
}

public fn f() -> Unit effects {secure} {
  secure.open()
}
