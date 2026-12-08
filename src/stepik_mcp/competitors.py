"""Поиск и сравнительный анализ курсов конкурентов на Stepik. Только чтение (GET)."""

import re
from statistics import median

from .client import StepikError, collect_limited, first_value
from .promo import _promo_completeness
from .render import clean

MAX_COMPARE_COURSES = 10
MAX_SEARCH_LIMIT = 50

_COURSE_URL_RE = re.compile(r"/course/(\d+)")

# Тематические сигналы жалоб в отзывах (эвристика, проверяется агентом по цитатам).
COMPLAINT_TOPICS = {
    "outdated": ("устарел", "старая версия", "неактуальн", "deprecated", "старый", "давно не обновл"),
    "practice_and_tasks": ("мало практик", "мало задач", "сложные задач", "не хватает задач", "нет практик",
                           "задач нет", "слишком прост", "слишком сложн"),
    "explanations_and_structure": ("непонятн", "плохо объясн", "мало теори", "вода", "поверхностн", "скомкан",
                                   "галопом", "нет объясн", "сложно понять", "забега"),
    "bugs_and_checker": ("ошибк", "баг", "тест не проход", "не работает", "сломан", "опечатк", "крив", "не принима"),
    "support_and_feedback": ("не отвеча", "поддержк", "обратн", "брошен", "заброшен", "игнор", "комментар"),
    "price_value": ("не стоит", "дорог", "денег", "переплат", "бесплатн", "цена", "возврат"),
}


def parse_course_id(value):
    """Принимает int, строку с числом или URL курса Stepik и возвращает int course_id."""
    if type(value) is int and value > 0:
        return value
    if isinstance(value, str):
        text = value.strip()
        if text.isdigit() and int(text) > 0:
            return int(text)
        match = _COURSE_URL_RE.search(text)
        if match:
            return int(match.group(1))
    raise StepikError(f"Некорректный ID или ссылка курса: {value!r}", status=400)


def _parse_course_ids(course_ids, max_count=MAX_COMPARE_COURSES):
    if not isinstance(course_ids, list) or not course_ids:
        raise StepikError("Передайте непустой список ID (или ссылок) курсов", status=400)
    parsed = list(dict.fromkeys(parse_course_id(item) for item in course_ids))
    if len(parsed) > max_count:
        raise StepikError(f"За один вызов можно сравнить не более {max_count} курсов", status=400)
    return parsed


def _to_float(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _round_or_none(value, digits=2):
    return round(value, digits) if value is not None else None


def _load_review_summaries(client, courses):
    summary_ids = [c.get("review_summary") for c in courses if c.get("review_summary")]
    if not summary_ids:
        return {}
    try:
        rows = client.by_ids("course-review-summaries", sorted(set(summary_ids)), key="course-review-summaries")
    except StepikError:
        return {}
    return {row.get("id"): row for row in rows if row.get("id") is not None}


def _load_users_map(client, courses):
    user_ids = []
    for course in courses:
        for uid in course.get("authors") or []:
            if isinstance(uid, int):
                user_ids.append(uid)
    if not user_ids:
        return {}
    try:
        rows = client.by_ids("users", sorted(set(user_ids)), key="users")
    except StepikError:
        return {}
    return {row.get("id"): row for row in rows if row.get("id") is not None}


def _load_tags_map(client, courses):
    tag_ids = []
    for course in courses:
        for tid in course.get("tags") or []:
            if isinstance(tid, int):
                tag_ids.append(tid)
    if not tag_ids:
        return {}
    try:
        rows = client.by_ids("tags", sorted(set(tag_ids)), key="tags")
    except StepikError:
        return {}
    return {row.get("id"): row for row in rows if row.get("id") is not None}


def _rating_info(course, summaries):
    row = summaries.get(course.get("review_summary"))
    if not row:
        return {"average": None, "count": 0, "distribution": None, "negative_pct": None}
    avg = _to_float(row.get("average"))
    count = int(row.get("count") or 0)
    dist_raw = row.get("distribution")
    dist = None
    neg_pct = None
    if isinstance(dist_raw, list) and len(dist_raw) == 5:
        dist = {str(i + 1): int(dist_raw[i] or 0) for i in range(5)}
        total = sum(dist.values())
        if total > 0:
            neg = dist["1"] + dist["2"] + dist["3"]
            neg_pct = round(neg * 100.0 / total, 1)
    return {
        "average": _round_or_none(avg, 2),
        "count": count,
        "distribution": dist,
        "negative_pct": neg_pct,
    }


def _course_metrics_row(client, course, summaries, users, catalog_positions=None):
    cid = course["id"]
    rating = _rating_info(course, summaries)
    price = _to_float(course.get("price"))
    promo_price = _to_float(course.get("default_promo_code_price"))
    learners = int(course.get("learners_count") or 0)
    certs = int(course.get("certificates_count") or 0)
    cert_ratio = round(certs * 100.0 / learners, 1) if learners > 0 and course.get("is_certificate_issued") else None
    authors = [
        users.get(uid, {}).get("full_name") or f"id {uid}"
        for uid in (course.get("authors") or [])
    ]
    return {
        "course_id": cid,
        "url": f"{client.base_url}/course/{cid}",
        "title": course.get("title") or "",
        "authors": authors,
        "catalog_position": (catalog_positions or {}).get(cid),
        "is_paid": bool(course.get("is_paid")),
        "price": price,
        "currency_code": course.get("currency_code"),
        "display_price": course.get("display_price"),
        "promo_code": course.get("default_promo_code_name"),
        "promo_price": promo_price,
        "rating": rating["average"],
        "reviews_count": rating["count"],
        "negative_reviews_pct": rating["negative_pct"],
        "learners_count": learners,
        "certificates_count": certs,
        "certs_per_learner_pct": cert_ratio,
        "lessons_count": int(course.get("lessons_count") or 0),
        "quizzes_count": int(course.get("quizzes_count") or 0),
        "challenges_count": int(course.get("challenges_count") or 0),
        "videos_duration_min": round((course.get("videos_duration") or 0) / 60.0, 1),
        "difficulty": course.get("difficulty"),
        "with_certificate": bool(course.get("with_certificate") or course.get("is_certificate_issued")),
        "became_published_at": course.get("became_published_at"),
        "update_date": course.get("update_date"),
        "summary": (course.get("summary") or "").strip()[:280],
    }


def _niche_summary(rows):
    paid_prices = [r["price"] for r in rows if r["is_paid"] and r["price"] is not None]
    ratings = [r["rating"] for r in rows if r["rating"] is not None and r["reviews_count"] > 0]
    learners = [r["learners_count"] for r in rows]
    return {
        "returned": len(rows),
        "paid_count": sum(1 for r in rows if r["is_paid"]),
        "free_count": sum(1 for r in rows if not r["is_paid"]),
        "median_price": round(median(paid_prices), 2) if paid_prices else None,
        "min_price": min(paid_prices) if paid_prices else None,
        "max_price": max(paid_prices) if paid_prices else None,
        "avg_rating": round(sum(ratings) / len(ratings), 2) if ratings else None,
        "total_learners": sum(learners),
    }


def search_courses(client, query, is_paid=None, language="ru", with_certificate=None,
                   tag=None, limit=15, sort_by="learners", include_catalog_rank=True):
    """Поиск курсов конкурентов по ключевому слову и фильтрам с метриками рейтинга и цены."""
    if not isinstance(query, str) or not query.strip():
        raise StepikError("Укажите непустой поисковый запрос query", status=400)
    query = query.strip()
    if type(limit) is not int or not 1 <= limit <= MAX_SEARCH_LIMIT:
        raise StepikError(f"limit должен быть целым числом от 1 до {MAX_SEARCH_LIMIT}", status=400)
    if sort_by not in ("learners", "rating", "price", "updated", "catalog"):
        raise StepikError("sort_by должен быть одним из: learners, rating, price, updated, catalog", status=400)

    params = {"search": query, "is_public": "true"}
    if language:
        params["language"] = language
    if is_paid is not None:
        params["is_paid"] = "true" if is_paid else "false"
    if with_certificate is not None:
        params["with_certificate"] = "true" if with_certificate else "false"
    if tag is not None:
        params["tag"] = tag

    courses_raw, _ = collect_limited(client, "courses", key="courses", max_items=max(limit * 3, 40),
                                     max_pages=3, **params)

    catalog_positions = {}
    if include_catalog_rank:
        sr_params = {"query": query, "type": "course"}
        if language:
            sr_params["language"] = language
        if is_paid is not None:
            sr_params["is_paid"] = "true" if is_paid else "false"
        if with_certificate is not None:
            sr_params["with_certificate"] = "true" if with_certificate else "false"
        if tag is not None:
            sr_params["tag"] = tag
        try:
            sr_rows, _ = collect_limited(client, "search-results", key="search-results",
                                         max_items=40, max_pages=2, **sr_params)
            for idx, item in enumerate(sr_rows, 1):
                cid = item.get("course") or item.get("target_id")
                if isinstance(cid, int) and cid not in catalog_positions:
                    catalog_positions[cid] = item.get("position") or idx
        except StepikError:
            catalog_positions = {}

    by_id = {c["id"]: c for c in courses_raw if c.get("id") is not None}

    # Если прямой поиск по courses дал меньше limit, дополняем курсами из каталога search-results.
    if len(by_id) < limit and catalog_positions:
        missing_ids = [cid for cid in catalog_positions if cid not in by_id][:limit - len(by_id)]
        if missing_ids:
            try:
                extra = client.by_ids("courses", missing_ids, key="courses")
                for course in extra:
                    if course.get("id") is not None and course.get("is_public", True):
                        by_id[course["id"]] = course
            except StepikError:
                pass

    courses = list(by_id.values())
    summaries = _load_review_summaries(client, courses)
    users = _load_users_map(client, courses)
    rows = [_course_metrics_row(client, c, summaries, users, catalog_positions) for c in courses]

    if sort_by == "learners":
        rows.sort(key=lambda r: (r["learners_count"], r["reviews_count"]), reverse=True)
    elif sort_by == "rating":
        rows.sort(key=lambda r: (r["rating"] or 0.0, r["reviews_count"]), reverse=True)
    elif sort_by == "price":
        rows.sort(key=lambda r: (r["price"] if r["price"] is not None else -1.0, r["learners_count"]), reverse=True)
    elif sort_by == "updated":
        rows.sort(key=lambda r: (r["update_date"] or ""), reverse=True)
    elif sort_by == "catalog":
        rows.sort(key=lambda r: (r["catalog_position"] is None, r["catalog_position"] or 999999,
                                 -r["learners_count"]))

    selected = rows[:limit]
    return {
        "status": "ok",
        "query": query,
        "filters": {
            "is_paid": is_paid, "language": language, "with_certificate": with_certificate,
            "tag": tag, "sort_by": sort_by,
        },
        "niche_summary": _niche_summary(selected),
        "courses": selected,
    }


def _load_syllabus(client, courses):
    section_ids = []
    for course in courses:
        section_ids.extend(course.get("sections") or [])
    if not section_ids:
        return {}

    sections = {s["id"]: s for s in client.by_ids("sections", list(dict.fromkeys(section_ids)), key="sections")}
    unit_ids = []
    for sid in section_ids:
        sec = sections.get(sid)
        if sec:
            unit_ids.extend(sec.get("units") or [])
    units = {u["id"]: u for u in client.by_ids("units", list(dict.fromkeys(unit_ids)), key="units")} if unit_ids else {}
    lesson_ids = [units[uid]["lesson"] for uid in unit_ids if uid in units and units[uid].get("lesson")]
    lessons = (
        {ls["id"]: ls for ls in client.by_ids("lessons", list(dict.fromkeys(lesson_ids)), key="lessons")}
        if lesson_ids else {}
    )

    out = {}
    for course in courses:
        modules = []
        public_lessons = 0
        for pos, sid in enumerate(course.get("sections") or [], 1):
            sec = sections.get(sid)
            if not sec:
                continue
            mod_lessons = []
            for lpos, uid in enumerate(sec.get("units") or [], 1):
                unit = units.get(uid)
                if not unit:
                    continue
                lesson = lessons.get(unit.get("lesson"))
                if not lesson:
                    continue
                is_pub = bool(lesson.get("is_public"))
                if is_pub:
                    public_lessons += 1
                mod_lessons.append({
                    "position": f"{pos}.{lpos}",
                    "lesson_id": lesson["id"],
                    "title": lesson.get("title") or "",
                    "is_public": is_pub,
                    "steps_visible": len(lesson.get("steps") or []),
                    "viewed_by": lesson.get("viewed_by"),
                    "passed_by": lesson.get("passed_by"),
                })
            modules.append({
                "position": pos,
                "section_id": sid,
                "title": sec.get("title") or "",
                "lessons_count": len(mod_lessons),
                "lessons": mod_lessons,
            })
        out[course["id"]] = {"modules_count": len(modules), "public_lessons_count": public_lessons, "modules": modules}
    return out


def compare_courses(client, course_ids, include_syllabus=True, include_promo=True):
    """Глубокое сравнение курсов конкурентов: метрики, цены, рейтинги, промостраницы и программы."""
    ids = _parse_course_ids(course_ids, max_count=MAX_COMPARE_COURSES)
    fetched = {c["id"]: c for c in client.by_ids("courses", ids, key="courses")}
    missing = [cid for cid in ids if cid not in fetched]
    courses = [fetched[cid] for cid in ids if cid in fetched]
    if not courses:
        raise StepikError(f"Ни один из запрошенных курсов не найден: {ids}", status=404)

    summaries = _load_review_summaries(client, courses)
    users = _load_users_map(client, courses)
    tags_map = _load_tags_map(client, courses)
    syllabi = _load_syllabus(client, courses) if include_syllabus else {}

    detailed = []
    for course in courses:
        cid = course["id"]
        rating = _rating_info(course, summaries)
        price = _to_float(course.get("price"))
        promo_price = _to_float(course.get("default_promo_code_price"))
        learners = int(course.get("learners_count") or 0)
        certs = int(course.get("certificates_count") or 0)
        cert_ratio = round(certs * 100.0 / learners, 1) if learners > 0 and course.get("is_certificate_issued") else None
        gross_ceiling = round(learners * price, 2) if (course.get("is_paid") and price is not None) else None

        authors = []
        for uid in course.get("authors") or []:
            u = users.get(uid, {})
            authors.append({
                "id": uid,
                "name": u.get("full_name") or f"id {uid}",
                "followers_count": u.get("followers_count"),
                "issued_certificates_count": u.get("issued_certificates_count"),
            })

        tags = [
            {"id": tid, "title": tags_map.get(tid, {}).get("title") or f"tag {tid}"}
            for tid in (course.get("tags") or [])
        ]

        entry = {
            "course_id": cid,
            "url": f"{client.base_url}/course/{cid}",
            "title": course.get("title") or "",
            "is_public": bool(course.get("is_public")),
            "language": course.get("language"),
            "authors": authors,
            "tags": tags,
            "pricing": {
                "is_paid": bool(course.get("is_paid")),
                "price": price,
                "currency_code": course.get("currency_code"),
                "display_price": course.get("display_price"),
                "promo_code": course.get("default_promo_code_name"),
                "promo_price": promo_price,
                "promo_discount": course.get("default_promo_code_discount"),
                "gross_revenue_upper_bound": gross_ceiling,
            },
            "audience_and_rating": {
                "learners_count": learners,
                "certificates_count": certs,
                "certs_per_learner_pct": cert_ratio,
                "rating": rating["average"],
                "reviews_count": rating["count"],
                "rating_distribution": rating["distribution"],
                "negative_reviews_pct": rating["negative_pct"],
            },
            "content": {
                "sections_count": len(course.get("sections") or []),
                "lessons_count": int(course.get("lessons_count") or 0),
                "quizzes_count": int(course.get("quizzes_count") or 0),
                "challenges_count": int(course.get("challenges_count") or 0),
                "peer_reviews_count": int(course.get("peer_reviews_count") or 0),
                "videos_duration_min": round((course.get("videos_duration") or 0) / 60.0, 1),
                "time_to_complete_hours": (
                    round((course.get("time_to_complete") or 0) / 3600.0, 1)
                    if course.get("time_to_complete") else None
                ),
                "readiness": course.get("readiness"),
                "with_certificate": bool(course.get("with_certificate") or course.get("is_certificate_issued")),
            },
            "dates": {
                "became_published_at": course.get("became_published_at"),
                "became_paid_at": course.get("became_paid_at"),
                "update_date": course.get("update_date"),
            },
            "promo_completeness": _promo_completeness(course),
        }

        if include_promo:
            entry["promo"] = {
                "summary": (course.get("summary") or "").strip(),
                "description": clean(course.get("description") or "", raw=False),
                "target_audience": clean(course.get("target_audience") or "", raw=False),
                "requirements": clean(course.get("requirements") or "", raw=False),
                "learning_format": clean(course.get("learning_format") or "", raw=False),
                "course_format": (course.get("course_format") or "").strip(),
                "workload": (course.get("workload") or "").strip(),
                "difficulty": course.get("difficulty"),
                "acquired_skills": list(course.get("acquired_skills") or []),
                "acquired_assets": list(course.get("acquired_assets") or []),
                "preview_lesson": course.get("preview_lesson"),
                "has_intro_video": bool(course.get("intro") or course.get("intro_video")),
                "has_cover": bool(course.get("cover")),
            }

        if include_syllabus and cid in syllabi:
            entry["syllabus"] = syllabi[cid]

        detailed.append(entry)

    paid_rows = [d for d in detailed if d["pricing"]["is_paid"] and d["pricing"]["price"] is not None]
    rated_rows = [d for d in detailed if d["audience_and_rating"]["rating"] is not None]
    summary = {
        "compared": len(detailed),
        "missing": missing,
        "most_learners": max(detailed, key=lambda d: d["audience_and_rating"]["learners_count"])["course_id"],
        "highest_rated": (
            max(rated_rows, key=lambda d: (d["audience_and_rating"]["rating"],
                                           d["audience_and_rating"]["reviews_count"]))["course_id"]
            if rated_rows else None
        ),
        "most_challenges": max(detailed, key=lambda d: d["content"]["challenges_count"])["course_id"],
        "median_paid_price": (
            round(median(d["pricing"]["price"] for d in paid_rows), 2) if paid_rows else None
        ),
    }

    return {
        "status": "ok",
        "summary": summary,
        "courses": detailed,
        "caveats": [
            "gross_revenue_upper_bound = learners_count * price — грубая верхняя оценка без учёта скидок, "
            "промокодов и бесплатного периода; реальную выручку чужих курсов Stepik API не раскрывает.",
            "Закрытые шаги платных курсов недоступны без покупки; названия модулей, уроков и счётчики "
            "viewed_by/passed_by приходят из публичного API.",
        ],
    }


def _classify_complaint_topics(text):
    low = (text or "").lower()
    matched = []
    for topic, markers in COMPLAINT_TOPICS.items():
        if any(marker in low for marker in markers):
            matched.append(topic)
    return matched


def competitor_reviews(client, course_ids, min_score=1, max_score=3, max_per_course=30):
    """Сбор обезличенных отзывов конкурентов (по умолчанию 1–3★) и группировка частых жалоб."""
    ids = _parse_course_ids(course_ids, max_count=MAX_COMPARE_COURSES)
    if type(min_score) is not int or type(max_score) is not int or not (1 <= min_score <= max_score <= 5):
        raise StepikError("min_score и max_score должны быть целыми числами от 1 до 5 (min_score <= max_score)",
                          status=400)
    if type(max_per_course) is not int or not 1 <= max_per_course <= 100:
        raise StepikError("max_per_course должен быть целым числом от 1 до 100", status=400)

    fetched = {c["id"]: c for c in client.by_ids("courses", ids, key="courses")}
    missing = [cid for cid in ids if cid not in fetched]
    courses = [fetched[cid] for cid in ids if cid in fetched]
    if not courses:
        raise StepikError(f"Ни один из запрошенных курсов не найден: {ids}", status=404)

    summaries = _load_review_summaries(client, courses)
    total_topics = {topic: 0 for topic in COMPLAINT_TOPICS}
    results = []

    for course in courses:
        cid = course["id"]
        rating = _rating_info(course, summaries)
        matched_reviews = []
        truncated = False

        # Если запрошен узкий диапазон (например 1..3), идём по каждому баллу через фильтр API,
        # чтобы не листать тысячи 5★ отзывов.
        for score in range(min_score, max_score + 1):
            remaining = max_per_course - len(matched_reviews)
            if remaining <= 0:
                truncated = True
                break
            batch, batch_trunc = collect_limited(
                client, "course-reviews", key="course-reviews",
                max_items=remaining, max_pages=5, course=cid, score=score,
            )
            if batch_trunc:
                truncated = True
            for rev in batch:
                text = clean(first_value(rev, "text", "body") or "", raw=False).strip()
                reply = clean(first_value(rev, "reply_text") or "", raw=False).strip()
                topics = _classify_complaint_topics(text)
                for topic in topics:
                    total_topics[topic] += 1
                matched_reviews.append({
                    "score": rev.get("score"),
                    "create_date": first_value(rev, "create_date", "created_at", "time"),
                    "text": text,
                    **({"reply_text": reply} if reply else {}),
                    **({"topics": topics} if topics else {}),
                })

        course_topics = {}
        for rev in matched_reviews:
            for topic in rev.get("topics") or []:
                course_topics[topic] = course_topics.get(topic, 0) + 1

        results.append({
            "course_id": cid,
            "title": course.get("title") or "",
            "url": f"{client.base_url}/course/{cid}",
            "rating": rating["average"],
            "total_reviews": rating["count"],
            "rating_distribution": rating["distribution"],
            "negative_reviews_pct": rating["negative_pct"],
            "loaded_matching_reviews": len(matched_reviews),
            "truncated": truncated,
            "topic_counts": dict(sorted(course_topics.items(), key=lambda kv: -kv[1])),
            "reviews": matched_reviews,
        })

    return {
        "status": "ok",
        "score_range": [min_score, max_score],
        "missing": missing,
        "niche_topic_counts": {k: v for k, v in sorted(total_topics.items(), key=lambda kv: -kv[1]) if v > 0},
        "courses": results,
        "note": "Отзывы обезличены (без имён и user_id). Классификация тем — эвристика по ключевым словам.",
    }
