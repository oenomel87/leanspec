/-! 연봉 승인의 도메인과 정책. 사람이 확정한 요구사항만 담는다. -/
namespace Spec

structure Employee where
  id : Nat
  isHR : Bool
  active : Bool
deriving Repr, DecidableEq

structure Request where
  targetId : Nat
  amount : Nat
  approved : Bool
deriving Repr, DecidableEq

/-- R002, R003: 재직 중인 인사 담당자가, 자기 것이 아닌, 아직 승인되지 않은 요청을 승인할 수 있다. -/
def CanApprove (actor : Employee) (r : Request) : Prop :=
  actor.active = true ∧ actor.isHR = true ∧ actor.id ≠ r.targetId ∧ r.approved = false

instance (actor : Employee) (r : Request) : Decidable (CanApprove actor r) := by
  unfold CanApprove
  exact inferInstance

end Spec
