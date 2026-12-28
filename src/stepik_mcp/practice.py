"""Создание и проверка практики: матрица покрытия, краш-тест заданий и банк паттернов.

design_practice и verify_tasks работают полностью локально (без запросов к Stepik).
search_github_patterns сначала ищет во встроенном банке паттернов по открытым курсам,
а при include_github=True дополнительно делает GET-запрос к GitHub Code Search API
только по белому списку репозиториев с разрешительными лицензиями (MIT / Apache-2.0).
"""

from collections import Counter
import json
import os
import re
import shutil
import urllib.error
import urllib.parse
import urllib.request

from . import coursemap, lessoncheck, lessontools, solution, steps
from .client import StepikError
from .publish import parse_lesson
from .steps import load_yaml, split_body

TAG = re.compile(r"<[^>]+>")
RUST_ERR_CODE = re.compile(r"error\[(E\d{4})\]")
SAMPLE_IN_LABEL = re.compile(r"(?i)(?:пример\s+ввод|sample\s+input|входные\s+данные|^ввод\s*:?)")
SAMPLE_OUT_LABEL = re.compile(r"(?i)(?:пример\s+вывод|sample\s+output|выходные\s+данные|^вывод\s*:?)")
COMPILE_FAIL_HINT = re.compile(r"(?i)(?:не\s+скомпилир|ошибк\w*\s+компиляц|compile[\s-]?error|error\[E\d{4}\])")
ERROR_QUESTION_HINT = re.compile(r"(?i)(?:ошибк|слома|не\s+скомпил|исправ|почему\s+не|баг|неверн|падает)")
ERROR_OPTION_PROMPT = re.compile(r"(?i)(?:вызов\w*\s+ошибк|не\s+скомпил|упадёт|приведёт\s+к\s+ошибк|с\s+ошибк)")

OPEN_COURSE_REPOS = {
    "google/comprehensive-rust": "Apache-2.0",
    "rust-lang/rustlings": "MIT",
    "rust-lang/rust-by-example": "MIT / Apache-2.0",
    "mainmatter/100-exercises-to-learn-rust": "MIT / Apache-2.0",
    "exercism/rust": "MIT",
}

POLICY_NOTE = (
    "Используй найденные материалы только как источник идей и проверяемых механик "
    "(только открытые лицензии MIT / Apache-2.0). Условие, сюжет и тесты пиши авторскими "
    "под текущий урок."
)

BUILTIN_PATTERNS = [
    {
        "topic": "Владение и перемещение (ownership, move)",
        "tags": ["ownership", "move", "владение", "перемещение", "drop", "copy", "clone", "string", "память"],
        "level": "intermediate",
        "quiz_ideas": [
            "Предскажи ошибку E0382 после передачи String в функцию или присваивания другой переменной.",
            "Сравни тип с Copy (i32) и тип без Copy (String) в одинаковом фрагменте кода.",
            "Выбери минимальный фикс для ошибки use of moved value: ссылка, clone() или возврат владения.",
        ],
        "code_task_ideas": [
            "Разогрев: принять String, преобразовать и вернуть владение обратно вызывающему коду.",
            "Рабочая задача: обработка списка записей без лишних .clone(), где владение переносится явно.",
            "Ловушка компилятора: частичное перемещение поля структуры (partial move) и доступ к оставшимся полям.",
        ],
        "traps": ["E0382: borrow of moved value", "partial move из struct", "лишний .clone() вместо заимствования"],
        "references": [
            {"repo": "google/comprehensive-rust", "license": "Apache-2.0"},
            {"repo": "rust-lang/rustlings", "license": "MIT"},
        ],
    },
    {
        "topic": "Заимствование и ссылки (borrowing, &T, &mut T)",
        "tags": ["borrowing", "reference", "заимствование", "ссылки", "&mut", "slice", "срез", "nll"],
        "level": "intermediate",
        "quiz_ideas": [
            "Предскажи E0502 при одновременном неизменяемом и изменяемом заимствовании.",
            "Определи, скомпилируется ли код с учётом non-lexical lifetimes (последнее использование ссылки).",
            "Выбери правильную сигнатуру функции: &str против String или &[T] против Vec<T>.",
        ],
        "code_task_ideas": [
            "Разогрев: функция, изменяющая переданный срез/вектор по &mut без возврата нового контейнера.",
            "Рабочая задача: поиск и обновление элемента по условию с аккуратным разделением чтения и записи.",
            "Ловушка компилятора: возврат ссылки на локальную переменную (E0515) и исправление через возврат значения.",
        ],
        "traps": ["E0502: mutable borrow while immutable exists", "E0499: two mutable borrows", "E0515: dangling ref"],
        "references": [
            {"repo": "google/comprehensive-rust", "license": "Apache-2.0"},
            {"repo": "rust-lang/rust-by-example", "license": "MIT / Apache-2.0"},
        ],
    },
    {
        "topic": "Структуры, перечисления и match (struct, enum, match)",
        "tags": ["struct", "enum", "match", "структуры", "перечисления", "сопоставление", "if let", "pattern"],
        "level": "novice",
        "quiz_ideas": [
            "Найди недостающую ветку в неполном match (E0004: non-exhaustive patterns).",
            "Предскажи, какая ветка match сработает при наличии диапазонов и связываний.",
            "Выбери подходящее представление состояния: несколько bool против enum.",
        ],
        "code_task_ideas": [
            "Разогрев: описать enum команд и вернуть строковое или числовое описание через match.",
            "Рабочая задача: мини-конечный автомат, который принимает последовательность команд и считает итог.",
            "Ловушка: обработка неизвестного ввода и граничных переходов без panic!.",
        ],
        "traps": ["неисчерпывающий match", "перекрытие ветки шаблоном _ раньше частного случая", "привязка переменной вместо константы"],
        "references": [
            {"repo": "google/comprehensive-rust", "license": "Apache-2.0"},
            {"repo": "rust-lang/rustlings", "license": "MIT"},
        ],
    },
    {
        "topic": "Типажи и обобщения (traits, generics, impl, dyn)",
        "tags": ["trait", "traits", "generics", "типажи", "обобщения", "derive", "display", "debug", "dyn"],
        "level": "intermediate",
        "quiz_ideas": [
            "Предскажи E0277 (trait bound is not satisfied) для обобщённой функции.",
            "Выбери между статической диспетчеризацией (impl Trait / <T: Trait>) и динамической (&dyn Trait).",
            "Найди ошибку при реализации чужого типажа для чужого типа (orphan rule, E0117).",
        ],
        "code_task_ideas": [
            "Разогрев: реализовать Display для пользовательской структуры и вывести форматированную строку.",
            "Рабочая задача: обобщённая функция агрегации или фильтрации с ограничениями PartialOrd/Clone.",
            "Ловушка: неоднородная коллекция через Vec<Box<dyn Trait>>.",
        ],
        "traps": ["E0277: missing trait bound", "orphan rule E0117", "object safety для dyn Trait"],
        "references": [
            {"repo": "google/comprehensive-rust", "license": "Apache-2.0"},
            {"repo": "mainmatter/100-exercises-to-learn-rust", "license": "MIT / Apache-2.0"},
        ],
    },
    {
        "topic": "Ошибки, Option и Result",
        "tags": ["option", "result", "error", "ошибки", "unwrap", "expect", "?", "thiserror", "anyhow"],
        "level": "intermediate",
        "quiz_ideas": [
            "Определи, что вернёт цепочка .and_then() / .unwrap_or() / ? на None и Err.",
            "Найди ошибку при использовании оператора ? внутри main() с возвращаемым типом ().",
            "Выбери между Option и Result для контракта конкретной функции.",
        ],
        "code_task_ideas": [
            "Разогрев: безопасный парсинг строки в число с осмысленным значением при ошибке без unwrap().",
            "Рабочая задача: цепочка шагов валидации с собственным enum ошибок и оператором ?.",
            "Ловушка: различать пустой результат (Option::None) и невалидный формат (Result::Err).",
        ],
        "traps": ["? в функции с неправильным типом ошибки", "злоупотребление unwrap()", "путаница Option и Result"],
        "references": [
            {"repo": "google/comprehensive-rust", "license": "Apache-2.0"},
            {"repo": "rust-lang/rustlings", "license": "MIT"},
        ],
    },
    {
        "topic": "Коллекции: Vec, HashMap, строки",
        "tags": ["vec", "hashmap", "collections", "коллекции", "строки", "entry", "utf-8", "string", "&str"],
        "level": "intermediate",
        "quiz_ideas": [
            "Предскажи поведение HashMap::entry(...).or_insert(...) на существующем и новом ключе.",
            "Найди ошибку при индексации String по байтовому диапазону на кириллице (UTF-8 panic).",
            "Выбери between get() и [] при обращении к элементам Vec.",
        ],
        "code_task_ideas": [
            "Разогрев: подсчёт частот слов через HashMap::entry.",
            "Рабочая задача: группировка записей по ключу с детерминированной сортировкой вывода.",
            "Ловушка: работа с UTF-8 символами через .chars() вместо байтового среза.",
        ],
        "traps": ["паника на срезе UTF-8", "недетерминированный порядок обхода HashMap", "лишние вставки в entry"],
        "references": [
            {"repo": "rust-lang/rustlings", "license": "MIT"},
            {"repo": "exercism/rust", "license": "MIT"},
        ],
    },
    {
        "topic": "Времена жизни (lifetimes)",
        "tags": ["lifetime", "lifetimes", "времена жизни", "'a", "'static", "elision"],
        "level": "intermediate",
        "quiz_ideas": [
            "Предскажи E0106 (missing lifetime specifier) в сигнатуре функции с двумя ссылками.",
            "Определи, когда компилятор сам выводит время жизни (lifetime elision), а когда нужна аннотация 'a.",
            "Найди, почему возвращаемая ссылка не может пережить временную переменную.",
        ],
        "code_task_ideas": [
            "Разогрев: функция longest<'a>(a: &'a str, b: &'a str) -> &'a str или её авторский аналог.",
            "Рабочая задача: структура-обёртка, хранящая ссылку &'a str на распарсенный фрагмент текста.",
            "Ловушка: разные времена жизни у двух входных ссылок, когда выход связан только с одной.",
        ],
        "traps": ["E0106: missing lifetime", "E0597: value does not live long enough", "избыточное 'static"],
        "references": [
            {"repo": "google/comprehensive-rust", "license": "Apache-2.0"},
            {"repo": "rust-lang/rust-by-example", "license": "MIT / Apache-2.0"},
        ],
    },
    {
        "topic": "Умные указатели: Box, Rc, RefCell",
        "tags": ["smart pointer", "box", "rc", "refcell", "arc", "mutex", "умные указатели", "куча", "heap"],
        "level": "experienced",
        "quiz_ideas": [
            "Выбери правильный указатель: Box, Rc, RefCell или Rc<RefCell<T>> для конкретного сценария.",
            "Предскажи, произойдёт ли паника в рантайме при двойном borrow_mut() у RefCell.",
            "Найди причину бесконечного размера рекурсивной структуры (E0072) и выбери фикс.",
        ],
        "code_task_ideas": [
            "Разогрев: рекурсивный enum (дерево/выражение) с Box и подсчётом результата.",
            "Рабочая задача: общий изменяемый счётчик/журнал через Rc<RefCell<T>>.",
            "Ловушка: цикл ссылок и осознанный выбор Weak.",
        ],
        "traps": ["E0072: recursive type has infinite size", "BorrowMutError panic в RefCell", "цикл Rc без Weak"],
        "references": [
            {"repo": "google/comprehensive-rust", "license": "Apache-2.0"},
            {"repo": "mainmatter/100-exercises-to-learn-rust", "license": "MIT / Apache-2.0"},
        ],
    },
    {
        "topic": "Итераторы и замыкания (iterators, closures)",
        "tags": ["iterator", "iterators", "closure", "closures", "итераторы", "замыкания", "map", "filter", "fold"],
        "level": "intermediate",
        "quiz_ideas": [
            "Сравни .iter(), .iter_mut() и .into_iter() по типам элементов и владению.",
            "Предскажи, почему цепочка .map() без .collect() ничего не делает (ленивость итераторов).",
            "Выбери между Fn, FnMut и FnOnce для замыкания, захватывающего переменную.",
        ],
        "code_task_ideas": [
            "Разогрев: фильтрация и преобразование последовательности через map/filter/collect.",
            "Рабочая задача: переписать цикл со сложной аккумуляцией через fold или цепочку адаптеров.",
            "Ловушка: замыкание с move и повторное использование захваченного значения.",
        ],
        "traps": ["ленивость итератора без терминального метода", "путаница iter/into_iter", "ошибка FnMut/FnOnce"],
        "references": [
            {"repo": "rust-lang/rustlings", "license": "MIT"},
            {"repo": "exercism/rust", "license": "MIT"},
        ],
    },
    {
        "topic": "Модули и тесты (modules, #[test])",
        "tags": ["module", "modules", "mod", "pub", "test", "tests", "модули", "тесты", "cargo test"],
        "level": "novice",
        "quiz_ideas": [
            "Определи, скомпилируется ли обращение к полю структуры из другого модуля без pub.",
            "Выбери между assert_eq!, assert! и #[should_panic] для проверки контракта.",
            "Найди причину ошибки видимости E0603 (private module/item).",
        ],
        "code_task_ideas": [
            "Разогрев: разделить логику на модуль и вызвать публичную функцию из main().",
            "Рабочая задача: реализовать функцию по контракту и пройти набор граничных тестов.",
            "Ловушка: сокрытие внутренних инвариантов структуры через приватные поля и конструктор.",
        ],
        "traps": ["E0603: private item", "неявный pub для полей struct", "тест без проверки граничного случая"],
        "references": [
            {"repo": "google/comprehensive-rust", "license": "Apache-2.0"},
            {"repo": "rust-lang/rust-by-example", "license": "MIT / Apache-2.0"},
        ],
    },
]


def _normalize_tests(raw_tests):
    """Нормализует tests из YAML ({input, output}) или [[input, output]] к списку пар."""
    pairs = []
    for item in raw_tests or []:
        if isinstance(item, dict) and "input" in item and "output" in item:
            pairs.append((str(item["input"]), str(item["output"])))
        elif isinstance(item, (list, tuple)) and len(item) == 2:
            pairs.append((str(item[0]), str(item[1])))
    return pairs


def _extract_condition_samples(condition):
    """Извлекает пары (ввод, вывод) из размеченных примеров в условии задачи."""
    lines = (condition or "").split("\n")
    inputs, outputs = [], []
    index = 0
    while index < len(lines):
        stripped = lines[index].strip()
        kind = None
        if SAMPLE_IN_LABEL.search(stripped):
            kind = "in"
        elif SAMPLE_OUT_LABEL.search(stripped):
            kind = "out"
        if kind:
            # Ищем ближайший блок кода в следующих 3 строках.
            scan = index + 1
            while scan < len(lines) and scan <= index + 3:
                fence_match = lessontools.FENCE_OPEN.match(lines[scan])
                if fence_match:
                    fence = fence_match[2]
                    body = []
                    close = scan + 1
                    while close < len(lines):
                        if lines[close].strip().startswith(fence) and not lines[close].strip().strip("`"):
                            break
                        body.append(lines[close])
                        close += 1
                    sample = "\n".join(body)
                    (inputs if kind == "in" else outputs).append(sample)
                    index = close
                    break
                scan += 1
        index += 1
    return list(zip(inputs, outputs))


def _norm_ws(text):
    return "\n".join(line.rstrip() for line in str(text).strip().split("\n"))


def _choice_options(data):
    """Варианты choice с единым флагом is_correct (YAML Stepik использует correct)."""
    out = []
    for opt in (data.get("options") or []):
        if isinstance(opt, dict):
            out.append({
                "text": str(opt.get("text") or ""),
                "is_correct": bool(opt.get("correct") or opt.get("is_correct")),
                "feedback": str(opt.get("feedback") or ""),
            })
    return out


def _terms_from_map(logic, lesson_position, prereqs):
    current = coursemap._lesson_key(lesson_position)
    entry = (logic or {}).get(lesson_position) or {}
    lesson_terms = coursemap.split_terms(entry.get("terms"))
    known = {term.lower() for key, row in (logic or {}).items()
             if coursemap._lesson_key(key) < current
             for term in coursemap.split_terms(row.get("terms"))}
    known.update(term.lower() for term in prereqs)
    lesson_lower = {term.lower() for term in lesson_terms}
    future = []
    seen = set()
    for key, row in (logic or {}).items():
        if coursemap._lesson_key(key) <= current:
            continue
        for term in coursemap.split_terms(row.get("terms")):
            low = term.lower()
            if low not in known and low not in lesson_lower and low not in seen:
                seen.add(low)
                future.append((term, key))
    return lesson_terms, known, future


def design_practice(course_id, lesson_position, level=None):
    """Строит матрицу покрытия урока и план квизов и задач на код. Без запросов к Stepik."""
    folder, item, path = lessontools.lesson_file(course_id, lesson_position)
    logic = lessoncheck._logic_or_empty(folder)
    effective_level = lessoncheck._resolve_level(folder, level)
    prereqs = lessoncheck._prerequisites(folder)
    lesson_terms, known_terms, future_terms = _terms_from_map(logic, lesson_position, prereqs)
    steps_list = lessoncheck._steps(path.read_text(encoding="utf-8"))

    theory_topics = []
    existing_tasks = []
    task_corpus = []
    for step in steps_list:
        if step["kind"] == "text":
            blocks = lessontools.code_blocks(step["condition"])
            prose = lessoncheck._prose(step["condition"])
            subheadings = [line.lstrip("# ").strip()
                           for line in step["condition"].split("\n")
                           if re.match(r"^\s*#{3,}\s+", line)]
            has_error_example = bool(RUST_ERR_CODE.search(step["condition"])) or any(
                "compile_fail" in (b.get("extra") or "").lower() for b in blocks
            )
            theory_topics.append({
                "step": step["number"],
                "sections": subheadings[:8],
                "words": len(prose.split()),
                "code_blocks": len(blocks),
                "has_error_example": has_error_example,
            })
        else:
            data = step.get("data") or {}
            opts = _choice_options(data) if step["kind"] == "choice" else []
            tests = _normalize_tests(data.get("tests")) if step["kind"] == "code" else []
            existing_tasks.append({
                "step": step["number"],
                "type": step["kind"],
                **({"solution": True} if step["solution"] else {}),
                **({"tests_count": len(tests)} if step["kind"] == "code" else {}),
                **({"options_count": len(opts),
                    "has_feedback": any(o["feedback"].strip() for o in opts)} if step["kind"] == "choice" else {}),
            })
            parts = [step["condition"]] + [o["text"] for o in opts] + [o["feedback"] for o in opts]
            task_corpus.append("\n".join(parts))

    corpus_text = "\n".join(task_corpus)
    covered, uncovered = [], []
    for term in lesson_terms:
        pat = lessoncheck.term_pattern(term)
        if pat and pat.search(corpus_text):
            covered.append(term)
        else:
            uncovered.append(term)

    quiz_formats = ["predict_output_or_error", "find_bug_or_fix"]
    if effective_level in ("intermediate", "experienced"):
        quiz_formats.append("trade_off_choice")

    suggestions = []
    if uncovered:
        suggestions.append(f"Закрыть квизами или задачами термины урока: {', '.join(uncovered[:8])}.")
    code_count = sum(1 for t in existing_tasks if t["type"] == "code")
    if code_count < 3:
        suggestions.append(f"Сейчас задач на код: {code_count}. Рекомендуется лестница из 3 уровней: "
                           "разогрев -> рабочая задача -> ловушка/идиоматика.")
    if any(t["type"] == "code" and not t.get("solution") for t in existing_tasks):
        suggestions.append("Добавить эталонное решение (solution:) к существующим задачам на код.")
    if any(t["type"] == "choice" and not t.get("has_feedback") for t in existing_tasks):
        suggestions.append("Добавить поясняющий feedback ко всем вариантам в квизах.")

    return {
        "status": "ok",
        "course_id": course_id,
        "lesson": lesson_position,
        "title": item.get("title"),
        "level": effective_level,
        "rules_file": "rules/TASK_PATTERNS.md",
        "theory_topics": theory_topics,
        "lesson_terms": lesson_terms,
        "covered_terms": covered,
        "uncovered_terms": uncovered,
        "known_terms_count": len(known_terms),
        "forbidden_future_terms": [{"term": t, "introduced_in": k} for t, k in future_terms[:30]],
        "existing_tasks": existing_tasks,
        "recommended_plan": {
            "quiz_formats": quiz_formats,
            "code_task_ladder": ["warmup", "working_case", "idiomatic_or_compiler_trap"],
            "suggestions": suggestions,
        },
        "note": "Используй rules/TASK_PATTERNS.md и COURSE_STYLE.md. После добавления заданий "
                "обязательно запусти stepik_verify_tasks перед публикацией.",
    }


def _check_ahead(text, future_terms):
    hits = []
    for term, intro in future_terms:
        pat = lessoncheck.term_pattern(term)
        if pat and pat.search(text):
            hits.append((term, intro))
    return hits


def _verify_code_step(folder, lesson_path, entry, condition, data, future_terms, strict_warnings):
    issues = []
    number = entry["number"]
    passed = 0
    failed = 0

    try:
        block = steps.build_block(steps.default_block("code"), entry["raw_body"])
    except StepikError as exc:
        issues.append({"step": number, "kind": "invalid_yaml", "severity": "error", "message": str(exc)})
        return issues, passed, failed

    try:
        steps.validate(block)
    except StepikError as exc:
        issues.append({"step": number, "kind": "block_validation", "severity": "error", "message": str(exc)})

    tests = _normalize_tests(data.get("tests"))
    if len(tests) < 3:
        issues.append({"step": number, "kind": "few_tests", "severity": "warning",
                       "message": f"Мало тестов ({len(tests)}); рекомендуется не меньше 3."})
    inputs = [_norm_ws(inp) for inp, _ in tests]
    if len(inputs) != len(set(inputs)):
        issues.append({"step": number, "kind": "duplicate_test_inputs", "severity": "warning",
                       "message": "Есть повторяющиеся входные данные в тестах."})
    outputs = [_norm_ws(out) for _, out in tests]
    if len(outputs) >= 2 and len(set(outputs)) == 1:
        issues.append({"step": number, "kind": "constant_expected_output", "severity": "warning",
                       "message": "Во всех тестах одинаковый ожидаемый вывод — задача легко обходится хардкодом."})
    elif len(outputs) >= 3:
        top_out, top_count = Counter(outputs).most_common(1)[0]
        if top_count / len(outputs) > 0.5:
            issues.append({
                "step": number, "kind": "trivial_output_passes_many", "severity": "warning",
                "message": f"Один и тот же вывод покрывает {top_count} из {len(outputs)} тестов.",
            })

    samples = _extract_condition_samples(condition)
    for idx, (s_in, s_out) in enumerate(samples):
        if idx < len(tests):
            t_in, t_out = tests[idx]
            if _norm_ws(s_in) != _norm_ws(t_in) or _norm_ws(s_out) != _norm_ws(t_out):
                issues.append({
                    "step": number, "kind": "sample_mismatch", "severity": "error",
                    "message": f"Пример #{idx + 1} в условии не совпадает с тестом #{idx + 1}.",
                })

    sol_ref = data.get("solution")
    if not sol_ref:
        issues.append({"step": number, "kind": "missing_solution", "severity": "warning",
                       "message": "У задачи на код не задано эталонное решение (solution:)."})
    else:
        try:
            report = solution.run_solution(folder, lesson_path, block, sol_ref)
            if report.get("status") == "failed":
                failed = 1
                detail = report.get("compile_error") or (
                    report["failures"][0].get("error") if report.get("failures") else "провалены тесты"
                )
                issues.append({
                    "step": number, "kind": "solution_failed", "severity": "error",
                    "message": f"Эталонное решение не прошло проверку: {solution._clip(detail, 180)}",
                })
            elif report.get("status") == "passed":
                passed = 1
                if strict_warnings and report.get("warnings"):
                    issues.append({
                        "step": number, "kind": "compiler_warnings", "severity": "warning",
                        "message": f"Предупреждения компилятора в эталонном решении: {solution._clip(report['warnings'], 180)}",
                    })
        except StepikError as exc:
            failed = 1
            issues.append({"step": number, "kind": "solution_error", "severity": "error", "message": str(exc)})

        # Проверяем, что шаблон не содержит готовое решение.
        relative = os.path.normpath(str(lesson_path.parent.relative_to(folder) / str(sol_ref)))
        try:
            sol_path = coursemap.sw._inside(folder, relative)
            if sol_path.is_file():
                sol_code = sol_path.read_text(encoding="utf-8")
                sol_norm = _norm_ws(sol_code)
                templates = steps.parse_templates((block.get("source") or {}).get("templates_data")) or {}
                for tmpl in templates.values():
                    code_part = tmpl.get("code") if isinstance(tmpl, dict) else tmpl
                    if code_part and len(sol_norm) >= 20 and _norm_ws(code_part) == sol_norm:
                        issues.append({
                            "step": number, "kind": "template_contains_solution", "severity": "error",
                            "message": "В шаблоне задачи оставлено полное эталонное решение.",
                        })
                for term, intro in _check_ahead(condition + "\n" + sol_code, future_terms)[:3]:
                    issues.append({
                        "step": number, "kind": "ahead_of_map", "severity": "warning",
                        "message": f"Термин «{term}» в задаче вводится позже (урок {intro}).",
                    })
        except StepikError:
            pass
    return issues, passed, failed


def _verify_choice_step(entry, condition, data, check_quiz_code):
    issues = []
    number = entry["number"]
    options = _choice_options(data)
    multiple = bool(data.get("multiple"))
    correct = [opt for opt in options if opt["is_correct"]]
    wrong = [opt for opt in options if not opt["is_correct"]]

    if len(options) < 3:
        issues.append({"step": number, "kind": "few_options", "severity": "warning",
                       "message": f"В квизе всего {len(options)} варианта; рекомендуется 3–5."})
    if not data.get("always_correct"):
        if len(correct) == 0:
            issues.append({"step": number, "kind": "invalid_correct_count", "severity": "error",
                           "message": "В квизе не отмечен ни один правильный ответ."})
        elif not multiple and len(correct) > 1:
            issues.append({"step": number, "kind": "invalid_correct_count", "severity": "error",
                           "message": "При single choice отмечено несколько правильных ответов."})
    if options and any(not opt["feedback"].strip() for opt in options):
        issues.append({"step": number, "kind": "missing_feedback", "severity": "warning",
                       "message": "Не у всех вариантов ответа есть поясняющий feedback."})
    if not multiple and len(correct) == 1 and wrong:
        c_len = len(TAG.sub("", correct[0]["text"]).strip())
        w_avg = sum(len(TAG.sub("", opt["text"]).strip()) for opt in wrong) / len(wrong)
        if c_len >= 40 and w_avg > 0 and c_len >= 2.2 * w_avg:
            issues.append({
                "step": number, "kind": "correct_option_stands_out", "severity": "warning",
                "message": f"Правильный ответ значительно длиннее неверных ({c_len} против ~{int(w_avg)} симв.).",
            })

    if check_quiz_code and shutil.which("rustc"):
        rust_blocks = [b for b in lessontools.code_blocks(condition) if b["lang"] in lessontools.RUST]
        if len(rust_blocks) == 1 and not multiple and len(correct) == 1:
            code = rust_blocks[0]["code"]
            phase, _, stderr = lessontools._run_rust(code, wrap_if_needed=True)
            correct_text = correct[0]["text"]
            claims_fail = bool(COMPILE_FAIL_HINT.search(correct_text))
            if claims_fail:
                if phase == "ok":
                    issues.append({
                        "step": number, "kind": "quiz_compile_mismatch", "severity": "error",
                        "message": "Правильный ответ утверждает, что код не скомпилируется, но rustc собрал его без ошибок.",
                    })
                elif phase == "compile_error":
                    expected_codes = sorted(set(RUST_ERR_CODE.findall(correct_text)))
                    got_codes = sorted(set(RUST_ERR_CODE.findall(stderr)))
                    missing = [c for c in expected_codes if c not in got_codes]
                    if missing:
                        issues.append({
                            "step": number, "kind": "quiz_error_code_mismatch", "severity": "error",
                            "message": f"В правильном ответе указан код {', '.join(missing)}, "
                                       f"но rustc выдал {', '.join(got_codes) or 'другую ошибку'}.",
                        })
            elif phase == "compile_error" and not ERROR_QUESTION_HINT.search(condition):
                issues.append({
                    "step": number, "kind": "quiz_code_does_not_compile", "severity": "warning",
                    "message": "Код в вопросе квиза не компилируется, хотя вопрос не спрашивает об ошибке.",
                })

        # Проверяем блоки кода с fn main() внутри правильных вариантов ответа.
        asks_for_error = bool(ERROR_OPTION_PROMPT.search(condition))
        for opt in correct:
            for block in lessontools.code_blocks(opt["text"]):
                if block["lang"] in lessontools.RUST and re.search(r"\bfn\s+main\s*\(", block["code"]):
                    phase, _, _ = lessontools._run_rust(block["code"], wrap_if_needed=False)
                    if phase == "compile_error" and not asks_for_error:
                        issues.append({
                            "step": number, "kind": "quiz_correct_option_code_error", "severity": "error",
                            "message": "Код в правильном варианте ответа не компилируется.",
                        })
    return issues


def verify_tasks(course_id, lesson_position, strict_warnings=True, check_quiz_code=True):
    """Автоматический краш-тест задач на код и квизов урока. Без запросов к Stepik."""
    folder, _, path = lessontools.lesson_file(course_id, lesson_position)
    text = path.read_text(encoding="utf-8")
    logic = lessoncheck._logic_or_empty(folder)
    prereqs = lessoncheck._prerequisites(folder)
    _, _, future_terms = _terms_from_map(logic, lesson_position, prereqs)

    parsed_entries = [entry for entry in parse_lesson(text) if not entry["delete"]]
    issues = []
    code_tasks = choice_tasks = passed_solutions = failed_solutions = 0

    for number, raw in enumerate(parsed_entries, 1):
        condition, yaml_text = split_body(raw["body"])
        if yaml_text is None:
            continue
        try:
            data = load_yaml(yaml_text)
            if not isinstance(data, dict):
                data = {}
        except StepikError as exc:
            issues.append({"step": number, "kind": "invalid_yaml", "severity": "error", "message": str(exc)})
            continue
        kind = str(data.get("type", "unknown"))
        entry = {"number": number, "step_id": raw["step_id"], "raw_body": raw["body"]}
        if kind == "code":
            code_tasks += 1
            step_issues, ok, bad = _verify_code_step(
                folder, path, entry, condition, data, future_terms, strict_warnings
            )
            issues.extend(step_issues)
            passed_solutions += ok
            failed_solutions += bad
        elif kind == "choice":
            choice_tasks += 1
            issues.extend(_verify_choice_step(entry, condition, data, check_quiz_code))

    return {
        "status": "issues_found" if issues else "ok",
        "course_id": course_id,
        "lesson": lesson_position,
        "tasks_checked": code_tasks + choice_tasks,
        "code_tasks": code_tasks,
        "choice_tasks": choice_tasks,
        "passed_solutions": passed_solutions,
        "failed_solutions": failed_solutions,
        "issues_count": len(issues),
        "issues": issues[:30],
        "note": "Краш-тест проверяет структуру YAML, тесты, совпадение примеров условия с tests, "
                "эталонные решения (solution:), шаблоны, термины будущих уроков и Rust-код в квизах. "
                "Ошибки severity='error' исправь до публикации.",
    }


def _query_github_allowlist(topic, limit):
    repos_filter = " ".join(f"repo:{repo}" for repo in OPEN_COURSE_REPOS)
    query = urllib.parse.quote(f"{topic} {repos_filter}")
    url = f"https://api.github.com/search/code?q={query}&per_page={max(1, min(int(limit), 20))}"
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "stepik-mcp",
    }
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(url, headers=headers, method="GET")
    with urllib.request.urlopen(request, timeout=10) as response:
        payload = json.loads(response.read().decode("utf-8"))
    results = []
    for item in payload.get("items") or []:
        repo = (item.get("repository") or {}).get("full_name", "")
        if repo not in OPEN_COURSE_REPOS:
            continue
        results.append({
            "repo": repo,
            "license": OPEN_COURSE_REPOS[repo],
            "path": item.get("path", ""),
            "url": item.get("html_url", ""),
        })
    return results


def search_github_patterns(topic, level="", include_github=True, limit=8):
    """Ищет паттерны квизов и задач во встроенном банке и (опционально) по открытым курсам GitHub."""
    query = (topic or "").strip()
    if not query:
        raise StepikError("topic: укажите тему для поиска паттернов", status=400)
    limit = max(1, min(int(limit), 20))
    level_filter = (level or "").strip().lower()
    tokens = [tok for tok in re.split(r"[\s,;/]+", query.lower()) if tok]

    matched = []
    for pattern in BUILTIN_PATTERNS:
        if level_filter and pattern["level"] != level_filter:
            continue
        haystack = " ".join([pattern["topic"], *pattern["tags"], *pattern["traps"]]).lower()
        if any(tok in haystack for tok in tokens):
            matched.append(pattern)

    github_matches = []
    github_status = "skipped"
    github_note = ""
    if include_github:
        try:
            github_matches = _query_github_allowlist(query, limit)
            github_status = "ok"
        except urllib.error.HTTPError as exc:
            github_status = "unavailable"
            github_note = f"GitHub API вернул HTTP {exc.code} (возможно, нужен GITHUB_TOKEN или достигнут лимит)."
        except Exception as exc:
            github_status = "unavailable"
            github_note = f"Не удалось обратиться к GitHub API: {type(exc).__name__}."

    return {
        "status": "ok",
        "topic": query,
        "allowlist": OPEN_COURSE_REPOS,
        "builtin_patterns": matched[:limit],
        "builtin_count": len(matched),
        "github_status": github_status,
        **({"github_note": github_note} if github_note else {}),
        "github_matches": github_matches[:limit],
        "policy": POLICY_NOTE,
    }
