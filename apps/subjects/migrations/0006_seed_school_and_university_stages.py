"""The remaining school and university stages, with their default subjects.

``0003_seed_baccalaureate_subjects`` seeds only "بكالوريا" (order 1) and
``0005_seed_health_faculties`` seeds the per-year health-faculty stages
(order 101+). The dashboard and the mobile apps also offer the four stages the
``seed_academic_data`` command has always described -- الابتدائية، المتوسطة،
الثانوية، الجامعة -- so a fresh deployment gets them from migrations too,
without needing anyone to run a command.

Orders 2..5 keep them right after "بكالوريا" and well before the health stages.
Only what is missing is created (``get_or_create`` by stage name, and by
subject name within the stage): an existing stage's wording, order and
subjects are never overwritten, and subjects already present under another
grade are not duplicated. Nothing is removed on reverse, because learners'
profiles, projects and sources may already point at these rows.
"""

from django.db import migrations

STAGES = (
    (
        "الابتدائية",
        "مرحلة تأسيسية للمهارات العامة والمواد الأساسية.",
        2,
        [
            "اللغة العربية",
            "الرياضيات",
            "العلوم",
            "التربية الإسلامية",
            "اللغة الإنجليزية",
        ],
    ),
    (
        "المتوسطة",
        "مرحلة بناء المعرفة الأساسية وتوسيع المفاهيم العامة.",
        3,
        [
            "اللغة العربية",
            "الرياضيات",
            "العلوم",
            "الدراسات الاجتماعية",
            "اللغة الإنجليزية",
        ],
    ),
    (
        "الثانوية",
        "مرحلة تعميق التخصص والتحضير للاختبارات النهائية والجامعة.",
        4,
        [
            "الرياضيات",
            "الفيزياء",
            "الكيمياء",
            "الأحياء",
            "اللغة العربية",
            "اللغة الإنجليزية",
        ],
    ),
    (
        "الجامعة",
        "مرحلة المهارات الأكاديمية والتخصصات العامة التمهيدية.",
        5,
        [
            "مهارات الدراسة",
            "اللغة الإنجليزية الأكاديمية",
            "البرمجة",
            "الإحصاء",
            "الفيزياء العامة",
            "الرياضيات العامة",
        ],
    ),
)


def seed(apps, schema_editor):
    EducationStage = apps.get_model("subjects", "EducationStage")
    Subject = apps.get_model("subjects", "Subject")
    for stage_name, description, order, subject_names in STAGES:
        stage, _ = EducationStage.objects.get_or_create(
            name=stage_name,
            defaults={
                "description": description,
                "order": order,
                "is_active": True,
            },
        )
        existing = set(Subject.objects.filter(education_stage=stage).values_list("name", flat=True))
        for subject_name in subject_names:
            if subject_name in existing:
                continue
            Subject.objects.get_or_create(
                name=subject_name,
                education_stage=stage,
                grade_level="",
                defaults={
                    "description": f"مادة {subject_name} ضمن مرحلة {stage.name}.",
                    "is_active": True,
                },
            )
            existing.add(subject_name)


class Migration(migrations.Migration):
    dependencies = [
        ("subjects", "0005_seed_health_faculties"),
    ]

    operations = [
        migrations.RunPython(seed, migrations.RunPython.noop),
    ]
