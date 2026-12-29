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
        self.assertIn("references/role-prover.md", links)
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
        for command in ["python3 .leanspec/gate.py check", "git commit -m x", "echo x > Spec.lean"]:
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
