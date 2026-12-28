"""Совместная работа над курсом: карта курса COURSE_LOGIC.md, режимы и состояние работ.

COURSE_MAP.md генерирует загрузчик (список файлов), а COURSE_LOGIC.md — рабочий
документ автора: о чём курс, модули и уроки, на что опирается каждый урок.
Файл создаётся один раз и дальше не перезаписывается; сервер только читает его
и сообщает, каких уроков в карте нет и что не заполнено.
"""

import json
import re

from .client import StepikError
from . import workspace as sw

LOGIC_FILE = "COURSE_LOGIC.md"
FIELDS = {
    "learns": "Что ученик узнаёт:",
    "depends": "Опирается на:",
    "terms": "Новые термины:",
    "tasks": "Задания:",
    "state": "Состояние:",
}
LEARNS = FIELDS["learns"]
LESSON_HEADING = re.compile(r"^###\s+(\d+\.\d+)\.?\s*(.*)$")
REPORT_NAME = re.compile(r"^(\d{4}-\d{2}-\d{2})-(review|student|second)-(\d+\.\d+)\b.*\.md$")
HANDOFF_NAME = re.compile(r"^\d{4}-\d{2}-\d{2}.*handoff.*\.md$")
MODES = ("edit", "student")
LIMIT = 30

# Сводка правил для ответа инструмента: старые папки курса хранят прежний AGENTS.md.
COMMON_RULES = [
    "Если в ответе есть last_handoff, прочитай эту передачу и предложи автору продолжить с того места.",
    "Решения автора записывай в DECISIONS.md, чтобы не предлагать их заново.",
    "В чат пиши коротко: номер замечания, где, суть одной строкой и буквы вариантов. Полный текст — в файле отчёта.",
    "Что делать дальше по курсу, показывает stepik_course_status.",
    "В конце сессии напиши передачу в sessions/ по sessions/HANDOFF_TEMPLATE.md.",
]
EDIT_RULES = [
    "Перед проверкой или правкой урока прочитай COURSE_LOGIC.md, COURSE_STYLE.md, DECISIONS.md и нужные файлы rules/.",
    "Пустые места карты заполняй по тексту уроков и показывай автору; цели курса и модулей подтверждает автор.",
    "Длинный урок читай по шагам: stepik_lesson_outline даёт строки файла для каждого шага.",
    "Перед рецензией вызови stepik_check_lesson: он находит термины из будущих уроков, отсылки и «очевидно». "
    "Примеры кода проверяй stepik_run_examples, комментарии учеников — stepik_comment_digest (если сохранены).",
    "Перед правкой урока сохрани версию: stepik_save_version. Вернуть весь файл или один шаг — "
    "stepik_restore_version (сначала без apply, показать автору).",
    "REVIEW: замечания с местом (шаг, step_id, цитата) и вариантами A/B/C пиши в sessions/ГГГГ-ММ-ДД-review-<урок>.md, "
    "урок не меняй. Если есть отчёт ученика (sessions/*-student-<урок>.md), начни с его находок.",
    "Жди ответа автора вида «1A, 2 — свой вариант, 3 пропусти». Принятые пункты вноси все сразу, отметь их "
    "в отчёте, затем один stepik_plan_push и один общий diff.",
    "Задание опирается только на то, что было в этом уроке и в предыдущих по карте. Для задачи на код добавь "
    "эталонное решение (solution: в YAML-блоке) — stepik_plan_push прогонит его на тестах.",
    "После правки урока обнови его запись в COURSE_LOGIC.md (термины, задания, «Состояние: исправлен»).",
    "Перед публикацией можно показать автору stepik_preview_lesson, а крупную правку сначала выложить в "
    "тестовый курс через stepik_stage_lesson.",
    "Публикация: если автор уже явно попросил опубликовать и в плане нет confirm_steps/confirm_delete — сразу "
    "stepik_plan_push → stepik_apply_push без второго вопроса; иначе покажи diff и жди «да».",
]
STUDENT_COMMON_RULES = [
    "Ты ученик, а не редактор: проходи уроки по порядку, не заглядывай в будущие уроки и не додумывай то, "
    "чего в курсе ещё не было.",
    "Примеры кода проверяй stepik_run_examples: ошибка или другой вывод в примере — находка.",
    "Отчёт пиши в sessions/ГГГГ-ММ-ДД-student-<урок>.md (для не-новичка можно с суффиксом уровня, "
    "например ...-student-<урок>-intermediate.md): укажи уровень ученика, затем находки — номер, где "
    "(шаг и цитата), что случилось с учеником, тяжесть (блокер / мешает / мелочь), критерий. "
    "Урок и карту не меняй.",
    "После отчёта предложи автору перейти к правке: режим «править курс вместе» начнёт с находок ученика.",
]
STUDENT_PROFILES = {
    "novice": {
        "label": "полный новичок",
        "rules_file": "rules/STUDENT_TEST_RULES.md",
        "read_first": ["rules/STUDENT_TEST_RULES.md", LOGIC_FILE],
        "role": (
            "Ты полный новичок: знаешь только то, что было в пройденных уроках этого курса. Любой "
            "необъяснённый термин, пропущенный шаг рассуждения или «догадайся сам» — находка."
        ),
        "rules": [
            "Критерии проверки — rules/STUDENT_TEST_RULES.md. Карту COURSE_LOGIC.md используй, чтобы понять, "
            "что ученик уже прошёл и что вводится позже, а не чтобы додумывать урок.",
            "Задания решай сам только по материалу урока. Не смог решить или пришлось догадываться — это находка.",
            "stepik_check_lesson подскажет термины из будущих уроков, отсылки и «очевидно»; проверь их глазами новичка.",
        ],
    },
    "intermediate": {
        "label": "специалист среднего уровня",
        "rules_file": "rules/STUDENT_INTERMEDIATE_RULES.md",
        "read_first": ["rules/STUDENT_INTERMEDIATE_RULES.md", "COURSE_STYLE.md", LOGIC_FILE],
        "role": (
            "Ты специалист среднего уровня: уже знаешь базу и/или прошёл предыдущую ступень, но этот курс "
            "проходишь впервые. Не придирайся к базовым понятиям из входных требований, но требуй глубины, "
            "технической точности, честных объяснений «почему это работает так» и осмысленной практики."
        ),
        "rules": [
            "Стартовые знания бери из «Для кого курс / Уровень ученика на входе / Что ученик уже должен уметь» "
            "в COURSE_STYLE.md, «Начальные требования» в COURSE_INFO.md (если есть) и «Для кого» в COURSE_LOGIC.md. "
            "Всё сверх заявленного входа без объяснения — скрытый пререквизит и находка.",
            "Критерии проверки — rules/STUDENT_INTERMEDIATE_RULES.md. Карту COURSE_LOGIC.md используй, чтобы "
            "сверять, какие новые темы уже введены в этом курсе, а какие запланированы позже.",
            "Задания решай сам, опираясь на входную базу и материал урока: проверяй, что задача отрабатывает "
            "именно новую концепцию, а не рутинный ввод-вывод, и что тесты честны к валидным альтернативным решениям.",
            "stepik_check_lesson подскажет термины из будущих уроков курса, отсылки и «очевидно»: отфильтруй "
            "то, что входит в базовый уровень ученика, и проверь реальные пробелы и забегания вперёд.",
        ],
    },
    "experienced": {
        "label": "специалист с опытом",
        "rules_file": "rules/STUDENT_EXPERIENCED_RULES.md",
        "read_first": ["rules/STUDENT_EXPERIENCED_RULES.md", "COURSE_STYLE.md", LOGIC_FILE],
        "role": (
            "Ты специалист с опытом: уверенно владеешь основой и практикой, но курс проходишь впервые. Ищи то, "
            "что мешает именно опытному: долгие повторы известного и воду, медленный темп, задания без новой "
            "мысли, неточности и антипаттерны, которые практик заметит сразу."
        ),
        "rules": [
            "Стартовые знания бери из COURSE_STYLE.md, COURSE_INFO.md (если есть) и COURSE_LOGIC.md. "
            "Оценивай, даёт ли урок реальную пользу сверх базы.",
            "Критерии проверки — rules/STUDENT_EXPERIENCED_RULES.md. Карту COURSE_LOGIC.md используй, чтобы "
            "видеть замысел курса и не путать осознанный повтор с водой.",
            "Задания решай сам с позиции практика: проверяй, не ломают ли тесты идиоматичные решения, есть ли "
            "в задачах реальный вызов и нет ли противоречий с индустриальной практикой.",
            "stepik_check_lesson используй как подсказку для проверки несогласованности и забеганий вперёд "
            "по новым темам курса.",
        ],
    },
}
LEVELS = {name: profile["role"] for name, profile in STUDENT_PROFILES.items()}


def _lesson_key(key):
    return tuple(int(part) for part in key.split("."))


def logic_skeleton(manifest, titles):
    """Заготовка карты по структуре курса. titles: {lesson_id: название}."""
    lines = [
        f"# Карта курса: {manifest['title']}", "",
        "> Ведут агент и автор вместе. Агент читает карту перед проверкой или правкой урока",
        "> и обновляет запись урока после правки. Цели курса и модулей подтверждает автор.",
        "> Новые термины пишите через запятую, код — в обратных кавычках: `print()`, `for`.",
        "> Сервер этот файл не перезаписывает.", "",
        "## О курсе", "",
        "- **Цель курса:**",
        "- **Для кого:**",
        "- **Уже знает на входе (термины):**",
        "- **Что ученик умеет в конце:**",
        "- **Сквозной пример или проект:**", "",
    ]
    for module in manifest["modules"]:
        lines += [f"## Модуль {module['position']}. {module['title']}", "",
                  "- **Зачем модуль:**",
                  "- **Что ученик умеет после модуля:**", ""]
        keys = sorted((key for key, item in manifest["lessons"].items()
                       if item["section_id"] == module["section_id"]), key=_lesson_key)
        for key in keys:
            item = manifest["lessons"][key]
            title = titles.get(item["lesson_id"]) or item.get("title") or f"урок {item['lesson_id']}"
            lines += [f"### {key}. {title}", ""]
            lines += [f"- **{label}**" for name, label in FIELDS.items() if name != "state"]
            lines += [f"- **{FIELDS['state']}** не проверен", ""]
    return "\n".join(lines)


def parse_logic(text):
    """Записи уроков карты: {"5.2": {"title": ..., "learns": ..., "terms": ..., ...}} в порядке файла."""
    lessons, current = {}, None
    for line in text.splitlines():
        heading = LESSON_HEADING.match(line)
        if heading:
            current = lessons.setdefault(heading[1], {"title": heading[2].strip()})
            continue
        if line.startswith("#"):
            current = None
        elif current is not None:
            for name, label in FIELDS.items():
                if label in line and name not in current:
                    current[name] = line.split(label, 1)[1].replace("**", "").strip()
    return lessons


def logic_gaps(text):
    """Уроки из карты и те, у которых не заполнено «Что ученик узнаёт»."""
    lessons = parse_logic(text)
    return list(lessons), [key for key, entry in lessons.items() if not entry.get("learns")]


def split_terms(value):
    """«список (list), `len()`; срез» -> ["список", "list", "`len()`", "срез"]."""
    terms = []
    for part in re.split(r"[,;]", value or ""):
        part = part.strip().rstrip(".")
        if part in ("", "-", "—", "нет"):
            continue
        if part.startswith("`"):
            terms.append(part)
            continue
        inner = re.findall(r"\(([^)]+)\)", part)
        outer = re.sub(r"\([^)]+\)", "", part).strip()
        for term in [outer, *inner]:
            if term.strip():
                terms.append(term.strip())
    return terms


PREREQ_LABEL = "Уже знает на входе (термины):"
STYLE_LEVEL_LABEL = "Уровень ученика на входе:"
STYLE_SKILLS_LABEL = "Что ученик уже должен уметь:"
STYLE_PREREQ_LABELS = ("Уже знает термины (пререквизиты):", "Уже знает термины:", "Пререквизиты:")


def parse_course_prerequisites(text):
    """Термины из «Уже знает на входе (термины):» в разделе «О курсе» карты COURSE_LOGIC.md."""
    in_about = False
    for line in (text or "").splitlines():
        if line.startswith("## "):
            in_about = "О курсе" in line
            continue
        if in_about and PREREQ_LABEL in line:
            value = line.split(PREREQ_LABEL, 1)[1].replace("**", "").strip()
            return split_terms(value)
    return []


def _map_level_name(value):
    text = (value or "").strip().lower()
    if not text:
        return None
    if any(word in text for word in ("intermediate", "средн", "мидл", "middle", "ступень 2")):
        return "intermediate"
    if any(word in text for word in ("experienced", "опытн", "senior", "продвинут")):
        return "experienced"
    if any(word in text for word in ("novice", "нович", "с нуля", "базов")):
        return "novice"
    return None


def read_course_student_defaults(folder):
    """Читает уровень на входе, background и пререквизиты из COURSE_STYLE.md (если файл есть)."""
    path = sw._inside(folder, "COURSE_STYLE.md")
    if not path.is_file():
        return {"level": None, "background": "", "prerequisites": []}
    level, background, prereqs = None, "", []
    in_audience = False
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("## "):
            in_audience = "Для кого" in line
            continue
        if not in_audience:
            continue
        clean = re.sub(r"<!--.*?-->", "", line).strip()
        if STYLE_LEVEL_LABEL in clean:
            level = _map_level_name(clean.split(STYLE_LEVEL_LABEL, 1)[1].replace("**", ""))
        elif STYLE_SKILLS_LABEL in clean:
            value = clean.split(STYLE_SKILLS_LABEL, 1)[1].replace("**", "").strip()
            if value not in ("", "-", "—"):
                background = value
        else:
            for label in STYLE_PREREQ_LABELS:
                if label in clean:
                    prereqs.extend(split_terms(clean.split(label, 1)[1].replace("**", "").strip()))
                    break
    return {"level": level, "background": background, "prerequisites": prereqs}


def detect_course_level(folder):
    """Уровень ученика из COURSE_STYLE.md, по умолчанию 'novice'."""
    return read_course_student_defaults(folder)["level"] or "novice"


def _read_manifest(folder, course_id):
    index = sw._inside(folder, ".course.json")
    try:
        manifest = json.loads(index.read_text(encoding="utf-8"))
        if manifest["version"] != 1 or manifest["course_id"] != course_id:
            raise ValueError("version or course ID mismatch")
        if not isinstance(manifest["modules"], list) or not isinstance(manifest["lessons"], dict):
            raise ValueError("invalid structure")
        for module in manifest["modules"]:
            sw._inside(folder, module["path"])
        for item in manifest["lessons"].values():
            sw._inside(folder, item["path"])
    except (ValueError, KeyError, TypeError) as exc:
        raise StepikError("Invalid .course.json; existing files were not overwritten") from exc
    return manifest


def _manifest(client, folder, course_id):
    index = sw._inside(folder, ".course.json")
    if index.exists():
        return _read_manifest(folder, course_id)
    lock = sw._inside(folder, ".stepik-cache.lock")
    if any(path != lock and path.name not in sw.SERVICE_ENTRIES for path in folder.iterdir()):
        raise StepikError("Course folder is not empty but has no .course.json; manual inspection required")
    manifest = sw.course_structure(client, course_id)
    sw._atomic_write(index, json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
    return manifest


def course_folder(course_id):
    """Папка уже скачанного курса; для локальных инструментов без запросов к Stepik."""
    if type(course_id) is not int or course_id < 1:
        raise StepikError("course_id must be a positive integer", status=400)
    folder = sw._inside(sw.workspace_root(), f"course-{course_id}")
    if not sw._inside(folder, ".course.json").is_file():
        raise StepikError("Папка курса не создана: сначала stepik_start_editing или stepik_cache_lesson", status=404)
    return folder


def read_logic(folder):
    path = sw._inside(folder, LOGIC_FILE)
    if not path.is_file():
        raise StepikError("Карты курса нет: сначала вызовите stepik_start_editing", status=404)
    return parse_logic(path.read_text(encoding="utf-8"))


def last_handoff(folder):
    sessions = sw._inside(folder, "sessions")
    if not sessions.is_dir():
        return None
    names = sorted(path.name for path in sessions.iterdir() if path.is_file() and HANDOFF_NAME.match(path.name))
    return f"sessions/{names[-1]}" if names else None


def start_editing(client, course_id, mode="edit", level=None, background=""):
    """Готовит папку курса к совместной работе и возвращает, что в карте ещё не заполнено."""
    if type(course_id) is not int or course_id < 1:
        raise StepikError("course_id must be a positive integer", status=400)
    if mode not in MODES:
        raise StepikError(f"mode: {' или '.join(MODES)}", status=400)
    explicit_level = level if isinstance(level, str) and level.strip() else None
    if explicit_level is not None and explicit_level not in LEVELS:
        raise StepikError(f"level: {', '.join(LEVELS)}", status=400)
    bg = background.strip() if isinstance(background, str) else ""
    root = sw.workspace_root()
    root.mkdir(parents=True, exist_ok=True)
    folder = sw._inside(root, f"course-{course_id}")
    folder.mkdir(exist_ok=True)
    lock = sw._inside(folder, ".stepik-cache.lock")
    try:
        lock.mkdir()
    except FileExistsError:
        raise StepikError("Course cache is busy. If a process crashed, inspect .stepik-cache.lock before removing it.") from None
    try:
        manifest = _manifest(client, folder, course_id)
        for module in manifest["modules"]:
            sw._inside(folder, module["path"]).mkdir(exist_ok=True)
        sw._write_instructions(folder)
        sw.save_index(folder, manifest)

        logic = sw._inside(folder, LOGIC_FILE)
        if logic.exists():
            status = "existing"
            text = logic.read_text(encoding="utf-8")
        else:
            status = "created"
            ids = [item["lesson_id"] for item in manifest["lessons"].values()]
            lessons = sw._objects(client, "lessons", ids) if ids else {}
            text = logic_skeleton(manifest, {lid: row.get("title", "") for lid, row in lessons.items()})
            sw._atomic_write(logic, text)

        present, empty = logic_gaps(text)
        order = sorted(manifest["lessons"], key=_lesson_key)
        missing = [key for key in order if key not in present]
        downloaded = [key for key in order if sw._inside(folder, manifest["lessons"][key]["path"]).is_file()]
        handoff = last_handoff(folder)
        if mode == "edit":
            effective_level = None
            level_source = None
            read_first = [LOGIC_FILE, "COURSE_STYLE.md", "DECISIONS.md", "rules/REVIEW_RULES.md"]
            rules = EDIT_RULES + COMMON_RULES
            hint = "Спроси автора, с какого урока начать."
        else:
            defaults = read_course_student_defaults(folder)
            if explicit_level is not None:
                effective_level = explicit_level
                level_source = None
            elif defaults["level"] is not None:
                effective_level = defaults["level"]
                level_source = "COURSE_STYLE.md"
            else:
                effective_level = "novice"
                level_source = None
            if not bg and defaults["background"]:
                bg = defaults["background"]
            profile = STUDENT_PROFILES[effective_level]
            read_first = list(profile["read_first"])
            if effective_level != "novice" and sw._inside(folder, "COURSE_INFO.md").is_file():
                read_first.append("COURSE_INFO.md")
            bg_rule = (
                [f"Заданный автором профиль стартовых знаний ученика: {bg}. "
                 "Опирайся на него при прохождении уроков и проверке пререквизитов."]
                if bg else []
            )
            rules = [profile["role"]] + bg_rule + profile["rules"] + STUDENT_COMMON_RULES + COMMON_RULES
            hint = "Спроси автора, какие уроки пройти (по умолчанию — с первого по порядку)."
        return {
            "status": "ready", "mode": mode,
            **({"level": effective_level} if mode == "student" else {}),
            **({"level_source": level_source} if mode == "student" and level_source else {}),
            **({"background": bg} if mode == "student" and bg else {}),
            "course_id": course_id, "course_path": str(folder),
            "course_logic": {"path": str(logic), "status": status},
            "lesson_count": len(order), "downloaded_lessons": len(downloaded),
            "lessons_without_summary": empty[:LIMIT], "lessons_without_summary_count": len(empty),
            "lessons_missing_in_map": missing[:LIMIT], "lessons_missing_in_map_count": len(missing),
            **({"last_handoff": handoff} if handoff else {}),
            "read_first": read_first,
            "rules": rules,
            "next": f"{hint} Уроки скачивай stepik_cache_lesson или весь курс stepik_pull_course; "
                    "пустые места карты заполняй по мере чтения уроков.",
        }
    finally:
        lock.rmdir()


def _comment_count(path):
    comments = path.with_name(path.name[:-3] + ".comments.md")
    if not comments.is_file():
        return None
    return sum(1 for line in comments.read_text(encoding="utf-8").splitlines() if line.startswith("### comment "))


def course_status(course_id):
    """Что сделано по курсу и что дальше. Только локальные файлы, без запросов к Stepik."""
    folder = course_folder(course_id)
    manifest = _read_manifest(folder, course_id)
    logic_path = sw._inside(folder, LOGIC_FILE)
    logic = parse_logic(logic_path.read_text(encoding="utf-8")) if logic_path.is_file() else {}

    reports = {}
    sessions = sw._inside(folder, "sessions")
    if sessions.is_dir():
        for path in sorted(sessions.iterdir()):
            match = REPORT_NAME.match(path.name)
            if match and path.is_file():
                reports.setdefault(match[3], {})[match[2]] = f"sessions/{path.name}"

    order = sorted(manifest["lessons"], key=_lesson_key)
    by_state, not_downloaded, commented = {}, [], []
    student_only, unchecked = [], []
    for key in order:
        path = sw._inside(folder, manifest["lessons"][key]["path"])
        if not path.is_file():
            not_downloaded.append(key)
        else:
            count = _comment_count(path)
            if count:
                commented.append((count, key))
        state = (logic.get(key, {}).get("state") or "нет в карте").lower()
        by_state.setdefault(state, []).append(key)
        done = reports.get(key, {})
        if "student" in done and "review" not in done:
            student_only.append(key)
        if not done and state in ("не проверен", "нет в карте"):
            unchecked.append(key)

    commented.sort(key=lambda pair: (-pair[0], _lesson_key(pair[1])))
    without_summary = [key for key in order if key in logic and not logic[key].get("learns")]
    suggestions = []
    if student_only:
        suggestions.append(f"Перейти к правке по отчётам ученика: {', '.join(student_only[:5])}")
    if commented:
        suggestions.append(f"Посмотреть уроки с комментариями: {', '.join(key for _, key in commented[:3])}")
    if unchecked:
        suggestions.append(f"Пройти учеником или проверить: {', '.join(unchecked[:5])}")
    if without_summary:
        suggestions.append(f"Заполнить карту для уроков: {', '.join(without_summary[:5])}")
    handoff = last_handoff(folder)
    return {
        "status": "ok", "course_id": course_id, "course_path": str(folder),
        "lesson_count": len(order), "course_logic": logic_path.is_file(),
        **({"last_handoff": handoff} if handoff else {}),
        "by_state": {state: keys[:LIMIT] for state, keys in by_state.items()},
        "not_downloaded": not_downloaded[:LIMIT], "not_downloaded_count": len(not_downloaded),
        "lessons_without_summary": without_summary[:LIMIT],
        "reports": {key: reports[key] for key in order if key in reports},
        "most_commented": [{"lesson": key, "comments": count} for count, key in commented[:5]],
        "next": suggestions or ["Все уроки проверены; можно пройти курс учеником ещё раз после правок."],
        "note": "Комментарии посчитаны только по сохранённым .comments.md (stepik_cache_lesson_comments).",
    }
