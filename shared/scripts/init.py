#!/usr/bin/env python3
"""leanspec 프로젝트의 틀을 만든다.

  init.py <대상 폴더> [--bare] [--model]

--bare 를 주면 연봉 승인 예시 없이 빈 틀만 만든다. --model 을 주면 예시에 TLA+ 모델(Model/)을 더한다.
이미 있는 파일은 덮어쓰지 않는다.
"""
import json
import os
import shutil
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import gate  # noqa: E402

TEMPLATES = os.path.join(os.path.dirname(HERE), "templates")
RENAME = {"dot-leanspec": ".leanspec", "dot-github": ".github", "dot-gitignore": ".gitignore"}
EXAMPLE_ONLY = ("Spec/", "Impl/", "Proof/")
BARE_ROOT = "-- 여기에 하위 모듈을 import 한다.\n"
BARE_LEDGER = {"requirements": [], "properties": []}


def main(argv):
    args = [a for a in argv[1:] if not a.startswith("--")]
    if not args:
        sys.exit(__doc__)
    dest = os.path.abspath(args[0])
    bare = "--bare" in argv
    made, kept = [], []
    for base, dirs, files in os.walk(TEMPLATES):
        dirs.sort()
        for name in sorted(files):
            src = os.path.join(base, name)
            parts = os.path.relpath(src, TEMPLATES).split(os.sep)
            r = "/".join(RENAME.get(p, p) for p in parts)
            if bare and r.startswith(EXAMPLE_ONLY):
                continue
            if r.startswith("Model/") and (bare or "--model" not in argv):
                continue
            out = os.path.join(dest, r)
            if os.path.exists(out):
                kept.append(r)
                continue
            os.makedirs(os.path.dirname(out), exist_ok=True)
            if bare and r in ("Spec.lean", "Impl.lean", "Proof.lean"):
                with open(out, "w", encoding="utf-8") as f:
                    f.write(BARE_ROOT)
            elif bare and r == ".leanspec/requirements.json":
                with open(out, "w", encoding="utf-8") as f:
                    json.dump(BARE_LEDGER, f, ensure_ascii=False, indent=2)
                    f.write("\n")
            else:
                shutil.copyfile(src, out)
            made.append(r)
    gate_out = os.path.join(dest, ".leanspec", "gate.py")
    if not os.path.exists(gate_out):
        shutil.copyfile(os.path.join(HERE, "gate.py"), gate_out)
        made.append(".leanspec/gate.py")
    print("만든 파일 %d개" % len(made))
    for r in made:
        print("- " + r)
    if kept:
        print("이미 있어서 그대로 둔 파일 %d개" % len(kept))
        for r in kept:
            print("- " + r)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
