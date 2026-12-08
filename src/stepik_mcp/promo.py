"""Чтение, планирование и публикация промостраницы курса Stepik.

Запись идёт по той же схеме, что и для уроков: plan_update_course ничего не
отправляет, строит diff и сохраняет план в .stepik/plans/; apply_push проверяет
ALLOWED_WRITE_COURSES и REMOTE_CHANGED, сохраняет снимок курса в snapshots/ и
отправляет PUT courses/<id> (и при необходимости обложку в course-images/<id>).
"""

import difflib
import hashlib
import json
import re
import secrets
from pathlib import Path

import yaml

from .client import StepikError
from .render import html_to_md, md_to_html
from .workspace import _atomic_write, _inside, workspace_root

# Поля, которые переносим из текущего GET courses/<id> при PUT, чтобы не затереть
# соседние настройки промостраницы и не трогать биллинг/внутренние поля.
PRESERVED_COURSE_FIELDS = (
    "title", "title_en", "language", "summary", "description", "target_audience",
    "requirements", "learning_format", "course_format", "workload", "difficulty",
    "acquired_skills", "acquired_assets", "content_details", "intro", "intro_video",
    "preview_lesson", "certificate", "is_certificate_auto_issued",
    "certificate_regular_threshold", "certificate_distinction_threshold",
    "is_certificate_with_score", "authors", "instructors", "is_enabled", "is_public",
    "is_adaptive", "is_idea_compatible",
)

# Поля, доступные к редактированию через stepik_plan_update_course.
PROMO_EDITABLE_FIELDS = (
    "title", "title_en", "language", "summary", "description", "target_audience",
    "requirements", "learning_format", "course_format", "workload", "difficulty",
    "acquired_skills", "acquired_assets", "content_details", "intro",
    "preview_lesson", "certificate", "is_certificate_auto_issued",
    "certificate_regular_threshold", "certificate_distinction_threshold",
    "is_certificate_with_score", "tags",
)

# Поля промостраницы, которые Stepik хранит как HTML.
HTML_PROMO_FIELDS = {"description", "requirements", "learning_format"}

# Поля-списки строк (JSON-массивы).
LIST_STR_FIELDS = {"acquired_skills", "acquired_assets", "content_details"}

# Обычные текстовые поля.
PLAIN_STR_FIELDS = {"title", "title_en", "language", "summary", "target_audience",
                    "course_format", "workload", "intro", "certificate"}

# Целочисленные и булевы поля.
INT_FIELDS = {"preview_lesson", "certificate_regular_threshold", "certificate_distinction_threshold"}
BOOL_FIELDS = {"is_certificate_auto_issued", "is_certificate_with_score"}

VALID_DIFFICULTIES = {None, "", "easy", "normal", "hard"}

# Ключевые блоки промостраницы для оценки полноты заполнения.
PROMO_COMPLETENESS_FIELDS = (
    "title", "summary", "description", "target_audience", "requirements",
    "learning_format", "acquired_skills", "acquired_assets", "difficulty", "cover",
)

# Соответствие заголовков Markdown (## ...) полям промостраницы при чтении из файла.
SECTION_HEADING_MAP = {
    "кратко": "summary",
    "summary": "summary",
    "описание": "description",
    "о курсе": "description",
    "description": "description",
    "для кого": "target_audience",
    "для кого этот курс": "target_audience",
    "target_audience": "target_audience",
    "начальные требования": "requirements",
    "требования": "requirements",
    "requirements": "requirements",
    "как проходит обучение": "learning_format",
    "learning_format": "learning_format",
    "формат": "course_format",
    "формат курса": "course_format",
    "course_format": "course_format",
    "нагрузка": "workload",
    "workload": "workload",
    "чему вы научитесь": "acquired_skills",
    "чему научитесь": "acquired_skills",
    "acquired_skills": "acquired_skills",
    "что вы получите": "acquired_assets",
    "что получите": "acquired_assets",
    "acquired_assets": "acquired_assets",
    "детали контента": "content_details",
    "content_details": "content_details",
}

_HTML_TAG_RE = re.compile(r"</?(?:p|div|ul|ol|li|br|h[1-6]|strong|em|b|i|a|img|table|blockquote|pre|code)\b",
                          re.IGNORECASE)
_LOCAL_IMG_MD_RE = re.compile(r"!\[[^\]]*\]\((?!https?://|//|/media/|data:)([^)\s]+)\)")
_LOCAL_IMG_HTML_RE = re.compile(r'<img\b[^>]*\bsrc=["\'](?!https?://|//|/media/|data:)([^"\']+)["\']',
                                re.IGNORECASE)


def _fetch_course(client, course_id):
    if type(course_id) is not int or course_id < 1:
        raise StepikError("course_id должен быть положительным целым числом", status=400)
    rows = client.by_ids("courses", [course_id])
    if not rows:
        raise StepikError(f"Курс {course_id} не найден или недоступен", status=404)
    return rows[0]


def _normalize_html_field(value):
    """Если передан Markdown без HTML-тегов, переводит его в HTML для Stepik."""
    text = value.strip()
    if not text:
        return ""
    if _HTML_TAG_RE.search(text):
        return text
    return md_to_html(text)


def _normalize_field(name, value):
    if name in HTML_PROMO_FIELDS:
        if not isinstance(value, str):
            raise StepikError(f"Поле {name} должно быть строкой", status=400)
        return _normalize_html_field(value)
    if name in PLAIN_STR_FIELDS:
        if not isinstance(value, str):
            raise StepikError(f"Поле {name} должно быть строкой", status=400)
        cleaned = value.strip()
        if name == "title" and not cleaned:
            raise StepikError("Название курса (title) не может быть пустым", status=400)
        if name == "language" and not cleaned:
            raise StepikError("Язык курса (language) не может быть пустым", status=400)
        return cleaned
    if name == "difficulty":
        if value is None or value == "":
            return None
        if not isinstance(value, str) or value.strip().lower() not in {"easy", "normal", "hard"}:
            raise StepikError("difficulty должен быть одним из: easy, normal, hard (или пусто)", status=400)
        return value.strip().lower()
    if name in LIST_STR_FIELDS:
        if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
            raise StepikError(f"Поле {name} должно быть списком строк", status=400)
        return [item.strip() for item in value if item.strip()]
    if name in INT_FIELDS:
        if value is None:
            if name == "preview_lesson":
                return None
            raise StepikError(f"Поле {name} должно быть целым числом", status=400)
        if type(value) is not int or value < 0:
            raise StepikError(f"Поле {name} должно быть неотрицательным целым числом", status=400)
        return value
    if name in BOOL_FIELDS:
        if type(value) is not bool:
            raise StepikError(f"Поле {name} должно быть логическим значением (true/false)", status=400)
        return value
    if name == "tags":
        if not isinstance(value, list) or not all(type(item) is int and item > 0 for item in value):
            raise StepikError("Поле tags должно быть списком положительных целых ID тегов", status=400)
        return list(dict.fromkeys(value))
    raise StepikError(f"Неизвестное поле промостраницы: {name}", status=400)


def _current_value(course, name):
    val = course.get(name)
    if name in LIST_STR_FIELDS:
        return list(val or [])
    if name == "tags":
        return list(val or [])
    if name in PLAIN_STR_FIELDS or name in HTML_PROMO_FIELDS:
        return val if isinstance(val, str) else ""
    return val


def _course_fingerprint(course, fields):
    data = {name: _current_value(course, name) for name in sorted(fields)}
    data["update_date"] = course.get("update_date")
    return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _format_for_diff(value):
    if value is None:
        return ""
    if isinstance(value, list):
        return "\n".join(f"- {item}" for item in value)
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _parse_bullet_list(body):
    items = []
    for line in body.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        match = re.match(r"^(?:[-*+]|\d+[.)])\s+(.*)$", stripped)
        item = match.group(1).strip() if match else stripped
        if item:
            items.append(item)
    return items


def parse_promo_file(text):
    """Разбирает Markdown-файл промостраницы (YAML frontmatter + разделы ## ...).

    Возвращает словарь обновлений (только указанные в файле поля) и cover_path (если задан).
    """
    text = text.replace("\r\n", "\n")
    updates = {}
    cover_path = None
    body = text

    if text.startswith("---\n"):
        end = text.find("\n---", 4)
        if end != -1:
            raw_fm = text[4:end]
            body = text[end + 4:].lstrip("\n")
            try:
                meta = yaml.safe_load(raw_fm) or {}
            except yaml.YAMLError as exc:
                raise StepikError(f"Некорректный YAML frontmatter в файле промостраницы: {exc}", status=400) from exc
            if not isinstance(meta, dict):
                raise StepikError("Frontmatter файла промостраницы должен быть словарём YAML", status=400)
            for key, value in meta.items():
                if key == "cover_path":
                    if value not in (None, ""):
                        cover_path = str(value).strip()
                elif key in PROMO_EDITABLE_FIELDS:
                    updates[key] = value

    # Разбор разделов «## Заголовок» (и необязательного «# Название» до первого ##).
    lines = body.split("\n")
    current_field = None
    current_lines = []

    def flush():
        if current_field is None:
            return
        content = "\n".join(current_lines).strip()
        if current_field in LIST_STR_FIELDS:
            updates[current_field] = _parse_bullet_list(content)
        else:
            updates[current_field] = content

    for line in lines:
        if line.startswith("# ") and current_field is None and "title" not in updates:
            heading_title = line[2:].strip()
            if heading_title:
                updates["title"] = heading_title
            continue
        if line.startswith("## "):
            flush()
            heading = line[3:].strip().lower().rstrip(":")
            current_field = SECTION_HEADING_MAP.get(heading)
            current_lines = []
            continue
        if current_field is not None:
            current_lines.append(line)
    flush()

    return updates, cover_path


def _promo_completeness(course):
    filled, missing = [], []
    for field in PROMO_COMPLETENESS_FIELDS:
        val = course.get(field)
        ok = bool(val.strip()) if isinstance(val, str) else bool(val)
        (filled if ok else missing).append(field)
    return {
        "filled": filled,
        "missing": missing,
        "score": f"{len(filled)}/{len(PROMO_COMPLETENESS_FIELDS)}",
    }


def get_course_promo(client, course_id):
    """Текущее состояние промостраницы курса со Stepik (только GET)."""
    course = _fetch_course(client, course_id)
    author_ids = course.get("authors") or []
    authors = []
    if author_ids:
        users = {u["id"]: u for u in client.by_ids("users", author_ids)}
        authors = [{"id": uid, "name": users.get(uid, {}).get("full_name") or f"id {uid}"} for uid in author_ids]

    tag_ids = course.get("tags") or []
    tags = []
    if tag_ids:
        tag_rows = {t["id"]: t for t in client.by_ids("tags", tag_ids)}
        tags = [{"id": tid, "title": tag_rows.get(tid, {}).get("title") or f"tag {tid}"} for tid in tag_ids]

    promo = {
        "title": course.get("title") or "",
        "title_en": course.get("title_en") or "",
        "language": course.get("language") or "",
        "summary": course.get("summary") or "",
        "description_html": course.get("description") or "",
        "description_md": html_to_md(course.get("description") or "") if course.get("description") else "",
        "target_audience": course.get("target_audience") or "",
        "requirements_html": course.get("requirements") or "",
        "requirements_md": html_to_md(course.get("requirements") or "") if course.get("requirements") else "",
        "learning_format_html": course.get("learning_format") or "",
        "learning_format_md": (
            html_to_md(course.get("learning_format") or "") if course.get("learning_format") else ""
        ),
        "course_format": course.get("course_format") or "",
        "workload": course.get("workload") or "",
        "difficulty": course.get("difficulty"),
        "acquired_skills": list(course.get("acquired_skills") or []),
        "acquired_assets": list(course.get("acquired_assets") or []),
        "content_details": list(course.get("content_details") or []),
        "cover": course.get("cover"),
        "intro": course.get("intro") or "",
        "intro_video": (course.get("intro_video") or {}).get("id")
        if isinstance(course.get("intro_video"), dict) else course.get("intro_video"),
        "preview_lesson": course.get("preview_lesson"),
        "certificate": course.get("certificate") or "",
        "is_certificate_issued": course.get("is_certificate_issued"),
        "is_certificate_auto_issued": course.get("is_certificate_auto_issued"),
        "certificate_regular_threshold": course.get("certificate_regular_threshold"),
        "certificate_distinction_threshold": course.get("certificate_distinction_threshold"),
        "is_certificate_with_score": course.get("is_certificate_with_score"),
        "tags": tags,
        "authors": authors,
    }

    actions = course.get("actions") or {}
    permissions = {
        key: bool(val.get("enabled")) if isinstance(val, dict) else bool(val)
        for key, val in actions.items()
        if key in ("edit_tags", "can_be_price_changed", "edit_advanced_settings", "can_be_deleted")
    }

    return {
        "status": "ok",
        "course_id": course_id,
        "url": f"{client.base_url}/course/{course_id}",
        "is_public": bool(course.get("is_public")),
        "is_paid": bool(course.get("is_paid")),
        "price": course.get("price"),
        "display_price": course.get("display_price"),
        "update_date": course.get("update_date"),
        "completeness": _promo_completeness(course),
        "permissions": permissions,
        "promo": promo,
    }


def _ensure_course_folder(course_id):
    root = workspace_root()
    root.mkdir(parents=True, exist_ok=True)
    folder = _inside(root, f"course-{course_id}")
    folder.mkdir(exist_ok=True)
    return folder


def plan_update_course(client, course_id, from_file=None, cover_path=None, **fields):
    """План обновления промостраницы курса на Stepik. Ничего не отправляет."""
    from . import publish

    publish._check_allowed(client, course_id)
    course = _fetch_course(client, course_id)
    folder = _ensure_course_folder(course_id)

    raw_updates = {}
    file_cover = None
    source_file = None
    source_sha = None
    if from_file is not None:
        rel = str(from_file).strip()
        if not rel:
            raise StepikError("from_file не может быть пустым", status=400)
        path = _inside(folder, rel)
        if not path.is_file():
            raise StepikError(f"Файл промостраницы не найден: {rel}", status=404)
        content_bytes = path.read_bytes()
        source_sha = publish._sha(content_bytes)
        source_file = path.relative_to(folder).as_posix()
        raw_updates, file_cover = parse_promo_file(content_bytes.decode("utf-8-sig"))

    # Явно переданные аргументы перекрывают значения из файла.
    for key, value in fields.items():
        if value is not None:
            raw_updates[key] = value

    effective_cover = cover_path if cover_path is not None else file_cover

    if not raw_updates and not effective_cover:
        raise StepikError("Не указаны поля для обновления промостраницы (и не задан from_file / cover_path)",
                          status=400)

    normalized = {}
    warnings = []
    for key, value in raw_updates.items():
        if key not in PROMO_EDITABLE_FIELDS:
            raise StepikError(f"Поле {key} нельзя менять этим инструментом", status=400)
        norm = _normalize_field(key, value)
        normalized[key] = norm
        if key in HTML_PROMO_FIELDS:
            if _LOCAL_IMG_MD_RE.search(value) or _LOCAL_IMG_HTML_RE.search(norm):
                warnings.append(
                    f"В поле {key} найдена локальная ссылка на картинку: Stepik не загружает вложения в "
                    "описание курса автоматически — используйте внешний HTTPS URL (например ucarecdn/cdn.stepik.net)."
                )

    if "tags" in normalized:
        actions = course.get("actions") or {}
        edit_tags = actions.get("edit_tags")
        if isinstance(edit_tags, dict) and not edit_tags.get("enabled"):
            warnings.append("Stepik сообщает actions.edit_tags=false: изменение тегов может быть отклонено API.")

    # Проверяем обложку, если задана.
    cover_plan = None
    if effective_cover:
        cpath = _inside(folder, str(effective_cover).strip())
        if not cpath.is_file():
            raise StepikError(f"Файл обложки не найден: {effective_cover}", status=404)
        suffix = cpath.suffix.lower()
        if suffix not in publish.IMAGE_TYPES:
            raise StepikError(f"Неподдерживаемый формат обложки: {suffix}", status=400)
        data = cpath.read_bytes()
        if len(data) > publish.MAX_IMAGE_BYTES:
            raise StepikError("Файл обложки превышает лимит 10 МБ", status=400)
        cover_plan = {
            "path": cpath.relative_to(folder).as_posix(),
            "sha256": publish._sha(data),
            "mime": publish.IMAGE_TYPES[suffix],
            "size": len(data),
        }

    # Сравниваем с текущими значениями на Stepik.
    changes = []
    actual_updates = {}
    diff_parts = [f"# План обновления промостраницы курса {course_id}", ""]
    for key in PROMO_EDITABLE_FIELDS:
        if key not in normalized:
            continue
        old_val = _current_value(course, key)
        new_val = normalized[key]
        if old_val == new_val:
            continue
        actual_updates[key] = new_val
        old_str = _format_for_diff(old_val)
        new_str = _format_for_diff(new_val)
        diff_lines = list(difflib.unified_diff(
            old_str.splitlines(), new_str.splitlines(),
            fromfile=f"stepik:{key}", tofile=f"new:{key}", lineterm="",
        ))
        diff_parts += [f"## {key}", "", "```diff", *diff_lines, "```", ""]
        changes.append({
            "field": key,
            "old_length": len(old_str),
            "new_length": len(new_str),
            "old_preview": old_str[:160],
            "new_preview": new_str[:160],
        })

    if cover_plan:
        diff_parts += ["## cover", "", f"- Загрузка обложки: `{cover_plan['path']}` ({cover_plan['size']} байт)", ""]

    if not actual_updates and not cover_plan:
        return {
            "status": "nothing_to_push",
            "course_id": course_id,
            "note": "Указанные поля промостраницы уже совпадают со Stepik.",
        }

    plan_id = publish._now().strftime("%Y%m%d-%H%M%S-") + secrets.token_hex(3)
    plans = _inside(folder, ".stepik/plans")
    plans.mkdir(parents=True, exist_ok=True)
    diff_path = _inside(plans, f"{plan_id}.diff.md")
    _atomic_write(diff_path, "\n".join(diff_parts), replace=True)

    watched = list(actual_updates.keys()) or ["title", "language"]
    plan = {
        "version": 1,
        "plan_id": plan_id,
        "kind": "update_course",
        "created_at": publish._now().isoformat(),
        "course_id": course_id,
        "remote_fingerprint": _course_fingerprint(course, watched),
        "watched_fields": watched,
        "updates": actual_updates,
        "cover": cover_plan,
        "source_file": source_file,
        "source_sha256": source_sha,
        "operations": [],
    }
    _atomic_write(_inside(plans, f"{plan_id}.json"), json.dumps(plan, ensure_ascii=False, indent=2) + "\n")

    return {
        "status": "planned",
        "plan_id": plan_id,
        "course_id": course_id,
        "kind": "update_course",
        "changed_fields": list(actual_updates.keys()),
        "changes": changes,
        **({"cover": cover_plan["path"]} if cover_plan else {}),
        **({"warnings": warnings} if warnings else {}),
        "diff_path": str(diff_path),
        "note": "На Stepik ничего не отправлено. Применяется stepik_apply_push после подтверждения автора.",
    }


def _build_course_put_payload(current, updates):
    payload = {}
    for key in PRESERVED_COURSE_FIELDS:
        if key not in current:
            continue
        value = current[key]
        if key == "intro_video":
            if isinstance(value, dict):
                value = value.get("id")
            if value is None:
                continue
        payload[key] = value
    payload.setdefault("title", current.get("title") or "")
    payload.setdefault("language", current.get("language") or "ru")
    payload.update(updates)
    return payload


def apply_update_course(client, folder, plan_path, plan):
    """Применяет план обновления промостраницы курса на Stepik."""
    from . import publish

    course_id = plan["course_id"]
    lock = _inside(folder, ".stepik-push.lock")
    try:
        lock.mkdir()
    except FileExistsError:
        raise StepikError("Публикация уже идёт. Если процесс упал, проверьте .stepik-push.lock") from None

    try:
        if plan.get("source_file"):
            src_path = _inside(folder, plan["source_file"])
            if not src_path.is_file() or publish._sha(src_path.read_bytes()) != plan.get("source_sha256"):
                raise StepikError(
                    "LOCAL_CHANGED: файл промостраницы изменился после плана. Постройте новый план",
                    status=409,
                )

        current = _fetch_course(client, course_id)
        if _course_fingerprint(current, plan["watched_fields"]) != plan["remote_fingerprint"]:
            raise StepikError(
                "REMOTE_CHANGED: настройки курса на Stepik изменились после плана. Постройте новый план",
                status=409,
            )

        cover_bytes = None
        cover = plan.get("cover")
        if cover:
            cpath = _inside(folder, cover["path"])
            if not cpath.is_file():
                raise StepikError(f"LOCAL_CHANGED: файл обложки {cover['path']} удалён после плана", status=409)
            cover_bytes = cpath.read_bytes()
            if publish._sha(cover_bytes) != cover["sha256"]:
                raise StepikError(f"LOCAL_CHANGED: файл обложки {cover['path']} изменился после плана", status=409)

        stamp = publish._now().strftime("%Y-%m-%d_%H%M%S")
        snapshots = _inside(folder, "snapshots")
        snapshots.mkdir(exist_ok=True)
        snapshot = _inside(snapshots, f"{stamp}-{plan['plan_id'][-6:]}-course-{course_id}.json")
        _atomic_write(snapshot, json.dumps(current, ensure_ascii=False, indent=2) + "\n")

        done = []
        updated_course = current
        updates = plan.get("updates") or {}
        if updates:
            payload = _build_course_put_payload(current, updates)
            response = client.put(f"courses/{course_id}", {"course": payload})
            rows = response.get("courses") or []
            if rows:
                updated_course = rows[0]
            publish._log(
                folder, course_id=course_id, operation="update_course",
                fields=sorted(updates.keys()), result="ok",
            )
            done.append({"op": "update_course", "fields": sorted(updates.keys())})

        if cover and cover_bytes is not None:
            response = client.upload(
                f"course-images/{course_id}", {}, Path(cover["path"]).name,
                cover_bytes, cover["mime"], method="PUT", file_field="cover",
            )
            publish._log(
                folder, course_id=course_id, operation="upload_cover",
                path=cover["path"], new_hash=cover["sha256"], result="ok",
            )
            done.append({"op": "upload_cover", "path": cover["path"],
                         "cover": ((response.get("course-images") or [{}])[0]).get("cover")})

        # Сохраняем свежий снимок курса в .stepik/course.json.
        meta_dir = _inside(folder, ".stepik")
        meta_dir.mkdir(exist_ok=True)
        _atomic_write(_inside(meta_dir, "course.json"),
                      json.dumps(updated_course, ensure_ascii=False, indent=2) + "\n", replace=True)

        plan["applied_at"] = publish._now().isoformat()
        plan["result"] = "ok"
        plan["snapshot"] = str(snapshot)
        _atomic_write(plan_path, json.dumps(plan, ensure_ascii=False, indent=2) + "\n", replace=True)
        return {
            "status": "published",
            "kind": "update_course",
            "course_id": course_id,
            "changed_fields": sorted(updates.keys()),
            "snapshot": str(snapshot),
            "done": done,
            "note": f"Промостраница курса {course_id} обновлена. Снимок до правки сохранён в snapshots/.",
        }
    except StepikError as exc:
        publish._log(folder, course_id=course_id, operation="update_course", result="error", error=str(exc))
        raise
    finally:
        lock.rmdir()
