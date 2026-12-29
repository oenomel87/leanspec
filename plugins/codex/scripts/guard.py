#!/usr/bin/env python3
"""보호 파일(명세, 요구사항 대장, 설정)을 바꾸는 순간을 사람에게 보인다.

  guard.py pre    PreToolUse: 편집 도구로 보호 파일을 고치려 하면 사용자에게 묻는다

대장에 속성이 하나도 없으면 묻지 않는다. 명세를 처음 쓰는 초안 단계로 본다. 속성이 등록된 뒤에는
명세가 증명의 기준으로 쓰이는 중이므로 묻는다.

한 번 멈추게 할 뿐이고 승인을 기록하거나 강제하지 않는다. 셸로 파일을 고치는 것은 막지 못한다.
명세 변경의 검토는 각 프로젝트의 절차(커밋, PR 승인, CODEOWNERS)가 맡는다.

--host codex 를 주면 Codex의 훅으로 동작한다. Codex의 훅은 사용자에게 묻는 결정("ask")을 지원하지
않으므로 묻지 않는다. 검사 캐시를 건드리는 시도만 막는다.
"""
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gate  # noqa: E402

PATCH_FILE = re.compile(r"^\*\*\* (?:Add|Update|Delete) File: (.+)$|^\*\*\* Move to: (.+)$", re.M)
CACHE_MSG = "검사 캐시는 직접 고치지 않는다."


def decide(kind, reason):
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": kind,
        "permissionDecisionReason": reason,
    }}, ensure_ascii=False))


def target(data):
    ti = data.get("tool_input") or {}
    path = ti.get("file_path") or ti.get("notebook_path")
    if not path:
        return None
    if not os.path.isabs(path):
        path = os.path.join(data.get("cwd") or os.getcwd(), path)
    return os.path.abspath(path)


def has_properties(root, cfg):
    """대장에 속성이 등록되어 있는가. 대장을 읽지 못하면 등록된 것으로 본다."""
    path = os.path.join(root, cfg["ledger"])
    if not os.path.exists(path):
        return False
    try:
        with open(path, encoding="utf-8") as f:
            return bool(json.load(f).get("properties"))
    except (OSError, ValueError, AttributeError):
        return True


def in_cache(r):
    return r == gate.CACHE or r.startswith(gate.CACHE + "/")


def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else "pre"
    if mode != "pre":
        return 0
    try:
        data = json.load(sys.stdin)
    except ValueError:
        return 0
    cwd = data.get("cwd") or os.getcwd()

    codex = "--host" in sys.argv and sys.argv[sys.argv.index("--host") + 1] == "codex"
    cmd = (data.get("tool_input") or {}).get("command")
    if isinstance(cmd, list):
        cmd = " ".join(str(c) for c in cmd)

    if cmd is not None and "file_path" not in (data.get("tool_input") or {}):
        # 셸 명령이거나 apply_patch 의 패치 본문이다.
        if (codex and data.get("tool_name") == "apply_patch") or (not codex and "*** Begin Patch" in cmd):
            # cwd가 상위 작업 폴더일 수도 있으므로 이동 전후의 경로별로 프로젝트를 찾는다.
            for source, dest in PATCH_FILE.findall(cmd):
                path = os.path.abspath(os.path.join(cwd, (source or dest).strip()))
                root = gate.find_root(os.path.dirname(path))
                if root and in_cache(gate.rel(root, path)):
                    decide("deny", CACHE_MSG)
                    break
            return 0
        root = gate.find_root(cwd)
        if not root:
            return 0
        if codex and gate.CACHE in cmd:
            decide("deny", CACHE_MSG)
        return 0

    path = target(data)
    if not path:
        return 0
    root = gate.find_root(os.path.dirname(path)) or gate.find_root(cwd)
    if not root:
        return 0
    r = gate.rel(root, path)
    cfg = gate.load_config(root)
    if in_cache(r):
        decide("deny", CACHE_MSG)
    elif not codex and gate.is_protected(root, cfg, path) and has_properties(root, cfg):
        decide("ask", "%s 는 보호 파일이다(명세, 요구사항 대장, 설정). 등록된 속성의 "
                      "검증 기준이 바뀌므로 사람이 내용을 확인해야 한다." % r)
    return 0


if __name__ == "__main__":
    sys.exit(main())
