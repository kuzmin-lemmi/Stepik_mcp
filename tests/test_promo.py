import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from stepik_mcp import promo, publish
from stepik_mcp.client import StepikClient, StepikError


class PromoFixture(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(dir=os.environ.get("STEPIK_MCP_TEST_TMPDIR"))
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name) / "Courses"
        environment = patch.dict(
            os.environ,
            {"COURSE_WORKSPACE_ROOT": str(self.root), "ALLOWED_WRITE_COURSES": "287360"},
        )
        environment.start()
        self.addCleanup(environment.stop)

        self.course = {
            "id": 287360,
            "title": "Наследие Асгарда. Часть 2",
            "title_en": "",
            "language": "ru",
            "summary": "",
            "description": "",
            "target_audience": "",
            "requirements": "",
            "learning_format": "",
            "course_format": "",
            "workload": "",
            "difficulty": None,
            "acquired_skills": [],
            "acquired_assets": [],
            "content_details": [],
            "cover": "https://cdn.stepik.net/media/courses/287360/cover.png",
            "intro": "",
            "intro_video": {"id": 999, "duration": 60},
            "preview_lesson": None,
            "certificate": "",
            "is_certificate_issued": False,
            "is_certificate_auto_issued": False,
            "certificate_regular_threshold": 80,
            "certificate_distinction_threshold": 90,
            "is_certificate_with_score": True,
            "authors": [41832573],
            "instructors": [41832573],
            "owner": 41832573,
            "tags": [10],
            "is_enabled": True,
            "is_public": False,
            "is_paid": False,
            "price": None,
            "display_price": "-",
            "is_adaptive": False,
            "is_idea_compatible": False,
            "update_date": "2026-12-08T10:00:00Z",
            "actions": {
                "edit_tags": {"enabled": True},
                "can_be_price_changed": {"enabled": True},
                "edit_advanced_settings": {"enabled": True},
            },
        }
        self.put_calls = []
        self.upload_calls = []

        self.client = StepikClient("", "")
        self.client.get = Mock(side_effect=self.get)
        self.client.put = Mock(side_effect=self.put)
        self.client.upload = Mock(side_effect=self.upload)
        self.folder = self.root / "course-287360"

    def get(self, endpoint, **params):
        if endpoint == "stepics/1":
            return {"users": [{"id": 41832573}]}
        if endpoint == "courses":
            ids = params.get("ids") or []
            return {"courses": [dict(self.course)] if 287360 in ids else []}
        if endpoint == "users":
            return {"users": [{"id": 41832573, "full_name": "Антон Кузьмин"}]}
        if endpoint == "tags":
            return {"tags": [{"id": 10, "title": "Программирование"}]}
        raise AssertionError(f"Unexpected GET {endpoint} {params}")

    def put(self, endpoint, payload):
        self.put_calls.append((endpoint, payload))
        self.assertEqual(endpoint, "courses/287360")
        self.assertIn("course", payload)
        self.course.update(payload["course"])
        self.course["update_date"] = "2026-12-08T11:00:00Z"
        return {"courses": [dict(self.course)]}

    def upload(self, endpoint, fields, filename, content, mime, method="POST", file_field="file"):
        self.upload_calls.append((endpoint, fields, filename, len(content), mime, method, file_field))
        new_cover = f"https://cdn.stepik.net/media/courses/287360/{filename}"
        self.course["cover"] = new_cover
        return {"course-images": [{"id": 287360, "cover": new_cover}]}

    def test_get_course_promo_reports_completeness_and_metadata(self):
        result = promo.get_course_promo(self.client, 287360)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["promo"]["authors"], [{"id": 41832573, "name": "Антон Кузьмин"}])
        self.assertEqual(result["promo"]["tags"], [{"id": 10, "title": "Программирование"}])
        self.assertEqual(result["promo"]["intro_video"], 999)
        self.assertIn("summary", result["completeness"]["missing"])
        self.assertIn("title", result["completeness"]["filled"])
        self.assertTrue(result["permissions"]["edit_tags"])

    def test_plan_and_apply_direct_fields_and_cover(self):
        self.folder.mkdir(parents=True, exist_ok=True)
        cover_file = self.folder / "cover.png"
        cover_file.write_bytes(b"\x89PNG\r\n\x1a\nfake")

        plan = promo.plan_update_course(
            self.client,
            287360,
            summary="Краткое описание Части 2",
            description="Привет, **Наследник**!\n\n- пункт 1\n- пункт 2",
            target_audience="Тем, кто прошёл Часть 1.",
            requirements="<p><strong>База Lua</strong></p>",
            learning_format="Короткие главы и задачи.",
            difficulty="normal",
            acquired_skills=["Писать функции", "  Использовать math.random  "],
            acquired_assets=["Рабочая игра"],
            cover_path="cover.png",
        )
        self.assertEqual(plan["status"], "planned")
        self.assertEqual(plan["kind"], "update_course")
        self.assertIn("description", plan["changed_fields"])
        self.assertEqual(plan["cover"], "cover.png")
        self.assertTrue(Path(plan["diff_path"]).is_file())
        self.assertEqual(len(self.put_calls), 0)

        applied = publish.apply_push(self.client, 287360, plan["plan_id"])
        self.assertEqual(applied["status"], "published")
        self.assertTrue(Path(applied["snapshot"]).is_file())
        self.assertEqual(len(self.put_calls), 1)

        sent = self.put_calls[0][1]["course"]
        self.assertEqual(sent["title"], "Наследие Асгарда. Часть 2")
        self.assertEqual(sent["language"], "ru")
        self.assertEqual(sent["intro_video"], 999)
        self.assertIn("<strong>Наследник</strong>", sent["description"])
        self.assertEqual(sent["requirements"], "<p><strong>База Lua</strong></p>")
        self.assertEqual(sent["acquired_skills"], ["Писать функции", "Использовать math.random"])
        self.assertEqual(sent["difficulty"], "normal")

        self.assertEqual(len(self.upload_calls), 1)
        ep, _, fname, _, mime, method, field = self.upload_calls[0]
        self.assertEqual((ep, fname, mime, method, field),
                         ("course-images/287360", "cover.png", "image/png", "PUT", "cover"))
        self.assertTrue((self.folder / ".stepik" / "course.json").is_file())

        # Повторный план с теми же данными ничего не отправляет.
        again = promo.plan_update_course(
            self.client, 287360,
            summary="Краткое описание Части 2",
            difficulty="normal",
            acquired_skills=["Писать функции", "Использовать math.random"],
        )
        self.assertEqual(again["status"], "nothing_to_push")

    def test_plan_from_markdown_file_and_local_change_guard(self):
        self.folder.mkdir(parents=True, exist_ok=True)
        promo_md = self.folder / "COURSE_PROMO.md"
        promo_md.write_text(
            "---\n"
            "difficulty: normal\n"
            "workload: 3-5 часов в неделю\n"
            "---\n\n"
            "# Наследие Асгарда: Создай игру и изучи Lua. Часть 2\n\n"
            "## Кратко\n\n"
            "Продолжение приключения.\n\n"
            "## Описание\n\n"
            "Развиваем игру **Асгард**.\n\n"
            "## Для кого\n\n"
            "Выпускникам Части 1.\n\n"
            "## Начальные требования\n\n"
            "Знание переменных и циклов.\n\n"
            "## Как проходит обучение\n\n"
            "Теория и практика.\n\n"
            "## Чему вы научитесь\n\n"
            "- Писать функции\n"
            "- Строить игровой цикл\n\n"
            "## Что вы получите\n\n"
            "- Полный движок RPG\n",
            encoding="utf-8",
        )

        plan = promo.plan_update_course(self.client, 287360, from_file="COURSE_PROMO.md", workload="4 часа в неделю")
        self.assertEqual(plan["status"], "planned")
        self.assertIn("acquired_skills", plan["changed_fields"])
        self.assertIn("workload", plan["changed_fields"])

        # Меняем файл после плана — apply_push должен отказаться.
        promo_md.write_text(promo_md.read_text(encoding="utf-8") + "\nДописка\n", encoding="utf-8")
        with self.assertRaises(StepikError) as ctx:
            publish.apply_push(self.client, 287360, plan["plan_id"])
        self.assertIn("LOCAL_CHANGED", str(ctx.exception))

    def test_remote_change_blocks_apply(self):
        plan = promo.plan_update_course(self.client, 287360, summary="Новое резюме")
        self.course["summary"] = "Кто-то изменил в вебе"
        with self.assertRaises(StepikError) as ctx:
            publish.apply_push(self.client, 287360, plan["plan_id"])
        self.assertIn("REMOTE_CHANGED", str(ctx.exception))
        self.assertEqual(len(self.put_calls), 0)

    def test_disallowed_course_and_invalid_values_rejected(self):
        with patch.dict(os.environ, {"ALLOWED_WRITE_COURSES": ""}):
            with self.assertRaises(StepikError) as ctx:
                promo.plan_update_course(self.client, 287360, summary="Тест")
            self.assertIn("WRITE_NOT_ALLOWED", str(ctx.exception))

        with self.assertRaises(StepikError):
            promo.plan_update_course(self.client, 287360, difficulty="impossible")
        with self.assertRaises(StepikError):
            promo.plan_update_course(self.client, 287360, title="   ")
        with self.assertRaises(StepikError):
            promo.plan_update_course(self.client, 287360, acquired_skills="not-a-list")


if __name__ == "__main__":
    unittest.main()
