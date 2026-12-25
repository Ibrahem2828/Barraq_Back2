import logging

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.tokens import default_token_generator
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from django.utils.encoding import force_bytes, force_str
from django.utils.http import urlsafe_base64_decode, urlsafe_base64_encode
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema, inline_serializer
from rest_framework import generics, permissions, serializers, status
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework_simplejwt.exceptions import TokenError
from rest_framework_simplejwt.tokens import RefreshToken
from rest_framework_simplejwt.views import TokenObtainPairView, TokenRefreshView, TokenVerifyView

from apps.common.throttling import ClientIPScopedRateThrottle

from .emailing import PASSWORD_CHANGED, PASSWORD_RESET_COMPLETED
from .exceptions import RegistrationDeliveryUnavailable, RegistrationValidationError
from .serializers import (
    ChangePasswordSerializer,
    CustomTokenObtainPairSerializer,
    LogoutSerializer,
    PasswordResetConfirmSerializer,
    PasswordResetRequestSerializer,
    RegisterResponseSerializer,
    RegisterSerializer,
    ResendEmailOTPResponseSerializer,
    ResendEmailOTPSerializer,
    UserSerializer,
    VerifiedEmailOTPResponseSerializer,
    VerifyEmailOTPSerializer,
)
from .services import (
    PendingOtpDispatch,
    issue_email_otp,
    resend_cooldown_remaining_seconds,
    resend_pending_registration,
    revoke_user_sessions,
    start_pending_registration,
    verify_email_otp,
    verify_pending_registration,
)
from .tasks import (
    send_email_otp,
    send_password_reset_email,
    send_registration_sms,
    send_security_notice,
    send_welcome_email,
)

User = get_user_model()
logger = logging.getLogger(__name__)

MESSAGE_RESPONSE = inline_serializer(name="MessageResponse", fields={"message": serializers.CharField()})


@extend_schema(tags=["Auth"], responses=OpenApiTypes.OBJECT)
class AuthRootView(APIView):
    permission_classes = [permissions.AllowAny]
    authentication_classes = []

    def get(self, request):
        base = request.build_absolute_uri("/").rstrip("/")
        return Response(
            {
                "register": f"{base}/api/v1/auth/register/",
                "login": f"{base}/api/v1/auth/login/",
                "refresh": f"{base}/api/v1/auth/refresh/",
                "verify": f"{base}/api/v1/auth/verify/",
                "verify_email": f"{base}/api/v1/auth/verify-email/",
                "resend_otp": f"{base}/api/v1/auth/resend-otp/",
                "logout": f"{base}/api/v1/auth/logout/",
                "password_reset": f"{base}/api/v1/auth/password-reset/",
            }
        )


def _enqueue_otp(email: str, code: str | None) -> None:
    """Queue an OTP without ever putting email/code values in an application log."""

    if code is None:
        return
    try:
        send_email_otp.delay(email, code)
    except Exception:  # noqa: BLE001 -- broker failures are safe, retryable client failures
        logger.warning('registration_otp_enqueue_failed')
        raise RegistrationDeliveryUnavailable() from None


def _enqueue_pending_otp(dispatch: PendingOtpDispatch) -> None:
    if dispatch.code is None:
        return
    if dispatch.channel == "email":
        _enqueue_otp(dispatch.normalized_email, dispatch.code)
        return
    try:
        send_registration_sms.apply_async(
            args=(dispatch.pending_id, dispatch.issued_at, dispatch.code),
            argsrepr=f"({dispatch.pending_id}, <issued_at>, <redacted>)",
        )
    except Exception:  # noqa: BLE001 -- public errors omit all delivery details
        logger.warning("registration_sms_enqueue_failed")
        raise RegistrationDeliveryUnavailable(channel="sms") from None


def _enqueue_courtesy(task, *args, kind: str) -> None:
    """Queue a non-critical message without ever failing the request that caused it.

    A welcome note or a security notice is a side effect of an action that has
    already succeeded and been committed. If the broker is down, the student
    must still get their account and their 200: swallowing the error here is
    the difference between "we could not post you a receipt" and "your password
    change failed". Nothing identifying is logged.
    """

    try:
        task.delay(*args)
    except Exception:  # noqa: BLE001 -- broker outage must not undo a committed action
        logger.warning('%s_enqueue_failed', kind)


@extend_schema(tags=["Auth"], request=RegisterSerializer, responses={201: RegisterResponseSerializer})
class RegisterView(APIView):
    permission_classes = [permissions.AllowAny]
    authentication_classes = []
    # Scoped throttle only: without this the view also inherits the global
    # 60/hour anonymous bucket, which every user behind one BFF would share.
    throttle_classes = [ClientIPScopedRateThrottle]
    throttle_scope = "register"

    def post(self, request):
        serializer = RegisterSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        dispatch = start_pending_registration(**serializer.validated_data)
        _enqueue_pending_otp(dispatch)
        return Response(
            {
                'verification_required': True,
                'email': dispatch.normalized_email,
                'expires_in': dispatch.expires_in_seconds,
                'resend_after_seconds': dispatch.resend_after_seconds,
                **({
                    'verification_channel': 'sms',
                    'phone_last_digits': dispatch.phone_number[-4:],
                } if dispatch.channel == 'sms' else {}),
            },
            status=status.HTTP_201_CREATED,
        )


@extend_schema(tags=["Auth"])
class LoginView(TokenObtainPairView):
    throttle_classes = [ClientIPScopedRateThrottle]
    throttle_scope = "login"
    serializer_class = CustomTokenObtainPairSerializer
    # simplejwt's TokenViewBase stub types both of these as the empty tuple
    # `()`; overriding them to open up login itself is the standard pattern.
    permission_classes = [permissions.AllowAny]  # type: ignore[assignment]
    authentication_classes: list = []  # type: ignore[assignment]


@extend_schema(tags=["Auth"])
class ThrottledTokenRefreshView(TokenRefreshView):
    # Not a docstring: drf-spectacular would publish it as the endpoint
    # description. Every session refresh lands here, so it gets its own
    # generous bucket instead of the global anonymous 60/hour one.
    throttle_classes = [ClientIPScopedRateThrottle]
    throttle_scope = "token_refresh"


@extend_schema(tags=["Auth"])
class ThrottledTokenVerifyView(TokenVerifyView):
    throttle_classes = [ClientIPScopedRateThrottle]
    throttle_scope = "token_refresh"


@extend_schema(tags=["Users"])
class UserMeView(generics.RetrieveUpdateAPIView):
    """The caller's own profile: read and edit, never delete.

    There is deliberately no DELETE here. The welcome token grant and the free
    plan are keyed on the account, and erasing the account freed its e-mail
    address, so delete-then-register-again meant a fresh grant every time.
    A student who wants an account removed asks support; an operator can erase
    one with ``delete_user_account`` (see its note about what that frees).
    """

    serializer_class = UserSerializer
    permission_classes = [permissions.IsAuthenticated]
    http_method_names = ["get", "patch", "head", "options"]

    def get_object(self):
        return self.request.user


@extend_schema(tags=["Auth"], request=LogoutSerializer, responses={204: None, 400: OpenApiTypes.OBJECT})
class LogoutView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request):
        serializer = LogoutSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            RefreshToken(serializer.validated_data["refresh"]).blacklist()
        except TokenError:
            return Response({"detail": "Refresh token is invalid."}, status=status.HTTP_400_BAD_REQUEST)
        return Response(status=status.HTTP_204_NO_CONTENT)


@extend_schema(tags=["Auth"], request=ChangePasswordSerializer, responses={200: MESSAGE_RESPONSE})
class ChangePasswordView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request):
        serializer = ChangePasswordSerializer(data=request.data, context={"request": request})
        serializer.is_valid(raise_exception=True)
        with transaction.atomic():
            request.user.set_password(serializer.validated_data["new_password"])
            request.user.save(update_fields=["password", "updated_at"])
            # Sign out every other session. A client may send its own refresh
            # token (optional) to stay signed in on this device; without it
            # every refresh token is revoked and this device re-authenticates
            # once its short-lived access token expires.
            revoke_user_sessions(request.user, keep_refresh=serializer.validated_data.get("refresh"))
        _enqueue_courtesy(send_security_notice, request.user.email, PASSWORD_CHANGED, kind="security_notice")
        return Response({"message": "Password changed successfully."})


@extend_schema(tags=["Auth"], request=PasswordResetRequestSerializer, responses={200: MESSAGE_RESPONSE})
class PasswordResetRequestView(APIView):
    permission_classes = [permissions.AllowAny]
    authentication_classes = []
    throttle_classes = [ClientIPScopedRateThrottle]
    throttle_scope = "password_reset"

    def post(self, request):
        serializer = PasswordResetRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = User.objects.filter(email__iexact=serializer.validated_data["email"], is_active=True).first()
        if user:
            uid = urlsafe_base64_encode(force_bytes(user.pk))
            token = default_token_generator.make_token(user)
            reset_url = f"{settings.FRONTEND_PASSWORD_RESET_URL}?uid={uid}&token={token}"
            try:
                send_password_reset_email.delay(user.email, reset_url)
            except Exception:  # noqa: BLE001 -- broker outage must not become an account-existence oracle
                # Enqueue only happens for existing accounts, so letting a
                # broker failure surface as a 500 would reveal which emails
                # have an account. Log it and answer exactly as for an
                # unknown address.
                logger.exception("password_reset_enqueue_failed", extra={"user_id": user.pk})
        return Response({"message": "If the account exists, reset instructions have been sent."})


@extend_schema(
    tags=["Auth"],
    request=VerifyEmailOTPSerializer,
    responses={200: VerifiedEmailOTPResponseSerializer, 400: OpenApiTypes.OBJECT},
    description="Verifies a registration OTP code and, on success, logs the user in "
    "(same response shape as /auth/login/): {access, refresh, user}.",
)
class VerifyEmailOTPView(APIView):
    permission_classes = [permissions.AllowAny]
    authentication_classes = []
    throttle_classes = [ClientIPScopedRateThrottle]
    throttle_scope = "email_otp_verify"

    def post(self, request):
        serializer = VerifyEmailOTPSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        email = serializer.validated_data['email']
        code = serializer.validated_data["code"]

        try:
            user = verify_pending_registration(email, code)
        except RegistrationValidationError as error:
            # A narrow compatibility bridge for rows created by the historical
            # pre-verification User flow. New registration never reaches it.
            if error.domain_code != 'pending_registration_missing':
                raise
            legacy_user = User.objects.filter(
                email__iexact=email,
                is_active=True,
                is_verified=False,
            ).first()
            if legacy_user is None:
                raise
            result = verify_email_otp(legacy_user, code)
            if result != 'ok':
                raise RegistrationValidationError(
                    {'code': ['The OTP is invalid or no longer valid.']},
                    code=f'otp_{result}',
                ) from error
            user = User.objects.get(pk=legacy_user.pk)

        _enqueue_courtesy(send_welcome_email, user.email, user.full_name, kind="welcome_email")
        token = CustomTokenObtainPairSerializer.get_token(user)
        return Response(
            {
                "refresh": str(token),
                "access": str(token.access_token),
                "user": UserSerializer(user).data,
            }
        )


@extend_schema(
    tags=["Auth"],
    request=ResendEmailOTPSerializer,
    responses={200: ResendEmailOTPResponseSerializer, 400: OpenApiTypes.OBJECT},
)
class ResendEmailOTPView(APIView):
    permission_classes = [permissions.AllowAny]
    authentication_classes = []
    throttle_classes = [ClientIPScopedRateThrottle]
    throttle_scope = "email_otp_resend"

    def post(self, request):
        serializer = ResendEmailOTPSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        email = serializer.validated_data['email']
        # Deliberately silent for a nonexistent/already-verified account (same
        # non-disclosure pattern as PasswordResetRequestView below). A genuine
        # pending registration gets its own row-locking resend policy.
        dispatch = resend_pending_registration(email)
        if dispatch is not None:
            _enqueue_pending_otp(dispatch)
            return Response(
                {
                    'message': 'If registration is pending, a new code has been sent.',
                    'expires_in': dispatch.expires_in_seconds,
                    'resend_after_seconds': dispatch.resend_after_seconds,
                }
            )
        else:
            # Legacy rows are retained only to finish registrations started
            # before PendingRegistration shipped. They never service new signups.
            user = (
                User.objects.filter(email__iexact=email, is_active=True, is_verified=False).first()
                if settings.REGISTRATION_OTP_CHANNEL == "email" else None
            )
            if user is None:
                return Response(
                    {
                        'message': 'If registration is pending, a new code has been sent.',
                        'expires_in': 0,
                        'resend_after_seconds': 0,
                    }
                )
            remaining = resend_cooldown_remaining_seconds(user)
            if remaining > 0:
                raise RegistrationValidationError(
                    {'retry_after_seconds': [str(remaining)]},
                    code='otp_resend_cooldown',
                )
            code = issue_email_otp(user)
            _enqueue_otp(user.email, code)
            return Response(
                {
                    'message': 'If registration is pending, a new code has been sent.',
                    'expires_in': 600,
                    'resend_after_seconds': 60,
                }
            )


@extend_schema(
    tags=["Auth"],
    request=PasswordResetConfirmSerializer,
    responses={200: MESSAGE_RESPONSE, 400: OpenApiTypes.OBJECT},
)
class PasswordResetConfirmView(APIView):
    permission_classes = [permissions.AllowAny]
    authentication_classes = []
    throttle_classes = [ClientIPScopedRateThrottle]
    throttle_scope = "password_reset"

    def post(self, request):
        serializer = PasswordResetConfirmSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            user_id = force_str(urlsafe_base64_decode(serializer.validated_data["uid"]))
            user = User.objects.get(pk=user_id, is_active=True)
        except (ValueError, TypeError, OverflowError, User.DoesNotExist):
            return Response({"detail": "Invalid reset link."}, status=status.HTTP_400_BAD_REQUEST)
        if not default_token_generator.check_token(user, serializer.validated_data["token"]):
            return Response({"detail": "Invalid or expired reset token."}, status=status.HTTP_400_BAD_REQUEST)
        from django.contrib.auth.password_validation import validate_password

        try:
            validate_password(serializer.validated_data["new_password"], user)
        except DjangoValidationError as exc:
            return Response({"new_password": list(exc.messages)}, status=status.HTTP_400_BAD_REQUEST)
        with transaction.atomic():
            user.set_password(serializer.validated_data["new_password"])
            user.save(update_fields=["password", "updated_at"])
            # A reset implies the old credential may be compromised: revoke
            # every outstanding refresh token for this user.
            revoke_user_sessions(user)
        _enqueue_courtesy(send_security_notice, user.email, PASSWORD_RESET_COMPLETED, kind="security_notice")
        return Response({"message": "Password reset successfully."})
