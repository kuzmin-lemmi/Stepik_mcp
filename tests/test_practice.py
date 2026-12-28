import asyncio
import io
import json
import shutil
import unittest
import urllib.error
from unittest.mock import patch

from stepik_mcp import coursemap, practice, server
from test_coursemap import PreparedCourse


class PracticeTests(PreparedCourse):
    def test_task_patterns_template_created_and_never_overwritten(self):
        self.prepare()
        patterns_path = self.folder / "rules" / "TASK_PATTERNS.md"
        self.assertTrue(patterns_path.is_file())
        content = patterns_path.read_text(encoding="utf-8")
        self.assertIn("Предскажи вывод", content)
        self.assertIn("google/comprehensive-rust", content)
        patterns_path.write_text("custom author notes", encoding="utf-8")
        coursemap.start_editing(self.client, 1)
        self.assertEqual(patterns_path.read_text(encoding="utf-8"), "custom author notes")

    def test_design_practice_builds_coverage_matrix_and_uncovered_terms(self):
        path = self.prepare()
        content = (
            "---\nformat: 6\n---\n# Ownership\n\n"
            "<!-- step_id: 11 -->\n## Шаг 1\n\n"
            "### Основы\n\nПеременная хранит значение. Вызов `print()` печатает.\n\n"
            "```rust,compile_fail\nlet s = String::from(\"a\");\n```\n\n"
            "<!-- step_id: 12 -->\n## Шаг 2\n\n"
            "Что выведет `print()`?\n\n"
            "```yaml stepik\ntype: choice\noptions:\n"
            "- text: '4'\n  correct: true\n"
            "- text: '5'\n  correct: false\n"
            "- text: '6'\n  correct: false\n```\n"
        )
        path.write_text(content, encoding="utf-8")
        result = practice.design_practice(1, "1.2", level="intermediate")
        self.assertEqual(result["level"], "intermediate")
        self.assertIn("`print()`", result["covered_terms"])
        self.assertIn("переменная", result["uncovered_terms"])
        self.assertTrue(result["theory_topics"][0]["has_error_example"])
        self.assertIn("trade_off_choice", result["recommended_plan"]["quiz_formats"])
        self.assertTrue(any(item["term"] == "цикл" for item in result["forbidden_future_terms"]))

    def test_verify_tasks_code_checks_samples_and_weak_tests(self):
        path = self.prepare()
        sol_dir = path.parent / "solutions"
        sol_dir.mkdir(exist_ok=True)
        sol_py = sol_dir / "echo.py"
        sol_py.write_text("print(input())\n", encoding="utf-8")
        content = (
            "---\nformat: 6\n---\n# Tasks\n\n"
            "<!-- step_id: 21 -->\n## Шаг 1\n\n"
            "Пример ввода:\n\n```text\n1\n```\n\n"
            "Пример вывода:\n\n```text\n99\n```\n\n"
            "```yaml stepik\ntype: code\nsolution: solutions/echo.py\nsamples_count: 1\n"
            "tests:\n"
            "- input: '1'\n  output: '1'\n"
            "- input: '1'\n  output: '1'\n```\n"
        )
        path.write_text(content, encoding="utf-8")
        result = practice.verify_tasks(1, "1.2")
        kinds = {item["kind"] for item in result["issues"]}
        self.assertEqual(result["status"], "issues_found")
        self.assertEqual(result["passed_solutions"], 1)
        self.assertIn("sample_mismatch", kinds)
        self.assertIn("few_tests", kinds)
        self.assertIn("duplicate_test_inputs", kinds)
        self.assertIn("constant_expected_output", kinds)

    @unittest.skipUnless(shutil.which("rustc"), "rustc not installed")
    def test_verify_tasks_rust_solution_warnings_and_choice_code(self):
        path = self.prepare()
        sol_dir = path.parent / "solutions"
        sol_dir.mkdir(exist_ok=True)
        (sol_dir / "sum.rs").write_text(
            "use std::io;\n"
            "fn main() {\n"
            "    let unused_var = 10;\n"
            "    let mut s = String::new();\n"
            "    io::stdin().read_line(&mut s).unwrap();\n"
            "    let v: i32 = s.trim().parse().unwrap();\n"
            "    println!(\"{}\", v * 2);\n"
            "}\n",
            encoding="utf-8",
        )
        content = (
            "---\nformat: 6\n---\n# Rust tasks\n\n"
            "<!-- step_id: 31 -->\n## Шаг 1\n\n"
            "Удвойте число.\n\n"
            "Пример ввода:\n```text\n3\n```\n"
            "Пример вывода:\n```text\n6\n```\n\n"
            "```yaml stepik\ntype: code\nsolution: solutions/sum.rs\nsamples_count: 1\n"
            "templates:\n  rust: |\n    fn main() {}\n"
            "tests:\n"
            "- input: '3'\n  output: '6'\n"
            "- input: '4'\n  output: '8'\n"
            "- input: '0'\n  output: '0'\n```\n\n"
            "<!-- step_id: 32 -->\n## Шаг 2\n\n"
            "Что произойдёт?\n\n"
            "```rust\nfn main() {\n    let x = 1;\n    println!(\"{x}\");\n}\n```\n\n"
            "```yaml stepik\ntype: choice\noptions:\n"
            "- text: 'Не скомпилируется: ошибка компиляции'\n  correct: true\n  feedback: 'ok'\n"
            "- text: 'Выведет 1'\n  correct: false\n  feedback: 'no'\n"
            "- text: 'Паника'\n  correct: false\n  feedback: 'no'\n```\n\n"
            "<!-- step_id: 33 -->\n## Шаг 3\n\n"
            "Что произойдёт?\n\n"
            "```rust\nlet s = String::from(\"hi\");\nlet t = s;\nprintln!(\"{s}\");\n```\n\n"
            "```yaml stepik\ntype: choice\noptions:\n"
            "- text: 'Ошибка error[E0382]: borrow of moved value'\n  correct: true\n  feedback: 'ok'\n"
            "- text: 'Успешно выведет строку hi без каких-либо ошибок'\n  correct: false\n  feedback: 'no'\n"
            "- text: 'Скомпилируется и выведет пустую строку на экран'\n  correct: false\n  feedback: 'no'\n```\n"
        )
        path.write_text(content, encoding="utf-8")
        result = practice.verify_tasks(1, "1.2", strict_warnings=True, check_quiz_code=True)
        by_step = {(item["step"], item["kind"]) for item in result["issues"]}
        self.assertEqual(result["passed_solutions"], 1)
        self.assertIn((1, "compiler_warnings"), by_step)
        self.assertIn((2, "quiz_compile_mismatch"), by_step)
        self.assertFalse(any(item["step"] == 3 for item in result["issues"]))

    def test_verify_tasks_choice_structure_issues(self):
        path = self.prepare()
        content = (
            "---\nformat: 6\n---\n# Quiz\n\n"
            "<!-- step_id: 41 -->\n## Шаг 1\n\n"
            "Вопрос?\n\n"
            "```yaml stepik\ntype: choice\noptions:\n"
            "- text: 'Очень длинный правильный ответ с подробным объяснением всей механики языка Rust'\n"
            "  correct: true\n"
            "- text: 'Нет'\n  correct: true\n"
            "- text: 'Да'\n  correct: false\n```\n"
        )
        path.write_text(content, encoding="utf-8")
        result = practice.verify_tasks(1, "1.2", check_quiz_code=False)
        kinds = {item["kind"] for item in result["issues"]}
        self.assertIn("invalid_correct_count", kinds)
        self.assertIn("missing_feedback", kinds)

    def test_search_github_patterns_offline_and_mocked(self):
        offline = practice.search_github_patterns("владение ownership", include_github=False)
        self.assertEqual(offline["github_status"], "skipped")
        self.assertGreaterEqual(offline["builtin_count"], 1)
        self.assertIn("MIT", offline["policy"])

        fake_body = json.dumps({
            "items": [
                {
                    "repository": {"full_name": "google/comprehensive-rust"},
                    "path": "src/ownership.md",
                    "html_url": "https://github.com/google/comprehensive-rust/blob/main/src/ownership.md",
                },
                {
                    "repository": {"full_name": "unknown/private-repo"},
                    "path": "secret.rs",
                    "html_url": "https://github.com/unknown/private-repo/blob/main/secret.rs",
                },
            ]
        }).encode("utf-8")

        class FakeResponse(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        with patch("urllib.request.urlopen", return_value=FakeResponse(fake_body)):
            online = practice.search_github_patterns("ownership", include_github=True)
        self.assertEqual(online["github_status"], "ok")
        self.assertEqual(len(online["github_matches"]), 1)
        self.assertEqual(online["github_matches"][0]["repo"], "google/comprehensive-rust")
        self.assertEqual(online["github_matches"][0]["license"], "Apache-2.0")

        err = urllib.error.HTTPError("https://api.github.com", 403, "Forbidden", {}, None)
        with patch.dict("os.environ", {"GITHUB_TOKEN": "ghp_secret_test_token"}), \
                patch("urllib.request.urlopen", side_effect=err):
            degraded = practice.search_github_patterns("traits", include_github=True)
        self.assertEqual(degraded["github_status"], "unavailable")
        self.assertGreaterEqual(degraded["builtin_count"], 1)
        self.assertNotIn("ghp_secret_test_token", json.dumps(degraded, ensure_ascii=False))

    def test_new_practice_tools_and_prompt_registered(self):
        tools = {tool.name for tool in asyncio.run(server.mcp.list_tools())}
        self.assertTrue({"stepik_design_practice", "stepik_verify_tasks", "stepik_search_github_patterns"} <= tools)
        prompts = {prompt.name for prompt in asyncio.run(server.mcp.list_prompts())}
        self.assertIn("stepik_create_tasks", prompts)
        text = server.prompt_create_tasks("266999", "2.1", "intermediate")
        self.assertIn("stepik_design_practice", text)
        self.assertIn("stepik_verify_tasks", text)
        self.assertIn("intermediate", text)
