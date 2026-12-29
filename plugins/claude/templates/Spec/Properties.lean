import Spec.Domain

/-!
구현이 지켜야 하는 속성. 구현을 인자로 받으므로 명세는 구현에 기대지 않는다.
속성의 문장은 여기에만 둔다. 증명 쪽에서 문장을 고쳐 쓸 수 없게 하기 위해서다.
-/
namespace Spec

/-- 승인 처리의 모양. 실패하면 `none`이고 상태는 바뀌지 않는다. -/
abbrev ApproveFn := Employee → Request → Option Request

/-- P1: 승인이 성공했다면 승인 조건을 만족했고, 결과는 승인 표시만 바뀐다. -/
def ApproveSound (f : ApproveFn) : Prop :=
  ∀ a r r', f a r = some r' → CanApprove a r ∧ r' = { r with approved := true }

/-- P2: 승인 조건을 만족하면 승인은 반드시 성공한다. -/
def ApproveComplete (f : ApproveFn) : Prop :=
  ∀ a r, CanApprove a r → (f a r).isSome = true

/-- W1: 승인 조건을 만족하는 입력이 실제로 있다. 없다면 P1과 P2는 공허하게 참이 된다. -/
def CanApproveInhabited : Prop :=
  ∃ a r, CanApprove a r

end Spec
