"""Curated Damascus University catalogue data for Baraq.

Subjects are the general faculty-year subject lists already seeded in
``subjects.0005_seed_health_faculties`` (Medicine, Pharmacy, Dentistry).
``level`` is only an internal ordering used to draw the curriculum map; the
student is never asked to pick a year. ``PREREQUISITES`` draws the promotion
tree (subject -> what it builds on).

Every resource below is an official link only (repository.damascusuniversity.edu.sy
items / searches) — nothing copyrighted is hosted. Hosted files can be added
later from the Django admin and students can upload their own copy from the
subject page. The official record for each subject is the Damascus University
open repository (https://repository.damascusuniversity.edu.sy).
"""

REPOSITORY = 'https://repository.damascusuniversity.edu.sy'

TRACKS = {
    "medicine": {
        "name_ar": "طب بشري",
        "name_en": "Medicine",
        "years": {
            1: [
                "التشريح العام (Anatomy)",
                "علم الأنسجة (Histology)",
                "علم الأجنّة (Embryology)",
                "الكيمياء الحيوية (Biochemistry)",
                "الفيزياء الطبية (Medical Physics)",
                "المصطلحات الطبية (Medical Terminology)",
            ],
            2: [
                "الفيزيولوجيا (Physiology)",
                "التشريح العصبي (Neuroanatomy)",
                "الكيمياء الحيوية السريرية (Clinical Biochemistry)",
                "علم المناعة (Immunology)",
                "علم الأحياء الدقيقة (Microbiology)",
            ],
            3: [
                "علم الأمراض (Pathology)",
                "علم الأدوية (Pharmacology)",
                "علم الطفيليات (Parasitology)",
                "الأحياء الدقيقة الطبية (Medical Microbiology)",
                "الطب الشرعي (Forensic Medicine)",
                "الإحصاء الحيوي (Biostatistics)",
            ],
            4: [
                "الأمراض الباطنة (Internal Medicine)",
                "الجراحة العامة (General Surgery)",
                "علم الأمراض الخاص (Systemic Pathology)",
                "الأشعة التشخيصية (Radiology)",
                "طب المجتمع (Community Medicine)",
            ],
            5: [
                "طب الأطفال (Pediatrics)",
                "التوليد وأمراض النساء (Obstetrics & Gynecology)",
                "الأمراض العصبية (Neurology)",
                "الأمراض النفسية (Psychiatry)",
                "أمراض الأذن والأنف والحنجرة (ENT)",
                "طب العيون (Ophthalmology)",
            ],
            6: [
                "الباطنة السريرية (Clinical Internal Medicine)",
                "الجراحة السريرية (Clinical Surgery)",
                "الإسعاف والطوارئ (Emergency Medicine)",
                "التخدير والعناية المركزة (Anesthesia & ICU)",
                "الأمراض الجلدية (Dermatology)",
            ],
        },
    },
    "pharmacy": {
        "name_ar": "صيدلة",
        "name_en": "Pharmacy",
        "years": {
            1: [
                "الكيمياء العامة (General Chemistry)",
                "الكيمياء العضوية (Organic Chemistry)",
                "علم الأحياء (Biology)",
                "التشريح والفيزيولوجيا (Anatomy & Physiology)",
                "الرياضيات والإحصاء (Math & Statistics)",
                "المصطلحات الصيدلانية (Pharmaceutical Terminology)",
            ],
            2: [
                "الكيمياء التحليلية (Analytical Chemistry)",
                "الكيمياء الحيوية (Biochemistry)",
                "علم الأحياء الدقيقة (Microbiology)",
                "الفيزيولوجيا (Physiology)",
                "علم العقاقير (Pharmacognosy)",
            ],
            3: [
                "علم الأدوية (Pharmacology)",
                "الكيمياء الدوائية (Medicinal Chemistry)",
                "الصيدلانيات (Pharmaceutics)",
                "علم الأمراض (Pathology)",
                "المناعة (Immunology)",
            ],
            4: [
                "علم الأدوية السريرية (Clinical Pharmacology)",
                "الحرائك الدوائية (Pharmacokinetics)",
                "الصيدلة السريرية (Clinical Pharmacy)",
                "علم السموم (Toxicology)",
                "تقنية الصيدلة الصناعية (Industrial Pharmacy)",
            ],
            5: [
                "العلاج الدوائي (Pharmacotherapy)",
                "الصيدلة السريرية المتقدمة (Advanced Clinical Pharmacy)",
                "التشريع الصيدلاني وأخلاقيات المهنة (Pharmacy Law & Ethics)",
                "ضبط الجودة (Quality Control)",
                "الصيدلة الاجتماعية (Social Pharmacy)",
            ],
        },
    },
    "dentistry": {
        "name_ar": "طب أسنان",
        "name_en": "Dentistry",
        "years": {
            1: [
                "التشريح العام (General Anatomy)",
                "علم الأنسجة (Histology)",
                "الكيمياء الحيوية (Biochemistry)",
                "تشريح الأسنان (Dental Anatomy)",
                "المواد السنية (Dental Materials)",
                "المصطلحات الطبية (Medical Terminology)",
            ],
            2: [
                "الفيزيولوجيا (Physiology)",
                "تشريح الرأس والعنق (Head & Neck Anatomy)",
                "علم الأنسجة الفموية (Oral Histology)",
                "علم الأحياء الدقيقة (Microbiology)",
                "المعالجة السنية التحفظية 1 (Operative Dentistry I)",
            ],
            3: [
                "علم الأمراض الفموية (Oral Pathology)",
                "علم الأدوية (Pharmacology)",
                "التعويضات السنية الثابتة (Fixed Prosthodontics)",
                "المداواة اللبية (Endodontics)",
                "الأشعة السنية (Dental Radiology)",
            ],
            4: [
                "أمراض النسج الداعمة (Periodontology)",
                "جراحة الفم (Oral Surgery)",
                "تقويم الأسنان (Orthodontics)",
                "طب أسنان الأطفال (Pedodontics)",
                "التعويضات المتحركة (Removable Prosthodontics)",
            ],
            5: [
                "جراحة الفم والفكين (Oral & Maxillofacial Surgery)",
                "طب الفم (Oral Medicine)",
                "الحالات الإسعافية السنية (Dental Emergencies)",
                "طب الأسنان المجتمعي (Community Dentistry)",
                "التخدير الموضعي (Local Anesthesia)",
            ],
        },
    },
}

# (track, prerequisite subject, dependent subject) — the promotion tree drawn on the map.
PREREQUISITES = {
    "medicine": [
        ("التشريح العام (Anatomy)", "التشريح العصبي (Neuroanatomy)"),
        ("علم الأنسجة (Histology)", "علم الأمراض (Pathology)"),
        ("الفيزيولوجيا (Physiology)", "علم الأمراض (Pathology)"),
        ("الفيزيولوجيا (Physiology)", "علم الأدوية (Pharmacology)"),
        ("الكيمياء الحيوية (Biochemistry)", "الكيمياء الحيوية السريرية (Clinical Biochemistry)"),
        ("الكيمياء الحيوية (Biochemistry)", "علم الأدوية (Pharmacology)"),
        ("علم الأحياء الدقيقة (Microbiology)", "الأحياء الدقيقة الطبية (Medical Microbiology)"),
        ("علم الأمراض (Pathology)", "علم الأمراض الخاص (Systemic Pathology)"),
        ("علم الأمراض (Pathology)", "الأمراض الباطنة (Internal Medicine)"),
        ("علم الأمراض (Pathology)", "الأمراض الجلدية (Dermatology)"),
        ("علم الأمراض (Pathology)", "الطب الشرعي (Forensic Medicine)"),
        ("علم الأدوية (Pharmacology)", "الأمراض الباطنة (Internal Medicine)"),
        ("التشريح العام (Anatomy)", "الجراحة العامة (General Surgery)"),
        ("علم الأدوية (Pharmacology)", "الجراحة العامة (General Surgery)"),
        ("التشريح العام (Anatomy)", "الأشعة التشخيصية (Radiology)"),
        ("التشريح العام (Anatomy)", "أمراض الأذن والأنف والحنجرة (ENT)"),
        ("التشريح العام (Anatomy)", "طب العيون (Ophthalmology)"),
        ("التشريح العام (Anatomy)", "التوليد وأمراض النساء (Obstetrics & Gynecology)"),
        ("الإحصاء الحيوي (Biostatistics)", "طب المجتمع (Community Medicine)"),
        ("التشريح العصبي (Neuroanatomy)", "الأمراض العصبية (Neurology)"),
        ("الأمراض العصبية (Neurology)", "الأمراض النفسية (Psychiatry)"),
        ("الأمراض الباطنة (Internal Medicine)", "الباطنة السريرية (Clinical Internal Medicine)"),
        ("الأمراض الباطنة (Internal Medicine)", "طب الأطفال (Pediatrics)"),
        ("الجراحة العامة (General Surgery)", "الجراحة السريرية (Clinical Surgery)"),
        ("علم الأدوية (Pharmacology)", "التخدير والعناية المركزة (Anesthesia & ICU)"),
        ("الباطنة السريرية (Clinical Internal Medicine)", "الإسعاف والطوارئ (Emergency Medicine)"),
        ("الجراحة السريرية (Clinical Surgery)", "الإسعاف والطوارئ (Emergency Medicine)"),
    ],
    "pharmacy": [
        ("الكيمياء العامة (General Chemistry)", "الكيمياء التحليلية (Analytical Chemistry)"),
        ("الكيمياء العضوية (Organic Chemistry)", "الكيمياء الحيوية (Biochemistry)"),
        ("علم الأحياء (Biology)", "الكيمياء الحيوية (Biochemistry)"),
        ("علم الأحياء (Biology)", "علم الأحياء الدقيقة (Microbiology)"),
        ("التشريح والفيزيولوجيا (Anatomy & Physiology)", "الفيزيولوجيا (Physiology)"),
        ("علم الأحياء (Biology)", "علم العقاقير (Pharmacognosy)"),
        ("الكيمياء العضوية (Organic Chemistry)", "علم العقاقير (Pharmacognosy)"),
        ("الفيزيولوجيا (Physiology)", "علم الأدوية (Pharmacology)"),
        ("الكيمياء الحيوية (Biochemistry)", "علم الأدوية (Pharmacology)"),
        ("علم الأحياء الدقيقة (Microbiology)", "المناعة (Immunology)"),
        ("الفيزيولوجيا (Physiology)", "علم الأمراض (Pathology)"),
        ("الكيمياء العضوية (Organic Chemistry)", "الكيمياء الدوائية (Medicinal Chemistry)"),
        ("الكيمياء التحليلية (Analytical Chemistry)", "الكيمياء الدوائية (Medicinal Chemistry)"),
        ("الكيمياء العامة (General Chemistry)", "الصيدلانيات (Pharmaceutics)"),
        ("الكيمياء التحليلية (Analytical Chemistry)", "الصيدلانيات (Pharmaceutics)"),
        ("علم الأدوية (Pharmacology)", "علم الأدوية السريرية (Clinical Pharmacology)"),
        ("علم الأدوية (Pharmacology)", "الحرائك الدوائية (Pharmacokinetics)"),
        ("الرياضيات والإحصاء (Math & Statistics)", "الحرائك الدوائية (Pharmacokinetics)"),
        ("علم الأدوية (Pharmacology)", "علم السموم (Toxicology)"),
        ("الصيدلانيات (Pharmaceutics)", "تقنية الصيدلة الصناعية (Industrial Pharmacy)"),
        ("الصيدلانيات (Pharmaceutics)", "ضبط الجودة (Quality Control)"),
        ("الكيمياء التحليلية (Analytical Chemistry)", "ضبط الجودة (Quality Control)"),
        ("علم الأدوية السريرية (Clinical Pharmacology)", "الصيدلة السريرية (Clinical Pharmacy)"),
        ("علم الأدوية السريرية (Clinical Pharmacology)", "العلاج الدوائي (Pharmacotherapy)"),
        ("الصيدلة السريرية (Clinical Pharmacy)", "العلاج الدوائي (Pharmacotherapy)"),
        ("الصيدلة السريرية (Clinical Pharmacy)", "الصيدلة السريرية المتقدمة (Advanced Clinical Pharmacy)"),
    ],
    "dentistry": [
        ("التشريح العام (General Anatomy)", "تشريح الرأس والعنق (Head & Neck Anatomy)"),
        ("التشريح العام (General Anatomy)", "الفيزيولوجيا (Physiology)"),
        ("علم الأنسجة (Histology)", "الفيزيولوجيا (Physiology)"),
        ("علم الأنسجة (Histology)", "علم الأنسجة الفموية (Oral Histology)"),
        ("الكيمياء الحيوية (Biochemistry)", "علم الأدوية (Pharmacology)"),
        ("الفيزيولوجيا (Physiology)", "علم الأدوية (Pharmacology)"),
        ("تشريح الأسنان (Dental Anatomy)", "المواد السنية (Dental Materials)"),
        ("تشريح الأسنان (Dental Anatomy)", "المعالجة السنية التحفظية 1 (Operative Dentistry I)"),
        ("المواد السنية (Dental Materials)", "المعالجة السنية التحفظية 1 (Operative Dentistry I)"),
        ("علم الأنسجة الفموية (Oral Histology)", "علم الأمراض الفموية (Oral Pathology)"),
        ("علم الأنسجة الفموية (Oral Histology)", "المداواة اللبية (Endodontics)"),
        ("علم الأنسجة الفموية (Oral Histology)", "أمراض النسج الداعمة (Periodontology)"),
        ("علم الأمراض الفموية (Oral Pathology)", "أمراض النسج الداعمة (Periodontology)"),
        ("علم الأمراض الفموية (Oral Pathology)", "طب الفم (Oral Medicine)"),
        ("علم الأدوية (Pharmacology)", "طب الفم (Oral Medicine)"),
        ("تشريح الرأس والعنق (Head & Neck Anatomy)", "الأشعة السنية (Dental Radiology)"),
        ("تشريح الرأس والعنق (Head & Neck Anatomy)", "جراحة الفم (Oral Surgery)"),
        ("تشريح الرأس والعنق (Head & Neck Anatomy)", "تقويم الأسنان (Orthodontics)"),
        ("تشريح الرأس والعنق (Head & Neck Anatomy)", "التخدير الموضعي (Local Anesthesia)"),
        ("علم الأدوية (Pharmacology)", "جراحة الفم (Oral Surgery)"),
        ("علم الأدوية (Pharmacology)", "التخدير الموضعي (Local Anesthesia)"),
        ("المواد السنية (Dental Materials)", "التعويضات السنية الثابتة (Fixed Prosthodontics)"),
        ("تشريح الأسنان (Dental Anatomy)", "التعويضات السنية الثابتة (Fixed Prosthodontics)"),
        ("تشريح الأسنان (Dental Anatomy)", "التعويضات المتحركة (Removable Prosthodontics)"),
        ("المواد السنية (Dental Materials)", "التعويضات المتحركة (Removable Prosthodontics)"),
        ("المعالجة السنية التحفظية 1 (Operative Dentistry I)", "طب أسنان الأطفال (Pedodontics)"),
        ("جراحة الفم (Oral Surgery)", "جراحة الفم والفكين (Oral & Maxillofacial Surgery)"),
        ("جراحة الفم (Oral Surgery)", "الحالات الإسعافية السنية (Dental Emergencies)"),
        ("المداواة اللبية (Endodontics)", "الحالات الإسعافية السنية (Dental Emergencies)"),
    ],
}

# Official Damascus University repository items (open access) that match each subject.
# title, item uuid
REPOSITORY_ITEMS = {
    "التشريح العام (Anatomy)": [
        ("التشريح 3 تشريح الجملة العصبية", "b664617f-952a-4b58-b9fc-49cc7fea5e4b"),
    ],
    "علم الأنسجة (Histology)": [
        ("علم الأنسجة 2", "fc69a3e1-6c9c-4641-a832-9ee57eecacd3"),
    ],
    "الكيمياء الحيوية (Biochemistry)": [
        ("كيمياء الحيوية  (أملية)", "2c89b7ba-4ce4-40d2-95b4-7b0c498ecec7"),
        ("الكيمياء الحيوية  (عملي + نظري)", "3c269b4b-27c0-4720-86fd-018c0c7d3b3c"),
    ],
    "الفيزياء الطبية (Medical Physics)": [
        ("فيزياء الإشعاع و تطبيقاته الطبية", "109d9d37-fbef-4059-9931-8cf414e7bae4"),
        ("تاريخ الفيزياء", "1c605be3-2f08-425d-8512-b78b0b6b9e1d"),
    ],
    "التشريح العصبي (Neuroanatomy)": [
        ("التشريح 3 تشريح الجملة العصبية", "b664617f-952a-4b58-b9fc-49cc7fea5e4b"),
        ("تشريح الرأس والعنق والجهاز العصبي المركزي  الجزء الثاني", "5ebde69b-a8e5-453b-a6cc-78dc3e79bac0"),
    ],
    "علم الأحياء الدقيقة (Microbiology)": [
        ("فيزيولوجيا الأحياء الدقيقة  (النظري)", "0ca0092c-2efd-4381-81fc-610a959d9960"),
    ],
    "علم الأمراض (Pathology)": [
        ("علم الأمراض شعاعي", "1941872c-6e55-4915-bd5b-e9026c9bdabd"),
        ("علم الأمراض  (أملية)", "7f8039d0-0273-4322-86c5-e72d89ec3e0b"),
    ],
    "علم الأدوية (Pharmacology)": [
        ("علم الأدوية  (أملية)", "951873f6-1937-4af6-bb55-256be57dc3a1"),
        ("علم الأدوية  (عملي)", "cda4d8ce-101e-4523-b31d-12afbd033bad"),
    ],
    "الإحصاء الحيوي (Biostatistics)": [
        ("الإحصاء الحيوي", "65a0f290-9837-42c9-8632-5079a5a50f28"),
    ],
    "علم الأمراض الخاص (Systemic Pathology)": [
        ("علم الأمراض الخاص 1", "ad2ecc56-1d24-4a93-b6f4-e1db8c9edf76"),
    ],
    "الأمراض النفسية (Psychiatry)": [
        ("أمراض النفسية  (أملية)", "8f3934c8-5904-4a7b-8f31-9df965aec4ac"),
    ],
    "أمراض الأذن والأنف والحنجرة (ENT)": [
        ("أمراض الأنف والأذن والحنجرة  (أملية)", "7d2e691b-76d2-4daf-b2ab-bf57c8ca0787"),
    ],
    "الكيمياء العامة (General Chemistry)": [
        ("كيمياء العامة  (الجزء النظري)", "30ebef7d-aacc-4f95-a96a-cf935a165330"),
        ("الكيمياء العضوية1(أملية)", "6c0323b3-2442-48ae-b661-555e1de9fc99"),
    ],
    "الكيمياء العضوية (Organic Chemistry)": [
        ("الكيمياء العضوية1(أملية)", "6c0323b3-2442-48ae-b661-555e1de9fc99"),
    ],
    "علم الأحياء (Biology)": [
        ("فيزيولوجيا الأحياء الدقيقة  (النظري)", "0ca0092c-2efd-4381-81fc-610a959d9960"),
    ],
    "الكيمياء التحليلية (Analytical Chemistry)": [
        ("الكيمياء العضوية(الجزء العملي)", "c0794418-3a32-490e-86b4-719d53d9ae8a"),
    ],
    "علم العقاقير (Pharmacognosy)": [
        ("علم العقاقير وكيمياء العقاقير  2  (النظري)", "48f6dfa8-14db-458f-8e29-528143892a43"),
        ("علم العقاقير وكيمياء العقاقير 2  (الجزء العملي)", "1afc1fd5-36eb-45db-8530-082586cd13a8"),
    ],
    "الكيمياء الدوائية (Medicinal Chemistry)": [
        ("الكيمياء العضوية1(أملية)", "6c0323b3-2442-48ae-b661-555e1de9fc99"),
    ],
    "علم السموم (Toxicology)": [
        ("علم السموم(أملية)", "283ce20f-21d6-4ef0-9079-04f16e4f5a4c"),
        ("مقدمة في علم السموم (عملي)", "cced0fa2-56a7-4f32-923a-5056cda4b6bb"),
    ],
    "العلاج الدوائي (Pharmacotherapy)": [
        ("تاثير العوامل الإمراضيه والعوامل المؤهبه للخراجات الدماغيه عند الأطفال على العلاج والإنذار", "d218e65a-6f14-4544-8992-5ba1054be83b"),
    ],
    "ضبط الجودة (Quality Control)": [
        ("استخدام أدوات ضبط الجودة الإحصائية في تحسين الجودة ضمن قطاع الاتصالات", "f253c478-5e25-45c7-ba82-c29c99b98fe4"),
        ("مراقبة الجودة في الصناعات النسيجية  (عملي)", "b0137677-b78d-4d83-9ecd-e19561737a14"),
    ],
    "التشريح العام (General Anatomy)": [
        ("التشريح 3 تشريح الجملة العصبية", "b664617f-952a-4b58-b9fc-49cc7fea5e4b"),
    ],
    "تشريح الأسنان (Dental Anatomy)": [
        ("تشريح ورسم ونحت الاسنان", "f375f1d3-2207-4610-9f10-b836033aeeb9"),
    ],
    "تشريح الرأس والعنق (Head & Neck Anatomy)": [
        ("تشريح الرأس والعنق والجهاز العصبي المركزي  الجزء الأول - الرأس والعنق", "3821ebf9-1174-4709-9df9-32059182891c"),
        ("تشريح الرأس والعنق والجهاز العصبي المركزي  الجزء الثاني", "5ebde69b-a8e5-453b-a6cc-78dc3e79bac0"),
    ],
    "علم الأنسجة الفموية (Oral Histology)": [
        ("علم الأنسجة حول السنية 3", "ce640a0e-db1c-496b-8438-80ad2ff5fb13"),
    ],
    "الأشعة السنية (Dental Radiology)": [
        ("الليزر في المعالجات التجميلية السنية اللثوية", "daa4eaa3-4d02-4e70-b83e-c2932fcc1894"),
    ],
    "أمراض النسج الداعمة (Periodontology)": [
        ("أمراض النسج حول السنية2(أملية)", "c846675a-e6d4-4802-8f34-78d5873fc6c8"),
    ],
    "التعويضات المتحركة (Removable Prosthodontics)": [
        ("تعويضات الأسنان المتحركة 1  (عملي)", "9d805009-abc1-42bd-b20b-9a263c41c39d"),
    ],
}
