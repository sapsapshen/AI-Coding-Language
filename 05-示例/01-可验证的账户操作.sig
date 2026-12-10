// 示例 01：可验证的账户操作
//
// 演示要点：
//   - 记录字段上的细化类型（balance >= 0）把不变量写进类型；
//   - requires/ensures 契约生成证明义务（SMT），成功路径自动验证；
//   - 属性测试使用细化驱动的生成器；
//   - 所有失败都是显式 Result，无隐式异常。
//
// 预期：sigil verify 在无 SMT 告警的情况下将本模块提升到 verified。

module examples::bank

use core::prelude
use core::result::{Result, Ok, Err}
use core::test::{assert_eq}

/// 账户余额始终非负——细化类型把这条不变量写进类型。
public type Account = {
  id: U64,
  balance: { v: I64 | v >= 0 },
}

@derive(Eq, Show, Encodable)
public type BankErr = NoFunds | Overflow

/// 从账户取出金额。
/// @param amt 必须为正（细化类型强制）。
/// @returns 成功时余额精确减少 amt；失败时余额不变。
@intent(summary: "演示细化类型、契约与验证义务", ticket: "SIGIL-EX-01")
public fn withdraw(acct: &mut Account, amt: { v: I64 | v > 0 }) -> Result<Unit, BankErr>
  ensures result is Ok(_) implies acct.balance == old(acct.balance) - amt
  ensures result is Err(NoFunds) implies acct.balance == old(acct.balance)
{
  if amt > acct.balance {
    Err(BankErr::NoFunds)
  } else {
    // 此赋值要求证明 balance - amt >= 0：来自 else 分支的 amt <= balance。
    acct.balance = acct.balance - amt;
    Ok(())
  }
}

/// 存入金额；显式检查溢出，不依赖隐式回绕。
public fn deposit(acct: &mut Account, amt: { v: I64 | v > 0 }) -> Result<Unit, BankErr>
  ensures result is Ok(_) implies acct.balance == old(acct.balance) + amt
  ensures result is Err(Overflow) implies acct.balance == old(acct.balance)
{
  // 9223372036854775807 = I64 最大值；balance >= 0 使该减法不会下溢。
  if amt > 9223372036854775807 - acct.balance {
    Err(BankErr::Overflow)
  } else {
    acct.balance = acct.balance + amt;
    Ok(())
  }
}

test "取款成功且余额正确减少" {
  let mut a = Account { id: 1, balance: 100 };
  let r = withdraw(&mut a, 40);
  assert_eq(r, Ok(()));
  assert_eq(a.balance, 60);
}

test "余额不足时余额不变" {
  let mut a = Account { id: 2, balance: 10 };
  let r = withdraw(&mut a, 50);
  assert_eq(r, Err(BankErr::NoFunds));
  assert_eq(a.balance, 10);
}

test "存款成功且余额增加" {
  let mut a = Account { id: 3, balance: 10 };
  let r = deposit(&mut a, 5);
  assert_eq(r, Ok(()));
  assert_eq(a.balance, 15);
}

test "存款溢出被拒绝且余额不变" {
  let mut a = Account { id: 4, balance: 9223372036854775807 };
  let r = deposit(&mut a, 1);
  assert_eq(r, Err(BankErr::Overflow));
  assert_eq(a.balance, 9223372036854775807);
}

// 属性测试：生成器由参数的细化谓词驱动（balance >= 0、amt > 0）。
// 种子由 test_id 哈希派生，可用 @seed(n) 固定；失败自动最小化。
property "任何成功取款后余额非负" (balance: { v: I64 | v >= 0 }, amt: { v: I64 | v > 0 }) {
  let mut a = Account { id: 0, balance: balance };
  match withdraw(&mut a, amt) {
    Ok(()) => assert_eq(a.balance, balance - amt),
    Err(NoFunds) => assert_eq(a.balance, balance),
    Err(Overflow) => assert_eq(a.balance, balance),
  }
}

// 渐进补全示例（故意保留在注释中）：
//   把余额检查留作空洞 `?` 时，`sigil holes --json` 会返回
//   期望类型 Bool、候选 `amt <= acct.balance`（来自约束求解器）与相关绑定。
