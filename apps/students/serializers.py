from rest_framework import serializers

from apps.subjects.models import EducationStage

from .models import StudentExam, StudentProfile


HEALTH_CATEGORIES = ('medicine', 'pharmacy', 'dentistry')


def _category_for_stage(stage) -> str:
    if stage is not None and stage.faculty in HEALTH_CATEGORIES:
        return stage.faculty
    return StudentProfile.StudentCategory.SCHOOL


class StudentProfileSerializer(serializers.ModelSerializer):
    education_stage_name = serializers.CharField(
        source='education_stage.name',
        read_only=True,
    )

    faculty = serializers.SerializerMethodField()
    study_year = serializers.IntegerField(source='education_stage.study_year', read_only=True, default=None)

    class Meta:
        model = StudentProfile
        extra_kwargs = {'study_goal': {'max_length': 2000}}
        fields = (
            'id',
            'education_stage',
            'education_stage_name',
            'faculty',
            'study_year',
            'student_category',
            'school_branch',
            'grade_level',
            'specialization',
            'study_goal',
            'daily_study_hours',
            'is_setup_completed',
            'created_at',
            'updated_at',
        )
        read_only_fields = (
            'id',
            'education_stage_name',
            'faculty',
            'study_year',
            'is_setup_completed',
            'created_at',
            'updated_at',
        )

    def get_faculty(self, obj: StudentProfile) -> str:
        category = obj.effective_category()
        if category in HEALTH_CATEGORIES:
            return category
        stage = obj.education_stage if obj.education_stage_id else None
        return getattr(stage, 'faculty', '') or ''

    def validate(self, attrs):
        category = attrs.get(
            'student_category',
            self.instance.student_category if self.instance is not None else '',
        )
        if category == StudentProfile.StudentCategory.OTHER:
            attrs['education_stage'] = None
            attrs['grade_level'] = ''
            attrs['school_branch'] = ''
        elif category in HEALTH_CATEGORIES:
            attrs['school_branch'] = ''
            if (
                self.instance is not None
                and 'student_category' in attrs
                and 'education_stage' not in attrs
            ):
                attrs['education_stage'] = None
                attrs['grade_level'] = ''
        elif category == StudentProfile.StudentCategory.SCHOOL:
            current = self.instance
            branch = attrs.get(
                'school_branch',
                current.school_branch if current is not None else '',
            ) or ''
            grade = str(
                attrs.get(
                    'grade_level',
                    current.grade_level if current is not None else '',
                )
                or ''
            ).strip()
            if branch and branch not in StudentProfile.SchoolBranch.values:
                raise serializers.ValidationError({'school_branch': 'Unknown school branch.'})
            if grade == 'baccalaureate' and branch not in StudentProfile.SchoolBranch.values:
                raise serializers.ValidationError({'school_branch': 'اختر الفرع (علمي أو أدبي).'})
            if grade in ('10', '11', 'baccalaureate') and 'education_stage' not in attrs:
                desired_name = 'بكالوريا' if grade == 'baccalaureate' else 'الثانوية'
                stage = (
                    current.education_stage
                    if current is not None and current.education_stage_id
                    else None
                )
                if stage is None or stage.name != desired_name:
                    matched = EducationStage.objects.filter(
                        is_active=True, name=desired_name
                    ).first()
                    if matched is not None:
                        attrs['education_stage'] = matched
        return attrs


class StudentProfileSetupSerializer(StudentProfileSerializer):
    education_stage = serializers.PrimaryKeyRelatedField(
        queryset=EducationStage.objects.filter(is_active=True),
        required=False,
        allow_null=True,
    )
    grade_level = serializers.CharField(max_length=50, required=False, allow_blank=True)
    student_category = serializers.ChoiceField(
        choices=StudentProfile.StudentCategory.choices,
        required=False,
        allow_blank=True,
    )
    school_branch = serializers.ChoiceField(
        choices=StudentProfile.SchoolBranch.choices,
        required=False,
        allow_blank=True,
    )

    def validate(self, attrs):
        category = attrs.get('student_category') or ''
        stage = attrs.get('education_stage')

        if not category:
            # Legacy payloads (the old onboarding): stage + grade were mandatory.
            if stage is None:
                raise serializers.ValidationError({'education_stage': 'This field is required.'})
            grade = str(attrs.get('grade_level') or '').strip()
            if not grade:
                raise serializers.ValidationError({'grade_level': 'This field is required.'})
            attrs['grade_level'] = grade
            attrs['student_category'] = _category_for_stage(stage)
            if (
                attrs['student_category'] == StudentProfile.StudentCategory.SCHOOL
                and stage.name == 'بكالوريا'
            ):
                attrs['grade_level'] = 'baccalaureate'
            return attrs

        if category == StudentProfile.StudentCategory.OTHER:
            attrs['education_stage'] = None
            attrs['grade_level'] = ''
            attrs['school_branch'] = ''
            return attrs

        if category == StudentProfile.StudentCategory.SCHOOL:
            grade = str(attrs.get('grade_level') or '').strip()
            if not grade:
                raise serializers.ValidationError({'grade_level': 'اختر الصف الدراسي.'})
            attrs['grade_level'] = grade
            branch = attrs.get('school_branch') or ''
            if grade == 'baccalaureate':
                if branch not in StudentProfile.SchoolBranch.values:
                    raise serializers.ValidationError(
                        {'school_branch': 'اختر الفرع (علمي أو أدبي).'}
                    )
            else:
                attrs['school_branch'] = ''
            if stage is None:
                stage_name = 'بكالوريا' if grade == 'baccalaureate' else 'الثانوية'
                stage = EducationStage.objects.filter(is_active=True, name=stage_name).first()
                if stage is None:
                    raise serializers.ValidationError(
                        {'education_stage': 'No school stage is configured.'}
                    )
                attrs['education_stage'] = stage
            return attrs

        # University health faculty: the student never has to pick a study year.
        attrs['school_branch'] = ''
        if stage is not None and stage.faculty and stage.faculty != category:
            raise serializers.ValidationError(
                {'education_stage': 'المرحلة المختارة لا تناسب الكلية.'}
            )
        attrs['education_stage'] = stage
        if stage is None:
            attrs['grade_level'] = ''
        return attrs


class StudentExamSerializer(serializers.ModelSerializer):
    subject_name = serializers.CharField(source='subject.name', read_only=True, default='')

    class Meta:
        model = StudentExam
        fields = ('id', 'title', 'exam_date', 'subject', 'subject_name', 'created_at')
        read_only_fields = ('id', 'subject_name', 'created_at')

    def validate_title(self, value):
        value = value.strip()
        if not value:
            raise serializers.ValidationError('This field may not be blank.')
        return value
