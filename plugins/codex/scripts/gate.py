#!/usr/bin/env python3
"""leanspec 검사기.

명세(Lean)와 증명이 약속한 상태인지 확인한다. 세션의 Stop 훅과 CI가 같은 파일을 쓴다.

  gate.py check [--strict] [--json] [--only lean|model] [--root DIR]   검사하고 결과를 출력한다
  gate.py hook                                     Stop 훅으로 실행한다(표준 입력으로 JSON을 받는다)

`Model/`에 TLA+ 모델(`이름.tla`와 같은 이름의 `이름.cfg`)이 있으면 TLC로 탐색한다. TLC는
환경변수 TLA2TOOLS_JAR가 가리키는 tla2tools.jar와 `java`로 실행한다. 내려받거나 설치하지 않는다.
모델 탐색 결과는 정해진 범위 안에서 반례가 없다는 뜻이고 증명이 아니다. Lean 증명 결과와 따로 출력한다.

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
    "model_dir": "Model",
    "model_timeout": 300,
    "model_workers": 2,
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
        model = p.get("model")
        if model is not None and not (isinstance(model, dict) and model.get("file") and model.get("name")):
            res.fail("대장", "%s: `model`은 {\"file\": \"Model/이름.tla\", \"name\": \"불변식 이름\"} 꼴이다" % pid)
            continue
        if not p.get("statement") and not model:
            res.fail("대장", "%s: `statement`(Lean 식)와 `model`(TLA+ 속성)이 모두 비어 있다" % pid)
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
        out = e.stdout or ""
        if isinstance(out, bytes):  # 시간 초과 때는 universal_newlines와 무관하게 bytes로 온다
            out = out.decode("utf-8", "replace")
        return 124, out + "\n(시간 초과 %d초)" % timeout


def tail(text, n=25):
    lines = text.strip().splitlines()
    return "\n".join(lines[-n:])


# ---------- 모델 탐색(TLA+/TLC) ----------

CFG_KEYS = {"INVARIANT", "INVARIANTS", "PROPERTY", "PROPERTIES", "SPECIFICATION", "INIT", "NEXT",
            "CONSTANT", "CONSTANTS", "CONSTRAINT", "CONSTRAINTS", "ACTION_CONSTRAINT",
            "ACTION_CONSTRAINTS", "SYMMETRY", "VIEW", "CHECK_DEADLOCK", "ALIAS", "POSTCONDITION"}
BASIS = re.compile(r"leanspec-basis:\s*([0-9a-f]{12})")


def model_files(root, cfg):
    d = cfg["model_dir"].strip("/") + "/"
    return [r for r in walk(root) if r.startswith(d) and r.endswith(".tla")
            and os.path.isfile(os.path.join(root, r[:-4] + ".cfg"))]


def cfg_checked(path):
    """TLC 설정 파일이 검사하는 불변식과 시간 속성의 이름."""
    with open(path, encoding="utf-8") as f:
        text = re.sub(r"\(\*.*?\*\)", " ", f.read(), flags=re.S)
    names, on = set(), False
    for line in text.splitlines():
        for tok in line.split("\\*")[0].split():
            if tok in CFG_KEYS:
                on = tok in ("INVARIANT", "INVARIANTS", "PROPERTY", "PROPERTIES")
            elif on:
                names.add(tok)
    return names


def run_tlc(root, cfg, r, java, jar):
    """모델 하나를 탐색한다. (결과, 위반한 속성 이름, 상태 수, 깊이, 출력)을 돌려준다."""
    name = os.path.basename(r)[:-4]
    meta = os.path.join(root, CACHE, "tlc", name)
    shutil.rmtree(meta, ignore_errors=True)
    os.makedirs(meta, exist_ok=True)
    cmd = [java, "-XX:+UseParallelGC", "-cp", jar, "tlc2.TLC", "-noGenerateSpecTE",
           "-workers", str(cfg["model_workers"]), "-metadir", meta, "-config", name + ".cfg", name + ".tla"]
    code, out = run(cmd, os.path.dirname(os.path.join(root, r)), cfg["model_timeout"])
    states = re.search(r"(\d+) distinct states found", out)
    depth = re.search(r"depth of the complete state graph search is (\d+)", out)
    states = int(states.group(1)) if states else None
    depth = int(depth.group(1)) if depth else None
    if code == 124:
        return "시간 초과", [], states, depth, out
    violated = re.findall(r"Error: Invariant (\S+) is violated", out)
    violated += re.findall(r"Error: Action property (\S+) is violated", out)
    violated += re.findall(r"Error: Temporal property (\S+) was violated", out)
    if "Temporal properties were violated" in out:
        violated.append("(시간 속성)")
    if "Deadlock reached" in out:
        violated.append("(교착)")
    if violated:
        return "반례", violated, states, depth, out
    if code == 0 and "No error has been found" in out:
        return "반례 없음", [], states, depth, out
    return "실행 오류", [], states, depth, out


def trace(out, n=40):
    """TLC 출력에서 반례의 상태 열을 잘라 낸다."""
    lines = out.splitlines()
    start = next((i for i, x in enumerate(lines) if x.startswith("Error:")), 0)
    end = next((i for i, x in enumerate(lines) if i > start and re.search(r"states generated", x)), len(lines))
    cut = [x for x in lines[start:end] if x.strip()]
    return "\n".join(cut[:n] + (["(이하 %d줄 생략)" % (len(cut) - n)] if len(cut) > n else []))


def check_model(root, cfg, res, props, strict, asked=False):
    files = model_files(root, cfg)
    linked = [p for p in props if p.get("model")]
    res.metrics["모델"] = []
    for p in linked:
        f = p["model"]["file"]
        if f not in files:
            res.fail("모델", "%s: `%s`가 없거나 같은 이름의 `.cfg`가 없다" % (p["id"], f))
        elif p["model"]["name"] not in cfg_checked(os.path.join(root, f[:-4] + ".cfg")):
            res.fail("모델", "%s: `%s.cfg`가 `%s`를 검사하지 않는다(INVARIANT 또는 PROPERTY에 없다)"
                     % (p["id"], f[:-4], p["model"]["name"]))
    if not files:
        if asked:
            d = cfg["model_dir"].strip("/") + "/"
            alone = [r for r in walk(root) if r.startswith(d) and r.endswith(".tla")]
            res.fail("모델", "모델 탐색을 요청했지만 탐색할 모델이 없다(%s). `%s이름.tla`와 같은 이름의 `.cfg`가 있어야 한다"
                     % ("`.cfg`가 없는 모델: " + ", ".join(alone) if alone else "`%s`에 `.tla`가 없다" % d, d))
        return
    java, jar = shutil.which("java"), os.environ.get("TLA2TOOLS_JAR", "")
    if not java or not os.path.isfile(jar):
        msg = ("모델 %d개를 탐색하지 못했다(%s). 모델 탐색은 확인되지 않은 상태다"
               % (len(files), "`java`가 없다" if not java else "TLA2TOOLS_JAR가 tla2tools.jar를 가리키지 않는다"))
        if strict:
            res.fail("모델", msg)
        else:
            res.warn("모델", msg)
        res.metrics["모델"] = [{"file": f, "결과": "실행 안 함"} for f in files]
        return
    now = res.metrics["명세_지문"]
    for f in files:
        result, violated, states, depth, out = run_tlc(root, cfg, f, java, jar)
        with open(os.path.join(root, f[:-4] + ".cfg"), encoding="utf-8") as fh:
            basis = BASIS.search(fh.read())
        basis = basis.group(1) if basis else None
        ids = [p["id"] for p in linked if p["model"]["file"] == f]
        res.metrics["모델"].append({"file": f, "결과": result, "위반": violated, "상태_수": states, "깊이": depth,
                                   "속성": ids, "기준_지문": basis, "기준_일치": None if basis is None else basis == now})
        if result == "반례":
            hit = [p["id"] for p in linked if p["model"]["file"] == f and p["model"]["name"] in violated]
            res.fail("모델", "%s: 반례가 있다 — %s%s\n%s" % (
                f, ", ".join(violated), " (속성 %s)" % ", ".join(hit) if hit else "", trace(out)))
        elif result != "반례 없음":
            res.fail("모델", "%s: %s. 반례가 없다는 뜻이 아니다\n%s" % (f, result, tail(out, 15)))
        if basis is not None and basis != now:
            res.warn("모델", "%s: 명세 지문 %s 기준의 모델이다(현재 %s). 변경 전 기준의 결과다. "
                             "모델을 명세에 맞춘 뒤 `.cfg`의 leanspec-basis를 고친다" % (f, basis, now))


def check_lean(root, cfg, res, props, spec_axioms, strict):
    props = [p for p in props if p.get("statement")]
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


def check(root, strict=False, only=None):
    cfg = load_config(root)
    res = Result()
    res.metrics["명세_지문"] = fingerprint(root, cfg)
    spec_axioms = check_text(root, cfg, res)
    props = check_ledger(root, cfg, res)
    res.metrics["증명_확인"] = None
    res.metrics["모델"] = []
    if only != "model":
        check_lean(root, cfg, res, props, spec_axioms, strict)
    if only != "lean":
        check_model(root, cfg, res, props, strict, asked=only == "model")
    return res


def model_lines(models):
    out = []
    for m in models:
        line = "- %s: %s" % (m["file"], m["결과"])
        if m["결과"] == "반례 없음":
            line += " (탐색한 범위 안에서. 상태 %s개, 깊이 %s)" % (m.get("상태_수"), m.get("깊이"))
        if m.get("속성"):
            line += " / 속성 " + ", ".join(m["속성"])
        if m.get("기준_일치") is False:
            line += " / 변경 전 기준"
        out.append(line)
    return out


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
    if m.get("모델"):
        out.append("모델 탐색(TLC, 증명이 아니다) %d개" % len(m["모델"]))
        out += model_lines(m["모델"])
    out.append("명세 지문 %s (명세, 대장, 설정이 바뀌면 달라진다)" % m.get("명세_지문"))
    return "\n".join(out)


# ---------- 명령 ----------

def state_hash(root):
    h = hashlib.sha256()
    h.update(sha(__file__).encode())
    h.update(os.environ.get("TLA2TOOLS_JAR", "").encode())
    try:
        model_dir = load_config(root)["model_dir"].strip("/") + "/"
    except (OSError, ValueError):
        model_dir = "Model/"
    for r in walk(root):
        if r.endswith(".lean") or r.startswith(DIR + "/") or r.startswith(model_dir) or r in (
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
        only = argv[argv.index("--only") + 1] if "--only" in argv and argv.index("--only") + 1 < len(argv) else None
        if "--only" in argv and only not in ("lean", "model"):
            sys.exit("--only 뒤에는 lean 또는 model이 온다")
        res = check(arg_root(argv), strict="--strict" in argv, only=only)
        if "--json" in argv:
            print(json.dumps({"failures": res.failures, "warnings": res.warnings, "metrics": res.metrics},
                             ensure_ascii=False, indent=2))
        else:
            print(report(res))
        return 1 if res.failures else 0
    sys.exit(__doc__)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
