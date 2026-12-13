"""离线回归：不登录、不发消息、不写用户目录或系统设置。"""
import ast
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "app"))
import remote_profile as RP


class ProfileIsolationTests(unittest.TestCase):
    def test_arguments(self):
        args = ["app", "--profile", "default"]
        self.assertEqual(RP.parse_profile(args, {}), "default")
        self.assertEqual(args, ["app"])
        for args, env in ((["app", "--profile"], {}), (["app", "--profile=../bad"], {}),
                          (["app", "--profile", "secondary"], {}),
                          (["app", "--profile", "default", "--profile", "default"], {}),
                          (["app", "--once"], {"ZY_REMOTE_PROFILE": "secondary"})):
            with self.assertRaises(ValueError):
                RP.parse_profile(list(args), env)

    def test_paths_and_names(self):
        legacy = os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"),
                              "ZhongYuToolBox")
        self.assertEqual(RP.PROFILE, "default")
        self.assertEqual(RP.base_dir(), legacy)
        self.assertEqual(RP.output_dir("legacy-out"), "legacy-out")
        self.assertEqual(RP.scoped_name("ZhongYu-Codex-Watch"), "ZhongYu-Codex-Watch")
        self.assertEqual(RP.profile_args(), ["--profile", "default"])

    def test_active_imports_share_profile_paths(self):
        probe = r'''
import sys, os, json
sys.path.insert(0, sys.argv.pop(1))
root = sys.argv.pop(1)
project = sys.argv.pop(1)
import remote_profile as RP
profile = RP.PROFILE
RP.base_dir = lambda: os.path.join(root, profile)
import codex_common, codex_watch, subject_watch, subject_folders, control_commands
import note_pages, send_text, lecture_render, zy_client, zy_upload
from pathlib import Path
expected = RP.base_dir()
assert codex_common.PROJECT == Path(project)
for path in (zy_client.creds_path(), zy_client.state_path(), zy_client.TOKEN_CACHE):
    assert os.path.dirname(path) == expected
assert Path(send_text.OUT_DIR) == Path(codex_watch.OUT) == Path(subject_watch.OUT) == Path(zy_upload.OUT_DIR)
assert Path(send_text.OUT_DIR) == Path(project) / '_out'
assert codex_common.codex_command()[0].lower().endswith('codex.exe')
print(json.dumps({'profile': profile, 'base': expected}))
'''
        with tempfile.TemporaryDirectory(dir=ROOT, prefix="profile-test-") as tmp:
            result = subprocess.run(
                [sys.executable, "-B", "-c", probe, str(ROOT / "app"), tmp, str(ROOT),
                 "--profile", "default"],
                capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout)["profile"], "default")

    def test_sources_compile_and_bootstrap_first(self):
        for file in (ROOT / "app").glob("*.py"):
            source = file.read_text(encoding="utf-8-sig")
            compile(source, str(file), "exec")
        guarded = (
            "codex_common", "codex_watch", "subject_watch", "subject_folders", "control_commands",
            "send_text", "zy_client", "zy_upload",
        )
        for name in guarded:
            tree = ast.parse((ROOT / "app" / (name + ".py")).read_text(encoding="utf-8-sig"))
            imports = [node for node in tree.body if isinstance(node, (ast.Import, ast.ImportFrom))]
            names = [
                alias.name if isinstance(node, ast.Import) else node.module
                for node in imports for alias in node.names
            ]
            self.assertIn("remote_profile", names, name)
            profile_index = next(i for i, imported in enumerate(names)
                                 if imported == "remote_profile")
            business = {"zy_client", "codex_watch", "subject_watch"}
            for index, imported in enumerate(names):
                if imported in business:
                    self.assertLess(profile_index, index, name)


if __name__ == "__main__":
    unittest.main()
