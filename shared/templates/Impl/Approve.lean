import Spec.Domain

namespace Impl
open Spec

/-- 승인 처리. 순수 함수이며 저장과 알림은 바깥 계층이 맡는다. -/
def approve (a : Employee) (r : Request) : Option Request :=
  if CanApprove a r then some { r with approved := true } else none

end Impl
