#!/usr/bin/env python3
"""leanspec 검사기.

명세(Lean)와 증명이 약속한 상태인지 확인한다. 세션의 Stop 훅과 CI가 같은 파일을 쓴다.

  gate.py check [--strict] [--json] [--root DIR]   검사하고 결과를 출력한다
  gate.py hook                                     Stop 훅으로 실행한다(표준 입력으로 JSON을 받는다)

명세 변경을 사람이 검토했는지는 이 검사기가 판단하지 않는다. 커밋, PR 승인, CODEOWNERS 같은 각 프로젝트의
절차에 맡긴다. 대신 보호 파일(명세, 대장, 설정) 전체의 지문을 결과에 함께 출력한다. 두 실행의 지문이
다르면 그 사이에 명세가 바뀐 것이다.

표준 라이브러리만 쓴다. Python 3.9 이상.
"""
import fnmatch
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys

DIR = ".leanspec"
CONFIG = DIR + "/config.json"
CACHE = DIR + "/.cache"
STD_AXIOMS = {"propext", "Classical.choice", "Quot.sound"}
SKIP_DIRS = {".git", ".lake", "node_modules", ".cache"}
DEFAULTS = {
    "protected": ["Spec/**", "Spec.lean", CONFIG, DIR + "/requirements.json", DIR + "/gate.py"],
    "ledger": DIR + "/requirements.json",
    "imports": ["Spec", "Impl", "Proof"],
    "allow_unproved": False,
    "build_timeout": 480,
}
STATUSES = ("확정", "미확정")


# ---------- 프로젝트와 설정 ----------

def find_root(start):
    d = os.path.abspath(start)
    if os.path.isfile(d):
        d = os.path.dirname(d)
    while True:
        if os.path.isfile(os.path.join(d, CONFIG)):
            return d
        parent = os.path.dirname(d)
        if parent == d:
            return None
        d = parent


def load_config(root):
    cfg = dict(DEFAULTS)
    with open(os.path.join(root, CONFIG), encoding="utf-8") as f:
        cfg.update(json.load(f))
    return cfg


def rel(root, path):
    return os.path.relpath(os.path.abspath(path), root).replace(os.sep, "/")


def matches(relpath, patterns):
    for p in patterns:
        if p.endswith("/**"):
            if relpath.startswith(p[:-2]):
                return True
        elif fnmatch.fnmatchcase(relpath, p):
            return True
    return False


def is_protected(root, cfg, path):
    r = rel(root, path)
    return not r.startswith("../") and matches(r, cfg["protected"])


def walk(root):
    for base, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
        for name in sorted(files):
            yield rel(root, os.path.join(base, name))


def protected_files(root, cfg):
    return [r for r in walk(root) if matches(r, cfg["protected"])]


def lean_files(root):
    return [r for r in walk(root) if r.endswith(".lean")]


def sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        h.update(f.read())
    return h.hexdigest()


# ---------- 명세 지문 ----------

def fingerprint(root, cfg):
    """보호 파일 전체(경로와 내용)의 지문. 명세가 바뀌면 달라진다."""
    h = hashlib.sha256()
    for r in protected_files(root, cfg):
        h.update(r.encode())
        h.update(b"\0")
        h.update(sha(os.path.join(root, r)).encode())
    return h.hexdigest()[:12]


# ---------- 검사 ----------

def strip_comments(text):
    """Lean 주석을 지운다. 줄 수는 그대로 둔다."""
    out, i, depth, n = [], 0, 0, len(text)
    while i < n:
        two = text[i:i + 2]
        if two == "/-":
            depth += 1
            i += 2
        elif two == "-/" and depth:
            depth -= 1
            i += 2
        elif depth:
            if text[i] == "\n":
                out.append("\n")
            i += 1
        elif two == "--":
            while i < n and text[i] != "\n":
                i += 1
        else:
            out.append(text[i])
            i += 1
    return "".join(out)


FORBIDDEN = [
    (re.compile(r"\b(sorry|admit)\b"), "미완성 증명(`{0}`)"),
    (re.compile(r"\bnative_decide\b"), "`native_decide`(컴파일러를 믿는 증명)"),
    (re.compile(r"\bimplemented_by\b"), "`implemented_by`(검증하지 않은 구현으로 바꿔치기)"),
    (re.compile(r"@\[\s*extern\b"), "`extern`(검증하지 않은 외부 구현)"),
    (re.compile(r"^\s*(?:private\s+|protected\s+)?unsafe\b", re.M), "`unsafe` 선언"),
]
AXIOM = re.compile(r"^\s*(?:private\s+|protected\s+)?axiom\s+([^\s:({\[]+)", re.M)


class Result:
    def __init__(self):
        self.failures = []
        self.warnings = []
        self.metrics = {}

    def fail(self, code, msg):
        self.failures.append((code, msg))

    def warn(self, code, msg):
        self.warnings.append((code, msg))


def check_text(root, cfg, res):
    spec_axioms = []
    sorry = 0
    for r in lean_files(root):
        with open(os.path.join(root, r), encoding="utf-8") as f:
            code = strip_comments(f.read())
        guarded = matches(r, cfg["protected"])
        for pat, label in FORBIDDEN:
            if guarded and "sorry" not in pat.pattern:
                continue  # 사람이 승인한 명세 파일에서는 미완성 증명만 막는다
            for m in pat.finditer(code):
                line = code.count("\n", 0, m.start()) + 1
                word = m.group(1) if m.groups() else ""
                res.fail("금지", "%s:%d: %s" % (r, line, label.format(word)))
                if "sorry" in pat.pattern:
                    sorry += 1
        for m in AXIOM.finditer(code):
            line = code.count("\n", 0, m.start()) + 1
            if guarded:
                spec_axioms.append(m.group(1))
            else:
                res.fail("가정", "%s:%d: 명세 밖에서 공리 `%s`를 선언했다. 가정은 보호 파일에 두고 승인받는다"
                         % (r, line, m.group(1)))
    res.metrics["미완성_증명"] = sorry
    res.metrics["명세의_가정"] = len(spec_axioms)
    return spec_axioms


def check_ledger(root, cfg, res):
    path = os.path.join(root, cfg["ledger"])
    try:
        with open(path, encoding="utf-8") as f:
            ledger = json.load(f)
    except OSError:
        res.fail("대장", "%s: 요구사항 대장이 없다" % cfg["ledger"])
        return []
    except ValueError as e:
        res.fail("대장", "%s: JSON이 아니다 (%s)" % (cfg["ledger"], e))
        return []
    reqs = {}
    for q in ledger.get("requirements", []):
        rid = q.get("id")
        if not rid or rid in reqs:
            res.fail("대장", "요구사항 번호가 없거나 겹친다: %r" % rid)
            continue
        reqs[rid] = q
        for key in ("text", "source"):
            if not q.get(key):
                res.fail("대장", "%s: `%s`가 비어 있다" % (rid, key))
        if q.get("status") not in STATUSES:
            res.fail("대장", "%s: 상태는 %s 중 하나다" % (rid, "/".join(STATUSES)))
    props, covered, seen = [], set(), set()
    for p in ledger.get("properties", []):
        pid = p.get("id")
        if not pid or pid in seen:
            res.fail("대장", "속성 번호가 없거나 겹친다: %r" % pid)
            continue
        seen.add(pid)
        if not p.get("statement"):
            res.fail("대장", "%s: `statement`(Lean 식)가 비어 있다" % pid)
            continue
        for rid in p.get("requirements", []):
            if rid not in reqs:
                res.fail("대장", "%s: 없는 요구사항 %s를 가리킨다" % (pid, rid))
            elif reqs[rid].get("status") != "확정":
                res.fail("대장", "%s: 미확정 요구사항 %s에 기대고 있다. 사람이 확정한 뒤에 속성으로 삼는다" % (pid, rid))
            covered.add(rid)
        props.append(p)
    confirmed = [r for r, q in reqs.items() if q.get("status") == "확정"]
    res.metrics["요구사항"] = len(reqs)
    res.metrics["확정"] = len(confirmed)
    res.metrics["미확정"] = len(reqs) - len(confirmed)
    res.metrics["속성_없는_확정_요구사항"] = sorted(set(confirmed) - covered)
    res.metrics["속성"] = len(props)
    return props


def run(cmd, root, timeout):
    try:
        p = subprocess.run(cmd, cwd=root, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                           timeout=timeout, universal_newlines=True)
        return p.returncode, p.stdout
    except subprocess.TimeoutExpired as e:
        return 124, (e.stdout or "") + "\n(시간 초과 %d초)" % timeout


def tail(text, n=25):
    lines = text.strip().splitlines()
    return "\n".join(lines[-n:])


def check_lean(root, cfg, res, props, spec_axioms, strict):
    proved = [p for p in props if p.get("proof")]
    unproved = [p["id"] for p in props if not p.get("proof")]
    res.metrics["증명_없는_속성"] = unproved
    res.metrics["증명_확인"] = None
    if unproved:
        msg = "증명이 연결되지 않은 속성: %s" % ", ".join(unproved)
        if strict and not cfg["allow_unproved"]:
            res.fail("증명", msg)
        else:
            res.warn("증명", msg)
    if not shutil.which("lake"):
        msg = "`lake`가 없어 빌드와 증명 검사를 실행하지 못했다. 증명은 확인되지 않은 상태다"
        if strict:
            res.fail("검사기", msg)
        else:
            res.warn("검사기", msg)
        return
    code, out = run(["lake", "build"], root, cfg["build_timeout"])
    if code != 0:
        res.fail("빌드", "`lake build` 실패\n" + tail(out))
        return
    if not proved:
        res.metrics["증명_확인"] = 0
        return
    lines = ["import %s" % m for m in cfg["imports"]]
    where = {}
    for p in proved:
        where[len(lines) + 1] = p
        lines.append("example : (%s) := %s" % (p["statement"], p["proof"]))
        lines.append("#print axioms %s" % p["proof"])
    os.makedirs(os.path.join(root, CACHE), exist_ok=True)
    check = os.path.join(root, CACHE, "check.lean")
    with open(check, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    code, out = run(["lake", "env", "lean", check], root, cfg["build_timeout"])
    bad = set()
    for m in re.finditer(r"check\.lean:(\d+):\d+: error:?\s*(.*)", out):
        p = where.get(int(m.group(1)))
        if p and p["id"] not in bad:
            bad.add(p["id"])
            res.fail("증명", "%s: `%s`가 `%s`의 증명이 아니다 (%s)"
                     % (p["id"], p["proof"], p["statement"], m.group(2)[:200]))
    if code != 0 and not bad:
        res.fail("증명", "증명 확인 파일을 검사하지 못했다\n" + tail(out))
        return
    allowed = STD_AXIOMS | set(spec_axioms)
    flat = " ".join(out.split())
    seen = set()
    for m in re.finditer(r"'([^']+)' depends on axioms: \[([^\]]*)\]", flat):
        seen.add(m.group(1))
        extra = [a.strip() for a in m.group(2).split(",") if a.strip()]
        extra = [a for a in extra if a not in allowed and a.split(".")[-1] not in allowed
                 and not any(a.endswith("." + s) for s in spec_axioms)]
        if extra:
            res.fail("가정", "`%s`가 승인되지 않은 공리에 기댄다: %s" % (m.group(1), ", ".join(extra)))
            bad.update(p["id"] for p in proved if p["proof"].split(".")[-1] == m.group(1).split(".")[-1])
    for m in re.finditer(r"'([^']+)' does not depend on any axioms", flat):
        seen.add(m.group(1))
    for p in proved:
        if p["id"] not in bad and p["proof"] not in seen and p["proof"].split(".")[-1] not in {s.split(".")[-1] for s in seen}:
            res.fail("가정", "%s: `%s`의 공리 의존성을 읽지 못했다" % (p["id"], p["proof"]))
    res.metrics["증명_확인"] = len(proved) - len(bad)


def check(root, strict=False):
    cfg = load_config(root)
    res = Result()
    res.metrics["명세_지문"] = fingerprint(root, cfg)
    spec_axioms = check_text(root, cfg, res)
    props = check_ledger(root, cfg, res)
    check_lean(root, cfg, res, props, spec_axioms, strict)
    return res


def report(res):
    out = []
    if res.failures:
        out.append("통과하지 못한 검사 %d건" % len(res.failures))
        out += ["- [%s] %s" % f for f in res.failures]
    if res.warnings:
        out.append("확인되지 않은 것 %d건" % len(res.warnings))
        out += ["- [%s] %s" % w for w in res.warnings]
    if not out:
        out.append("모든 검사를 통과했다")
    m = res.metrics
    out.append("요구사항 %s개(확정 %s, 미확정 %s) / 속성 %s개(증명 확인 %s) / 명세의 가정 %s개"
               % (m.get("요구사항"), m.get("확정"), m.get("미확정"), m.get("속성"),
                  "안 함" if m.get("증명_확인") is None else m.get("증명_확인"), m.get("명세의_가정")))
    out.append("명세 지문 %s (명세, 대장, 설정이 바뀌면 달라진다)" % m.get("명세_지문"))
    return "\n".join(out)


# ---------- 명령 ----------

def state_hash(root):
    h = hashlib.sha256()
    h.update(sha(__file__).encode())
    for r in walk(root):
        if r.endswith(".lean") or r.startswith(DIR + "/") or r in (
                "lean-toolchain", "lakefile.toml", "lake-manifest.json"):
            h.update(r.encode())
            h.update(sha(os.path.join(root, r)).encode())
    return h.hexdigest()


def cmd_hook():
    try:
        data = json.load(sys.stdin)
    except ValueError:
        data = {}
    root = find_root(data.get("cwd") or os.getcwd())
    if not root:
        return 0
    seen_path = os.path.join(root, CACHE, "seen")
    state = state_hash(root)
    try:
        with open(seen_path) as f:
            if f.read().strip() == state:
                return 0
    except OSError:
        pass
    res = check(root)
    text = report(res)
    if res.failures and not data.get("stop_hook_active"):
        reason = ("leanspec 검사를 통과하지 못했다. 구현과 증명을 고쳐서 통과시킨다. "
                  "보호 파일(명세, 대장, 설정)을 바꿔야만 풀리는 문제라면 바꾸지 말고 사용자에게 무엇을 왜 바꿔야 하는지 묻는다. "
                  "증명을 통과시키려고 명세를 약하게 고치지 않는다.\n" + text)
        print(json.dumps({"decision": "block", "reason": reason}, ensure_ascii=False))
        return 0
    if res.failures or res.warnings:
        print(json.dumps({"systemMessage": "leanspec: " + text}, ensure_ascii=False))
    if not res.failures and not res.warnings:
        os.makedirs(os.path.dirname(seen_path), exist_ok=True)
        with open(seen_path, "w") as f:
            f.write(state)
    return 0


def arg_root(argv):
    start = argv[argv.index("--root") + 1] if "--root" in argv else os.getcwd()
    root = find_root(start)
    if not root:
        sys.exit("leanspec 프로젝트가 아니다(%s 가 없다)" % CONFIG)
    return root


def main(argv):
    cmd = argv[1] if len(argv) > 1 else "check"
    if cmd == "hook":
        return cmd_hook()
    if cmd == "check":
        res = check(arg_root(argv), strict="--strict" in argv)
        if "--json" in argv:
            print(json.dumps({"failures": res.failures, "warnings": res.warnings, "metrics": res.metrics},
                             ensure_ascii=False, indent=2))
        else:
            print(report(res))
        return 1 if res.failures else 0
    sys.exit(__doc__)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
