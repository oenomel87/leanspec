#!/usr/bin/env python3
"""shared/ 의 원본을 각 플러그인 폴더로 복사한다.

플러그인은 설치할 때 자기 폴더만 복사되므로 폴더 밖의 파일을 쓸 수 없다.
그래서 공유 원본을 플러그인마다 넣어 두고, 이 스크립트로 같게 유지한다.

  tools/sync.py           복사한다
  tools/sync.py --check   복사본이 원본과 다르면 실패한다(CI용)

아래 PLAN의 대상 경로는 생성물이다. 직접 고치지 말고 shared/ 를 고친 뒤 다시 실행한다.
"""
import filecmp
import os
import shutil
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
IGNORE = shutil.ignore_patterns("__pycache__", ".DS_Store")

# (원본, 대상) — 폴더는 통째로 바꾸고 파일은 하나만 바꾼다.
PLAN = [
    ("shared/scripts", "plugins/claude/scripts"),
    ("shared/templates", "plugins/claude/templates"),
    ("shared/skills", "plugins/claude/skills"),
    ("shared/roles/spec-reviewer.md", "plugins/claude/agents/spec-reviewer.md"),
    ("shared/roles/prover.md", "plugins/claude/agents/prover.md"),
    ("shared/scripts", "plugins/codex/scripts"),
    ("shared/templates", "plugins/codex/templates"),
    ("shared/skills", "plugins/codex/skills"),
]
# Codex에는 Claude Code처럼 전용 역할 에이전트 슬롯이 없으므로 역할 문서를 통합 스킬의 참고 문서로 넣는다.
for _host in ("claude", "codex"):
    for _role in ("spec-reviewer", "prover"):
        PLAN.append(("shared/roles/%s.md" % _role,
                     "plugins/%s/skills/leanspec/references/role-%s.md" % (_host, _role)))


def files(path):
    if os.path.isfile(path):
        return {"": path}
    out = {}
    for base, dirs, names in os.walk(path):
        dirs[:] = [d for d in dirs if d != "__pycache__"]
        for n in names:
            if n != ".DS_Store":
                full = os.path.join(base, n)
                out[os.path.relpath(full, path)] = full
    return out


def expected():
    """대상 경로 → 원본 경로. 뒤의 항목이 폴더 안에 파일을 더할 수 있다."""
    want = {}
    for src, dst in PLAN:
        for r, full in files(os.path.join(ROOT, src)).items():
            want[os.path.normpath(os.path.join(dst, r))] = full
    return want


def generated_dirs():
    return sorted({dst for src, dst in PLAN if os.path.isdir(os.path.join(ROOT, src))})


def check():
    want = expected()
    bad = []
    for dst, src in sorted(want.items()):
        full = os.path.join(ROOT, dst)
        if not os.path.isfile(full):
            bad.append("없음: " + dst)
        elif not filecmp.cmp(src, full, shallow=False):
            bad.append("다름: " + dst)
    for d in generated_dirs():
        for r in files(os.path.join(ROOT, d)):
            p = os.path.normpath(os.path.join(d, r))
            if p not in want:
                bad.append("원본 없음: " + p)
    return bad


def sync():
    for d in generated_dirs():
        shutil.rmtree(os.path.join(ROOT, d), ignore_errors=True)
    for dst, src in expected().items():
        full = os.path.join(ROOT, dst)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        shutil.copyfile(src, full)


def main(argv):
    if "--check" in argv:
        bad = check()
        for b in bad:
            print(b)
        print("복사본이 원본과 %s" % ("다르다. tools/sync.py 를 실행한다" if bad else "같다"))
        return 1 if bad else 0
    sync()
    print("복사한 파일 %d개" % len(expected()))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
