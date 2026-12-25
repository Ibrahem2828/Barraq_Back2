"""Shared catalogue seeding logic used by the migration and the command.

``seed_catalog`` accepts a models namespace (``django.apps.apps`` at runtime
or historical models inside a migration) so both paths run the exact same
code without importing live models from a migration.
"""

from __future__ import annotations

import re
from urllib.parse import quote

from .curriculum_data import PREREQUISITES, REPOSITORY, REPOSITORY_ITEMS, TRACKS

ORDINALS_AR = {
    1: "الأولى",
    2: "الثانية",
    3: "الثالثة",
    4: "الرابعة",
    5: "الخامسة",
    6: "السادسة",
}


def split_subject_name(full_name: str) -> tuple[str, str]:
    match = re.match(r"^(.*?)\s*\((.+)\)\s*$", full_name)
    if match:
        return match.group(1).strip(), match.group(2).strip()
    return full_name.strip(), ""


def subject_slug(track: str, name_ar: str, name_en: str, level: int, index: int) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", (name_en or "").lower()).strip("-")
    return (f"{track}-{base}" if base else f"{track}-{level}-{index}")[:110]


def build_aliases(name_ar: str, name_en: str) -> list[str]:
    aliases = [name_ar, name_en]
    short = re.sub(r"^ال", "", name_ar)
    if short and short != name_ar:
        aliases.append(short)
    if "فيزيولوجيا" in name_ar:
        aliases.append(name_ar.replace("فيزيولوجيا", "فسيولوجيا"))
    return [alias for alias in dict.fromkeys(aliases) if alias]


def seed_catalog(models, stdout=None, stderr=None) -> dict[str, int]:
    def _model(app_label, model_name):
        getter = getattr(models, "get_model", None)
        return getter(app_label, model_name) if getter is not None else getattr(models, model_name)

    CatalogSubject = _model("catalog", "CatalogSubject")
    CatalogResource = _model("catalog", "CatalogResource")
    Subject = _model("subjects", "Subject")

    created_subjects = updated_subjects = created_resources = 0
    subjects_by_key: dict[tuple[str, str], object] = {}

    for track, track_data in TRACKS.items():
        track_name_ar = track_data["name_ar"]
        track_name_en = track_data["name_en"]
        for level, names in track_data["years"].items():
            for index, full_name in enumerate(names, start=1):
                name_ar, name_en = split_subject_name(full_name)
                slug = subject_slug(track, name_ar, name_en, level, index)
                linked_subject = Subject.objects.filter(
                    education_stage__faculty=track,
                    education_stage__study_year=level,
                    name=full_name,
                ).first()
                level_ar = ORDINALS_AR.get(level, str(level))
                defaults = {
                    "name_en": name_en,
                    "slug": slug,
                    "aliases": build_aliases(name_ar, name_en),
                    "level": level,
                    "order": index,
                    "description_ar": (
                        f"مقرر {name_ar} ضمن منهاج {track_name_ar} — السنة {level_ar}، "
                        "جامعة دمشق."
                    ),
                    "description_en": (
                        f"{name_en or name_ar} — {track_name_en} curriculum, "
                        f"year {level}, Damascus University."
                    ),
                    "source_url": f"{REPOSITORY}/search?query={quote(name_ar)}",
                    "subject": linked_subject,
                    "is_active": True,
                }
                subject, created = CatalogSubject.objects.update_or_create(
                    track=track, name_ar=name_ar, defaults=defaults
                )
                created_subjects += int(created)
                updated_subjects += int(not created)
                subjects_by_key[(track, name_ar)] = subject

                resources = [
                    {
                        "kind": "link",
                        "title_ar": f"دليل المقرر في مستودع جامعة دمشق — {name_ar}",
                        "title_en": f"Damascus University repository — {name_en or name_ar}",
                        "description_ar": (
                            "رابط رسمي للبحث عن محاضرات ومصادر المقرر في مستودع جامعة دمشق "
                            "المفتوح. يمكنك رفع نسختك الخاصة لتفاعل بها مع الشخصيات."
                        ),
                        "source_url": f"{REPOSITORY}/search?query={quote(name_ar)}",
                        "edition": "جامعة دمشق",
                        "order": 0,
                    }
                ]
                for item_index, (item_title, item_uuid) in enumerate(
                    REPOSITORY_ITEMS.get(full_name, []), start=1
                ):
                    resources.append(
                        {
                            "kind": "lecture",
                            "title_ar": item_title,
                            "title_en": f"{name_en or name_ar} — Damascus University repository",
                            "description_ar": (
                                "مصدر منشور في مستودع جامعة دمشق المفتوح ضمن مواد هذا المقرر."
                            ),
                            "source_url": f"{REPOSITORY}/items/{item_uuid}",
                            "edition": "مستودع جامعة دمشق",
                            "order": item_index,
                        }
                    )
                for resource in resources:
                    _, created_resource = CatalogResource.objects.update_or_create(
                        subject=subject,
                        source_url=resource["source_url"],
                        defaults=resource,
                    )
                    created_resources += int(created_resource)

    prerequisite_links = 0
    for track, pairs in PREREQUISITES.items():
        for source_full, target_full in pairs:
            source_name = split_subject_name(source_full)[0]
            target_name = split_subject_name(target_full)[0]
            source = subjects_by_key.get((track, source_name))
            target = subjects_by_key.get((track, target_name))
            if source is None or target is None:
                if stderr is not None:
                    stderr.write(f"Skipping unknown prerequisite {track}: {source_name} -> {target_name}")
                continue
            target.prerequisites.add(source)
            prerequisite_links += 1

    summary = {
        "subjects": len(subjects_by_key),
        "created_subjects": created_subjects,
        "updated_subjects": updated_subjects,
        "created_resources": created_resources,
        "prerequisite_links": prerequisite_links,
    }
    if stdout is not None:
        stdout.write(
            f"Catalog seeded: {summary['subjects']} subjects "
            f"({created_subjects} new, {updated_subjects} refreshed), "
            f"{created_resources} new resources, {prerequisite_links} prerequisite links."
        )
    return summary
