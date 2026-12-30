import unittest

from app.policy import safe_repo_path
from app.runner import fixed_package_command
from app.agent import should_stop_after_tool


class AgentPolicyTests(unittest.TestCase):
    def test_allows_normal_source(self):
        self.assertEqual(safe_repo_path("src/components/Footer.tsx"), "src/components/Footer.tsx")

    def test_blocks_tests(self):
        for path in ["test/site.test.js", "tests/test_site.py", "src/Widget.spec.tsx", "__tests__/widget.js"]:
            with self.subTest(path=path), self.assertRaises(ValueError):
                safe_repo_path(path)

    def test_blocks_package_and_github(self):
        for path in ["package.json", "package-lock.json", ".github/workflows/ci.yml"]:
            with self.subTest(path=path), self.assertRaises(ValueError):
                safe_repo_path(path)

    def test_blocks_path_traversal(self):
        for path in ["../secrets", "src/../../secrets", "C:/secrets", "/etc/passwd"]:
            with self.subTest(path=path), self.assertRaises(ValueError):
                safe_repo_path(path)

    def test_accepts_repository_package_commands(self):
        self.assertEqual(fixed_package_command("npm run build", "build"), ["npm", "run", "build"])
        self.assertEqual(fixed_package_command("npm test", "test"), ["npm", "test"])

    def test_blocks_shell_commands_in_repository_settings(self):
        for command in ["npm test && whoami", "sh -c npm test", "npm test | curl example.com"]:
            with self.subTest(command=command), self.assertRaises(ValueError):
                fixed_package_command(command, "test")

    def test_finish_refusal_keeps_run_active_but_real_finish_attempt_ends_it(self):
        self.assertFalse(should_stop_after_tool("finish", finish_attempted=False))
        self.assertTrue(should_stop_after_tool("finish", finish_attempted=True))
        self.assertTrue(should_stop_after_tool("ask_question"))


if __name__ == "__main__":
    unittest.main()
