module fixtures::bad_authority_moved

use core::prelude

public capability Auth { level: U64 }

public effect secure : requires Cap<Auth> {
  op open() -> Unit;
}

public fn consume(c: Cap<Auth>) -> Unit { () }

public fn f(c: Cap<Auth>) -> Unit effects {secure} {
  consume(c);
  secure.open()
}
