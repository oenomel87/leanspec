---- MODULE Approve ----
(* 연봉 승인의 사건 순서 모델. 인사 담당자 여럿이 같은 요청을 승인하거나 반려한다.
   R002 인사팀이 최종 승인한다 / R003 자기 연봉은 직접 승인할 수 없다 *)
EXTENDS FiniteSets, Naturals

CONSTANTS HR,      \* 인사 담당자
          Target   \* 요청의 대상자

VARIABLES status,     \* 요청의 상태
          decisions   \* 내려진 결정 <<담당자, 결과>>

vars == <<status, decisions>>

Init == status = "pending" /\ decisions = {}

Decide(a, result) ==
    /\ status = "pending"
    /\ a # Target
    /\ status' = result
    /\ decisions' = decisions \cup {<<a, result>>}

Next == \E a \in HR : Decide(a, "approved") \/ Decide(a, "rejected")

Spec == Init /\ [][Next]_vars

\* R003
NoSelfApprove == \A d \in decisions : d[1] # Target

\* 한 요청에는 결정이 한 번만 내려진다
DecidedOnce == Cardinality(decisions) <= 1
====
