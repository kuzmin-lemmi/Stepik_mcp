"""Работа с комментариями и решениями через план и подтверждение.

plan_delete_comments находит комментарии по фильтру и сохраняет план, ничего
не удаляя. apply_delete_comments удаляет ровно комментарии из плана, если
автор назвал их точное число, и только те, что не изменились после плана.
По умолчанию в план попадают только комментарии аккаунта токена и только
без ответов: чужие комментарии и ветки с ответами — по явному флагу.
all_in_lesson берёт все комментарии одного урока: любых авторов, с ответами
и без фильтра по тексту.
Полные копии удалённых комментариев остаются в snapshots/.

plan_publish_solution готовит публикацию решения задания во вкладке «Решения»
и закрепление комментария, ничего не отправляя. apply_publish_solution после
подтверждения текста отправляет (или прикрепляет уже засчитанное) решение,
публикует комментарий и закрепляет его.
"""

import hashlib
import html
import json
import re
import secrets
import time
from datetime import datetime, timezone

from .client import StepikError, collect_limited
from .publish import _check_allowed, _log
from .render import md_to_html
from .solution import run_code
from .workspace import _atomic_write, _inside, workspace_root

MAX_COMMENTS = 5000
PREVIEW = 120
SOLUTION_POLL_ATTEMPTS = 30
SOLUTION_POLL_DELAY = 1.0
MAX_COMMENT_LENGTH = 150000


def plain_text(value):
    """Текст комментария без HTML и лишних пробелов: по нему работает фильтр."""
    text = re.sub(r"<[^>]+>", " ", value or "")
    return " ".join(html.unescape(text).split())


def _sha(text):
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


def _now():
    return datetime.now(timezone.utc)


def _service_folder(course_id):
    """Папка курса для планов и журнала; создаётся, если курс ещё не скачивали."""
    root = workspace_root()
    folder = _inside(root, f"course-{course_id}")
    _inside(folder, ".stepik/plans").mkdir(parents=True, exist_ok=True)
    return folder


def _course_steps(client, course_id):
    """step_id -> позиция «модуль.урок.шаг» для всех шагов курса."""
    course = client.by_ids("courses", [course_id])
    if not course:
        raise StepikError(f"Курс {course_id} не найден или недоступен", status=404)
    sections = client.by_ids("sections", course[0].get("sections") or [])
    units = client.by_ids("units", [unit for section in sections for unit in section.get("units") or []])
    lessons = {lesson["id"]: lesson for lesson in client.by_ids("lessons", [unit.get("lesson") for unit in units])}
    section_position = {section["id"]: section.get("position") for section in sections}
    positions = {}
    for unit in units:
        lesson = lessons.get(unit.get("lesson")) or {}
        for number, step_id in enumerate(lesson.get("steps") or [], 1):
            positions[step_id] = f"{section_position.get(unit.get('section'))}.{unit.get('position')}.{number}"
    return positions


def plan_delete_comments(client, course_id, text=None, contains=None, lesson_position=None, user_id=None,
                         include_replied=False, all_in_lesson=False):
    _check_allowed(client, course_id)
    if all_in_lesson:
        if not lesson_position:
            raise StepikError("all_in_lesson удаляет комментарии одного урока: укажите lesson_position вида 6.2",
                              status=400)
        include_replied = True
    elif not text and not contains:
        raise StepikError("Нужен фильтр: text (весь текст комментария) или contains (часть текста)", status=400)
    if lesson_position is not None and not re.fullmatch(r"[1-9][0-9]*\.[1-9][0-9]*", lesson_position):
        raise StepikError("lesson_position должен быть вида 6.2", status=400)
    me = ((client.get("stepics/1").get("users") or [{}])[0]).get("id")
    author = user_id if user_id is not None or all_in_lesson else me
    positions = _course_steps(client, course_id)
    rows, truncated = collect_limited(client, "comments", max_items=MAX_COMMENTS, course=course_id)

    wanted_text = plain_text(text) if text else None
    needle = contains.casefold() if contains else None
    matched, skipped = [], []
    for row in rows:
        position = positions.get(row.get("target"))
        if position is None:
            continue  # комментарий не под шагом этого курса
        if lesson_position and not position.startswith(lesson_position + "."):
            continue
        if (author is not None and row.get("user") != author) or row.get("is_deleted"):
            continue
        body = plain_text(row.get("text"))
        if wanted_text is not None and body != wanted_text:
            continue
        if needle is not None and needle not in body.casefold():
            continue
        item = {"id": row["id"], "step_id": row.get("target"), "position": position, "user": row.get("user"),
                "time": row.get("time"), "parent": row.get("parent"), "replies": row.get("reply_count") or 0,
                "text_sha256": _sha(row.get("text")), "preview": body[:PREVIEW]}
        if item["replies"] and not include_replied:
            skipped.append({"id": row["id"], "position": position, "reason": f"есть ответы ({item['replies']})"})
            continue
        matched.append(item)

    summary = {"course_id": course_id, "found": len(matched), "scanned": len(rows),
               **({"truncated": True} if truncated else {}),
               "skipped": skipped[:20], "skipped_count": len(skipped)}
    if not matched:
        return {"status": "nothing_to_delete", **summary, "note": "Подходящих комментариев нет. Ничего не удалено."}

    folder = _service_folder(course_id)
    plan_id = _now().strftime("%Y%m%d-%H%M%S-") + secrets.token_hex(3)
    plans = _inside(folder, ".stepik/plans")
    plan = {"version": 1, "plan_id": plan_id, "kind": "delete_comments", "created_at": _now().isoformat(),
            "course_id": course_id, "author": author, "include_replied": include_replied,
            "all_in_lesson": all_in_lesson, "comments": matched}
    lines = [f"Удаление комментариев курса {course_id}: {len(matched)} шт.", ""]
    for item in matched:
        reply = f", ответ на {item['parent']}" if item["parent"] else ""
        lines.append(f"- comment {item['id']} · шаг {item['position']} · user {item['user']} · {item['time']}{reply}: "
                     f"{item['preview']}")
    listing = _inside(plans, f"{plan_id}.comments.txt")
    _atomic_write(listing, "\n".join(lines) + "\n")
    _atomic_write(_inside(plans, f"{plan_id}.json"), json.dumps(plan, ensure_ascii=False, indent=2) + "\n")
    by_lesson, by_user = {}, {}
    for item in matched:
        lesson = item["position"].rsplit(".", 1)[0]
        by_lesson[lesson] = by_lesson.get(lesson, 0) + 1
        by_user[item["user"]] = by_user.get(item["user"], 0) + 1
    if all_in_lesson and author is None:
        warning = (f"Удаляются комментарии всех авторов урока {lesson_position}, включая учеников "
                   f"и ветки с ответами: {len(matched)} шт.")
    elif author != me:
        warning = f"Это комментарии другого пользователя ({author}), не автора курса"
    else:
        warning = None
    return {
        "status": "planned", "plan_id": plan_id, **summary, "confirm_count": len(matched),
        "by_lesson": by_lesson, "by_user": by_user, "examples": [item["preview"] for item in matched[:5]],
        "list_path": str(listing),
        **({"warning": warning} if warning else {}),
        "note": "Ничего не удалено. Покажите автору список и вызывайте stepik_apply_delete_comments с "
                "confirm_count, только если автор подтвердил удаление. Удаление на Stepik не отменить; "
                "копии комментариев сохранятся в snapshots/.",
    }


def apply_delete_comments(client, course_id, plan_id, confirm_count):
    _check_allowed(client, course_id)
    if not re.fullmatch(r"\d{8}-\d{6}-[0-9a-f]{6}", plan_id or ""):
        raise StepikError("Некорректный plan_id", status=400)
    folder = _service_folder(course_id)
    plan_path = _inside(folder, f".stepik/plans/{plan_id}.json")
    if not plan_path.is_file():
        raise StepikError("План не найден. Сначала вызовите stepik_plan_delete_comments", status=404)
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    if plan.get("kind") != "delete_comments" or plan["course_id"] != course_id:
        raise StepikError("Это не план удаления комментариев этого курса", status=400)
    if plan.get("applied_at"):
        raise StepikError("План уже применён", status=409)
    planned = plan["comments"]
    if confirm_count != len(planned):
        raise StepikError(f"DELETE_NOT_CONFIRMED: план удаляет {len(planned)} комментариев; передайте это число "
                          "в confirm_count, только если автор подтвердил удаление", status=409)

    lock = _inside(folder, ".stepik-comments-delete.lock")
    try:
        lock.mkdir()
    except FileExistsError:
        raise StepikError("Удаление уже идёт. Если процесс упал, проверьте .stepik-comments-delete.lock") from None
    try:
        current = {row["id"]: row for row in client.by_ids("comments", [item["id"] for item in planned])}
        snapshots = _inside(folder, "snapshots")
        snapshots.mkdir(exist_ok=True)
        snapshot = _inside(snapshots, f"{_now().strftime('%Y-%m-%d_%H%M%S')}-{plan_id[-6:]}-comments.json")
        _atomic_write(snapshot, json.dumps([current[item["id"]] for item in planned if item["id"] in current],
                                           ensure_ascii=False, indent=2) + "\n")
        deleted, skipped = [], []
        # Сначала ответы, потом корни веток: удалённый корень может унести ответы с собой.
        for item in sorted(planned, key=lambda item: item.get("parent") is None):
            row = current.get(item["id"])
            reason = None
            if row is None or row.get("is_deleted"):
                reason = "уже удалён"
            elif row.get("user") != item["user"] or _sha(row.get("text")) != item["text_sha256"]:
                reason = "изменился после плана"
            elif (row.get("reply_count") or 0) and not plan.get("include_replied"):
                reason = "появились ответы"
            if reason:
                skipped.append({"id": item["id"], "reason": reason})
                continue
            try:
                client.delete(f"comments/{item['id']}")
            except StepikError as exc:
                _log(folder, course_id=course_id, comment_id=item["id"], step_id=item["step_id"],
                     operation="delete_comment", result="error", error=str(exc))
                skipped.append({"id": item["id"], "reason": str(exc)})
                break  # не продолжаем вслепую после ошибки API
            _log(folder, course_id=course_id, comment_id=item["id"], step_id=item["step_id"],
                 operation="delete_comment", old_hash=item["text_sha256"], result="ok")
            deleted.append(item["id"])
        plan["applied_at"] = _now().isoformat()
        plan["result"] = {"deleted": len(deleted), "skipped": len(skipped)}
        _atomic_write(plan_path, json.dumps(plan, ensure_ascii=False, indent=2) + "\n", replace=True)
        return {
            "status": "deleted" if len(deleted) == len(planned) else "partial", "plan_id": plan_id,
            "deleted": len(deleted), "planned": len(planned), "skipped": skipped[:20], "snapshot": str(snapshot),
            "note": "Копии удалённых комментариев сохранены в snapshot; на Stepik их не вернуть.",
        }
    finally:
        lock.rmdir()


# --------------------------------------------------------------------------
# Решения заданий: локальная проверка, публикация и закрепление
# --------------------------------------------------------------------------

def _step_source(client, step_id):
    rows = client.by_ids("step-sources", [step_id])
    if not rows:
        raise StepikError(f"Шаг {step_id} не найден или недоступен", status=404)
    return rows[0]


def _step_context(client, step_id, course_id=None):
    """Шаг -> (step, course_id, lesson_id) с проверкой, что писать в курс можно."""
    steps = client.by_ids("steps", [step_id])
    if not steps:
        raise StepikError(f"Шаг {step_id} не найден или недоступен", status=404)
    step = steps[0]
    lesson_id = step.get("lesson")
    if not lesson_id:
        raise StepikError(f"API не вернул урок для шага {step_id}", status=502)
    units = client.get("units", lesson=lesson_id).get("units", []) or []
    units = [unit for unit in units if unit.get("lesson") == lesson_id]
    sections = client.by_ids("sections", sorted({unit.get("section") for unit in units if unit.get("section")}))
    courses = sorted({section.get("course") for section in sections if section.get("course")})
    if course_id is not None:
        if course_id not in courses:
            raise StepikError(f"WRITE_NOT_ALLOWED: шаг {step_id} не входит в курс {course_id}", status=403)
        chosen = course_id
    elif not courses:
        raise StepikError(f"Шаг {step_id} не привязан ни к одному курсу", status=404)
    elif len(courses) > 1:
        raise StepikError(
            f"Шаг {step_id} входит в несколько курсов ({', '.join(map(str, courses))}); укажите course_id",
            status=400,
        )
    else:
        chosen = courses[0]
    _check_allowed(client, chosen)
    return step, chosen, lesson_id


def _own_submissions(client, step_id, user_id):
    rows, _ = collect_limited(
        client, "submissions", key="submissions", max_items=200, step=step_id, user=user_id,
    )
    return rows


def _find_own_submission(client, step_id, user_id, submission_id):
    row = next((item for item in _own_submissions(client, step_id, user_id)
                if item.get("id") == submission_id), None)
    if row is None:
        raise StepikError(
            f"Решение {submission_id} не найдено среди решений шага {step_id} этого аккаунта",
            status=404,
        )
    return row


def _poll_submission(client, step_id, user_id, submission_id):
    row = None
    for number in range(SOLUTION_POLL_ATTEMPTS):
        row = next((item for item in _own_submissions(client, step_id, user_id)
                    if item.get("id") == submission_id), None)
        if row is None:
            return None
        if row.get("status") not in (None, "evaluation"):
            return row
        if number + 1 < SOLUTION_POLL_ATTEMPTS:
            time.sleep(SOLUTION_POLL_DELAY)
    return row


def _comment_sha(text):
    return _sha(text)


def plan_publish_solution(client, step_id, text, code=None, language=None, submission_id=None,
                          pin=True, course_id=None):
    """План публикации решения во вкладке «Решения»; на Stepik ничего не отправляет."""
    if not isinstance(text, str) or not text.strip():
        raise StepikError("text: нужен текст комментария в Markdown", status=400)
    if (code is None) == (submission_id is None):
        raise StepikError(
            "Укажите что-то одно: code (новое решение) или submission_id (ваше уже засчитанное решение)",
            status=400,
        )
    step, chosen_course, lesson_id = _step_context(client, step_id, course_id)
    source = _step_source(client, step_id)
    block = source.get("block") or {}
    actions = step.get("actions") or {}
    if block.get("name") == "text" or not actions.get("submit"):
        raise StepikError(f"Шаг {step_id} — не задание: публиковать решение можно только под заданием", status=400)
    if len(step.get("discussion_threads") or []) < 2:
        raise StepikError(f"У шага {step_id} нет вкладки «Решения»", status=400)
    comment_markdown = text.strip()
    comment_html = md_to_html(comment_markdown)
    if len(comment_html) > MAX_COMMENT_LENGTH:
        raise StepikError(f"Текст комментария слишком длинный ({len(comment_html)} символов HTML)", status=400)
    me = ((client.get("stepics/1").get("users") or [{}])[0]).get("id")
    if me is None:
        raise StepikError("API не вернул текущего пользователя", status=502)

    report = None
    chosen_submission = None
    if submission_id is not None:
        if not isinstance(submission_id, int):
            raise StepikError("submission_id должен быть числом", status=400)
        row = _find_own_submission(client, step_id, me, submission_id)
        status = row.get("status")
        if status == "evaluation":
            raise StepikError(f"Решение {submission_id} ещё проверяется Stepik; повторите позже", status=409)
        if status != "correct":
            raise StepikError(
                f"SUBMISSION_NOT_CORRECT: решение {submission_id} не засчитано (status={status})",
                status=400,
            )
        chosen_submission = int(submission_id)
    else:
        if block.get("name") != "code":
            raise StepikError(
                "code: новое решение можно отправить только для задачи на код; для другого задания укажите submission_id",
                status=400,
            )
        report = run_code(block, code, language)
        if report.get("status") == "failed":
            raise StepikError(
                f"SOLUTION_FAILED: решение не прошло локальные тесты "
                f"({report.get('passed')}/{report.get('total')}): "
                + json.dumps(report.get("failures") or [], ensure_ascii=False),
                status=400,
            )
        language = report.get("language")

    folder = _service_folder(chosen_course)
    first = _now()
    plan_id = first.strftime("%Y%m%d-%H%M%S-") + secrets.token_hex(3)
    plans = _inside(folder, ".stepik/plans")
    comment_sha = _comment_sha(comment_html)
    plan = {
        "version": 1, "plan_id": plan_id, "kind": "publish_solution", "created_at": first.isoformat(),
        "course_id": chosen_course, "step_id": step_id, "lesson_id": lesson_id,
        "step_position": step.get("position"), "comment_markdown": comment_markdown,
        "comment_html": comment_html, "comment_sha256": comment_sha, "pin": bool(pin),
        "submission_id": chosen_submission, "code": code, "language": language,
        "local_check": report,
    }
    lines = [
        f"Публикация решения шага {step_id} (урок {lesson_id}, курс {chosen_course})",
        f"Вкладка: Решения · закрепить: {'да' if pin else 'нет'}",
        f"Подтверждение: confirm_sha256={comment_sha}",
        "",
    ]
    if chosen_submission is not None:
        lines.append(f"Решение: существующее submission {chosen_submission}")
    else:
        result = report or {}
        if result.get("status") == "passed":
            check = f"локальная проверка пройдена ({result.get('passed')}/{result.get('total')})"
        elif result.get("status") == "not_run":
            check = f"локально не проверялось: {result.get('note')}"
        else:
            check = f"локальная проверка: {result.get('status')}"
        lines.append(f"Решение: новое, язык {language}, {check}")
    lines += ["", "Комментарий (Markdown):", "", comment_markdown, ""]
    if code:
        lines += ["Код решения:", "", "```", code.rstrip(), "```", ""]
    listing = _inside(plans, f"{plan_id}.solution.txt")
    _atomic_write(listing, "\n".join(lines) + "\n")
    _atomic_write(_inside(plans, f"{plan_id}.json"), json.dumps(plan, ensure_ascii=False, indent=2) + "\n")
    submission_info = (
        {"mode": "existing", "id": chosen_submission} if chosen_submission is not None
        else {"mode": "new", "language": language, "local_check": report}
    )
    result = {
        "status": "planned", "plan_id": plan_id, "course_id": chosen_course, "step_id": step_id,
        "lesson_id": lesson_id, "step_position": step.get("position"), "thread": "solutions",
        "pin": bool(pin), "confirm_sha256": comment_sha, "submission": submission_info,
        "comment_preview": plain_text(comment_html)[:PREVIEW], "list_path": str(listing),
        "plan_path": str(_inside(plans, f"{plan_id}.json")),
        "note": "На Stepik ничего не отправлено. Покажите автору текст комментария и решение; "
                "stepik_apply_publish_solution вызывайте только после явного подтверждения с confirm_sha256.",
    }
    if report and report.get("status") == "not_run":
        result["warning"] = report.get("note")
    return result


def _apply_failure(plan, plan_path, folder, course_id, reason):
    plan["failure"] = reason
    _atomic_write(plan_path, json.dumps(plan, ensure_ascii=False, indent=2) + "\n", replace=True)
    _log(folder, course_id=course_id, lesson_id=plan.get("lesson_id"), step_id=plan["step_id"],
         operation="publish_solution", result="error", error=reason)


def apply_publish_solution(client, course_id, plan_id, confirm_sha256):
    """Публикует план: отправляет/прикрепляет решение, пишет комментарий и закрепляет."""
    _check_allowed(client, course_id)
    if not re.fullmatch(r"\d{8}-\d{6}-[0-9a-f]{6}", plan_id or ""):
        raise StepikError("Некорректный plan_id", status=400)
    folder = _service_folder(course_id)
    plan_path = _inside(folder, f".stepik/plans/{plan_id}.json")
    if not plan_path.is_file():
        raise StepikError("План не найден. Сначала вызовите stepik_plan_publish_solution", status=404)
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    if plan.get("kind") != "publish_solution" or plan.get("course_id") != course_id:
        raise StepikError("Это не план публикации решения этого курса", status=400)
    if plan.get("applied_at"):
        raise StepikError("План уже применён", status=409)
    if not isinstance(confirm_sha256, str) or not secrets.compare_digest(
            confirm_sha256.strip().lower(), plan.get("comment_sha256", "")):
        raise StepikError(
            "PUBLISH_NOT_CONFIRMED: передайте confirm_sha256 из плана, только если автор подтвердил текст комментария",
            status=409,
        )
    if plan.get("failure"):
        raise StepikError(f"PLAN_FAILED: {plan['failure']}", status=409)

    step, _, _ = _step_context(client, plan["step_id"], course_id)
    source = _step_source(client, plan["step_id"])
    if (source.get("block") or {}).get("name") == "text" or not (step.get("actions") or {}).get("submit"):
        raise StepikError(f"Шаг {plan['step_id']} больше не задание", status=409)
    me = ((client.get("stepics/1").get("users") or [{}])[0]).get("id")
    if me is None:
        raise StepikError("API не вернул текущего пользователя", status=502)

    submission_id = plan.get("submission_id")
    if submission_id is not None:
        row = _poll_submission(client, plan["step_id"], me, submission_id)
        if row is None:
            _apply_failure(plan, plan_path, folder, course_id,
                           f"решение {submission_id} не найдено среди решений шага")
            raise StepikError(f"Решение {submission_id} не найдено на Stepik", status=404)
        status = row.get("status")
        if status in (None, "evaluation"):
            raise StepikError(
                f"SUBMISSION_EVALUATION: Stepik ещё проверяет решение {submission_id}; повторите позже",
                status=409,
            )
        if status != "correct":
            reason = f"Stepik оценил решение как {status} (score {row.get('score')})"
            _apply_failure(plan, plan_path, folder, course_id, reason)
            raise StepikError(f"SOLUTION_NOT_CORRECT: {reason}; комментарий не опубликован", status=409)
    else:
        if not plan.get("code") or not plan.get("language"):
            raise StepikError("В плане нет ни submission_id, ни решения", status=400)
        if not plan.get("attempt_id"):
            attempt_response = client.post("attempts", {"attempt": {"step": plan["step_id"]}})
            attempt = (attempt_response.get("attempts") or [{}])[0]
            attempt_id = attempt.get("id")
            if not attempt_id:
                raise StepikError("Stepik не вернул attempt при отправке решения", status=502)
            plan["attempt_id"] = attempt_id
            _atomic_write(plan_path, json.dumps(plan, ensure_ascii=False, indent=2) + "\n", replace=True)
        if not plan.get("submission_id"):
            submission_response = client.post("submissions", {"submission": {
                "attempt": plan["attempt_id"],
                "reply": {"code": plan["code"], "language": plan["language"]},
            }})
            created = (submission_response.get("submissions") or [{}])[0]
            created_id = created.get("id")
            if not created_id:
                raise StepikError("Stepik не вернул submission при отправке решения", status=502)
            plan["submission_id"] = created_id
            plan["submission_created"] = True
            _atomic_write(plan_path, json.dumps(plan, ensure_ascii=False, indent=2) + "\n", replace=True)
            _log(folder, course_id=course_id, lesson_id=plan.get("lesson_id"), step_id=plan["step_id"],
                 operation="create_submission", submission_id=created_id, attempt_id=plan["attempt_id"],
                 result="ok")
        submission_id = plan["submission_id"]
        row = _poll_submission(client, plan["step_id"], me, submission_id)
        if row is None:
            _apply_failure(plan, plan_path, folder, course_id,
                           f"созданное решение {submission_id} не найдено среди решений шага")
            raise StepikError(f"Созданное решение {submission_id} не найдено на Stepik", status=502)
        status = row.get("status")
        if status in (None, "evaluation"):
            raise StepikError(
                f"SUBMISSION_EVALUATION: Stepik ещё проверяет решение {submission_id}; повторите позже",
                status=409,
            )
        if status != "correct":
            reason = f"Stepik оценил решение как {status} (score {row.get('score')})"
            _apply_failure(plan, plan_path, folder, course_id, reason)
            raise StepikError(f"SOLUTION_NOT_CORRECT: {reason}; комментарий не опубликован", status=409)

    comment_id = plan.get("comment_id")
    if not comment_id:
        response = client.post("comments", {"comment": {
            "target": plan["step_id"], "parent": None, "text": plan["comment_html"],
            "thread": "solutions", "submission": submission_id,
        }})
        created = (response.get("comments") or [{}])[0]
        comment_id = created.get("id")
        if not comment_id:
            raise StepikError("Stepik не вернул созданный комментарий", status=502)
        plan["comment_id"] = comment_id
        _atomic_write(plan_path, json.dumps(plan, ensure_ascii=False, indent=2) + "\n", replace=True)
        _log(folder, course_id=course_id, lesson_id=plan.get("lesson_id"), step_id=plan["step_id"],
             operation="publish_solution_comment", comment_id=comment_id, submission_id=submission_id,
             new_hash=plan["comment_sha256"], result="ok")

    if plan.get("pin") and not plan.get("pinned"):
        try:
            response = client.put(f"comments/{comment_id}", {"comment": {
                "target": plan["step_id"], "parent": None, "text": plan["comment_html"],
                "thread": "solutions", "is_pinned": True,
            }})
            row = (response.get("comments") or [{}])[0]
            pinned = bool(row.get("is_pinned"))
            if not pinned:
                try:
                    checked = client.get("comments", ids=[comment_id])
                    current = (checked.get("comments") or [{}])[0]
                    pinned = bool(current.get("is_pinned"))
                except StepikError:
                    pinned = False
        except StepikError as exc:
            plan["pin_error"] = str(exc)
            _atomic_write(plan_path, json.dumps(plan, ensure_ascii=False, indent=2) + "\n", replace=True)
            _log(folder, course_id=course_id, lesson_id=plan.get("lesson_id"), step_id=plan["step_id"],
                 operation="pin_comment", comment_id=comment_id, result="error", error=str(exc))
            return {
                "status": "partial", "plan_id": plan_id, "course_id": course_id, "step_id": plan["step_id"],
                "comment_id": comment_id, "submission_id": submission_id, "pinned": False,
                "error": str(exc),
                "note": "Комментарий опубликован, но не закреплён. Повторите stepik_apply_publish_solution "
                        "с тем же confirm_sha256 после устранения причины.",
            }
        if not pinned:
            plan["pin_error"] = "Stepik не подтвердил закрепление"
            _atomic_write(plan_path, json.dumps(plan, ensure_ascii=False, indent=2) + "\n", replace=True)
            _log(folder, course_id=course_id, lesson_id=plan.get("lesson_id"), step_id=plan["step_id"],
                 operation="pin_comment", comment_id=comment_id, result="error",
                 error=plan["pin_error"])
            return {
                "status": "partial", "plan_id": plan_id, "course_id": course_id, "step_id": plan["step_id"],
                "comment_id": comment_id, "submission_id": submission_id, "pinned": False,
                "error": plan["pin_error"],
                "note": "Комментарий опубликован, но не закреплён. Повторите stepik_apply_publish_solution "
                        "с тем же confirm_sha256 после устранения причины.",
            }
        plan["pinned"] = True
        plan["pin_error"] = None
        _log(folder, course_id=course_id, lesson_id=plan.get("lesson_id"), step_id=plan["step_id"],
             operation="pin_comment", comment_id=comment_id, new_hash=plan["comment_sha256"], result="ok")

    now = _now()
    plan["applied_at"] = now.isoformat()
    pinned = bool(plan.get("pin") and plan.get("pinned"))
    plan["result"] = {"comment_id": comment_id, "submission_id": submission_id, "pinned": pinned}
    _atomic_write(plan_path, json.dumps(plan, ensure_ascii=False, indent=2) + "\n", replace=True)
    snapshots = _inside(folder, "snapshots")
    snapshots.mkdir(exist_ok=True)
    snapshot = _inside(snapshots, f"{now.strftime('%Y-%m-%d_%H%M%S')}-{plan_id[-6:]}-solution-comment.json")
    _atomic_write(snapshot, json.dumps({
        "plan_id": plan_id, "course_id": course_id, "lesson_id": plan.get("lesson_id"),
        "step_id": plan["step_id"], "comment_id": comment_id, "submission_id": submission_id,
        "text": plan["comment_html"], "pinned": pinned,
    }, ensure_ascii=False, indent=2) + "\n")
    step_url = f"https://stepik.org/lesson/{plan.get('lesson_id')}/step/{plan.get('step_position') or 1}"
    return {
        "status": "published", "plan_id": plan_id, "course_id": course_id, "step_id": plan["step_id"],
        "lesson_id": plan.get("lesson_id"), "comment_id": comment_id, "submission_id": submission_id,
        "pinned": pinned, "step_url": step_url, "snapshot": str(snapshot),
        "note": "Решение опубликовано во вкладке «Решения»." + (" Комментарий закреплён." if pinned else ""),
    }
