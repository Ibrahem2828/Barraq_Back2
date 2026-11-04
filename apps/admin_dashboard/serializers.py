from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db.models import Count
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from apps.organizations.models import Classroom, Organization, OrganizationMembership
from apps.organizations.scope import (
    ScopeDenied,
    accessible_organization_ids,
    assert_organization_allowed,
    is_unrestricted,
    resolve_grantable_scopes,
    validate_grantable_roles,
)
from apps.quizzes.models import Quiz, QuizAttempt
from apps.sources.models import (
    StudentSource,
    StudentSourceCollection,
    StudentSourceInteraction,
)
from apps.students.models import StudentProfile
from apps.study_plans.models import StudyPlan, StudyTask
from apps.users.identity import normalize_email
from apps.users.models import phone_number_validator

from .models import AdminPermission, AdminRole, AdminUserRole, AuditLog
from .services import (
    SECTION_PERMISSIONS,
    SUPER_ADMIN_ROLE,
    get_allowed_apps,
    get_user_admin_permissions,
    is_super_admin_user,
)

User = get_user_model()


class UserBriefSerializer(serializers.ModelSerializer):
    class Meta:
        model = User
        fields = ('id', 'email', 'full_name', 'role', 'is_active')


class AdminPermissionSerializer(serializers.ModelSerializer):
    class Meta:
        model = AdminPermission
        fields = (
            'id',
            'code',
            'name',
            'description',
            'category',
            'is_active',
            'created_at',
            'updated_at',
        )
        read_only_fields = ('id', 'created_at', 'updated_at')


class AdminRoleSerializer(serializers.ModelSerializer):
    permissions = AdminPermissionSerializer(many=True, read_only=True)
    permission_ids = serializers.PrimaryKeyRelatedField(
        queryset=AdminPermission.objects.filter(is_active=True),
        many=True,
        source='permissions',
        write_only=True,
        required=False,
    )
    permission_codes = serializers.SlugRelatedField(
        queryset=AdminPermission.objects.filter(is_active=True),
        many=True,
        slug_field='code',
        source='permissions',
        write_only=True,
        required=False,
    )

    class Meta:
        model = AdminRole
        fields = (
            'id',
            'name',
            'code',
            'description',
            'is_system',
            'is_active',
            'permissions',
            'permission_ids',
            'permission_codes',
            'created_at',
            'updated_at',
        )
        read_only_fields = ('id', 'is_system', 'created_at', 'updated_at')

    def validate(self, attrs):
        request = self.context.get('request')
        actor = request.user if request else None
        instance = self.instance
        if instance and instance.code == 'super_admin' and not is_super_admin_user(actor):
            raise serializers.ValidationError('Only Super Admin can update Super Admin role.')
        if instance and instance.is_system and attrs.get('permissions') == []:
            raise serializers.ValidationError('System roles cannot have an empty permissions set.')
        return attrs

    def create(self, validated_data):
        permissions = validated_data.pop('permissions', [])
        role = AdminRole.objects.create(**validated_data)
        if permissions:
            role.permissions.set(permissions)
        return role

    def update(self, instance, validated_data):
        permissions = validated_data.pop('permissions', None)
        for field, value in validated_data.items():
            setattr(instance, field, value)
        instance.save()
        if permissions is not None:
            instance.permissions.set(permissions)
        return instance


class AdminUserRoleSerializer(serializers.ModelSerializer):
    role = AdminRoleSerializer(read_only=True)
    assigned_by = UserBriefSerializer(read_only=True)

    class Meta:
        model = AdminUserRole
        fields = ('id', 'role', 'assigned_by', 'assigned_at', 'is_active')


class AdminUserSerializer(serializers.ModelSerializer):
    roles = serializers.SerializerMethodField()
    permissions = serializers.SerializerMethodField()
    scopes = serializers.SerializerMethodField()

    class Meta:
        model = User
        fields = (
            'id',
            'email',
            'full_name',
            'phone_number',
            'role',
            'is_active',
            'is_staff',
            'is_superuser',
            'roles',
            'permissions',
            'scopes',
            'created_at',
            'updated_at',
        )
        read_only_fields = fields

    def _assignments(self, obj):
        """Active assignments, from the prefetch the viewset already does.

        Filtering in Python rather than issuing a query: this runs once per
        row, and the difference between the two is the difference between a
        constant number of queries per page and one per account on it.
        """
        return [
            assignment
            for assignment in obj.admin_user_roles.all()
            if assignment.is_active and assignment.role.is_active
        ]

    @property
    def _all_permission_codes(self):
        cached = getattr(self, '_permission_code_cache', None)
        if cached is None:
            cached = sorted(
                AdminPermission.objects.filter(is_active=True).values_list('code', flat=True)
            )
            self._permission_code_cache = cached
        return cached

    @property
    def _viewer_reach(self):
        """Resolved once for the whole page, not once per row."""
        if not hasattr(self, '_viewer_reach_cache'):
            from apps.organizations.scope import viewer_scope_reach

            request = self.context.get('request')
            viewer = getattr(request, 'user', None)
            self._viewer_reach_cache = None if viewer is None else viewer_scope_reach(viewer)
        return self._viewer_reach_cache

    @extend_schema_field(AdminRoleSerializer(many=True))
    def get_roles(self, obj):
        seen = {}
        for assignment in self._assignments(obj):
            seen[assignment.role_id] = assignment.role
        return AdminRoleSerializer(list(seen.values()), many=True).data

    @extend_schema_field(serializers.ListField(child=serializers.CharField()))
    def get_permissions(self, obj):
        if obj.is_superuser:
            return self._all_permission_codes
        codes = set()
        for assignment in self._assignments(obj):
            if assignment.role.code == SUPER_ADMIN_ROLE:
                return self._all_permission_codes
            codes.update(
                permission.code
                for permission in assignment.role.permissions.all()
                if permission.is_active
            )
        return sorted(codes)

    @extend_schema_field(serializers.ListField(child=serializers.DictField()))
    def get_scopes(self, obj):
        """What this account's roles apply to.

        Without it the directory answers "who is an admin" but not "an admin
        of what", which is the only question that matters once more than one
        organization exists. Names and public ids only -- the same compact
        shape the identity response uses.
        """
        from apps.organizations.scope import describe_scope_rows, reduce_scopes_to_reach

        rows = [
            scope for assignment in self._assignments(obj) for scope in assignment.scopes.all()
        ]
        return reduce_scopes_to_reach(describe_scope_rows(rows), self._viewer_reach)


class RoleScopeSerializer(serializers.Serializer):
    """One grant: what kind of scope, and which organization or class."""

    scope_type = serializers.ChoiceField(choices=['global', 'organization', 'class'])
    organization = serializers.UUIDField(required=False, allow_null=True)
    classroom = serializers.UUIDField(required=False, allow_null=True)

    def validate(self, attrs):
        scope_type = attrs['scope_type']
        if scope_type == 'organization' and not attrs.get('organization'):
            raise serializers.ValidationError({'organization': 'An organization is required.'})
        if scope_type == 'class' and not attrs.get('classroom'):
            raise serializers.ValidationError({'classroom': 'A class is required.'})
        return attrs


class AdminUserCreateSerializer(serializers.ModelSerializer):
    password = serializers.CharField(write_only=True, min_length=8, max_length=256)
    role_ids = serializers.PrimaryKeyRelatedField(
        queryset=AdminRole.objects.filter(is_active=True),
        many=True,
        required=False,
        write_only=True,
    )
    role_codes = serializers.SlugRelatedField(
        queryset=AdminRole.objects.filter(is_active=True),
        many=True,
        slug_field='code',
        required=False,
        write_only=True,
    )
    scopes = RoleScopeSerializer(many=True, required=False, write_only=True)

    class Meta:
        model = User
        fields = (
            'id',
            'email',
            'full_name',
            'phone_number',
            'password',
            'role_ids',
            'role_codes',
            'scopes',
        )
        read_only_fields = ('id',)

    def validate(self, attrs):
        request = self.context['request']
        roles = attrs.get('role_ids') or attrs.get('role_codes') or []
        if any(role.code == 'super_admin' for role in roles) and not is_super_admin_user(request.user):
            raise serializers.ValidationError('Only Super Admin can create Super Admin users.')
        if not is_super_admin_user(request.user):
            actor_permissions = get_user_admin_permissions(request.user)
            for role in roles:
                role_permissions = set(role.permissions.values_list('code', flat=True))
                if not role_permissions.issubset(actor_permissions):
                    raise serializers.ValidationError('Cannot assign roles with permissions you do not have.')
        # Same rule as assign_roles: a new admin cannot be handed reach the
        # operator creating them does not have.
        resolved_scopes = resolve_grantable_scopes(request.user, attrs.get('scopes') or [])
        validate_grantable_roles(request.user, roles, resolved_scopes)
        attrs['resolved_scopes'] = resolved_scopes
        return attrs


class AdminUserUpdateSerializer(serializers.ModelSerializer):
    class Meta:
        model = User
        fields = ('full_name', 'phone_number', 'is_active')

    def validate(self, attrs):
        request = self.context['request']
        if is_super_admin_user(self.instance) and not is_super_admin_user(request.user):
            raise serializers.ValidationError('Only Super Admin can update Super Admin users.')
        return attrs


class AssignRolesSerializer(serializers.Serializer):
    role_ids = serializers.PrimaryKeyRelatedField(
        queryset=AdminRole.objects.filter(is_active=True),
        many=True,
        required=False,
    )
    role_codes = serializers.SlugRelatedField(
        queryset=AdminRole.objects.filter(is_active=True),
        slug_field='code',
        many=True,
        required=False,
    )
    #: An explicit scope is required.  Legacy global reach was established by
    #: the one-time data migration, never by silently broadening new grants.
    scopes = RoleScopeSerializer(many=True, required=False)

    def validate(self, attrs):
        roles = attrs.get('role_ids') or attrs.get('role_codes') or []
        if not roles:
            raise serializers.ValidationError('At least one role is required.')
        request = self.context['request']
        target_user = self.context['target_user']
        if is_super_admin_user(target_user) and not is_super_admin_user(request.user):
            raise serializers.ValidationError('Only Super Admin can change Super Admin roles.')
        if any(role.code == 'super_admin' for role in roles) and not is_super_admin_user(request.user):
            raise serializers.ValidationError('Only Super Admin can assign Super Admin role.')
        if not is_super_admin_user(request.user):
            actor_permissions = get_user_admin_permissions(request.user)
            for role in roles:
                role_permissions = set(role.permissions.values_list('code', flat=True))
                if not role_permissions.issubset(actor_permissions):
                    raise serializers.ValidationError('Cannot assign roles with permissions you do not have.')
        resolved_scopes = resolve_grantable_scopes(request.user, attrs.get('scopes') or [])
        validate_grantable_roles(request.user, roles, resolved_scopes)
        attrs['roles'] = roles
        attrs['scopes'] = resolved_scopes
        return attrs


class StudentProfileBriefSerializer(serializers.ModelSerializer):
    education_stage_name = serializers.CharField(source='education_stage.name', read_only=True)

    class Meta:
        model = StudentProfile
        fields = (
            'education_stage',
            'education_stage_name',
            'grade_level',
            'specialization',
            'study_goal',
            'daily_study_hours',
            'is_setup_completed',
        )


class ManagedUserSerializer(serializers.ModelSerializer):
    student_profile = StudentProfileBriefSerializer(read_only=True)
    counts = serializers.SerializerMethodField()

    class Meta:
        model = User
        fields = (
            'id',
            'email',
            'full_name',
            'phone_number',
            'role',
            'is_active',
            'is_staff',
            'created_at',
            'updated_at',
            'student_profile',
            'counts',
        )

    @extend_schema_field(serializers.DictField(child=serializers.IntegerField()))
    def get_counts(self, obj):
        return {
            'collections_count': getattr(obj, 'collections_count', 0),
            'sources_count': getattr(obj, 'sources_count', 0),
            'study_plans_count': getattr(obj, 'study_plans_count', 0),
            'quizzes_count': getattr(obj, 'quizzes_count', 0),
        }


class ManagedUserCreateSerializer(serializers.Serializer):
    """A learner (or staff) account created from the dashboard.

    The same identity rules as self-registration (normalized email, phone
    format, Django's password policy). The account belongs to an
    organization when one is given -- and must for a scoped administrator,
    who can only add people to organizations they manage. A dashboard role
    (e.g. organization_manager) may be granted in the same step, under the
    same rules as the admin-creation endpoint: never beyond the caller's own
    permissions or reach, and scoped to that organization.
    """

    email = serializers.EmailField()
    full_name = serializers.CharField(max_length=255)
    phone_number = serializers.CharField(
        max_length=32, required=False, allow_blank=True, validators=[phone_number_validator]
    )
    password = serializers.CharField(write_only=True, min_length=10, max_length=256)
    organization = serializers.UUIDField(required=False, allow_null=True)
    classroom = serializers.UUIDField(required=False, allow_null=True)
    member_type = serializers.ChoiceField(
        choices=OrganizationMembership.MemberType.choices,
        default=OrganizationMembership.MemberType.STUDENT,
    )
    role_codes = serializers.SlugRelatedField(
        queryset=AdminRole.objects.filter(is_active=True),
        many=True,
        slug_field='code',
        required=False,
    )

    def validate_email(self, value):
        email = normalize_email(value)
        if User.objects.filter(email__iexact=email).exists():
            raise serializers.ValidationError(
                'A user with this email already exists.', code='email_already_registered'
            )
        return email

    def validate_password(self, value):
        try:
            validate_password(value)
        except DjangoValidationError as exc:
            raise serializers.ValidationError(list(exc.messages)) from exc
        return value

    def validate(self, attrs):
        request = self.context['request']
        actor = request.user
        organization = classroom = None
        if attrs.get('organization'):
            organization = Organization.objects.filter(public_id=attrs['organization']).first()
            if organization is None or organization.status != Organization.Status.ACTIVE:
                raise serializers.ValidationError({'organization': 'Organization not found.'})
        reach = accessible_organization_ids(actor, 'users.create')
        if organization is None:
            if not is_unrestricted(reach):
                raise serializers.ValidationError(
                    {'organization': 'Choose the organization this account belongs to.'}
                )
        else:
            try:
                assert_organization_allowed(actor, organization, 'users.create')
            except ScopeDenied as exc:
                raise serializers.ValidationError(
                    {'organization': 'You cannot add users to this organization.'}
                ) from exc
        if attrs.get('classroom'):
            classroom = Classroom.objects.filter(public_id=attrs['classroom']).first()
            if classroom is None or organization is None or classroom.organization_id != organization.id:
                raise serializers.ValidationError(
                    {'classroom': 'The class must belong to the chosen organization.'}
                )

        roles = attrs.get('role_codes') or []
        if any(role.code == 'super_admin' for role in roles) and not is_super_admin_user(actor):
            raise serializers.ValidationError({'role_codes': 'Only Super Admin can grant Super Admin.'})
        if not is_super_admin_user(actor):
            actor_permissions = get_user_admin_permissions(actor)
            for role in roles:
                if not set(role.permissions.values_list('code', flat=True)) <= actor_permissions:
                    raise serializers.ValidationError(
                        {'role_codes': 'Cannot assign roles with permissions you do not have.'}
                    )
        resolved_scopes = []
        if roles:
            # A role applies where the account lives: its organization (or
            # class), or the whole platform for a super admin's platform roles.
            if classroom is not None:
                raw = [{'scope_type': 'class', 'classroom': classroom.public_id}]
            elif organization is not None:
                raw = [{'scope_type': 'organization', 'organization': organization.public_id}]
            else:
                raw = [{'scope_type': 'global'}]
            resolved_scopes = resolve_grantable_scopes(actor, raw)
            validate_grantable_roles(actor, roles, resolved_scopes)

        attrs['organization'] = organization
        attrs['classroom'] = classroom
        attrs['roles'] = roles
        attrs['resolved_scopes'] = resolved_scopes
        return attrs


class ManagedUserUpdateSerializer(serializers.ModelSerializer):
    class Meta:
        model = User
        fields = ('full_name', 'phone_number', 'is_active')


class AdminMeSerializer(serializers.Serializer):
    id = serializers.IntegerField()
    email = serializers.EmailField()
    full_name = serializers.CharField()
    role = serializers.CharField()
    roles = AdminRoleSerializer(many=True)
    permissions = serializers.ListField(child=serializers.CharField())
    is_superuser = serializers.BooleanField()
    is_staff = serializers.BooleanField()
    allowed_sections = serializers.DictField(child=serializers.BooleanField())
    #: Backend-authoritative app access; see services.get_allowed_apps.
    allowed_apps = serializers.ListField(child=serializers.CharField())
    #: Which data each grant applies to. Context for the dashboard to render,
    #: never the authorization itself -- the backend re-derives scope on every
    #: request, so a client that ignores or forges this gains nothing.
    scopes = serializers.ListField(child=serializers.DictField())


class AdminOverviewSerializer(serializers.Serializer):
    users_count = serializers.IntegerField()
    students_count = serializers.IntegerField()
    admins_count = serializers.IntegerField()
    sources_count = serializers.IntegerField()
    collections_count = serializers.IntegerField()
    study_plans_count = serializers.IntegerField()
    quizzes_count = serializers.IntegerField()
    quiz_attempts_count = serializers.IntegerField()
    character_interactions_count = serializers.IntegerField()
    new_users_today = serializers.IntegerField()
    new_users_this_week = serializers.IntegerField()
    new_sources_this_week = serializers.IntegerField()
    subscriptions_count = serializers.IntegerField()
    ai_jobs_count = serializers.IntegerField()
    ai_jobs_pending_count = serializers.IntegerField()
    ai_jobs_failed_count = serializers.IntegerField()
    ai_jobs_completed_count = serializers.IntegerField()
    ai_feedback_count = serializers.IntegerField()
    ai_average_rating = serializers.FloatField(allow_null=True)
    notifications_count = serializers.IntegerField()
    unread_notifications_count = serializers.IntegerField()
    support_tickets_count = serializers.IntegerField()
    open_support_tickets_count = serializers.IntegerField()
    active_subscriptions_count = serializers.IntegerField(allow_null=True)
    free_users_count = serializers.IntegerField()
    premium_users_count = serializers.IntegerField()
    pro_users_count = serializers.IntegerField()
    school_users_count = serializers.IntegerField()
    subscriptions_by_plan = serializers.ListField()
    system_health = serializers.DictField()


class AIUsageTotalsSerializer(serializers.Serializer):
    job_count = serializers.IntegerField()
    completed_count = serializers.IntegerField()
    input_tokens = serializers.IntegerField()
    output_tokens = serializers.IntegerField()
    total_tokens = serializers.IntegerField()
    cost_usd = serializers.DecimalField(max_digits=12, decimal_places=6)


class AIUsageMonthToDateSerializer(serializers.Serializer):
    year_month = serializers.CharField()
    job_count = serializers.IntegerField()
    cost_usd = serializers.DecimalField(max_digits=12, decimal_places=6)


class AIUsageDailyPointSerializer(serializers.Serializer):
    date = serializers.DateField()
    job_count = serializers.IntegerField()
    cost_usd = serializers.DecimalField(max_digits=12, decimal_places=6)
    total_tokens = serializers.IntegerField()


class AIUsageByCharacterSerializer(serializers.Serializer):
    character = serializers.CharField()
    job_count = serializers.IntegerField()
    cost_usd = serializers.DecimalField(max_digits=12, decimal_places=6)
    total_tokens = serializers.IntegerField()


class AdminAIUsageSerializer(serializers.Serializer):
    range_days = serializers.IntegerField()
    totals = AIUsageTotalsSerializer()
    month_to_date = AIUsageMonthToDateSerializer()
    daily = AIUsageDailyPointSerializer(many=True)
    by_character = AIUsageByCharacterSerializer(many=True)


class SystemHealthSerializer(serializers.Serializer):
    database = serializers.CharField()
    cache = serializers.CharField()
    storage = serializers.CharField()
    media_root_exists = serializers.BooleanField()
    media_root_writable = serializers.BooleanField()
    static_root_exists = serializers.BooleanField()
    ai_service_enabled = serializers.BooleanField()
    app_name = serializers.CharField()
    app_version = serializers.CharField()
    app_phase = serializers.CharField()
    environment = serializers.CharField()
    debug = serializers.BooleanField()
    allowed_hosts_count = serializers.IntegerField()


class AuditLogSerializer(serializers.ModelSerializer):
    actor = UserBriefSerializer(read_only=True)

    class Meta:
        model = AuditLog
        fields = (
            'id',
            'actor',
            'action',
            'target_type',
            'target_id',
            'metadata',
            'ip_address',
            'user_agent',
            'created_at',
        )
        read_only_fields = fields


class AdminStudentSourceCollectionSerializer(serializers.ModelSerializer):
    user = UserBriefSerializer(read_only=True)
    subject_name = serializers.CharField(source='subject.name', read_only=True)
    source_count = serializers.IntegerField(read_only=True)
    total_file_size = serializers.IntegerField(read_only=True)

    class Meta:
        model = StudentSourceCollection
        fields = (
            'id',
            'user',
            'name',
            'description',
            'subject',
            'subject_name',
            'color',
            'icon',
            'status',
            'source_count',
            'total_file_size',
            'created_at',
            'updated_at',
        )


class AdminStudentSourceSerializer(serializers.ModelSerializer):
    user = UserBriefSerializer(read_only=True)
    subject_name = serializers.CharField(source='subject.name', read_only=True)
    collection_name = serializers.CharField(source='collection.name', read_only=True)
    file_url = serializers.SerializerMethodField()

    class Meta:
        model = StudentSource
        fields = (
            'id',
            'user',
            'title',
            'description',
            'source_type',
            'subject',
            'subject_name',
            'collection',
            'collection_name',
            'original_filename',
            'file_size',
            'mime_type',
            'extension',
            'status',
            'file_url',
            'created_at',
            'updated_at',
        )

    @extend_schema_field(serializers.CharField(allow_null=True))
    def get_file_url(self, obj):
        if not obj.file:
            return None
        request = self.context.get('request')
        return request.build_absolute_uri(obj.file.url) if request else obj.file.url


class AdminStudyTaskSerializer(serializers.ModelSerializer):
    class Meta:
        model = StudyTask
        fields = ('id', 'title', 'task_date', 'estimated_minutes', 'priority', 'status', 'order')


class AdminStudyPlanSerializer(serializers.ModelSerializer):
    user = UserBriefSerializer(read_only=True)
    subject_name = serializers.CharField(source='subject.name', read_only=True)
    tasks = AdminStudyTaskSerializer(many=True, read_only=True)

    class Meta:
        model = StudyPlan
        fields = (
            'id',
            'user',
            'title',
            'description',
            'subject',
            'subject_name',
            'start_date',
            'end_date',
            'daily_study_minutes',
            'goal',
            'difficulty_level',
            'status',
            'generation_type',
            'completion_percentage',
            'created_at',
            'updated_at',
            'tasks',
        )


class AdminQuizSerializer(serializers.ModelSerializer):
    user = UserBriefSerializer(read_only=True)
    subject_name = serializers.CharField(source='subject.name', read_only=True)
    attempts_count = serializers.IntegerField(read_only=True)

    class Meta:
        model = Quiz
        fields = (
            'id',
            'user',
            'title',
            'description',
            'subject',
            'subject_name',
            'topic',
            'difficulty_level',
            'quiz_type',
            'generation_type',
            'status',
            'questions_count',
            'time_limit_minutes',
            'attempts_count',
            'created_at',
            'updated_at',
        )


class AdminQuizAttemptSerializer(serializers.ModelSerializer):
    user = UserBriefSerializer(read_only=True)
    quiz_title = serializers.CharField(source='quiz.title', read_only=True)

    class Meta:
        model = QuizAttempt
        fields = (
            'id',
            'user',
            'quiz',
            'quiz_title',
            'status',
            'started_at',
            'submitted_at',
            'score',
            'max_score',
            'percentage',
            'correct_answers_count',
            'wrong_answers_count',
            'unanswered_count',
            'duration_seconds',
            'created_at',
            'updated_at',
        )


class AdminCharacterInteractionSerializer(serializers.ModelSerializer):
    user = UserBriefSerializer(read_only=True)
    source_title = serializers.CharField(source='source.title', read_only=True)
    collection_name = serializers.CharField(source='collection.name', read_only=True)

    class Meta:
        model = StudentSourceInteraction
        fields = (
            'id',
            'user',
            'source',
            'source_title',
            'collection',
            'collection_name',
            'character',
            'action',
            'status',
            'result_type',
            'result_id',
            'message',
            'metadata',
            'created_at',
            'updated_at',
        )


def build_admin_me_payload(user):
    # Imported here: apps.organizations depends on apps.admin_dashboard for
    # permission resolution, so a module-level import would close the cycle.
    from apps.organizations.scope import describe_scopes

    roles = AdminRole.objects.filter(
        user_roles__user=user,
        user_roles__is_active=True,
        is_active=True,
    ).distinct()
    permissions = sorted(get_user_admin_permissions(user))
    permission_set = set(permissions)
    return {
        'id': user.id,
        'email': user.email,
        'full_name': user.full_name,
        'role': user.role,
        'roles': roles,
        'permissions': permissions,
        'is_superuser': user.is_superuser,
        'is_staff': user.is_staff,
        'allowed_sections': {
            section: permission in permission_set
            for section, permission in SECTION_PERMISSIONS.items()
        },
        'allowed_apps': get_allowed_apps(user),
        'scopes': describe_scopes(user),
    }


def managed_user_queryset():
    return User.objects.annotate(
        collections_count=Count('student_source_collections', distinct=True),
        sources_count=Count('student_sources', distinct=True),
        study_plans_count=Count('study_plans', distinct=True),
        quizzes_count=Count('quizzes', distinct=True),
    )


class _PlacementSerializer(serializers.Serializer):
    public_id = serializers.UUIDField()
    name = serializers.CharField()


class _CharacterCountsSerializer(serializers.Serializer):
    fahes = serializers.IntegerField()
    khota = serializers.IntegerField()
    rasheed = serializers.IntegerField()
    kholasa = serializers.IntegerField()
    sada = serializers.IntegerField()


class StudentPerformanceRowSerializer(serializers.Serializer):
    id = serializers.IntegerField()
    full_name = serializers.CharField()
    email = serializers.EmailField()
    organizations = _PlacementSerializer(many=True)
    classes = _PlacementSerializer(many=True)
    quizzes_submitted = serializers.IntegerField()
    average_score = serializers.FloatField(allow_null=True)
    last_quiz_at = serializers.DateTimeField(allow_null=True)
    ai_requests = serializers.IntegerField()
    ai_completed = serializers.IntegerField()
    ai_failed = serializers.IntegerField()
    ai_by_character = _CharacterCountsSerializer()
    last_ai_at = serializers.DateTimeField(allow_null=True)
    last_activity_at = serializers.DateTimeField(allow_null=True)
    needs_attention = serializers.BooleanField()


class _RecentAttemptSerializer(serializers.Serializer):
    quiz_title = serializers.CharField()
    subject = serializers.CharField(allow_null=True)
    percentage = serializers.FloatField(allow_null=True)
    correct_answers_count = serializers.IntegerField()
    wrong_answers_count = serializers.IntegerField()
    unanswered_count = serializers.IntegerField()
    duration_seconds = serializers.IntegerField(allow_null=True)
    submitted_at = serializers.DateTimeField(allow_null=True)


class _RecentAIActivitySerializer(serializers.Serializer):
    character = serializers.CharField()
    task_type = serializers.CharField()
    status = serializers.CharField()
    created_at = serializers.DateTimeField()
    completed_at = serializers.DateTimeField(allow_null=True)


class StudentPerformanceDetailSerializer(StudentPerformanceRowSerializer):
    period_days = serializers.IntegerField()
    recent_attempts = _RecentAttemptSerializer(many=True)
    recent_ai_activity = _RecentAIActivitySerializer(many=True)


class StudentPerformanceSummarySerializer(serializers.Serializer):
    period_days = serializers.IntegerField()
    students_count = serializers.IntegerField()
    active_students = serializers.IntegerField()
    needs_attention = serializers.IntegerField()
    quizzes_submitted = serializers.IntegerField()
    average_score = serializers.FloatField(allow_null=True)
    ai_requests = serializers.IntegerField()
    ai_completed = serializers.IntegerField()
    ai_failed = serializers.IntegerField()
    ai_by_character = _CharacterCountsSerializer()
    score_distribution = serializers.DictField(child=serializers.IntegerField())
