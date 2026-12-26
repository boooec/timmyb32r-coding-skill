"""Exercise ordinary Codex requests through the same hook as Desktop."""

import sqlite3
import subprocess
import unittest
from contextlib import closing
from unittest.mock import patch

import test_hooks
from review_hook import digest, review_status

INITIAL, FINAL = "[review]", "[final-review]"


class RequestTests(unittest.TestCase):
    def setUp(self):
        self.hooks = test_hooks.HookTests()
        self.hooks.setUp()
        self.addCleanup(self.hooks.doCleanups)
        self.root = self.hooks.directory / "fixture"
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        self.source = self.root / "app.py"
        self.source.write_text("value = 0\n")
        self.submit("Поищем варианты")

    def submit(self, prompt):
        self.hooks.root.update(cwd=str(self.root), turn_id=prompt)
        return self.hooks.send("UserPromptSubmit", prompt=prompt)

    def status(self):
        return review_status(self.hooks.directory, digest(self.hooks.root["session_id"]))

    def shell(self, command, name):
        call = dict(tool_name="Bash", tool_use_id=name, tool_input={"command": command})
        before = self.hooks.send("PreToolUse", **call)
        result = subprocess.run(command, cwd=self.root, shell=True, capture_output=True, check=True)
        after = self.hooks.send("PostToolUse", **call, tool_response={"exit_code": result.returncode})
        return before, after

    def test_reads_and_planning_need_no_review(self):
        with closing(sqlite3.connect(self.root / "db")) as db:
            db.execute("create table items(id)")
        for command in ("python3 -B -c 'from pathlib import Path; print(Path(\"app.py\").read_text())'",
                        "sqlite3 -readonly db 'select count(*) from items'"):
            with self.subTest(command=command):
                self.assertEqual(self.shell(command, "read-" + command.split()[0]), ({}, {}))
                self.assertEqual(self.hooks.send("Stop", last_assistant_message="Пока только план."), {})
        self.submit("Что означает [code]?")
        self.assertEqual(self.hooks.send("PostToolUse", tool_name="update_plan"), {})
        self.assertEqual(self.hooks.send("Stop", last_assistant_message="Обсудим [spec] позже."), {})

    def test_same_tool_can_write_even_when_prompt_says_read_only(self):
        self.submit("[no-changes]\nПосмотри")
        command = "python3 -B -c 'from pathlib import Path; Path(\"app.py\").write_text(\"value = 1\")'"
        self.shell(command, "write")
        self.assertEqual(self.source.read_text(), "value = 1")
        self.hooks.assert_blocked()
        self.hooks.complete_pair(INITIAL)
        self.hooks.assert_blocked()
        self.hooks.complete_pair(FINAL)
        self.assertEqual(self.hooks.send("Stop"), {})

    def test_uncertain_shell_never_exempts_an_edit(self):
        for fault in ("no_id", "no_exit", "wrong_call", "different_command", "different_cwd", "running"):
            with self.subTest(fault=fault):
                self.submit(fault)
                call = dict(tool_name="Bash", tool_use_id=fault, tool_input={"command": "python3 -B -c 'print(1)'"})
                if fault == "no_id":
                    del call["tool_use_id"]
                self.hooks.send("PreToolUse", **call)
                result = {"exit_code": 0}
                if fault == "no_exit":
                    result = {"stdout": "partial"}
                elif fault == "wrong_call":
                    call["tool_use_id"] = "other"
                elif fault == "different_command":
                    call["tool_input"] = {"command": "python3 -B -c 'print(2)'"}
                elif fault == "different_cwd":
                    call["cwd"] = str(self.root.parent)
                elif fault == "running":
                    result["session_id"] = 42
                self.hooks.send("PostToolUse", **call, tool_response=result)
                self.hooks.assert_blocked()
                self.hooks.root["session_id"] += "x"

    def test_desktop_shell_wrapper_checks_the_same_project(self):
        call = dict(tool_name="functions.exec_command", tool_use_id="query",
                    tool_input={"cmd": "/bin/zsh -lc 'python3 -B -c \"print(1)\"'", "workdir": "."})
        self.assertEqual(self.hooks.send("PreToolUse", **call), {})
        self.assertEqual(self.hooks.send("PostToolUse", **call, tool_response={"exitCode": 0}), {})
        self.assertEqual(self.hooks.send("Stop"), {})

    def test_progress_during_marked_retry_requires_started_identity_but_not_its_vote(self):
        role = test_hooks.ROLES[0]
        for identified in (False, True):
            for start_first in (False, True):
                with self.subTest(identified=identified, start_first=start_first):
                    self.hooks.root["session_id"] = f"retry-{identified}-{start_first}"
                    self.submit("Проверить правку")
                    self.hooks.failed_launch(role, INITIAL)
                    agent = self.hooks.new_agent(role)
                    marker = self.hooks.retry_marker(role, INITIAL)
                    call = self.hooks.pending_launch(role, INITIAL, identified=identified, marker=marker)
                    if start_first:
                        self.hooks.send("SubagentStart", **agent)
                    self.hooks.send("PostToolUse", **call, tool_response=agent)
                    if not start_first:
                        self.hooks.send("SubagentStart", **agent)
                    self.submit("Сколько осталось?")
                    self.assertEqual(self.hooks.send("Stop", last_assistant_message="Жду ревью."), {})
                    self.assertEqual(self.status()["initial"], 0)
                    self.hooks.finish("CHANGES\n" + marker, **agent)
                    self.assertEqual(self.status()["rejected_rounds"], 1)
                    self.assertEqual(self.status()["initial"], 0)

    def test_unstarted_retry_cannot_be_treated_as_a_known_reader(self):
        role = test_hooks.ROLES[0]
        self.hooks.failed_launch(role, INITIAL)
        agent = self.hooks.new_agent(role)
        self.hooks.retry(role, INITIAL, origin=agent)
        self.submit("Сколько осталось?")
        self.hooks.assert_blocked()

    def test_progress_during_previous_review_is_a_question(self):
        first, peer = self.hooks.launch_pair(INITIAL)
        self.hooks.finish("CHANGES", **first)
        self.submit("Как продвигается ревью?")
        self.assertEqual(self.hooks.send("Stop", last_assistant_message="Жду второй ответ."), {})
        self.hooks.finish("CHANGES", **peer)
        self.assertEqual(self.status()["rejected_rounds"], 1)

    def test_late_changes_belong_to_the_unfinished_task_once(self):
        for number, first_verdict in enumerate(("PASS", "CHANGES"), 1):
            first, peer = self.hooks.launch_pair(INITIAL)
            self.hooks.finish(first_verdict, **first)
            self.submit("Сколько осталось?")
            self.assertEqual(self.hooks.send("Stop"), {})
            self.hooks.finish("CHANGES", **peer)
            self.assertEqual(self.status()["rejected_rounds"], number)
        first, peer = self.hooks.launch_pair(INITIAL)
        self.submit("Ещё один вопрос")
        self.hooks.finish("CHANGES", **peer)
        self.hooks.finish("CHANGES", **first)
        self.assertEqual(self.status()["rejected_rounds"], 3)
        self.assertEqual(self.status()["initial"], 0)

    def test_exhaustion_does_not_block_questions_or_approve_edits(self):
        for _ in range(3):
            self.hooks.complete_pair(INITIAL, "CHANGES")
        self.hooks.assert_closed("Автоповторы остановлены")
        self.submit("Сколько осталось?")
        self.assertEqual(self.hooks.send("PreToolUse", tool_name="Bash", tool_input={"command": "git status"}), {})
        self.assertEqual(self.hooks.send("Stop"), {})
        self.assertEqual(self.status()["rejected_rounds"], 3)
        self.submit("Продолжай")
        self.assertIn("DISPUTED", self.hooks.denied_launch(test_hooks.ROLES[0], INITIAL))
        self.assertNotEqual(self.status()["completion"], "PASS")
        self.submit("Другая задача")
        self.hooks.launch(self.hooks.new_agent(test_hooks.ROLES[0]), task_name="review_new_task", fork_turns="none")
        self.assertEqual(self.status()["rejected_rounds"], 0)
        self.hooks.assert_blocked()

    def test_new_task_marker_preserves_the_budget_boundary_on_retry(self):
        for _ in range(2):
            self.hooks.complete_pair(INITIAL, "CHANGES")
        for role in test_hooks.ROLES:
            self.hooks.failed_launch(role, INITIAL)
        self.submit("Другая задача")
        first, second = test_hooks.ROLES
        denied = self.hooks.spawn(agent_type=first, message=INITIAL, fork_turns="none",
                                  task_name="review_new_task")
        reason = denied["hookSpecificOutput"]["permissionDecisionReason"]
        self.assertEqual(self.status()["rejected_rounds"], 2)
        name = reason.split("task_name=")[1].split(".")[0]
        self.assertTrue(name.startswith("review_new_retry_"))
        marker = "review-id: " + name.split("_")[-1]
        self.assertEqual(self.hooks.spawn(agent_type=first, message=INITIAL + "\n" + marker,
                                          fork_turns="none", task_name=name), {})
        self.assertEqual(self.status()["rejected_rounds"], 0)
        agent = self.hooks.new_agent(first)
        self.hooks.send("SubagentStart", **agent)
        self.hooks.finish("CHANGES\n" + marker, **agent)
        marker = self.hooks.retry(second, INITIAL)
        agent = self.hooks.new_agent(second)
        self.hooks.send("SubagentStart", **agent)
        self.hooks.finish("CHANGES\n" + marker, **agent)
        self.assertEqual(self.status()["rejected_rounds"], 1)
        self.assertNotEqual(self.status()["completion"], "BLOCKED")

    def test_new_task_prefix_cannot_reset_an_active_round(self):
        self.hooks.complete_pair(INITIAL, "CHANGES")
        self.hooks.launch(self.hooks.new_agent(test_hooks.ROLES[0]), task_name="review_new_task", fork_turns="none")
        self.assertEqual(self.status()["rejected_rounds"], 1)
        self.hooks.assert_blocked()

    def test_known_tools_and_status_are_reads_outside_git(self):
        self.root = self.hooks.directory
        self.submit("Проверить состояние")
        for tool, args in (
                ("mcp__codex_apps__github_fetch_file", {"path": "app.py"}),
                ("mcp__codex_apps__github.fetch_file", {"path": "app.py"}),
                ("mcp__arcanum__arcanum_pr_data", {"pr_id": 42}),
                ("mcp__timmy__gate", {"action": "status", "run": "run"}),
                ("Bash", {"command": 'python3 -I -B "$HOME/.local/share/timmy-review/review_hook.py" --status session-a'}),
                ("Bash", {"command": 'sqlite3 -readonly -init /dev/null /data/items.db "SELECT id,name FROM items LIMIT 10"'}),
                ("Bash", {"command": "sqlite3 -readonly -init /dev/null /data/items.db 'SELECT id FROM items LIMIT 10'"})):
            with self.subTest(tool=tool, args=args):
                for event in ("PreToolUse", "PostToolUse"):
                    self.assertEqual(self.hooks.send(event, tool_name=tool, tool_input=args), {})
                self.assertEqual(self.hooks.send("Stop"), {})

    def test_arcadia_never_uses_worktree_snapshots(self):
        self.root = self.hooks.directory / "arcadia"
        self.root.mkdir()
        self.submit("Посмотри")
        command = "python3 -B -c 'print(1)'"
        with patch("review_hook.Path.home", return_value=self.hooks.directory), \
                patch("review_hook.snapshot.fingerprint", return_value="snapshot") as fingerprint:
            self.shell(command, "read")
            fingerprint.assert_not_called()
        self.hooks.assert_blocked()

    def test_only_exact_read_tools_and_commands_bypass_review(self):
        self.root = self.hooks.directory
        for tool, args in (
                ("mcp__other__arcanum_pr_data", {"pr_id": 42}),
                ("functions.mcp__arcanum__arcanum_pr_data", {"pr_id": 42}),
                ("mcp__codex_apps__github_update_file", {"path": "app.py"}),
                ("mcp__timmy__gate", {"action": "check", "run": "run"}),
                ("Bash", {"command": 'python3 -I -B "$HOME/.local/share/timmy-review/review_hook.py" --status session-a >out'}),
                ("Bash", {"command": 'sqlite3 -readonly -init /dev/null /data/items.db ".shell touch out"'}),
                ("Bash", {"command": 'sqlite3 -readonly -init /dev/null /data/items.db "SELECT writefile(1,2) FROM items"'}),
                ("Bash", {"command": 'sqlite3 -readonly -init /dev/null /data/items.db "SELECT id FROM items LIMIT 10" >out'}),
                ("Bash", {"command": 'sqlite3 -readonly -init /dev/null /data/items.db "SELECT id FROM items LIMIT 10; DELETE FROM items"'}),
                ("Bash", {"command": 'sqlite3 -readonly -init /dev/null /data/items.db "SELECT id FROM items LIMIT 10" && touch out'}),
                ("Bash", {"command": 'sqlite3 -readonly -init /dev/null /data/items.db "SELECT id FROM items LIMIT 10" | tee out'}),
                ("Bash", {"command": 'sqlite3 -readonly -init /dev/null /data/items.db "SELECT id FROM items LIMIT 10"\nrm out'})):
            with self.subTest(tool=tool, args=args):
                self.submit(str(args))
                self.hooks.send("PreToolUse", tool_name=tool, tool_input=args)
                self.hooks.assert_blocked()

    def test_chat_deliverable_requires_both_pairs(self):
        for marker in ("[spec]", "[code]"):
            with self.subTest(marker=marker):
                self.submit("Подготовь готовый документ")
                result = dict(last_assistant_message=marker + "\nГотовый результат")
                self.assertEqual(self.hooks.send("Stop", **result).get("decision"), "block")
                self.hooks.complete_pair(INITIAL)
                self.assertEqual(self.hooks.send("Stop", **result).get("decision"), "block")
                self.hooks.complete_pair(FINAL)
                self.assertEqual(self.hooks.send("Stop", **result), {})
                self.assertEqual(self.status()["completion"], "PASS")

    def test_explicit_review_and_question_during_edit(self):
        self.submit("Проведи ревью")
        self.hooks.complete_pair(INITIAL)
        self.hooks.assert_blocked()
        self.hooks.complete_pair(FINAL)
        self.assertEqual(self.hooks.send("Stop"), {})
        self.submit("Исправь")
        self.hooks.send("PostToolUse", tool_name="apply_patch")
        self.hooks.complete_pair(INITIAL)
        self.submit("Сколько осталось?")
        self.assertEqual(self.hooks.send("Stop", last_assistant_message="Остались проверки."), {})
        self.assertEqual(self.status()["initial"], 0)
        self.submit("Продолжай")
        self.hooks.send("PostToolUse", tool_name="apply_patch")
        self.hooks.assert_blocked()

    def test_rejection_count_survives_verified_fix_and_followups(self):
        self.submit("Исправь")
        for version in (1, 2, 3):
            command = f"python3 -m unittest test_case_{version}"
            pair = self.hooks.launch_pair(INITIAL)
            for agent in pair:
                self.hooks.finish(f"CHANGES\nCase {version}\nreview-check: app.py | {command}", **agent)
            self.assertEqual(self.status()["rejected_rounds"], version)
            self.hooks.verified_fix(self.source, version, command)
            self.assertEqual(self.status()["rejected_rounds"], version)
            if version == 2:
                self.assertIn("минимальным решением", self.hooks.send("Stop")["reason"])
                self.hooks.send("Interrupt")
                self.submit("Сколько осталось?")
                self.assertEqual(self.hooks.send("Stop"), {})
                self.submit("Уточнение")
                self.assertEqual(self.hooks.send("Stop"), {})
                self.submit("Продолжай")
                self.assertEqual(self.status()["rejected_rounds"], 2)
        self.assertIn("Не расширяй", self.hooks.send("Stop")["reason"])
        self.assertNotEqual(self.status()["completion"], "PASS")
        self.assertIn("systemMessage", self.hooks.send("Stop", last_assistant_message="DISPUTED\nРиск потери строк."))

    def test_new_task_before_first_rejection_excludes_the_old_peer(self):
        first, peer = self.hooks.launch_pair(INITIAL)
        self.hooks.finish(**first)
        self.submit("Другая задача")
        current = self.hooks.new_agent(test_hooks.ROLES[0])
        self.hooks.launch(current, task_name="review_new_task", fork_turns="none")
        self.hooks.finish(**current)
        self.hooks.finish("CHANGES", **peer)
        self.assertEqual(self.status()["rejected_rounds"], 0)
        self.assertEqual(self.status()["initial"], 1)

    def test_fixes_after_questions_reset_only_the_stall_counter(self):
        for version in (1, 2):
            command = f"python3 -B -m unittest test_case_{version}"
            first, peer = self.hooks.launch_pair(INITIAL)
            self.hooks.finish(**first)
            if version == 2:
                self.submit("Сколько осталось?")
            self.hooks.finish(f"CHANGES\nCase {version}\nreview-check: app.py | {command}", **peer)
            self.submit("Продолжай")
            self.hooks.verified_fix(self.source, version, command, reminder=True)
            self.assertEqual(self.status()["rejected_rounds"], version)
        self.hooks.complete_pair(INITIAL, "CHANGES")
        self.assertEqual(self.status()["rejected_rounds"], 3)
        self.assertNotEqual(self.status()["completion"], "BLOCKED")
        self.assertIn("Не расширяй", self.hooks.send("Stop")["reason"])

    def test_new_task_releases_budget_but_old_pair_cannot_judge_it(self):
        self.hooks.complete_pair(INITIAL, "CHANGES")
        old, peer = self.hooks.launch_pair(INITIAL)
        self.hooks.finish("CHANGES", **old)
        self.submit("Новая задача")
        self.assertEqual(self.status()["rejected_rounds"], 2)
        current = self.hooks.new_agent(test_hooks.ROLES[0])
        self.hooks.launch(current, task_name="review_new_task", fork_turns="none")
        self.hooks.finish(**current)
        self.hooks.finish("CHANGES", **peer)
        self.hooks.send("PostToolUse", tool_name="apply_patch")
        self.assertEqual(self.status()["rejected_rounds"], 0)
        self.hooks.assert_blocked()
        self.hooks.complete_pair(INITIAL)
        self.hooks.complete_pair(FINAL)
        self.assertEqual(self.hooks.send("Stop"), {})

    def test_other_project_starts_with_no_rejections(self):
        self.hooks.complete_pair(INITIAL, "CHANGES")
        self.root = self.hooks.directory / "other"
        self.submit("В другом проекте")
        self.assertEqual(self.status()["rejected_rounds"], 0)
        self.assertEqual(self.hooks.send("Stop"), {})
