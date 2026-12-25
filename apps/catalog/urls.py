from django.urls import path

from .views import (
    CatalogCurriculumView,
    CatalogResourceDownloadView,
    CatalogSubjectDetailView,
    CatalogSummaryDetailView,
    ProjectCatalogAttachView,
    ProjectCatalogDismissView,
    ProjectCatalogSuggestionView,
)

urlpatterns = [
    path("catalog/curriculum/", CatalogCurriculumView.as_view(), name="catalog-curriculum"),
    path("catalog/subjects/<int:pk>/", CatalogSubjectDetailView.as_view(), name="catalog-subject-detail"),
    path(
        "catalog/resources/<int:pk>/download/",
        CatalogResourceDownloadView.as_view(),
        name="catalog-resource-download",
    ),
    path("catalog/summaries/<int:pk>/", CatalogSummaryDetailView.as_view(), name="catalog-summary-detail"),
    path(
        "projects/<uuid:public_id>/catalog-suggestion/",
        ProjectCatalogSuggestionView.as_view(),
        name="project-catalog-suggestion",
    ),
    path(
        "projects/<uuid:public_id>/catalog-attach/",
        ProjectCatalogAttachView.as_view(),
        name="project-catalog-attach",
    ),
    path(
        "projects/<uuid:public_id>/catalog-dismiss/",
        ProjectCatalogDismissView.as_view(),
        name="project-catalog-dismiss",
    ),
]
