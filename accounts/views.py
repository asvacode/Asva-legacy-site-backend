from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from uuid import uuid4
from django.db import IntegrityError

from rest_framework import permissions, status
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework_simplejwt.views import TokenObtainPairView
from rest_framework_simplejwt.tokens import RefreshToken

from .models import ExistingMember, UserProfile
from .serializers import (
    EmailOrUsernameTokenSerializer,
    ExistingMemberActivationSerializer,
    ReferenceSerializer,
    RegisterSerializer,
)
from .utils import generate_reference_code, normalize_phone_number

from payments.models import Payment
import logging

User = get_user_model()
ACTIVATION_RESPONSE = {
    "detail": (
        "If the membership matches our records, the account has been activated "
        "and can be used to log in."
    )
}
logger = logging.getLogger(__name__)

class AuthApiRootView(APIView):
    permission_classes = [permissions.AllowAny]

    def get(self, request, *args, **kwargs):
        return Response(
            {
                "detail": "ASVA auth API",
                "endpoints": {
                    "register": {"method": "POST", "url": "/api/auth/register"},
                    "activate_existing_member": {
                        "method": "POST",
                        "url": "/api/auth/activate-existing-member",
                    },
                    "login": {"method": "POST", "url": "/api/auth/login"},
                    "logout": {"method": "POST", "url": "/api/auth/logout"},
                    "token_refresh": {"method": "POST", "url": "/api/auth/token/refresh"},
                },
            }
        )


class RegisterView(APIView):
    permission_classes = [permissions.AllowAny]

    def post(self, request, *args, **kwargs):
        serializer = RegisterSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = serializer.save()
        profile = user.profile
        return Response(
            {
                "id": user.id,
                "username": user.username,
                "email": user.email,
                "reference_code": profile.reference_code,
            },
            status=status.HTTP_201_CREATED,
        )

class ExistingMemberActivationView(APIView):
    permission_classes = [permissions.AllowAny]

    def post(self, request, *args, **kwargs):
        serializer = ExistingMemberActivationSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        normalized_phone = serializer.validated_data["phone_number"]
        email = serializer.validated_data["email"]
        password = serializer.validated_data["password"]
        name = serializer.validated_data['name']
        username = serializer.validated_data["username"]

        try:
            with transaction.atomic():
                member = (
                    ExistingMember.objects.select_for_update()
                    .filter(phone_number=normalized_phone)
                    .first()
                )
                if member is None:
                    return Response(
                        {"detail": "You are not an existing member."},
                        status=status.HTTP_404_NOT_FOUND,
                    )

                if member.user is not None:
                    user = User.objects.select_for_update().filter(existing_member_record=member).first()
                    profile = (
                        UserProfile.objects.select_for_update()
                        .filter(user=user)
                        .first()
                    )
                    if profile is None:
                        logger.warning(
                            "Missing UserProfile for existing member user_id=%s",
                            user.pk,
                        )
                else:
                    profile = (
                        UserProfile.objects.select_for_update()
                        .filter(phone_number=normalized_phone)
                        .first()
                    )
                    user = (
                        profile.user
                        if profile is not None
                        else User(username=username)
                    )

                if profile is not None and (profile.is_active or user.is_active):
                    return Response(ACTIVATION_RESPONSE, status=status.HTTP_200_OK)

                email_taken = User.objects.filter(email__iexact=email)
                username_taken = User.objects.filter(username__iexact=username)
                if user.pk is not None:
                    email_taken = email_taken.exclude(pk=user.pk)
                    username_taken = username_taken.exclude(pk=user.pk)

                if email_taken.exists():
                    return Response(
                        {"email": ["A user with this email already exists."]},
                        status=status.HTTP_400_BAD_REQUEST,
                    )
                if username_taken.exists():
                    return Response(
                        {"username": ["A user with this username already exists."]},
                        status=status.HTTP_400_BAD_REQUEST,
                    )

                try:
                    validate_password(password, user=user)
                except DjangoValidationError as exc:
                    return Response(
                        {"password": list(exc.messages)},
                        status=status.HTTP_400_BAD_REQUEST,
                    )

                user.email = email
                user.first_name = name
                user.username = username
                user.set_password(password)
                user.is_active = True
                user.save()

                if profile is None:
                    profile = UserProfile.objects.create(
                        user=user,
                        reference_code=generate_reference_code(),
                        phone_number=normalized_phone,
                        is_active=True,
                    )
                elif not profile.is_active:
                    profile.is_active = True
                    profile.save(update_fields=["is_active"])

                if member.user_id != user.pk:
                    member.user = user
                    member.save(update_fields=["user"])

        except IntegrityError:
            return Response(
                {"detail": "A user with this email or username already exists."},
                status=status.HTTP_409_CONFLICT,
            )

        return Response(ACTIVATION_RESPONSE, status=status.HTTP_200_OK)

class ProfileView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, *args, **kwargs):
        profile = UserProfile.objects.get(user=request.user)
        serializer = ReferenceSerializer({"reference_code": profile.reference_code, "is_active": profile.is_active, "phone_number": profile.phone_number})
        return Response(serializer.data)


class EmailOrUsernameTokenView(TokenObtainPairView):
    serializer_class = EmailOrUsernameTokenSerializer


class LogoutView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, *args, **kwargs):
        refresh_token = request.data.get("refresh")
        if not refresh_token:
            return Response(
                {"detail": "Refresh token required."},
                status=status.HTTP_400_BAD_REQUEST
            )
        try:
            token = RefreshToken(refresh_token)
            token.blacklist()
        except Exception:
            return Response(
                {"detail": "Invalid or expired token."},
                status=status.HTTP_400_BAD_REQUEST
            )

        return Response(
            {"detail": "Logged out successfully."},
            status=status.HTTP_205_RESET_CONTENT
        )