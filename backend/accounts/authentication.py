from rest_framework.authentication import TokenAuthentication
from rest_framework.exceptions import PermissionDenied

# What an account that still has a temporary password may call.
ALLOWED_SUFFIXES = ("/auth/change-password/", "/auth/me/", "/auth/logout/")


class ForcedChangeTokenAuthentication(TokenAuthentication):
    """Token auth that locks an account with a temporary password.

    Until the doctor sets their own password, every API call except
    change-password, me and logout answers 403 password_change_required.
    """

    def authenticate(self, request):
        result = super().authenticate(request)
        if result is None:
            return None
        user = result[0]
        if getattr(user, "must_change_password", False) and not request.path.endswith(ALLOWED_SUFFIXES):
            raise PermissionDenied({
                "detail": "You must choose a new password before continuing.",
                "code": "password_change_required",
            })
        return result
