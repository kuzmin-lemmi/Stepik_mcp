import asyncio
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from stepik_mcp import publish, render, server, workspace as sw
from stepik_mcp.client import StepikClient, StepikError


class LessonPublicFixture(unittest.TestCase):
    """Курс из двух модулей и фейковый Stepik, который хранит is_public уроков."""

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(dir=os.environ.get("STEPIK_MCP_TEST_TMPDIR"))
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name) / "Courses"
        environment = patch.dict(os.environ, {"COURSE_WORKSPACE_ROOT": str(self.root),
                                              "ALLOWED_WRITE_COURSES": "1"})
        environment.start()
        self.addCleanup(environment.stop)
        self.data = {
            "courses": [{"id": 1, "title": "Course", "sections": [10, 20]}],
            "sections": [
                {"id": 10, "course": 1, "title": "Module 1", "position": 1, "units": [100, 101]},
                {"id": 20, "course": 1, "title": "Module 2", "position": 2, "units": [200]},
            ],
            "units": [
                {"id": 100, "lesson": 1000, "section": 10, "position": 1},
                {"id": 101, "lesson": 1001, "section": 10, "position": 2},
                {"id": 200, "lesson": 2000, "section": 20, "position": 1},
            ],
            "lessons": [
                {"id": 1000, "title": "Lesson A", "steps": [11], "is_public": True, "is_comments_enabled": True},
                {"id": 1001, "title": "Lesson B", "steps": [12], "is_public": False, "is_comments_enabled": True},
                {"id": 2000, "title": "Lesson C", "steps": [13], "is_public": False, "is_comments_enabled": True},
            ],
            "step-sources": [
                {"id": 11, "lesson": 1000, "block": {"name": "text", "text": "<p>A</p>"}},
                {"id": 12, "lesson": 1001, "block": {"name": "text", "text": "<p>B</p>"}},
                {"id": 13, "lesson": 2000, "block": {"name": "text", "text": "<p>C</p>"}},
            ],
        }
        self.client = StepikClient("", "")
        self.client.get = Mock(side_effect=self.get)
        self.client.put = Mock(side_effect=self.put)
        self.client.post = Mock(side_effect=AssertionError("post"))
        self.client.delete = Mock(side_effect=AssertionError("delete"))
        sw.cache_lesson(self.client, 1, "1.1")
        self.folder = self.root / "course-1"

    def get(self, endpoint, **params):
        if endpoint == "stepics/1":
            return {"users": [{"id": 7}]}
        rows = self.data[endpoint]
        if "lesson" in params:
            return {endpoint: [row for row in rows if row.get("lesson") == params["lesson"]]}
        return {endpoint: [row for row in rows if row["id"] in params["ids"]]}

    def put(self, endpoint, payload):
        self.assertEqual(endpoint.rsplit("/", 1)[0], "lessons")
        row = self.lesson(int(endpoint.rsplit("/", 1)[1]))
        lesson = payload["lesson"]
        self.assertIn("title", lesson)  # Stepik не принимает PUT lessons без title
        row.update(lesson)
        return {"lessons": [row]}

    def lesson(self, lesson_id):
        return next(row for row in self.data["lessons"] if row["id"] == lesson_id)

    def plan(self, public, **kwargs):
        return publish.plan_set_lesson_public(self.client, 1, public, **kwargs)

    def apply(self, plan):
        return publish.apply_push(self.client, 1, plan["plan_id"])


class LessonPublicPlanTests(LessonPublicFixture):
    def test_plan_all_lessons_reports_only_changes(self):
        plan = self.plan(False)
        self.assertEqual(plan["status"], "planned")
        self.assertEqual(plan["public"], False)
        self.assertEqual(plan["changes"], [{
            "lesson_position": "1.1", "lesson_id": 1000, "title": "Lesson A",
            "is_public": {"было": True, "станет": False},
        }])
        self.assertEqual(plan["unchanged"], ["1.2", "2.1"])
        self.assertTrue((self.folder / ".stepik/plans" / f"{plan['plan_id']}.json").is_file())
        self.client.put.assert_not_called()

    def test_nothing_to_push_when_state_matches(self):
        result = self.plan(False, lesson_positions=["1.2"])
        self.assertEqual(result["status"], "nothing_to_push")
        self.assertEqual(result["unchanged"], ["1.2"])
        self.assertEqual(list((self.folder / ".stepik/plans").glob("*.json")), [])
        self.client.put.assert_not_called()

    def test_module_position_and_lesson_positions(self):
        plan = self.plan(True, module_position=2)
        self.assertEqual([change["lesson_position"] for change in plan["changes"]], ["2.1"])
        plan = self.plan(True, lesson_positions=["1.2", "2.1"])
        self.assertEqual([change["lesson_position"] for change in plan["changes"]], ["1.2", "2.1"])
        self.assertEqual(plan["changes"][0]["is_public"], {"было": False, "станет": True})

    def test_invalid_arguments(self):
        for public in (1, 0, "true", None):
            with self.subTest(public=public), self.assertRaisesRegex(StepikError, "public"):
                self.plan(public)
        with self.assertRaisesRegex(StepikError, "что-то одно"):
            self.plan(True, lesson_positions=["1.2"], module_position=1)
        with self.assertRaisesRegex(StepikError, "нет модуля"):
            self.plan(True, module_position=9)
        with self.assertRaisesRegex(StepikError, "нет в структуре"):
            self.plan(True, lesson_positions=["9.9"])
        for bad in ([], "1.2", ["1"], ["0.1"], [12]):
            with self.subTest(bad=bad), self.assertRaises(StepikError):
                self.plan(True, lesson_positions=bad)

    def test_writes_require_allowlist(self):
        with patch.dict(os.environ, {"ALLOWED_WRITE_COURSES": ""}):
            with self.assertRaisesRegex(StepikError, "WRITE_NOT_ALLOWED"):
                self.plan(True, lesson_positions=["1.2"])
        self.client.put.assert_not_called()


class LessonPublicApplyTests(LessonPublicFixture):
    def test_apply_opens_lessons_with_snapshot_and_log(self):
        plan = self.plan(True, lesson_positions=["1.2", "2.1"])
        self.assertEqual([change["lesson_position"] for change in plan["changes"]], ["1.2", "2.1"])
        result = self.apply(plan)
        self.assertEqual(result["status"], "published")
        self.assertEqual(result["kind"], "set_lesson_public")
        self.assertTrue(self.lesson(1001)["is_public"])
        self.assertTrue(self.lesson(2000)["is_public"])
        self.assertEqual(result["done"], [
            {"op": "set_lesson_public", "lesson_id": 1001, "lesson_position": "1.2", "is_public": True},
            {"op": "set_lesson_public", "lesson_id": 2000, "lesson_position": "2.1", "is_public": True},
        ])
        snapshot = json.loads(Path(result["snapshot"]).read_text(encoding="utf-8"))
        self.assertEqual([(row["lesson_id"], row["is_public"]) for row in snapshot["lessons"]],
                         [(1001, False), (2000, False)])
        self.assertEqual(self.client.put.call_args_list[0].args,
                         ("lessons/1001", {"lesson": {"title": "Lesson B", "is_public": True}}))
        log = [json.loads(line) for line in
               (self.folder / "logs/stepik-write.log").read_text(encoding="utf-8").splitlines()]
        self.assertEqual([(row["operation"], row["lesson_id"], row["new_public"]) for row in log],
                         [("set_lesson_public", 1001, True), ("set_lesson_public", 2000, True)])
        with self.assertRaisesRegex(StepikError, "уже применён"):
            self.apply(plan)
        self.assertEqual(self.plan(True, lesson_positions=["1.2", "2.1"])["status"], "nothing_to_push")

    def test_apply_closes_demo_access(self):
        plan = self.plan(False, lesson_positions=["1.1"])
        self.assertEqual([change["lesson_position"] for change in plan["changes"]], ["1.1"])
        result = self.apply(plan)
        self.assertEqual(result["status"], "published")
        self.assertFalse(self.lesson(1000)["is_public"])
        self.assertIn("закрыты", result["note"])

    def test_apply_opens_demo_access_for_module(self):
        plan = self.plan(True, module_position=2)
        result = self.apply(plan)
        self.assertEqual(result["status"], "published")
        self.assertTrue(self.lesson(2000)["is_public"])
        self.assertFalse(self.lesson(1001)["is_public"])
        self.assertIn("без записи на курс", result["note"])

    def test_remote_change_after_plan_blocks_apply(self):
        plan = self.plan(True, lesson_positions=["1.2"])
        self.lesson(1001)["is_public"] = True
        with self.assertRaisesRegex(StepikError, "REMOTE_CHANGED"):
            self.apply(plan)
        self.client.put.assert_not_called()

    def test_lesson_removed_from_course_after_plan_blocks_apply(self):
        plan = self.plan(True, lesson_positions=["1.2"])
        unit = next(row for row in self.data["units"] if row["id"] == 101)
        self.data["units"].remove(unit)
        self.data["sections"][0]["units"].remove(101)
        with self.assertRaisesRegex(StepikError, "REMOTE_CHANGED"):
            self.apply(plan)
        self.client.put.assert_not_called()

    def test_current_title_is_sent_on_apply(self):
        plan = self.plan(True, lesson_positions=["1.2"])
        self.lesson(1001)["title"] = "Lesson B renamed"
        self.apply(plan)
        self.assertEqual(self.client.put.call_args.args,
                         ("lessons/1001", {"lesson": {"title": "Lesson B renamed", "is_public": True}}))
        self.assertEqual(self.lesson(1001)["title"], "Lesson B renamed")


class PublicOutlineTests(LessonPublicFixture):
    def test_course_outline_shows_demo_access(self):
        text = render.render_course(self.client, 1)
        self.assertIn("Lesson A** — `lesson/1000`, шагов: 1, демо-доступ: открыт", text)
        self.assertIn("Lesson B** — `lesson/1001`, шагов: 1, демо-доступ: закрыт", text)

    def test_tool_is_registered_as_read_only(self):
        tools = {tool.name: tool for tool in asyncio.run(server.mcp.list_tools())}
        self.assertIn("stepik_plan_set_lesson_public", tools)
        self.assertTrue(tools["stepik_plan_set_lesson_public"].annotations.read_only_hint)


if __name__ == "__main__":
    unittest.main()
