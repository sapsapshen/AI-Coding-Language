// 示例 06：MVP 可运行程序（run 入口）
//
// 这是编译器 MVP 新增的可执行示例（05-示例/01 是库+测试示例）。
// 演示：细化类型、requires/ensures 运行时监控、&mut 引用、match、main 返回 I64。
//
// 运行：
//   python sigil.py run 05-示例/06-MVP-可运行程序.sig
//   python sigil.py run 05-示例/06-MVP-可运行程序.sig --json

module examples::mvp

use core::prelude
use core::result::{Result, Ok, Err}

/// 计数器：value 永远非负。
public type Counter = { value: { v: I64 | v >= 0 } }

@derive(Show)
public type CounterErr = Negative | Other

public fn add(c: &mut Counter, delta: { v: I64 | v > 0 }) -> Result<Unit, CounterErr>
  requires delta > 0
  ensures result is Ok(_) implies c.value == old(c.value) + delta
{
  c.value = c.value + delta;
  Ok(())
}

public fn reset(c: &mut Counter) -> Unit
  ensures c.value == 0
{
  c.value = 0;
}

public fn main() -> I64 {
  let mut c = Counter { value: 0 };
  match add(&mut c, 40) {
    Ok(()) => (),
    Err(_) => (),
  };
  reset(&mut c);

  let mut c2 = Counter { value: 7 };
  match add(&mut c2, 5) {
    Ok(()) => c2.value,
    Err(_) => 0,
  }
}
