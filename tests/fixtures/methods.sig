module fixtures::methods

use core::prelude
use core::result::{Option, Some, None}

test "list methods" {
  let xs = [10, 20, 30];
  assert_eq(xs.len(), 3);
  match xs.get(1) {
    Some(v) => assert_eq(v, 20),
    None => assert_eq(false, true),
  }
}

test "string methods" {
  assert_eq("  OK  ".trim(), "OK");
  assert_eq("AbC".lower(), "abc");
}
