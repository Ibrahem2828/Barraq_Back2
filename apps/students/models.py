from django.conf import settings
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models

from apps.common.models import BaseModel


class StudentProfile(BaseModel):
    class StudentCategory(models.TextChoices):
        SCHOOL = 'school', 'School student'
        MEDICINE = 'medicine', 'Medicine'
        PHARMACY = 'pharmacy', 'Pharmacy'
        DENTISTRY = 'dentistry', 'Dentistry'
        OTHER = 'other', 'Other'

    class SchoolBranch(models.TextChoices):
        SCIENTIFIC = 'scientific', 'Scientific'
        LITERARY = 'literary', 'Literary'

    HEALTH_CATEGORIES = ('medicine', 'pharmacy', 'dentistry')

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='student_profile',
    )
    education_stage = models.ForeignKey(
        'subjects.EducationStage',
        on_delete=models.SET_NULL,
        related_name='student_profiles',
        null=True,
        blank=True,
    )
    grade_level = models.CharField(max_length=50, blank=True)
    student_category = models.CharField(max_length=20, blank=True, default='')
    school_branch = models.CharField(max_length=20, blank=True, default='')
    specialization = models.CharField(max_length=100, blank=True)
    study_goal = models.TextField(blank=True)
    daily_study_hours = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        validators=[MinValueValidator(1), MaxValueValidator(24)],
    )
    is_setup_completed = models.BooleanField(default=False)

    class Meta:
        ordering = ('-updated_at',)
        verbose_name = 'Student Profile'
        verbose_name_plural = 'Student Profiles'

    def effective_category(self) -> str:
        """The explicit onboarding category, falling back to the stage's faculty."""
        if self.student_category:
            return self.student_category
        stage = self.education_stage if self.education_stage_id else None
        if stage is not None:
            if stage.faculty in self.HEALTH_CATEGORIES:
                return stage.faculty
            return 'school'
        return ''

    def __str__(self):
        return f"Profile - {self.user.email}"


class StudentExam(BaseModel):
    """An upcoming exam the student counts down to (a date and an optional subject)."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='student_exams',
    )
    subject = models.ForeignKey(
        'subjects.Subject',
        on_delete=models.SET_NULL,
        related_name='student_exams',
        null=True,
        blank=True,
    )
    title = models.CharField(max_length=120)
    exam_date = models.DateField()

    class Meta:
        ordering = ('exam_date', 'id')
        verbose_name = 'Student Exam'
        verbose_name_plural = 'Student Exams'

    def __str__(self):
        return f'{self.title} - {self.exam_date}'
