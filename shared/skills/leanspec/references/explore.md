# Lean 전수 탐색

증명하기 전에, 그리고 요구사항을 되묻기 전에 작은 범위의 모든 경우를 실행해 반례를 찾는다. 의심 가는 사례만 골라 실행하면 읽어서 이미 아는 것만 확인하게 된다.

규칙이 한 번의 요청으로 끝날 때 쓴다(입력과 현재 상태를 받아 결과를 내는 함수). 사건의 순서, 동시 요청, 재시도가 문제면 [모델 탐색](model.md)을 쓴다.

## 순서

1. 속성 후보를 `Bool`을 내는 함수로 쓴다. 확정 전의 후보는 `Spec/`이 아니라 탐색 파일에 둔다.
2. 범위를 정한다. 각 타입의 값을 몇 개로 줄일지 적는다(예: 직원 번호 0~2, 금액 0과 1).
3. 범위의 모든 조합을 목록으로 만들고, 후보를 어기는 것을 걸러 출력한다.
4. 탐색 파일은 프로젝트 밖의 임시 폴더에 만들고, 프로젝트 루트에서 실행한다. 탐색 파일이 `Spec`과 `Impl`을 가져오려면 먼저 `lake build`가 되어 있어야 한다. 프로젝트 안에 두면 검사 대상이 되고, 검사 캐시 폴더(`.leanspec/.cache`)는 훅이 막는다.

   ```bash
   mkdir -p "${TMPDIR:-/tmp}/leanspec-explore"
   lake build
   lake env lean "${TMPDIR:-/tmp}/leanspec-explore/explore.lean"
   ```

```lean
import Spec
import Impl
open Spec

def employees : List Employee :=
  [0, 1, 2].flatMap fun id =>
  [true, false].flatMap fun isHR =>
  [true, false].map fun active => { id, isHR, active }

def requests : List Request :=
  [0, 1, 2].flatMap fun targetId =>
  [true, false].map fun approved => { targetId, amount := 0, approved }

/-- 후보: 승인에 성공했다면 승인자는 대상자가 아니다. -/
def noSelfApprove (a : Employee) (r : Request) : Bool :=
  match Impl.approve a r with
  | some _ => a.id != r.targetId
  | none => true

def cases : List (Employee × Request) :=
  employees.flatMap fun a => requests.map fun r => (a, r)

#eval cases.length
#eval (cases.filter fun (a, r) => !noSelfApprove a r).take 5
```

위 예시는 72가지를 실행하고 위반 목록으로 `[]`를 낸다. `List`에는 `do` 표기를 쓸 수 없으므로 `flatMap`과 `map`으로 조합을 만든다.

## 보고

- 범위(값의 개수와 조합 수)와 결과를 함께 적는다. "직원 12명 × 요청 6건 = 72가지에서 반례 없음"처럼 쓴다.
- 반례가 없다는 것은 그 범위 안에서만 참이다. 증명이라고 쓰지 않는다.
- 반례는 업무 사례로 바꿔 사용자에게 묻는다([요구사항 정하기](elicit.md)).
- 범위를 줄이며 뺀 것(예: 금액은 결과에 영향이 없다고 보고 하나로 고정)을 적는다. 뺀 것이 결과에 영향을 주면 탐색이 놓친다.

## 지킬 것

- 조합 수가 수십만을 넘으면 범위를 줄인다. 한 번의 실행이 1분을 넘지 않게 한다.
- 탐색에서 통과한 후보를 속성으로 삼으려면 사람의 확정이 필요하다. 그 뒤에 [명세 쓰기](spec.md)로 옮긴다.
