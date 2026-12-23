"""Study reference for Medicine, Pharmacy and Dentistry students.

Short, textbook-level facts meant as a revision aid next to the student's own
course material. It is NOT a clinical reference: it never replaces the
university textbook, the instructor, or a prescribing reference, and it says so
in the API response so every client shows the same notice.

Keep entries conservative: one standard fact per field, no doses, no
treatment recommendations for patients.
"""

DISCLAIMER = {
    "ar": "مادة مساعدة للدراسة والمراجعة فقط، وليست مرجعاً سريرياً ولا نصيحة طبية. راجِع دائماً كتاب مقررك وأستاذك، ولا تعتمد على هذه المعلومات في أي قرار علاجي.",
    "en": "A study and revision aid only, not a clinical reference or medical advice. Always check your course textbook and instructor, and never use it for a treatment decision.",
}

ALL = ("medicine", "pharmacy", "dentistry")
MED_PHARM = ("medicine", "pharmacy")
MED_DENT = ("medicine", "dentistry")

# term_en, term_ar, definition_ar, faculties, category
_TERMS = [
    ("Homeostasis", "الاستتباب", "حفاظ الجسم على ثبات بيئته الداخلية رغم تغيّر الظروف الخارجية.", ALL, "physiology"),
    ("Etiology", "المسبّبات", "دراسة أسباب المرض وعوامل خطره.", ALL, "pathology"),
    ("Pathogenesis", "آلية الإمراض", "تسلسل الأحداث الخلوية والجزيئية التي تؤدي من السبب إلى ظهور المرض.", ALL, "pathology"),
    ("Hypertrophy", "الضخامة", "زيادة حجم الخلايا فيكبر العضو، دون زيادة في عددها.", ALL, "pathology"),
    ("Hyperplasia", "فرط التنسّج", "زيادة عدد الخلايا في النسيج.", ALL, "pathology"),
    ("Metaplasia", "الحُؤول", "استبدال نوع خلوي ناضج بنوع ناضج آخر استجابة لتخريش مزمن.", ALL, "pathology"),
    ("Dysplasia", "خلل التنسّج", "تغيّرات في شكل الخلايا وتنظيمها قد تسبق التسرطن.", ALL, "pathology"),
    ("Apoptosis", "الموت الخلوي المبرمج", "موت خلوي منظّم يتطلب طاقة ولا يسبب التهاباً عادةً.", ALL, "pathology"),
    ("Necrosis", "النخر", "موت خلوي غير منظّم بعد أذية، يترافق عادةً مع التهاب.", ALL, "pathology"),
    ("Ischemia", "نقص التروية", "نقص تدفق الدم إلى نسيج بما لا يلبّي حاجته من الأكسجين.", MED_DENT, "pathology"),
    ("Infarction", "احتشاء", "نخر نسيجي ناتج عن انقطاع التروية.", MED_DENT, "pathology"),
    ("Edema", "وذمة", "تجمّع سائل زائد في الحيز بين الخلايا.", ALL, "pathology"),
    ("Pharmacokinetics", "الحرائك الدوائية", "ما يفعله الجسم بالدواء: الامتصاص والتوزع والاستقلاب والإطراح (ADME).", ALL, "pharmacology"),
    ("Pharmacodynamics", "الديناميكا الدوائية", "ما يفعله الدواء بالجسم: آلية التأثير والعلاقة بين الجرعة والاستجابة.", ALL, "pharmacology"),
    ("Bioavailability", "التوافر الحيوي", "نسبة الجرعة التي تبلغ الدوران الجهازي دون تغيير؛ تساوي 100% بالطريق الوريدي.", ALL, "pharmacology"),
    ("First-pass metabolism", "الاستقلاب الكبدي الأول", "استقلاب جزء من الدواء الممتص من الأمعاء في الكبد قبل بلوغه الدوران الجهازي، فينقص توافره الحيوي.", ALL, "pharmacology"),
    ("Half-life", "نصف العمر", "الزمن اللازم لانخفاض تركيز الدواء في البلازما إلى النصف.", ALL, "pharmacology"),
    ("Therapeutic index", "المشعر العلاجي", "النسبة بين الجرعة السامة والجرعة الفعّالة؛ كلما صغر كان الدواء أقل أماناً.", ALL, "pharmacology"),
    ("Agonist", "ناهض", "مادة ترتبط بمستقبِل وتفعّله.", ALL, "pharmacology"),
    ("Antagonist", "مضاد", "مادة ترتبط بمستقبِل دون أن تفعّله، وتمنع تأثير الناهض.", ALL, "pharmacology"),
    ("Sensitivity", "الحساسية (اختبار)", "قدرة الاختبار على كشف المرضى فعلاً: الإيجابيات الصحيحة ÷ كل المصابين.", MED_PHARM, "biostatistics"),
    ("Specificity", "النوعية (اختبار)", "قدرة الاختبار على استبعاد غير المصابين: السلبيات الصحيحة ÷ كل غير المصابين.", MED_PHARM, "biostatistics"),
    ("Proximal / Distal", "داني / قاصٍ", "الأقرب / الأبعد عن نقطة الاتصال بالجذع أو عن نقطة المرجع.", ALL, "anatomy"),
    ("Medial / Lateral", "إنسي / وحشي", "الأقرب / الأبعد عن الخط المتوسط للجسم.", ALL, "anatomy"),
    ("Anterior / Posterior", "أمامي / خلفي", "نحو واجهة الجسم / نحو ظهره.", ALL, "anatomy"),
    ("Enamel", "الميناء", "الطبقة الخارجية لتاج السن، وهي أكثر نسج الجسم تمعدناً.", ("dentistry",), "dental"),
    ("Dentin", "العاج", "النسيج المتمعدن تحت الميناء والملتصق بالحجرة اللبية، ويحوي أنيبيبات عاجية.", ("dentistry",), "dental"),
    ("Pulp", "اللبّ", "نسيج رخو في وسط السن يحوي الأوعية والأعصاب.", ("dentistry",), "dental"),
    ("Cementum", "الملاط", "نسيج متمعدن يغطي جذر السن ويثبّت ألياف الرباط اللثوي.", ("dentistry",), "dental"),
    ("Periodontal ligament", "الرباط اللثوي", "نسيج ضام ليفي يربط الملاط بالعظم السنخي.", ("dentistry",), "dental"),
    ("Caries", "النخر السني", "تخرّب موضع في نسج السن الصلبة بفعل أحماض تنتجها جراثيم اللويحة من تخمّر السكريات.", ("dentistry",), "dental"),
    ("Malocclusion", "سوء الإطباق", "عدم انسجام العلاقة بين الأسنان العلوية والسفلية عند الإطباق.", ("dentistry",), "dental"),
    ("Dental formula", "الصيغة السنية", "عدد الأسنان في كل ربع فك: الدائمة 2 قاطع، 1 ناب، 2 ضاحك، 3 رحى (32 سناً)، واللبنية 2 و1 و0 و2 (20 سناً).", ("dentistry",), "dental"),
]

# class_en, class_ar, examples, mechanism_ar, key_adverse_ar, faculties
_DRUG_CLASSES = [
    ("ACE inhibitors", "مثبطات الإنزيم المحوّل للأنجيوتنسين", ["enalapril", "lisinopril", "ramipril"], "تثبّط ACE فينقص أنجيوتنسين II وتزداد البراديكينين.", "سعال جاف، فرط بوتاسيوم الدم، وذمة وعائية، وممنوعة بالحمل.", MED_PHARM),
    ("ARBs", "حاصرات مستقبلات الأنجيوتنسين", ["losartan", "valsartan"], "تحصر مستقبل AT1 لأنجيوتنسين II.", "فرط بوتاسيوم الدم، وممنوعة بالحمل؛ السعال أندر منه مع مثبطات ACE.", MED_PHARM),
    ("Beta blockers", "حاصرات بيتا", ["propranolol", "metoprolol", "atenolol"], "تحصر مستقبلات بيتا الأدرينالية (metoprolol وatenolol انتقائية لـ β1).", "بطء قلب، تشنج قصبي عند غير الانتقائية، وقد تقنّع أعراض نقص السكر.", MED_PHARM),
    ("Calcium channel blockers", "حاصرات قنوات الكالسيوم", ["amlodipine", "nifedipine", "verapamil", "diltiazem"], "تحصر قنوات الكالسيوم من النمط L في العضلة الملساء الوعائية والقلب.", "وذمة محيطية مع مشتقات الديهيدروبيريدين، وإمساك مع verapamil.", MED_PHARM),
    ("Thiazide diuretics", "مدرّات الثيازيد", ["hydrochlorothiazide"], "تثبّط المنقل المشترك Na-Cl في الأنبوب الملتف القاصي.", "نقص بوتاسيوم وصوديوم الدم، فرط حمض اليوريك، فرط كالسيوم الدم.", MED_PHARM),
    ("Loop diuretics", "مدرّات العروة", ["furosemide"], "تثبّط المنقل المشترك Na-K-2Cl في الطرف الصاعد الغليظ من عروة هنله.", "نقص بوتاسيوم وكالسيوم الدم، وسمّية سمعية.", MED_PHARM),
    ("Statins", "الستاتينات", ["atorvastatin", "simvastatin"], "تثبّط إنزيم HMG-CoA reductase فينقص تصنيع الكولسترول في الكبد.", "اعتلال عضلي، ارتفاع ناقلات الأمين الكبدية.", MED_PHARM),
    ("Penicillins", "البنسلينات", ["amoxicillin", "ampicillin"], "تثبّط تصنيع جدار الجرثوم بارتباطها ببروتينات PBP.", "فرط حساسية، إسهال.", ALL),
    ("Macrolides", "الماكروليدات", ["azithromycin", "clarithromycin", "erythromycin"], "ترتبط بالوحدة 50S الريبوزومية فتثبّط تصنيع البروتين.", "اضطرابات هضمية، إطالة QT؛ erythromycin وclarithromycin يثبّطان CYP3A4.", ALL),
    ("Fluoroquinolones", "الفلوروكينولونات", ["ciprofloxacin", "levofloxacin"], "تثبّط DNA gyrase وtopoisomerase IV.", "التهاب وتمزق الأوتار، إطالة QT.", MED_PHARM),
    ("Proton pump inhibitors", "مثبطات مضخة البروتون", ["omeprazole", "pantoprazole"], "تثبّط مضخة H+/K+ ATPase في الخلايا الجدارية بشكل غير عكوس.", "مع الاستعمال الطويل: نقص مغنزيوم الدم، نقص فيتامين B12، خطر كسور.", MED_PHARM),
    ("NSAIDs", "مضادات الالتهاب غير الستيروئيدية", ["ibuprofen", "diclofenac"], "تثبّط إنزيمات COX فينقص تصنيع البروستاغلاندينات.", "قرحة هضمية ونزف، تدهور وظيفة الكلية.", ALL),
    ("Opioids", "الأفيونيات", ["morphine", "codeine"], "تنهض مستقبلات μ الأفيونية.", "تثبيط تنفسي، إمساك، اعتماد.", MED_PHARM),
    ("Benzodiazepines", "البنزوديازيبينات", ["diazepam", "lorazepam"], "تعزّز تأثير GABA على مستقبل GABA-A فتزيد تواتر فتح قناة الكلور.", "تسكين، اعتماد، تثبيط تنفسي مع الكحول أو الأفيونيات.", MED_PHARM),
    ("Warfarin", "الوارفارين", ["warfarin"], "يثبّط تصنيع عوامل التخثر المعتمدة على فيتامين K (II وVII وIX وX).", "نزف، مسخ للجنين؛ تُراقَب بقيمة INR، وتتأثر بتداخلات دوائية كثيرة.", MED_PHARM),
    ("Heparin", "الهيبارين", ["heparin", "enoxaparin"], "ينشّط مضاد الثرومبين فيثبّط عاملي Xa وIIa.", "نزف، قلة صفيحات ناجمة عن الهيبارين (HIT).", MED_PHARM),
    ("Metformin", "الميتفورمين", ["metformin"], "ينقص إنتاج الغلوكوز الكبدي ويحسّن حساسية الأنسولين.", "اضطرابات هضمية؛ حماض لبني نادر عند القصور الكلوي.", MED_PHARM),
    ("Amide local anesthetics", "المخدّرات الموضعية الأميدية", ["lidocaine", "articaine"], "تحصر قنوات الصوديوم الفولتية في العصب فتمنع انتقال الإشارة الألمية.", "سمّية جهازية عند الجرعات الزائدة أو الحقن الوعائي؛ يُضاف أحياناً epinephrine لإطالة الأثر.", ("dentistry", "medicine")),
    ("Chlorhexidine", "الكلورهيكسيدين", ["chlorhexidine"], "مطهّر ذو تأثير ممتد على اللويحة السنية.", "تلوّن بني للأسنان واللسان، وتبدّل مؤقت بالتذوق عند الاستعمال الطويل.", ("dentistry",)),
]


def reference(faculty: str | None = None) -> dict:
    """Glossary terms and drug classes, optionally limited to one faculty."""

    def keep(faculties):
        return not faculty or faculty in faculties

    return {
        "disclaimer": DISCLAIMER,
        "terms": [
            {"term": t, "term_ar": a, "definition_ar": d, "category": c}
            for t, a, d, f, c in _TERMS
            if keep(f)
        ],
        "drug_classes": [
            {"name": n, "name_ar": na, "examples": ex, "mechanism_ar": m, "adverse_ar": ad}
            for n, na, ex, m, ad, f in _DRUG_CLASSES
            if keep(f)
        ],
    }
