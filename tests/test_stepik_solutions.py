import asyncio
import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from stepik_mcp import moderation, server, solution, steps
from stepik_mcp.client import StepikClient, StepikError

ME = 7
GOOD_CODE = "a, b = map(int, input().split())\nprint(a + b)"


class SolutionRunTests(unittest.TestCase):
    def setUp(self):
        self.block = {
            "name": "code",
            "source": {
                "code": steps.DEFAULT_CODE_CHECKER,
                "execution_time_limit": 2,
                "templates_data": "::python3\n::header\nimport sys\n::code\npass\n::footer\n",
                "test_cases": [["5 5\n", "10\n"], ["2 3\n", "5\n"]],
            },
        }

    def test_check_solution_passes_all_tests(self):
        client = StepikClient("", "")
        client.get = lambda endpoint, **params: {
            "step-sources": [{"id": 11, "block": self.block}],
        }
        report = solution.check_step_solution(client, 11, GOOD_CODE)
        self.assertEqual((report["status"], report["step_id"], report["language"]), ("passed", 11, "python3"))
        self.assertEqual((report["passed"], report["total"]), (2, 2))
        self.assertEqual(report["failures"], [])

    def test_check_solution_reports_failure_details(self):
        report = solution.run_code(self.block, "print('wrong')")
        self.assertEqual((report["status"], report["passed"], report["total"]), ("failed", 0, 2))
        self.assertEqual(report["failures"][0]["test"], 1)
        self.assertEqual(report["failures"][0]["expected"], "10\n")

    def test_language_is_required_when_task_has_several(self):
        block = {**self.block, "source": {
            **self.block["source"], "templates_data": "::python3\npass\n::lua\nprint(1)\n",
        }}
        with self.assertRaisesRegex(StepikError, "Укажите language"):
            solution.run_code(block, GOOD_CODE)
        with self.assertRaisesRegex(StepikError, "Язык ruby не найден"):
            solution.run_code(block, GOOD_CODE, "ruby")

    def test_unsupported_or_missing_interpreter_is_not_run(self):
        block = {**self.block, "source": {
            **self.block["source"], "templates_data": "::ruby\nputs 1\n",
        }}
        report = solution.run_code(block, "puts 1", "ruby")
        self.assertEqual(report["status"], "not_run")
        self.assertIn("не поддерживает язык", report["note"])

        with patch.dict(solution.RUNTIMES, {".py": ("python", lambda: None)}):
            report = solution.run_code(self.block, GOOD_CODE)
        self.assertEqual(report["status"], "not_run")
        self.assertIn("Не найден интерпретатор", report["note"])

    def test_non_code_step_is_rejected(self):
        block = {"name": "text", "text": "<p>hi</p>"}
        with self.assertRaisesRegex(StepikError, "только для задач типа code"):
            solution.run_code(block, GOOD_CODE)

    def test_custom_checker_is_noted(self):
        block = {**self.block, "source": {**self.block["source"], "code": "def check(reply, clue): return 1"}}
        self.assertIn("свой checker", solution.run_code(block, GOOD_CODE)["note"])

    def test_rust_missing_rustc_is_not_run(self):
        block = {
            "name": "code",
            "source": {
                "code": steps.DEFAULT_CODE_CHECKER,
                "execution_time_limit": 2,
                "templates_data": "::rust\nfn main() {}\n",
                "test_cases": [["5 5\n", "10\n"]],
            },
        }
        with patch.dict(solution.RUNTIMES, {".rs": ("rust", lambda: None)}):
            report = solution.run_code(block, "fn main() {}")
        self.assertEqual(report["status"], "not_run")
        self.assertIn("Не найден интерпретатор", report["note"])

    @unittest.skipUnless(shutil.which("rustc"), "rustc not installed")
    def test_rust_solution_passes_fails_and_reports_compile_error(self):
        block = {
            "name": "code",
            "source": {
                "code": steps.DEFAULT_CODE_CHECKER,
                "execution_time_limit": 2,
                "templates_data": "::rust\nfn main() {}\n",
                "test_cases": [["5 5\n", "10\n"], ["2 3\n", "5\n"]],
            },
        }
        good_rust = (
            "use std::io;\n"
            "fn main() {\n"
            "    let mut s = String::new();\n"
            "    io::stdin().read_line(&mut s).unwrap();\n"
            "    let mut it = s.split_whitespace().map(|x| x.parse::<i32>().unwrap());\n"
            "    println!(\"{}\", it.next().unwrap() + it.next().unwrap());\n"
            "}\n"
        )
        passed = solution.run_code(block, good_rust)
        self.assertEqual((passed["status"], passed["passed"], passed["total"], passed["language"]),
                         ("passed", 2, 2, "rust"))
        self.assertEqual(passed["failures"], [])

        failed = solution.run_code(block, 'fn main() { println!("0"); }\n')
        self.assertEqual((failed["status"], failed["passed"], failed["total"]), ("failed", 0, 2))
        self.assertEqual(failed["failures"][0]["expected"], "10\n")

        broken = solution.run_code(block, "fn main() { let x: i32 = \"oops\"; }\n")
        self.assertEqual((broken["status"], broken["passed"], broken["total"]), ("failed", 0, 2))
        self.assertIn("compile_error", broken)
        self.assertIn("E0308", broken["compile_error"])


class SolutionPublishingTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(dir=os.environ.get("STEPIK_MCP_TEST_TMPDIR"))
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name) / "Courses"
        environment = patch.dict(os.environ, {"COURSE_WORKSPACE_ROOT": str(self.root), "ALLOWED_WRITE_COURSES": "1"})
        environment.start()
        self.addCleanup(environment.stop)

        self.block = {
            "name": "code",
            "source": {
                "code": steps.DEFAULT_CODE_CHECKER,
                "execution_time_limit": 2,
                "templates_data": "::python3\nprint(1)\n",
                "test_cases": [["5 5\n", "10\n"]],
            },
        }
        self.text_block = {"name": "text", "text": "<p>theory</p>"}
        self.steps = [
            {"id": 11, "lesson": 1000, "position": 1, "actions": {"submit": "#", "comment": "#"},
             "discussion_threads": ["77-11-1", "77-11-2"]},
            {"id": 12, "lesson": 1000, "position": 2, "actions": {"comment": "#"},
             "discussion_threads": ["77-12-1"]},
        ]
        self.sections = [{"id": 10, "course": 1}]
        self.units = [{"id": 100, "lesson": 1000, "section": 10}]
        self.sources = [
            {"id": 11, "lesson": 1000, "block": self.block},
            {"id": 12, "lesson": 1000, "block": self.text_block},
        ]
        self.submissions = [
            {"id": 501, "status": "correct", "score": 1.0, "attempt": 601, "user": ME, "step": 11},
            {"id": 502, "status": "wrong", "score": 0.0, "attempt": 602, "user": ME, "step": 11},
            {"id": 503, "status": "correct", "score": 1.0, "attempt": 603, "user": 99, "step": 11},
        ]
        self.comments = []
        self.posts = []
        self.puts = []
        self.attempts = []
        self.next_status = "correct"
        self.next_attempt_id = 700
        self.next_submission_id = 900
        self.next_comment_id = 300

        self.client = StepikClient("", "")
        self.client.get = self.get
        self.client.by_ids = self.by_ids
        self.client.post = self.post
        self.client.put = self.put

    def by_ids(self, endpoint, ids, key=None):
        table = {
            "steps": self.steps, "sections": self.sections, "step-sources": self.sources,
            "submissions": [{k: v for k, v in row.items() if k not in ("user", "step")} for row in self.submissions],
        }[endpoint]
        return [row for row in table if row["id"] in ids]

    def get(self, endpoint, **params):
        if endpoint == "stepics/1":
            return {"users": [{"id": ME}]}
        if endpoint == "steps":
            return {"steps": [row for row in self.steps if row["id"] in params.get("ids", [])]}
        if endpoint == "step-sources":
            return {"step-sources": [row for row in self.sources if row["id"] in params.get("ids", [])]}
        if endpoint == "sections":
            return {"sections": [row for row in self.sections if row["id"] in params.get("ids", [])]}
        if endpoint == "units":
            return {"units": [row for row in self.units if row["lesson"] == params.get("lesson")]}
        if endpoint == "submissions":
            if "ids" in params:
                ids = params["ids"]
                rows = [{k: v for k, v in row.items() if k not in ("user", "step")}
                        for row in self.submissions if row["id"] in ids]
            else:
                rows = [row for row in self.submissions
                        if row["step"] == params.get("step") and row["user"] == params.get("user")]
            return {"submissions": rows, "meta": {"has_next": False}}
        if endpoint == "comments":
            ids = params.get("ids", [])
            return {"comments": [row for row in self.comments if row["id"] in ids]}
        raise AssertionError(f"unexpected GET {endpoint} {params}")

    def post(self, endpoint, payload):
        self.posts.append((endpoint, payload))
        if endpoint == "attempts":
            attempt = {"id": self.next_attempt_id, "step": payload["attempt"]["step"], "user": ME, "status": "active"}
            self.next_attempt_id += 1
            self.attempts.append(attempt)
            return {"attempts": [attempt]}
        if endpoint == "submissions":
            attempt_id = payload["submission"]["attempt"]
            attempt = next(row for row in self.attempts if row["id"] == attempt_id)
            row = {"id": self.next_submission_id, "status": self.next_status, "score": 1.0 if self.next_status == "correct" else 0.0,
                   "reply": payload["submission"]["reply"], "attempt": attempt_id, "user": ME, "step": attempt["step"]}
            self.next_submission_id += 1
            self.submissions.append(row)
            return {"submissions": [{k: v for k, v in row.items() if k not in ("user", "step")}]}
        if endpoint == "comments":
            comment = payload["comment"]
            row = {"id": self.next_comment_id, "target": comment["target"], "parent": comment.get("parent"),
                   "text": comment["text"], "thread": comment.get("thread"), "submission": comment.get("submission"),
                   "is_pinned": False, "user": ME}
            self.next_comment_id += 1
            self.comments.append(row)
            return {"comments": [row]}
        raise AssertionError(f"unexpected POST {endpoint}")

    def put(self, endpoint, payload):
        self.puts.append((endpoint, payload))
        cid = int(endpoint.rsplit("/", 1)[1])
        row = next(item for item in self.comments if item["id"] == cid)
        row["is_pinned"] = bool(payload["comment"].get("is_pinned"))
        return {"comments": [row]}

    def plan(self, **kwargs):
        params = {"step_id": 11, "text": "Решение:\n\n```python\nprint(10)\n```"}
        params.update(kwargs)
        return moderation.plan_publish_solution(self.client, **params)

    def test_plan_with_existing_submission_does_not_write(self):
        result = self.plan(submission_id=501)
        self.assertEqual((result["status"], result["course_id"], result["thread"], result["pin"]), ("planned", 1, "solutions", True))
        self.assertEqual(result["submission"], {"mode": "existing", "id": 501})
        self.assertEqual(result["confirm_sha256"], result["confirm_sha256"].strip())
        self.assertEqual(self.posts, [])
        self.assertEqual(self.puts, [])
        listing = Path(result["list_path"]).read_text(encoding="utf-8")
        self.assertIn("существующее submission 501", listing)
        self.assertIn("Решение:", listing)

    def test_plan_rejects_wrong_foreign_or_ambiguous_submission(self):
        with self.assertRaisesRegex(StepikError, "SUBMISSION_NOT_CORRECT"):
            self.plan(submission_id=502)
        with self.assertRaisesRegex(StepikError, "не найдено среди решений"):
            self.plan(submission_id=503)
        with self.assertRaisesRegex(StepikError, "Укажите что-то одно"):
            self.plan(submission_id=501, code=GOOD_CODE)

    def test_plan_with_code_checks_locally_and_refuses_failing(self):
        result = self.plan(code=GOOD_CODE)
        self.assertEqual(result["submission"]["mode"], "new")
        self.assertEqual(result["submission"]["language"], "python3")
        self.assertEqual(result["submission"]["local_check"]["status"], "passed")
        self.assertEqual(self.posts, [])
        with self.assertRaisesRegex(StepikError, "SOLUTION_FAILED"):
            self.plan(code="print('wrong')")
        self.assertEqual(self.posts, [])

    def test_plan_rejects_text_step_and_missing_thread(self):
        with self.assertRaisesRegex(StepikError, "не задание"):
            self.plan(step_id=12, submission_id=501)
        self.steps[0]["discussion_threads"] = ["77-11-1"]
        with self.assertRaisesRegex(StepikError, "нет вкладки"):
            self.plan(submission_id=501)

    def test_apply_requires_confirm_hash(self):
        planned = self.plan(submission_id=501)
        with self.assertRaisesRegex(StepikError, "PUBLISH_NOT_CONFIRMED"):
            moderation.apply_publish_solution(self.client, 1, planned["plan_id"], "bad")
        self.assertEqual(self.posts, [])
        self.assertEqual(self.puts, [])

    def test_apply_posts_solution_comment_and_pins(self):
        planned = self.plan(submission_id=501)
        result = moderation.apply_publish_solution(self.client, 1, planned["plan_id"], planned["confirm_sha256"])
        self.assertEqual((result["status"], result["pinned"], result["submission_id"], result["comment_id"]),
                         ("published", True, 501, 300))
        self.assertEqual(result["step_url"], "https://stepik.org/lesson/1000/step/1")
        self.assertEqual(self.posts[0][0], "comments")
        comment = self.posts[0][1]["comment"]
        self.assertEqual((comment["target"], comment["thread"], comment["submission"], comment["parent"]),
                         (11, "solutions", 501, None))
        self.assertIn("<pre><code", comment["text"])
        self.assertEqual(self.puts[0][0], "comments/300")
        self.assertTrue(self.puts[0][1]["comment"]["is_pinned"])
        self.assertTrue(Path(result["snapshot"]).is_file())
        log = (self.root / "course-1" / "logs" / "stepik-write.log").read_text(encoding="utf-8")
        self.assertIn('"publish_solution_comment"', log)
        self.assertIn('"pin_comment"', log)
        with self.assertRaisesRegex(StepikError, "уже применён"):
            moderation.apply_publish_solution(self.client, 1, planned["plan_id"], planned["confirm_sha256"])
        self.assertEqual(len(self.posts), 1)
        self.assertEqual(len(self.puts), 1)

    def test_apply_creates_attempt_submission_comment_and_pin(self):
        planned = self.plan(code=GOOD_CODE)
        result = moderation.apply_publish_solution(self.client, 1, planned["plan_id"], planned["confirm_sha256"])
        self.assertEqual((result["status"], result["pinned"]), ("published", True))
        endpoints = [endpoint for endpoint, _ in self.posts]
        self.assertEqual(endpoints, ["attempts", "submissions", "comments"])
        self.assertEqual(self.posts[0][1], {"attempt": {"step": 11}})
        self.assertEqual(self.posts[1][1], {"submission": {"attempt": 700, "reply": {"code": GOOD_CODE, "language": "python3"}}})
        created_submission = result["submission_id"]
        self.assertEqual(self.posts[2][1]["comment"]["submission"], created_submission)
        plan = json.loads(Path(planned["plan_path"]).read_text(encoding="utf-8"))
        self.assertEqual((plan["attempt_id"], plan["submission_id"], plan["pinned"]), (700, created_submission, True))
        log = (self.root / "course-1" / "logs" / "stepik-write.log").read_text(encoding="utf-8")
        self.assertIn('"create_submission"', log)

    def test_wrong_submission_is_not_commented_and_plan_fails(self):
        planned = self.plan(code=GOOD_CODE)
        self.next_status = "wrong"
        with self.assertRaisesRegex(StepikError, "SOLUTION_NOT_CORRECT"):
            moderation.apply_publish_solution(self.client, 1, planned["plan_id"], planned["confirm_sha256"])
        self.assertEqual([endpoint for endpoint, _ in self.posts], ["attempts", "submissions"])
        self.assertEqual(self.puts, [])
        with self.assertRaisesRegex(StepikError, "PLAN_FAILED"):
            moderation.apply_publish_solution(self.client, 1, planned["plan_id"], planned["confirm_sha256"])

    def test_pin_failure_is_partial_and_retry_pins_existing_comment(self):
        planned = self.plan(submission_id=501)
        original_put = self.client.put
        calls = {"count": 0}

        def flaky_put(endpoint, payload):
            calls["count"] += 1
            if calls["count"] == 1:
                raise StepikError("Stepik вернул 500 на PUT comments/300")
            return original_put(endpoint, payload)

        self.client.put = flaky_put
        first = moderation.apply_publish_solution(self.client, 1, planned["plan_id"], planned["confirm_sha256"])
        self.assertEqual((first["status"], first["pinned"], first["comment_id"]), ("partial", False, 300))
        self.assertEqual(len([p for p in self.posts if p[0] == "comments"]), 1)
        second = moderation.apply_publish_solution(self.client, 1, planned["plan_id"], planned["confirm_sha256"])
        self.assertEqual((second["status"], second["pinned"], second["comment_id"]), ("published", True, 300))
        self.assertEqual(len([p for p in self.posts if p[0] == "comments"]), 1)

    def test_pin_false_skips_put(self):
        planned = self.plan(submission_id=501, pin=False)
        result = moderation.apply_publish_solution(self.client, 1, planned["plan_id"], planned["confirm_sha256"])
        self.assertEqual((result["status"], result["pinned"]), ("published", False))
        self.assertEqual(self.puts, [])

    def test_course_outside_allowlist(self):
        with patch.dict(os.environ, {"ALLOWED_WRITE_COURSES": "2"}):
            with self.assertRaisesRegex(StepikError, "WRITE_NOT_ALLOWED"):
                self.plan(submission_id=501)

    def test_new_tools_are_registered_with_annotations(self):
        tools = {tool.name: tool for tool in asyncio.run(server.mcp.list_tools())}
        self.assertTrue({"stepik_check_solution", "stepik_plan_publish_solution",
                         "stepik_apply_publish_solution"} <= set(tools))
        self.assertTrue(tools["stepik_plan_publish_solution"].annotations.read_only_hint)
        self.assertFalse(tools["stepik_apply_publish_solution"].annotations.read_only_hint)
        self.assertFalse(tools["stepik_apply_publish_solution"].annotations.destructive_hint)


if __name__ == "__main__":
    unittest.main()
