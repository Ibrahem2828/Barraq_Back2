from django.urls import path

from .views import (
    HealthReferenceView,
    StudentExamDestroyView,
    StudentExamListCreateView,
    StudentProfileDetailView,
    StudentProfileSetupView,
)

urlpatterns = [
    path(
        'students/setup-profile/',
        StudentProfileSetupView.as_view(),
        name='student-setup-profile',
    ),
    path(
        'students/profile/',
        StudentProfileDetailView.as_view(),
        name='student-profile',
    ),
    path('students/exams/', StudentExamListCreateView.as_view(), name='student-exams'),
    path('students/exams/<int:pk>/', StudentExamDestroyView.as_view(), name='student-exam-detail'),
    path('students/health-reference/', HealthReferenceView.as_view(), name='student-health-reference'),
]
