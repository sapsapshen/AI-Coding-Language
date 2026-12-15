module fixtures::session_wrong_order

use core::prelude

public type P = session {
  send Str;
  recv U64;
  end
}

public fn bad(ch: Chan<P>) -> Unit {
  let x = recv(ch);
  ()
}
