import Spec.Properties
import Impl.Approve

namespace Proof
open Spec

theorem approve_sound : ApproveSound Impl.approve := by
  intro a r r' h
  unfold Impl.approve at h
  split at h
  · rename_i hc
    injection h with h
    exact ⟨hc, h.symm⟩
  · simp at h

theorem approve_complete : ApproveComplete Impl.approve := by
  intro a r hc
  simp [Impl.approve, hc]

theorem canApprove_inhabited : CanApproveInhabited :=
  ⟨⟨1, true, true⟩, ⟨2, 100, false⟩, by simp [CanApprove]⟩

end Proof
