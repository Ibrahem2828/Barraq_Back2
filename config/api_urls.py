from django.urls import include, path

from apps.subscriptions import token_policy_api, wallet_api

urlpatterns = [
    path('subscriptions/wallet/', wallet_api.Wallet.as_view()),
    path('admin/token-policy/', token_policy_api.AdminTokenPolicyView.as_view()),
    path('admin/token-packages/', token_policy_api.AdminTokenPackagesView.as_view()),
    path('admin/token-packages/<slug:code>/', token_policy_api.AdminTokenPackageView.as_view()),
    path('subscriptions/wallet/receipts/', wallet_api.Submit.as_view()),
    path('admin/payments/', wallet_api.Queue.as_view()),
    path('admin/payments/export/', wallet_api.Export.as_view()),
    path('admin/payments/<uuid:pk>/receipt/', wallet_api.Receipt.as_view()),
    path('admin/payments/<uuid:pk>/decision/', wallet_api.Decision.as_view()),
    path('', include('apps.common.urls')),
    path('', include('apps.users.urls')),
    path('', include('apps.students.urls')),
    path('', include('apps.subjects.urls')),
    path('', include('apps.projects.urls')),
    path('', include('apps.study_plans.urls')),
    path('', include('apps.quizzes.urls')),
    path('', include('apps.sources.urls')),
    path('subscriptions/', include('apps.subscriptions.urls')),
    path('ai/', include('apps.ai_integration.urls')),
    path('', include('apps.analytics.urls')),
    path('', include('apps.summaries.urls')),
    path('', include('apps.catalog.urls')),
    path('', include('apps.audio.urls')),
    path('', include('apps.notifications.urls')),
    path('', include('apps.support.urls')),
    path('', include('apps.waitlist.urls')),
    path('', include('apps.desk.urls')),
    path('', include('apps.mistakes.urls')),
    path('', include('apps.study_groups.urls')),
    path('admin/', include('apps.journey.admin_urls')),
    path('', include('apps.journey.student_urls')),
    path('admin/', include('apps.knowledge.admin_urls')),
    path('', include('apps.knowledge.student_urls')),
    path('admin/', include('apps.admin_dashboard.urls')),
    # Scoped organization administration lives under the same admin
    # prefix as the rest of the dashboard surface.
    path('admin/', include('apps.organizations.admin_urls')),
    path('admin/', include('apps.class_work.admin_urls')),
    # Learner-facing join flow: authenticated students, not admins.
    path('', include('apps.organizations.student_urls')),
    path('', include('apps.class_work.student_urls')),
]
