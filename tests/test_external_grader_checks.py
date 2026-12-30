import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from stepik_mcp import lessoncheck, lessontools


class ExternalGraderCheckTests(unittest.TestCase):
    def test_valid_missing_and_testing_queue(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "course"
            tasks_dir = Path(tmp) / "tasks"
            (tasks_dir / "1.3-modern").mkdir(parents=True)
            (tasks_dir / "1.3-modern" / "task.yaml").write_text("mode: io\n", encoding="utf-8")
            folder.mkdir()
            (folder / ".external-grader.json").write_text(
                json.dumps({"tasks_dir": str(tasks_dir), "prod_queue": "course251069"}),
                encoding="utf-8",
            )

            steps = [
                {
                    "number": 1,
                    "kind": "external-grader",
                    "data": {
                        "source": {
                            "queue_name": "course251069",
                            "grader_payload": {"task_id": "1.3-modern"},
                        }
                    },
                },
                {
                    "number": 2,
                    "kind": "external-grader",
                    "data": {
                        "source": {
                            "queue_name": "course251069_testing",
                            "grader_payload": {"task_id": "missing-task"},
                        }
                    },
                },
            ]
            issues = lessoncheck._check_external_grader(steps, folder)
            self.assertEqual(len(issues), 2)
            self.assertEqual(issues[0]["step"], 2)
            self.assertEqual(issues[0]["severity"], "warning")
            self.assertIn("prod_queue", issues[0]["message"])
            self.assertEqual(issues[1]["step"], 2)
            self.assertEqual(issues[1]["severity"], "error")
            self.assertIn("missing-task", issues[1]["message"])


class FortranRunExamplesTests(unittest.TestCase):
    def test_run_examples_fortran_match_and_diff(self):
        lesson_md = (
            "<!-- step_id: 1 -->\n"
            "## Шаг 1 | step_id: 1 | text\n\n"
            "```fortran\n"
            "program hi\n"
            "  print *, 'Hi'\n"
            "end program hi\n"
            "```\n\n"
            "```text\n"
            "Hi\n"
            "```\n\n"
            "```\n"
            "program bad\n"
            "  print *, 'Nope'\n"
            "end program bad\n"
            "```\n\n"
            "```text\n"
            "Expected\n"
            "```\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            lesson_path = folder / "01.01-lesson-1.md"
            lesson_path.write_text(lesson_md, encoding="utf-8")
            (folder / ".external-grader.json").write_text(
                json.dumps({"fortran_runner": ["dummy-runner"]}),
                encoding="utf-8",
            )

            def fake_run(cmd, input="", **_kwargs):
                out = " Hi\n" if "hi" in input else " Nope\n"
                return subprocess.CompletedProcess(
                    args=cmd,
                    returncode=0,
                    stdout=json.dumps({"stdout": out, "error": ""}),
                    stderr="",
                )

            with (
                patch.object(lessontools, "lesson_file", return_value=(folder, {}, lesson_path)),
                patch("stepik_mcp.lessontools.shutil.which", return_value=None),
                patch("stepik_mcp.lessontools.subprocess.run", side_effect=fake_run),
            ):
                report = lessontools.run_examples(251069, "1.1")

            self.assertEqual(report["examples"], 2)
            self.assertEqual(report["counts"].get("ok"), 1)
            self.assertEqual(report["counts"].get("differs"), 1)
            self.assertEqual(len(report["problems"]), 1)
            self.assertEqual(report["problems"][0]["lang"], "fortran")


if __name__ == "__main__":
    unittest.main()
