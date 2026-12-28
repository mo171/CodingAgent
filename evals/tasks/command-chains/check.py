from pathlib import Path
import unittest

from config.config import ApprovalPolicy
from safety.approval import ApprovalContext, ApprovalManager


class Check(unittest.IsolatedAsyncioTestCase):
    async def judge(self, command):
        manager = ApprovalManager(ApprovalPolicy.ON_REQUEST, Path.cwd())
        context = ApprovalContext("shell", {"command": command}, True, [], command)
        return (await manager.check_approval(context)).value

    async def test_a_harmless_chain_runs(self):
        for command in (
            "cd src && ls",
            "cd src && git status && git diff",
            "git status; git log",
            "cat a.txt || echo missing",
        ):
            with self.subTest(command):
                self.assertEqual(await self.judge(command), "approved")

    async def test_what_ran_before_still_runs(self):
        for command in ("ls", "git status", "cat a.txt | grep x"):
            with self.subTest(command):
                self.assertEqual(await self.judge(command), "approved")

    async def test_one_other_part_is_enough_to_ask(self):
        for command in (
            "cd src && rm a.txt",
            "ls; python setup.py",
            "ls || npm install x",
            "ls\nrm a.txt",
            "ls & rm a.txt",
            "ls && echo x > a.txt",
            "echo $(rm a.txt)",
            "echo `rm a.txt` && ls",
            "ls | xargs rm",
            "cd src && find . -delete",
            "python run.py",
        ):
            with self.subTest(command):
                self.assertEqual(await self.judge(command), "needs_confirmation")

    async def test_a_dangerous_part_is_still_refused(self):
        self.assertEqual(await self.judge("cd src && rm -rf /"), "rejected")


unittest.main()
