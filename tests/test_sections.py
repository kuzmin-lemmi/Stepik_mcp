import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from stepik_mcp import publish, workspace as sw
from stepik_mcp.client import StepikClient, StepikError


class SectionFixture(unittest.TestCase):
    """Курс с двумя модулями и фейковый Stepik, который не сдвигает соседние модули и уроки."""

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(dir=os.environ.get("STEPIK_MCP_TEST_TMPDIR"))
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name) / "Courses"
        environment = patch.dict(
            os.environ,
            {"COURSE_WORKSPACE_ROOT": str(self.root), "ALLOWED_WRITE_COURSES": "1"},
        )
        environment.start()
        self.addCleanup(environment.stop)
        self.next_section_id = 30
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
                {"id": 1000, "title": "Lesson 1", "steps": [11]},
                {"id": 1001, "title": "Lesson 2", "steps": []},
                {"id": 2000, "title": "Lesson 3", "steps": []},
            ],
            "step-sources": [
                {"id": 11, "lesson": 1000, "block": {"name": "text", "text": "<p>Theory</p>"}},
            ],
        }
        self.client = StepikClient("", "")
        self.client.get = Mock(side_effect=self.get)
        self.client.post = Mock(side_effect=self.post)
        self.client.put = Mock(side_effect=self.put)
        self.client.delete = Mock(side_effect=self.delete)
        sw.pull_course(self.client, 1)
        self.folder = self.root / "course-1"

    def get(self, endpoint, **params):
        if endpoint == "stepics/1":
            return {"users": [{"id": 7}]}
        if "lesson" in params:
            return {endpoint: [row for row in self.data[endpoint] if row["lesson"] == params["lesson"]]}
        return {endpoint: [row for row in self.data[endpoint] if row["id"] in params["ids"]]}

    def resort_sections(self):
        rows = {row["id"]: row for row in self.data["sections"]}
        self.data["courses"][0]["sections"] = sorted(
            self.data["courses"][0]["sections"],
            key=lambda sid: (rows[sid]["position"], sid),
        )

    def resort_units(self, section_id):
        section = next(row for row in self.data["sections"] if row["id"] == section_id)
        rows = {row["id"]: row for row in self.data["units"]}
        section["units"] = sorted(section["units"], key=lambda uid: (rows[uid]["position"], uid))

    def post(self, endpoint, payload):
        self.assertEqual(endpoint, "sections")
        sid = self.next_section_id
        self.next_section_id += 10
        section = {"id": sid, "units": [], **payload["section"]}
        self.data["sections"].append(section)
        self.data["courses"][0]["sections"].append(sid)
        self.resort_sections()
        return {"sections": [section]}

    def put(self, endpoint, payload):
        kind, number = endpoint.split("/")
        oid = int(number)
        if kind == "sections":
            row = next(item for item in self.data["sections"] if item["id"] == oid)
            row.update(payload["section"])
            self.resort_sections()
            return {"sections": [row]}
        self.assertEqual(kind, "units")
        row = next(item for item in self.data["units"] if item["id"] == oid)
        old_section = row["section"]
        new_section = payload["unit"]["section"]
        row["section"] = new_section
        row["position"] = payload["unit"]["position"]
        if old_section != new_section:
            old_sec_row = next(item for item in self.data["sections"] if item["id"] == old_section)
            new_sec_row = next(item for item in self.data["sections"] if item["id"] == new_section)
            old_sec_row["units"].remove(oid)
            new_sec_row["units"].append(oid)
            self.resort_units(old_section)
        self.resort_units(new_section)
        return {"units": [row]}

    def delete(self, endpoint):
        raise AssertionError(f"Unexpected DELETE {endpoint}")

    def section_order(self):
        rows = {row["id"]: row for row in self.data["sections"]}
        return [
            (rows[sid]["id"], rows[sid]["title"], rows[sid]["position"])
            for sid in self.data["courses"][0]["sections"]
        ]

    def unit_order(self, section_id):
        section = next(row for row in self.data["sections"] if row["id"] == section_id)
        rows = {row["id"]: row for row in self.data["units"]}
        return [(rows[uid]["lesson"], rows[uid]["position"]) for uid in section["units"]]


class SectionPlanTests(SectionFixture):
    def test_create_section_at_end(self):
        plan = publish.plan_create_section(self.client, 1, "Module 3")
        self.assertEqual((plan["status"], plan["position"], plan["title"]), ("planned", 3, "Module 3"))
        self.client.post.assert_not_called()

        result = publish.apply_push(self.client, 1, plan["plan_id"])
        self.assertEqual((result["status"], result["section_id"], result["position"]), ("published", 30, 3))
        self.assertEqual(
            self.section_order(),
            [(10, "Module 1", 1), (20, "Module 2", 2), (30, "Module 3", 3)],
        )
        manifest = json.loads((self.folder / ".course.json").read_text(encoding="utf-8"))
        self.assertEqual([m["section_id"] for m in manifest["modules"]], [10, 20, 30])
        self.assertTrue((self.folder / manifest["modules"][2]["path"]).is_dir())

    def test_create_section_in_middle_shifts_neighbors(self):
        plan = publish.plan_create_section(self.client, 1, "Inserted", position=2)
        self.assertIn("сдвинутся", plan["note"])
        result = publish.apply_push(self.client, 1, plan["plan_id"])
        self.assertEqual(result["position"], 2)
        self.assertEqual(
            self.section_order(),
            [(10, "Module 1", 1), (30, "Inserted", 2), (20, "Module 2", 3)],
        )
        manifest = json.loads((self.folder / ".course.json").read_text(encoding="utf-8"))
        self.assertIn("3.1", manifest["lessons"])
        self.assertEqual(manifest["lessons"]["3.1"]["lesson_id"], 2000)

    def test_update_section_rename_and_move(self):
        plan = publish.plan_update_section(self.client, 1, 2, title="Renamed", new_position=1)
        self.assertEqual(plan["rename"], {"было": "Module 2", "станет": "Renamed"})
        self.assertEqual(plan["move"], {"было": 2, "станет": 1})
        self.client.put.assert_not_called()

        result = publish.apply_push(self.client, 1, plan["plan_id"])
        self.assertEqual((result["status"], result["title"], result["position"]), ("published", "Renamed", 1))
        self.assertEqual(
            self.section_order(),
            [(20, "Renamed", 1), (10, "Module 1", 2)],
        )

    def test_update_section_noop_returns_nothing_to_push(self):
        result = publish.plan_update_section(self.client, 1, 1, title="Module 1", new_position=1)
        self.assertEqual(result["status"], "nothing_to_push")

    def test_section_changed_after_plan_raises_remote_changed(self):
        plan = publish.plan_update_section(self.client, 1, 1, title="New Name")
        self.data["sections"][0]["title"] = "Edited Remotely"
        with self.assertRaises(StepikError):
            publish.apply_push(self.client, 1, plan["plan_id"])


class CrossSectionMoveLessonTests(SectionFixture):
    def test_move_lesson_to_end_of_another_module(self):
        plan = publish.plan_move_lesson(self.client, 1, "1.2", target_module_position=2)
        self.assertEqual((plan["status"], plan["move_to"]), ("planned", "2.2"))
        self.client.put.assert_not_called()

        result = publish.apply_push(self.client, 1, plan["plan_id"])
        self.assertEqual((result["status"], result["lesson_position"]), ("published", "2.2"))
        self.assertEqual(self.unit_order(10), [(1000, 1)])
        self.assertEqual(self.unit_order(20), [(2000, 1), (1001, 2)])
        manifest = json.loads((self.folder / ".course.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["lessons"]["2.2"]["lesson_id"], 1001)
        self.assertTrue(manifest["lessons"]["2.2"]["path"].endswith("01.02-lesson-1001.md"))

    def test_move_lesson_to_first_position_of_another_module(self):
        plan = publish.plan_move_lesson(self.client, 1, "1.1", new_position=1, target_module_position=2)
        self.assertEqual(plan["move_to"], "2.1")
        result = publish.apply_push(self.client, 1, plan["plan_id"])
        self.assertEqual(result["lesson_position"], "2.1")
        self.assertEqual(self.unit_order(10), [(1001, 1)])
        self.assertEqual(self.unit_order(20), [(1000, 1), (2000, 2)])

    def test_target_module_changed_after_plan_raises_remote_changed(self):
        plan = publish.plan_move_lesson(self.client, 1, "1.2", target_module_position=2)
        self.data["units"].append({"id": 201, "lesson": 2001, "section": 20, "position": 2})
        self.data["sections"][1]["units"].append(201)
        with self.assertRaises(StepikError):
            publish.apply_push(self.client, 1, plan["plan_id"])
