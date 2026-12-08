import unittest
from unittest.mock import Mock

from stepik_mcp import competitors
from stepik_mcp.client import StepikClient, StepikError


class CompetitorsTests(unittest.TestCase):
    def setUp(self):
        self.courses = {
            101: {
                "id": 101,
                "title": "Lua с нуля до игры",
                "is_public": True,
                "language": "ru",
                "is_paid": True,
                "price": "2500.00",
                "currency_code": "RUB",
                "display_price": "2500 ₽",
                "default_promo_code_name": "SPRING",
                "default_promo_code_price": "1900.00",
                "default_promo_code_discount": "600.00",
                "learners_count": 500,
                "certificates_count": 100,
                "is_certificate_issued": True,
                "with_certificate": True,
                "lessons_count": 20,
                "quizzes_count": 40,
                "challenges_count": 60,
                "peer_reviews_count": 0,
                "videos_duration": 3600,
                "time_to_complete": 36000,
                "readiness": 1.0,
                "review_summary": 901,
                "authors": [1],
                "tags": [5],
                "sections": [10],
                "summary": "Практический курс Lua",
                "description": "<p>Описание курса 101</p>",
                "target_audience": "Новичкам",
                "requirements": "<p>Без опыта</p>",
                "learning_format": "<p>Текст и задачи</p>",
                "course_format": "",
                "workload": "3 часа в неделю",
                "difficulty": "easy",
                "acquired_skills": ["Таблицы", "Функции"],
                "acquired_assets": ["Игра"],
                "cover": "https://cdn.stepik.net/cover101.png",
                "intro": "",
                "intro_video": None,
                "preview_lesson": 1001,
                "became_published_at": "2025-01-10T00:00:00Z",
                "became_paid_at": "2025-02-01T00:00:00Z",
                "update_date": "2026-11-01T00:00:00Z",
            },
            102: {
                "id": 102,
                "title": "Бесплатный Lua",
                "is_public": True,
                "language": "ru",
                "is_paid": False,
                "price": None,
                "currency_code": None,
                "display_price": "-",
                "learners_count": 2000,
                "certificates_count": 0,
                "is_certificate_issued": False,
                "with_certificate": False,
                "lessons_count": 10,
                "quizzes_count": 5,
                "challenges_count": 10,
                "videos_duration": 0,
                "time_to_complete": 7200,
                "readiness": 0.8,
                "review_summary": 902,
                "authors": [2],
                "tags": [5],
                "sections": [20],
                "summary": "Введение в Lua",
                "description": "",
                "target_audience": "",
                "requirements": "",
                "learning_format": "",
                "difficulty": None,
                "acquired_skills": [],
                "acquired_assets": [],
                "cover": None,
                "became_published_at": "2024-05-01T00:00:00Z",
                "update_date": "2025-01-01T00:00:00Z",
            },
        }
        self.summaries = {
            901: {"id": 901, "course": 101, "average": 4.85, "count": 100, "distribution": [1, 1, 3, 15, 80]},
            902: {"id": 902, "course": 102, "average": 4.10, "count": 50, "distribution": [5, 5, 10, 10, 20]},
        }
        self.users = {
            1: {"id": 1, "full_name": "Автор Один", "followers_count": 1200, "issued_certificates_count": 300},
            2: {"id": 2, "full_name": "Автор Два", "followers_count": 50, "issued_certificates_count": 0},
        }
        self.sections = {
            10: {"id": 10, "title": "Модуль 1", "units": [100]},
            20: {"id": 20, "title": "Основы", "units": [200]},
        }
        self.units = {
            100: {"id": 100, "section": 10, "lesson": 1001},
            200: {"id": 200, "section": 20, "lesson": 2001},
        }
        self.lessons = {
            1001: {"id": 1001, "title": "Старт", "is_public": True, "steps": [1, 2], "viewed_by": 450, "passed_by": 300},
            2001: {"id": 2001, "title": "Урок 1", "is_public": False, "steps": [], "viewed_by": 1500, "passed_by": 900},
        }
        self.reviews = {
            (101, 1): [
                {"id": 1, "course": 101, "user": 555, "score": 1,
                 "text": "Материал устарел и в задаче баг, тест не проходит!", "create_date": "2026-10-01T00:00:00Z"},
            ],
            (101, 2): [
                {"id": 2, "course": 101, "user": 556, "score": 2,
                 "text": "Слишком дорого, не стоит своих денег, мало практики.", "reply_text": "Добавили задачи!"},
            ],
            (101, 3): [],
            (102, 1): [],
            (102, 2): [
                {"id": 3, "course": 102, "user": 557, "score": 2,
                 "text": "Непонятно объясняется, одна вода и автор не отвечает на комментарии."},
            ],
            (102, 3): [],
        }

        self.client = StepikClient("", "")
        self.client.get = Mock(side_effect=self.get)

    def get(self, endpoint, **params):
        if endpoint == "courses":
            if "ids" in params:
                return {"courses": [self.courses[i] for i in params["ids"] if i in self.courses]}
            return {"meta": {"page": 1, "has_next": False}, "courses": [self.courses[101]]}
        if endpoint == "search-results":
            return {
                "meta": {"page": 1, "has_next": False},
                "search-results": [
                    {"course": 102, "position": 1},
                    {"course": 101, "position": 3},
                ],
            }
        if endpoint == "course-review-summaries":
            return {"course-review-summaries": [self.summaries[i] for i in params["ids"] if i in self.summaries]}
        if endpoint == "users":
            return {"users": [self.users[i] for i in params["ids"] if i in self.users]}
        if endpoint == "tags":
            return {"tags": [{"id": 5, "title": "Lua"}]}
        if endpoint == "sections":
            return {"sections": [self.sections[i] for i in params["ids"] if i in self.sections]}
        if endpoint == "units":
            return {"units": [self.units[i] for i in params["ids"] if i in self.units]}
        if endpoint == "lessons":
            return {"lessons": [self.lessons[i] for i in params["ids"] if i in self.lessons]}
        if endpoint == "course-reviews":
            rows = self.reviews.get((params["course"], params["score"]), [])
            return {"meta": {"page": 1, "has_next": False}, "course-reviews": rows}
        raise AssertionError(f"Unexpected GET {endpoint} {params}")

    def test_parse_course_id_variants(self):
        self.assertEqual(competitors.parse_course_id(287000), 287000)
        self.assertEqual(competitors.parse_course_id("287000"), 287000)
        self.assertEqual(competitors.parse_course_id("https://stepik.org/course/287000/promo"), 287000)
        with self.assertRaises(StepikError):
            competitors.parse_course_id("https://stepik.org/lesson/123")

    def test_search_courses_merges_catalog_and_computes_niche_summary(self):
        result = competitors.search_courses(self.client, "lua", limit=10, sort_by="catalog")
        self.assertEqual(result["status"], "ok")
        self.assertEqual([c["course_id"] for c in result["courses"]], [102, 101])
        self.assertEqual(result["courses"][1]["catalog_position"], 3)
        self.assertEqual(result["courses"][1]["rating"], 4.85)
        self.assertEqual(result["courses"][1]["certs_per_learner_pct"], 20.0)
        self.assertEqual(result["niche_summary"]["paid_count"], 1)
        self.assertEqual(result["niche_summary"]["free_count"], 1)
        self.assertEqual(result["niche_summary"]["median_price"], 2500.0)

    def test_compare_courses_full_report_with_syllabus_and_promo(self):
        result = competitors.compare_courses(
            self.client,
            ["https://stepik.org/course/101/promo", 102, 999],
            include_syllabus=True,
            include_promo=True,
        )
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["summary"]["missing"], [999])
        self.assertEqual(result["summary"]["most_learners"], 102)
        self.assertEqual(result["summary"]["highest_rated"], 101)
        self.assertEqual(result["summary"]["most_challenges"], 101)

        c101 = result["courses"][0]
        self.assertEqual(c101["pricing"]["gross_revenue_upper_bound"], 1250000.0)
        self.assertEqual(c101["audience_and_rating"]["negative_reviews_pct"], 5.0)
        self.assertEqual(c101["promo_completeness"]["score"], "10/10")
        self.assertEqual(c101["syllabus"]["public_lessons_count"], 1)
        self.assertEqual(c101["syllabus"]["modules"][0]["lessons"][0]["viewed_by"], 450)

    def test_competitor_reviews_anonymizes_and_classifies_complaints(self):
        result = competitors.competitor_reviews(self.client, [101, 102], min_score=1, max_score=3)
        self.assertEqual(result["status"], "ok")
        self.assertIn("outdated", result["niche_topic_counts"])
        self.assertIn("bugs_and_checker", result["niche_topic_counts"])
        self.assertIn("price_value", result["niche_topic_counts"])
        self.assertIn("support_and_feedback", result["niche_topic_counts"])

        c101_reviews = result["courses"][0]["reviews"]
        self.assertEqual(len(c101_reviews), 2)
        for rev in c101_reviews:
            self.assertNotIn("user", rev)
            self.assertNotIn("user_id", rev)
        self.assertEqual(c101_reviews[1]["reply_text"], "Добавили задачи!")


if __name__ == "__main__":
    unittest.main()
