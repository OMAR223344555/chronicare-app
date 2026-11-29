from rest_framework import serializers

from .models import User


class UserSerializer(serializers.ModelSerializer):
    class Meta:
        model = User
        fields = [
            "id", "username", "email", "full_name", "role", "status",
            "specialty", "license_number", "date_joined", "must_change_password",
        ]
        read_only_fields = ["id", "role", "status", "date_joined", "must_change_password"]


class RegisterSerializer(serializers.ModelSerializer):
    """Public self-registration: patients only.

    There is no role choice. Any role, specialty or license sent by a client
    is ignored, so nobody can sign up as a doctor or admin. Doctors are
    created by an administrator (see CreateDoctorSerializer).
    """

    # Declared explicitly so the model's auto unique-validator does not fire
    # first; validate() below returns the clearer "already registered" error.
    email = serializers.EmailField()
    password = serializers.CharField(write_only=True, min_length=8)

    class Meta:
        model = User
        fields = ["email", "full_name", "password"]

    def validate(self, attrs):
        email = (attrs.get("email") or "").strip().lower()
        attrs["email"] = email
        if User.objects.filter(email__iexact=email).exists():
            # One email belongs to exactly one account, whichever path
            # created it first.
            raise serializers.ValidationError(
                {"email": "This email is already registered. Sign in instead, "
                          "or use a different email address."}
            )
        return attrs

    def create(self, validated_data):
        password = validated_data.pop("password")
        user = User(
            username=validated_data["email"],  # email doubles as the username
            role=User.Role.PATIENT,
            status=User.Status.ACTIVE,
            **validated_data,
        )
        user.set_password(password)
        user.save()
        return user


class CreateDoctorSerializer(serializers.ModelSerializer):
    """Admin-only: create a doctor account with a temporary password."""

    email = serializers.EmailField()
    password = serializers.CharField(write_only=True, min_length=8)
    full_name = serializers.CharField(max_length=150)
    specialty = serializers.CharField(max_length=120)
    license_number = serializers.CharField(max_length=60)

    class Meta:
        model = User
        fields = ["email", "full_name", "password", "specialty", "license_number"]

    def validate(self, attrs):
        email = (attrs.get("email") or "").strip().lower()
        attrs["email"] = email
        existing = User.objects.filter(email__iexact=email).first()
        if existing is not None:
            raise serializers.ValidationError(
                {"email": "This email is already registered as a " + existing.role +
                          ". Each account needs its own email address."}
            )
        return attrs

    def create(self, validated_data):
        password = validated_data.pop("password")
        user = User(
            username=validated_data["email"],
            role=User.Role.DOCTOR,
            status=User.Status.ACTIVE,  # created by an admin = already approved
            must_change_password=True,
            **validated_data,
        )
        user.set_password(password)
        user.save()
        return user


class ChangePasswordSerializer(serializers.Serializer):
    current_password = serializers.CharField()
    new_password = serializers.CharField(min_length=8)


class LoginSerializer(serializers.Serializer):
    email = serializers.EmailField()
    password = serializers.CharField()
