"""Medicine, Pharmacy and Dentistry: one stage per year, with a general list of subjects.

These are common subjects of the faculties, NOT any one university's official
curriculum: they are a starting point the team edits from the dashboard and
the student can adjust. Names carry the English term in parentheses, the way
students in these faculties study.

Only what is missing is created; nothing is removed on reverse because
learners' projects may already point at these subjects.
"""

from django.db import migrations

FACULTIES = {
    "medicine": (
        "طب بشري",
        {
            1: ["التشريح العام (Anatomy)", "علم الأنسجة (Histology)", "علم الأجنّة (Embryology)", "الكيمياء الحيوية (Biochemistry)", "الفيزياء الطبية (Medical Physics)", "المصطلحات الطبية (Medical Terminology)"],
            2: ["الفيزيولوجيا (Physiology)", "التشريح العصبي (Neuroanatomy)", "الكيمياء الحيوية السريرية (Clinical Biochemistry)", "علم المناعة (Immunology)", "علم الأحياء الدقيقة (Microbiology)"],
            3: ["علم الأمراض (Pathology)", "علم الأدوية (Pharmacology)", "علم الطفيليات (Parasitology)", "الأحياء الدقيقة الطبية (Medical Microbiology)", "الطب الشرعي (Forensic Medicine)", "الإحصاء الحيوي (Biostatistics)"],
            4: ["الأمراض الباطنة (Internal Medicine)", "الجراحة العامة (General Surgery)", "علم الأمراض الخاص (Systemic Pathology)", "الأشعة التشخيصية (Radiology)", "طب المجتمع (Community Medicine)"],
            5: ["طب الأطفال (Pediatrics)", "التوليد وأمراض النساء (Obstetrics & Gynecology)", "الأمراض العصبية (Neurology)", "الأمراض النفسية (Psychiatry)", "أمراض الأذن والأنف والحنجرة (ENT)", "طب العيون (Ophthalmology)"],
            6: ["الباطنة السريرية (Clinical Internal Medicine)", "الجراحة السريرية (Clinical Surgery)", "الإسعاف والطوارئ (Emergency Medicine)", "التخدير والعناية المركزة (Anesthesia & ICU)", "الأمراض الجلدية (Dermatology)"],
        },
    ),
    "pharmacy": (
        "صيدلة",
        {
            1: ["الكيمياء العامة (General Chemistry)", "الكيمياء العضوية (Organic Chemistry)", "علم الأحياء (Biology)", "التشريح والفيزيولوجيا (Anatomy & Physiology)", "الرياضيات والإحصاء (Math & Statistics)", "المصطلحات الصيدلانية (Pharmaceutical Terminology)"],
            2: ["الكيمياء التحليلية (Analytical Chemistry)", "الكيمياء الحيوية (Biochemistry)", "علم الأحياء الدقيقة (Microbiology)", "الفيزيولوجيا (Physiology)", "علم العقاقير (Pharmacognosy)"],
            3: ["علم الأدوية (Pharmacology)", "الكيمياء الدوائية (Medicinal Chemistry)", "الصيدلانيات (Pharmaceutics)", "علم الأمراض (Pathology)", "المناعة (Immunology)"],
            4: ["علم الأدوية السريرية (Clinical Pharmacology)", "الحرائك الدوائية (Pharmacokinetics)", "الصيدلة السريرية (Clinical Pharmacy)", "علم السموم (Toxicology)", "تقنية الصيدلة الصناعية (Industrial Pharmacy)"],
            5: ["العلاج الدوائي (Pharmacotherapy)", "الصيدلة السريرية المتقدمة (Advanced Clinical Pharmacy)", "التشريع الصيدلاني وأخلاقيات المهنة (Pharmacy Law & Ethics)", "ضبط الجودة (Quality Control)", "الصيدلة الاجتماعية (Social Pharmacy)"],
        },
    ),
    "dentistry": (
        "طب أسنان",
        {
            1: ["التشريح العام (General Anatomy)", "علم الأنسجة (Histology)", "الكيمياء الحيوية (Biochemistry)", "تشريح الأسنان (Dental Anatomy)", "المواد السنية (Dental Materials)", "المصطلحات الطبية (Medical Terminology)"],
            2: ["الفيزيولوجيا (Physiology)", "تشريح الرأس والعنق (Head & Neck Anatomy)", "علم الأنسجة الفموية (Oral Histology)", "علم الأحياء الدقيقة (Microbiology)", "المعالجة السنية التحفظية 1 (Operative Dentistry I)"],
            3: ["علم الأمراض الفموية (Oral Pathology)", "علم الأدوية (Pharmacology)", "التعويضات السنية الثابتة (Fixed Prosthodontics)", "المداواة اللبية (Endodontics)", "الأشعة السنية (Dental Radiology)"],
            4: ["أمراض النسج الداعمة (Periodontology)", "جراحة الفم (Oral Surgery)", "تقويم الأسنان (Orthodontics)", "طب أسنان الأطفال (Pedodontics)", "التعويضات المتحركة (Removable Prosthodontics)"],
            5: ["جراحة الفم والفكين (Oral & Maxillofacial Surgery)", "طب الفم (Oral Medicine)", "الحالات الإسعافية السنية (Dental Emergencies)", "طب الأسنان المجتمعي (Community Dentistry)", "التخدير الموضعي (Local Anesthesia)"],
        },
    ),
}


def seed(apps, schema_editor):
    EducationStage = apps.get_model("subjects", "EducationStage")
    Subject = apps.get_model("subjects", "Subject")
    order = 100
    for faculty, (label, years) in FACULTIES.items():
        for year, names in years.items():
            order += 1
            stage, _ = EducationStage.objects.get_or_create(
                name=f"{label} - السنة {year}",
                defaults={"order": order, "is_active": True, "faculty": faculty, "study_year": year},
            )
            existing = set(Subject.objects.filter(education_stage=stage).values_list("name", flat=True))
            for name in names:
                if name not in existing:
                    Subject.objects.create(name=name, education_stage=stage, grade_level=str(year), is_active=True)


class Migration(migrations.Migration):
    dependencies = [
        ("subjects", "0004_education_stage_faculty"),
    ]

    operations = [migrations.RunPython(seed, migrations.RunPython.noop)]
