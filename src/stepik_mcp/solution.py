"""Локальная проверка решения задачи на код до публикации на Stepik.

Решение запускается так же, как на Stepik (header + решение + footer), на всех
тестах шага. Секреты сервера в окружение не передаются, код выполняется во
временной папке с ограничением времени. Ничего на Stepik не отправляется.
"""

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from .client import StepikError
from .steps import DEFAULT_CODE_CHECKER, parse_templates
from .workspace import _inside

# Расширение файла -> (префикс языка Stepik, как найти интерпретатор).
RUNTIMES = {
    ".py": ("python", lambda: sys.executable),
    ".jl": ("julia", lambda: shutil.which("julia")),
    ".lua": ("lua", lambda: shutil.which("lua") or shutil.which("lua54")
             or shutil.which("lua53") or shutil.which("luajit")),
    ".rs": ("rust", lambda: shutil.which("rustc")),
}
SUPPORTED = "Python, Julia, Lua и Rust"
MAX_REPORTED = 3
RUST_COMPILE_TIMEOUT = 30


def _clip(text, limit=200):
    text = str(text)
    return text if len(text) <= limit else text[:limit] + "…"


def _environment():
    keep = ("PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "HOME", "USERPROFILE",
            "LANG", "RUSTUP_HOME", "CARGO_HOME")
    env = {key: os.environ[key] for key in keep if key in os.environ}
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def _extension_for(language):
    name = (language or "").strip().lower()
    if name.startswith(("python", "pypy")):
        return ".py"
    if name.startswith("julia"):
        return ".jl"
    if name.startswith("lua"):
        return ".lua"
    if name.startswith("rust"):
        return ".rs"
    return None


def choose_language(block, language=None):
    """Язык из шаблонов шага: явный, единственный или ошибка со списком."""
    source = block.get("source") or {}
    templates = parse_templates(source.get("templates_data")) or {}
    if language:
        requested = str(language).strip()
        for name in templates:
            if name.lower() == requested.lower():
                return name
        for name in templates:
            if name.lower().startswith(requested.lower()):
                return name
        if not templates:
            return requested
        raise StepikError(
            f"Язык {requested} не найден в шаблоне задачи; доступны: {', '.join(sorted(templates))}",
            status=400,
        )
    if len(templates) == 1:
        return next(iter(templates))
    if not templates:
        raise StepikError("В шаблоне задачи нет языков (templates_data)", status=400)
    raise StepikError(
        f"Укажите language: в задаче несколько языков: {', '.join(sorted(templates))}",
        status=400,
    )


def _template_parts(block, language):
    source = block.get("source") or {}
    templates = parse_templates(source.get("templates_data")) or {}
    entry = templates.get(language)
    if isinstance(entry, dict):
        return entry.get("header") or "", entry.get("footer") or ""
    return "", ""


def run_code(block, code, language=None):
    """Прогоняет решение на тестах шага. Возвращает сводку; провал — passed < total."""
    if not isinstance(code, str) or not code.strip():
        raise StepikError("code: пустое решение", status=400)
    if block.get("name") != "code":
        raise StepikError(
            f"Локальная проверка поддерживается только для задач типа code, а не {block.get('name')}",
            status=400,
        )
    source = block.get("source") or {}
    tests = source.get("test_cases") or []
    if not isinstance(tests, list) or not tests:
        raise StepikError("В задаче нет тестов (test_cases)", status=400)
    language = choose_language(block, language)
    extension = _extension_for(language)
    runtime = RUNTIMES.get(extension) if extension else None
    if runtime is None:
        return {
            "status": "not_run", "language": language,
            "note": f"Локальный запуск не поддерживает язык {language}; доступны {SUPPORTED}. Решение не проверено",
        }
    prefix, find = runtime
    interpreter = find()
    if not interpreter:
        return {
            "status": "not_run", "language": language,
            "note": f"Не найден интерпретатор для {language} ({prefix}); решение не проверено",
        }

    header, footer = _template_parts(block, language)
    program = "\n".join(
        part for part in (header.rstrip("\n"), code.rstrip("\n"), footer.rstrip("\n")) if part
    ) + "\n"
    try:
        limit = max(int(source.get("execution_time_limit") or 5), 1) * 3
    except (TypeError, ValueError):
        limit = 15

    failures = []
    warnings = ""
    with tempfile.TemporaryDirectory(prefix="stepik-solution-") as work:
        program_path = Path(work) / f"main{extension}"
        program_path.write_text(program, encoding="utf-8")
        if extension == ".rs":
            binary = Path(work) / ("main.exe" if os.name == "nt" else "main")
            compile_timeout = max(limit, RUST_COMPILE_TIMEOUT)
            try:
                compiled = subprocess.run(
                    [interpreter, "--edition=2021", str(program_path), "-o", str(binary)],
                    capture_output=True, text=True, encoding="utf-8", errors="replace",
                    timeout=compile_timeout, cwd=work, env=_environment(),
                )
            except subprocess.TimeoutExpired:
                report = {
                    "status": "failed", "language": language, "passed": 0, "total": len(tests),
                    "compile_error": f"превышено время компиляции {compile_timeout} с",
                    "failures": [{"test": 0, "error": f"превышено время компиляции {compile_timeout} с"}],
                }
                if source.get("code") != DEFAULT_CODE_CHECKER:
                    report["note"] = "У задачи свой checker; локально вывод сравнивается с ожидаемым без пробелов по краям"
                return report
            if compiled.returncode != 0:
                stderr = (compiled.stderr or "").strip()
                first_line = next((line for line in stderr.splitlines() if line.strip()), f"код {compiled.returncode}")
                report = {
                    "status": "failed", "language": language, "passed": 0, "total": len(tests),
                    "compile_error": _clip(stderr or first_line, 500),
                    "failures": [{"test": 0, "error": _clip(first_line, 200)}],
                }
                if source.get("code") != DEFAULT_CODE_CHECKER:
                    report["note"] = "У задачи свой checker; локально вывод сравнивается с ожидаемым без пробелов по краям"
                return report
            warn_lines = [line for line in (compiled.stderr or "").splitlines() if "warning:" in line]
            if warn_lines:
                warnings = _clip("\n".join(warn_lines), 300)
            command = [str(binary)]
        else:
            command = [interpreter, str(program_path)]
        for number, test in enumerate(tests, 1):
            if not isinstance(test, (list, tuple)) or len(test) != 2:
                raise StepikError(f"test_cases[{number}]: ожидается пара [ввод, вывод]", status=400)
            given, expected = str(test[0]), str(test[1])
            try:
                result = subprocess.run(
                    command, input=given, capture_output=True,
                    text=True, encoding="utf-8", errors="replace", timeout=limit,
                    cwd=work, env=_environment(),
                )
                got = result.stdout
                error = result.stderr.strip().splitlines()[-1:] if result.returncode else []
            except subprocess.TimeoutExpired:
                got, error = "", [f"превышено время {limit} с"]
            if error or got.strip() != expected.strip():
                failures.append({
                    "test": number, "input": _clip(given), "expected": _clip(expected),
                    "got": _clip(got), **({"error": _clip(error[0])} if error else {}),
                })
    report = {
        "status": "passed" if not failures else "failed", "language": language,
        "passed": len(tests) - len(failures), "total": len(tests),
        "failures": failures[:MAX_REPORTED],
        **({"warnings": warnings} if warnings else {}),
    }
    if source.get("code") != DEFAULT_CODE_CHECKER:
        report["note"] = "У задачи свой checker; локально вывод сравнивается с ожидаемым без пробелов по краям"
    return report


def run_solution(folder, lesson_path, block, solution):
    """Прогоняет эталонное решение из файла урока на тестах задачи."""
    if not isinstance(solution, str) or not solution.strip():
        raise StepikError("solution: укажите путь к файлу решения", status=400)
    relative = os.path.normpath(str(lesson_path.parent.relative_to(folder) / solution))
    path = _inside(folder, relative)
    if not path.is_file():
        raise StepikError(f"Файл решения не найден: {solution}", status=404)
    runtime = RUNTIMES.get(path.suffix.lower())
    if runtime is None:
        raise StepikError(f"solution: поддерживаются {', '.join(sorted(RUNTIMES))}", status=400)
    prefix = runtime[0]
    templates = parse_templates((block.get("source") or {}).get("templates_data")) or {}
    language = next((name for name in templates if name.lower().startswith(prefix)), prefix)
    return run_code(block, path.read_text(encoding="utf-8"), language)


def check_step_solution(client, step_id, code, language=None):
    """GET шага и локальный прогон решения без записи на Stepik."""
    rows = client.by_ids("step-sources", [step_id])
    if not rows:
        raise StepikError(f"Шаг {step_id} не найден или недоступен", status=404)
    block = rows[0].get("block") or {}
    report = run_code(block, code, language)
    return {"step_id": step_id, **report}
