"""Signed login tokens for DiagnoSure.

Login returns a token signed with the project's SECRET_KEY (Django's signing
module, HMAC-SHA256). The frontend sends it back as
``Authorization: Bearer <token>`` and the API uses it to decide whose data a
request may read or change. Tokens expire after TOKEN_MAX_AGE seconds.
"""
from django.core import signing

from .models import AppUser

TOKEN_SALT = "diagnosure.auth.token"
TOKEN_MAX_AGE = 7 * 24 * 60 * 60  # 7 days


def issue_token(user):
    return signing.dumps({"uid": user.id}, salt=TOKEN_SALT)


def user_from_request(request):
    """Return the AppUser named by a valid bearer token, or None."""
    header = request.headers.get("Authorization", "")
    if not header.startswith("Bearer "):
        return None
    try:
        data = signing.loads(header[len("Bearer "):].strip(), salt=TOKEN_SALT, max_age=TOKEN_MAX_AGE)
    except signing.BadSignature:  # also covers SignatureExpired
        return None
    return AppUser.objects.filter(id=data.get("uid")).first()
