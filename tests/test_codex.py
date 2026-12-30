"""설치 폴더만 있는 환경에서 Codex가 전달하는 JSON으로 훅을 실행한다."""
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class CodexPluginTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.plugin = self.base / "installed plugin"
        shutil.copytree(ROOT / "plugins/codex", self.plugin)
        self.hooks = json.loads((self.plugin / "hooks/hooks.json").read_text())["hooks"]
        self.project = self.base / "example"
        subprocess.run([sys.executable, self.plugin / "scripts/init.py", self.project],
                       check=True, capture_output=True)

    def hook(self, event, cwd=None, **payload):
        rule, = self.hooks[event]
        if "matcher" in rule:
            self.assertTrue(re.search(rule["matcher"], payload["tool_name"]))
        handler, = rule["hooks"]
        command = handler["command"].replace("${PLUGIN_ROOT}", str(self.plugin))
        executable, *args = shlex.split(command)
        self.assertEqual(executable, "python3")
        cwd = cwd or self.project
        data = dict(payload, cwd=str(cwd), hook_event_name=event)
        # 로컬 Lean 설치 여부와 관계없이 lake 미설치 경로를 재현한다.
        result = subprocess.run([sys.executable, *args], cwd=cwd, env=dict(os.environ, PATH=""),
                                input=json.dumps(data), capture_output=True, text=True, check=True)
        return json.loads(result.stdout or "{}")

    def pre(self, tool, command, cwd=None):
        output = self.hook("PreToolUse", cwd, tool_name=tool, tool_input={"command": command})
        return output.get("hookSpecificOutput", {}).get("permissionDecision")

    def test_skills(self):
        manifest = json.loads((self.plugin / ".codex-plugin/plugin.json").read_text())
        skills = self.plugin / manifest["skills"]
        self.assertEqual({p.parent.name for p in skills.glob("*/SKILL.md")}, {"leanspec"})
        text = (skills / "leanspec/SKILL.md").read_text()
        links = re.findall(r"\]\(([^)#]+)\)", text)
        for role in ("prover", "spec-reviewer"):
            self.assertIn(f"references/role-{role}.md", links)
        for link in links:
            self.assertTrue((skills / "leanspec" / link).exists(), link)
        for ref in (skills / "leanspec/references").glob("*.md"):
            for link in re.findall(r"\]\(([^)#]+)\)", ref.read_text()):
                self.assertTrue((ref.parent / link).exists(), "%s -> %s" % (ref.name, link))

    def test_patch_paths(self):
        for header in ["Add File: .leanspec/.cache/seen", "Update File: a\n*** Move to: .leanspec/.cache/seen"]:
            with self.subTest(header=header):
                patch = "*** Begin Patch\n*** " + header + "\n*** End Patch"
                self.assertEqual(self.pre("apply_patch", patch), "deny")
        self.assertEqual(self.pre("apply_patch", "*** Begin Patch\n*** Delete File: "
                                  "example/.leanspec/.cache/seen\n*** End Patch", self.base), "deny")
        self.assertIsNone(self.pre("apply_patch", "*** Begin Patch\n*** Update File: Spec.lean\n"
                                  "@@\n+-- .cache\n*** End Patch"))

    def test_shell(self):
        self.assertEqual(self.pre("Bash", "echo x > .leanspec/.cache/seen"), "deny")
        outside = 'mkdir -p "${TMPDIR:-/tmp}/leanspec-explore"'
        for command in ["python3 .leanspec/gate.py check", "git commit -m x", "echo x > Spec.lean", outside,
                        'cat > "${TMPDIR:-/tmp}/leanspec-explore/explore.lean" <<EOF\nimport Spec\nEOF',
                        "lake build", 'lake env lean "${TMPDIR:-/tmp}/leanspec-explore/explore.lean"',
                        "python3 .leanspec/gate.py check --only model"]:
            self.assertIsNone(self.pre("Bash", command))

    def fingerprint(self, message):
        return re.search(r"명세 지문 ([0-9a-f]{12})", message).group(1)

    def test_stop(self):
        self.assertEqual(self.hook("Stop", self.base), {})
        for _ in range(2):
            message = self.hook("Stop")["systemMessage"]
            self.assertIn("lake", message)
        before = self.fingerprint(message)
        impl = self.project / "Impl/Approve.lean"
        impl.write_text(impl.read_text() + "\n-- changed\n")
        self.assertEqual(self.fingerprint(self.hook("Stop")["systemMessage"]), before)
        (self.project / "Spec.lean").write_text("-- changed\n")
        message = self.hook("Stop", self.project / "Impl")["systemMessage"]
        self.assertNotEqual(self.fingerprint(message), before)
        self.assertNotIn("decision", self.hook("Stop"))
        proof = self.project / "Proof/Approve.lean"
        proof.write_text(proof.read_text() + "\ntheorem t : True := by sorry\n")
        result = self.hook("Stop")
        self.assertEqual(result["decision"], "block")
        self.assertIn("[금지]", result["reason"])
        self.assertIn("systemMessage", self.hook("Stop", stop_hook_active=True))
        self.assertFalse((self.project / ".git").exists())


FAKE_JAVA = """#!%s
import os, sys
name = sys.argv[-1]
mode = os.environ.get("FAKE_TLC", "ok")
if mode == "ok":
    print("Model checking completed. No error has been found.")
    print("9 states generated, 5 distinct states found, 0 states left on queue.")
    print("The depth of the complete state graph search is 2.")
elif mode == "bad":
    print("Error: Invariant DecidedOnce is violated.")
    print("Error: The behavior up to this point is:")
    print("State 1: <Initial predicate>")
    print("9 states generated, 5 distinct states found, 0 states left on queue.")
    sys.exit(12)
elif mode == "temporal":
    print("Error: Temporal property Eventually was violated.")
    print("State 2: Stuttering")
    sys.exit(13)
elif mode == "slow":
    print("Computing initial states...", flush=True)
    import time
    time.sleep(30)
else:
    print("Error: Parsing or semantic analysis failed.")
    sys.exit(150)
"""


class ModelTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.project = self.base / "example"
        self.scripts = ROOT / "plugins/codex/scripts"
        subprocess.run([sys.executable, self.scripts / "init.py", self.project, "--model"],
                       check=True, capture_output=True)
        self.bin = self.base / "bin"
        self.bin.mkdir()
        java = self.bin / "java"
        java.write_text(FAKE_JAVA % sys.executable)
        java.chmod(0o755)
        self.jar = self.base / "tla2tools.jar"
        self.jar.write_text("")

    def check(self, *args, mode="ok", jar=True):
        env = dict(os.environ, PATH=str(self.bin), FAKE_TLC=mode)
        env.pop("TLA2TOOLS_JAR", None)
        if jar:
            env["TLA2TOOLS_JAR"] = str(self.jar)
        result = subprocess.run([sys.executable, self.project / ".leanspec/gate.py", "check", "--json", *args],
                                cwd=self.project, env=env, capture_output=True, text=True)
        return result.returncode, json.loads(result.stdout)

    def link(self, name):
        ledger = self.project / ".leanspec/requirements.json"
        data = json.loads(ledger.read_text())
        data["properties"].append({"id": "M1", "requirements": ["R003"], "text": "결정은 한 번",
                                   "model": {"file": "Model/Approve.tla", "name": name}})
        ledger.write_text(json.dumps(data, ensure_ascii=False))

    def test_init(self):
        self.assertTrue((self.project / "Model/Approve.cfg").exists())
        plain = self.base / "plain"
        subprocess.run([sys.executable, self.scripts / "init.py", plain], check=True, capture_output=True)
        self.assertFalse((plain / "Model").exists())
        result = subprocess.run([sys.executable, plain / ".leanspec/gate.py", "check", "--json"], cwd=plain,
                                env=dict(os.environ, PATH=""), capture_output=True, text=True)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(json.loads(result.stdout)["metrics"]["모델"], [])

    def test_ok(self):
        self.link("DecidedOnce")
        code, out = self.check("--only", "model")
        self.assertEqual((code, out["failures"], out["warnings"]), (0, [], []))
        model, = out["metrics"]["모델"]
        self.assertEqual((model["결과"], model["상태_수"], model["깊이"], model["속성"]), ("반례 없음", 5, 2, ["M1"]))
        self.assertIsNone(out["metrics"]["증명_확인"])

    def test_counterexample_and_error(self):
        self.link("DecidedOnce")
        code, out = self.check("--only", "model", mode="bad")
        self.assertEqual(code, 1)
        self.assertIn("반례가 있다", out["failures"][0][1])
        self.assertIn("M1", out["failures"][0][1])
        code, out = self.check("--only", "model", mode="broken")
        self.assertEqual(code, 1)
        self.assertIn("실행 오류", out["failures"][0][1])
        self.assertEqual(out["metrics"]["모델"][0]["결과"], "실행 오류")

    def test_temporal(self):
        code, out = self.check("--only", "model", mode="temporal")
        self.assertEqual(code, 1)
        self.assertEqual(out["metrics"]["모델"][0]["결과"], "반례")
        self.assertEqual(out["metrics"]["모델"][0]["위반"], ["Eventually"])

    def test_timeout(self):
        config = self.project / ".leanspec/config.json"
        config.write_text(json.dumps(dict(json.loads(config.read_text()), model_timeout=1)))
        code, out = self.check("--only", "model", mode="slow")
        self.assertEqual(code, 1)
        self.assertEqual(out["metrics"]["모델"][0]["결과"], "시간 초과")
        self.assertIn("시간 초과", out["failures"][0][1])
        env = dict(os.environ, PATH=str(self.bin), TLA2TOOLS_JAR=str(self.jar), FAKE_TLC="slow")
        hook = subprocess.run([sys.executable, self.project / ".leanspec/gate.py", "hook"], env=env,
                              input=json.dumps({"cwd": str(self.project)}), capture_output=True, text=True)
        self.assertEqual(json.loads(hook.stdout)["decision"], "block")

    def test_no_target(self):
        shutil.rmtree(self.project / "Model")
        for args in [("--only", "model"), ("--only", "model", "--strict")]:
            code, out = self.check(*args)
            self.assertEqual(code, 1)
            self.assertIn("탐색할 모델이 없다", out["failures"][0][1])
        (self.project / "Model").mkdir()
        (self.project / "Model/Alone.tla").write_text("")
        self.assertIn("Model/Alone.tla", self.check("--only", "model")[1]["failures"][0][1])
        code, out = self.check()
        self.assertEqual((code, out["metrics"]["모델"]), (0, []))

    def test_missing_tool(self):
        code, out = self.check("--only", "model", jar=False)
        self.assertEqual(code, 0)
        self.assertIn("TLA2TOOLS_JAR", out["warnings"][0][1])
        self.assertEqual(out["metrics"]["모델"][0]["결과"], "실행 안 함")
        code, out = self.check("--only", "model", "--strict", jar=False)
        self.assertEqual(code, 1)

    def test_ledger(self):
        self.link("NotInConfig")
        code, out = self.check("--only", "model")
        self.assertEqual(code, 1)
        self.assertIn("검사하지 않는다", out["failures"][0][1])

    def test_stale(self):
        cfg = self.project / "Model/Approve.cfg"
        cfg.write_text("\\* leanspec-basis: 000000000000\n" + cfg.read_text())
        code, out = self.check("--only", "model")
        self.assertEqual(code, 0)
        self.assertIn("변경 전 기준", out["warnings"][0][1])
        now = out["metrics"]["명세_지문"]
        cfg.write_text(cfg.read_text().replace("000000000000", now))
        self.assertEqual(self.check("--only", "model")[1]["warnings"], [])

    def test_hook(self):
        env = dict(os.environ, PATH=str(self.bin), TLA2TOOLS_JAR=str(self.jar), FAKE_TLC="bad")
        run = lambda: subprocess.run([sys.executable, self.project / ".leanspec/gate.py", "hook"], env=env,
                                     input=json.dumps({"cwd": str(self.project)}), capture_output=True, text=True)
        self.assertEqual(json.loads(run().stdout)["decision"], "block")


LAKE = shutil.which("lake") or shutil.which("lake", path=str(Path.home() / ".elan/bin"))
JAR = os.environ.get("TLA2TOOLS_JAR", "")
REAL = bool(LAKE and shutil.which("java") and os.path.isfile(JAR))


@unittest.skipUnless(REAL, "실제 도구가 필요하다: lake, java, TLA2TOOLS_JAR")
class RealToolsTest(unittest.TestCase):
    """실제 Lean과 TLC로 예시와 문서의 코드를 실행한다. 도구가 없으면 건너뛴다."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.project = self.base / "example"
        subprocess.run([sys.executable, ROOT / "shared/scripts/init.py", self.project, "--model"],
                       check=True, capture_output=True)
        self.env = dict(os.environ, PATH=os.path.dirname(LAKE) + os.pathsep + os.environ["PATH"])

    def check(self, *args):
        result = subprocess.run([sys.executable, self.project / ".leanspec/gate.py", "check", "--json", *args],
                                cwd=self.project, env=self.env, capture_output=True, text=True)
        return result.returncode, json.loads(result.stdout)

    def test_example(self):
        code, out = self.check("--strict")
        self.assertEqual((code, out["failures"], out["warnings"]), (0, [], []))
        self.assertEqual(out["metrics"]["증명_확인"], 3)
        model, = out["metrics"]["모델"]
        self.assertEqual((model["결과"], model["상태_수"], model["깊이"]), ("반례 없음", 3, 2))

    def test_invariant(self):
        tla = self.project / "Model/Approve.tla"
        tla.write_text(tla.read_text().replace("    /\\ a # Target\n", ""))
        code, out = self.check("--only", "model")
        self.assertEqual(code, 1)
        self.assertIn("NoSelfApprove", out["metrics"]["모델"][0]["위반"])
        self.assertIn("State 1", out["failures"][0][1])

    def test_temporal(self):
        tla = self.project / "Model/Approve.tla"
        tla.write_text(tla.read_text().replace("\n====", '\nEventually == <>(status # "pending")\n===='))
        cfg = self.project / "Model/Approve.cfg"
        cfg.write_text(cfg.read_text() + "PROPERTY Eventually\n")
        code, out = self.check("--only", "model")
        self.assertEqual(code, 1)
        self.assertEqual(out["metrics"]["모델"][0]["결과"], "반례")
        self.assertIn("Eventually", out["metrics"]["모델"][0]["위반"])

    def test_syntax_error(self):
        (self.project / "Model/Approve.tla").write_text("---- MODULE Approve ----\nInit == \n====\n")
        code, out = self.check("--only", "model")
        self.assertEqual((code, out["metrics"]["모델"][0]["결과"]), (1, "실행 오류"))

    def test_explore_doc(self):
        text = (ROOT / "shared/skills/leanspec/references/explore.md").read_text()
        lean = re.search(r"```lean\n(.*?)```", text, re.S).group(1)
        path = self.base / "outside/explore.lean"
        path.parent.mkdir()
        path.write_text(lean)
        subprocess.run([LAKE, "build"], cwd=self.project, env=self.env, check=True, capture_output=True)
        result = subprocess.run([LAKE, "env", "lean", str(path)], cwd=self.project, env=self.env,
                                capture_output=True, text=True)
        self.assertEqual((result.returncode, result.stdout.split()), (0, ["72", "[]"]), result.stdout)


class ClaudeGuardTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.project = Path(tmp.name) / "example"
        self.scripts = ROOT / "plugins/claude/scripts"
        subprocess.run([sys.executable, self.scripts / "init.py", self.project], check=True, capture_output=True)

    def pre(self, tool, **tool_input):
        data = {"cwd": str(self.project), "tool_name": tool, "tool_input": tool_input, "permission_mode": "auto"}
        result = subprocess.run([sys.executable, self.scripts / "guard.py", "pre"], input=json.dumps(data),
                                capture_output=True, text=True, check=True)
        return json.loads(result.stdout or "{}").get("hookSpecificOutput", {}).get("permissionDecision")

    def test_edit(self):
        self.assertEqual(self.pre("Edit", file_path=str(self.project / "Spec/Domain.lean")), "ask")
        self.assertEqual(self.pre("Write", file_path=str(self.project / ".leanspec/.cache/seen")), "deny")
        self.assertIsNone(self.pre("Edit", file_path=str(self.project / "Impl/Approve.lean")))

    def test_draft(self):
        ledger = self.project / ".leanspec/requirements.json"
        self.assertEqual(self.pre("Edit", file_path=str(ledger)), "ask")
        data = json.loads(ledger.read_text())
        data["properties"] = []
        ledger.write_text(json.dumps(data, ensure_ascii=False))
        for name in ["Spec/Domain.lean", "Spec/New.lean", ".leanspec/requirements.json"]:
            self.assertIsNone(self.pre("Write", file_path=str(self.project / name)))
        ledger.write_text("{broken")
        self.assertEqual(self.pre("Edit", file_path=str(self.project / "Spec/Domain.lean")), "ask")

    def test_shell(self):
        for command in ["git add -A && git commit -m x", "python3 .leanspec/gate.py check"]:
            self.assertIsNone(self.pre("Bash", command=command))
        self.assertFalse((self.project / ".leanspec/spec.lock").exists())
