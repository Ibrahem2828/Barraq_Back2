from rest_framework import serializers

from apps.subjects.models import EducationStage

from .models import StudentExam, StudentProfile


class StudentProfileSerializer(serializers.ModelSerializer):
    education_stage_name = serializers.CharField(
        source='education_stage.name',
        read_only=True,
    )

    faculty = serializers.CharField(source='education_stage.faculty', read_only=True, default='')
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


class StudentProfileSetupSerializer(StudentProfileSerializer):
    education_stage = serializers.PrimaryKeyRelatedField(
        queryset=EducationStage.objects.filter(is_active=True),
        required=True,
    )
    grade_level = serializers.CharField(max_length=50, required=True, allow_blank=False)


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
