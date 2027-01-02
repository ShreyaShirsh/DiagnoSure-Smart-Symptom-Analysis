"""API views for DiagnoSure.

Endpoint map (matches the frontend fetch calls):
  POST   /api/user/                 register a user
  POST   /api/login/                authenticate, return public user data + token
  POST   /api/password/             change password, return a new token          [token]
  POST   /api/analyze/              run the disease-determination engine
  GET    /api/reports/<user_id>/    list a user's saved reports (history/diet)   [token]
  GET    /api/family/?user_id=..    list family members                          [token]
  POST   /api/family/               add a family member                          [token]
  DELETE /api/family/               remove a family member                       [token]

[token] = needs ``Authorization: Bearer <token>`` from /api/login/, and only
the token's own user can be read or changed. /api/analyze/ works without a
token (anonymous assessment) but only saves a report for a logged-in user.
"""
from rest_framework.decorators import api_view
from rest_framework.response import Response
from rest_framework import status

from .models import AppUser, FamilyMember, Report
from .serializers import (
    AppUserSerializer, PublicUserSerializer,
    FamilyMemberSerializer, ReportSerializer,
)
from .engine.rag_engine import get_engine
from .engine.llm_explainer import generate_explanation
from .auth import issue_token, user_from_request


def _unauthorized():
    return Response({"error": "Please log in again."}, status=status.HTTP_401_UNAUTHORIZED)


def _forbidden():
    return Response({"error": "You can only access your own data."}, status=status.HTTP_403_FORBIDDEN)


def _same_user(user, user_id):
    try:
        return int(user_id) == user.id
    except (TypeError, ValueError):
        return False


# ---------------------------------------------------------------------------
# Auth
# ---------------------------------------------------------------------------
@api_view(["POST"])
def register_user(request):
    serializer = AppUserSerializer(data=request.data)
    if serializer.is_valid():
        serializer.save()
        return Response(serializer.data, status=status.HTTP_201_CREATED)
    return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)


@api_view(["POST"])
def login_user(request):
    email = (request.data.get("email") or "").strip().lower()
    password = request.data.get("password") or ""
    # Case-insensitive, so accounts registered with capital letters still work.
    user = AppUser.objects.filter(email__iexact=email).first()
    if user is None:
        return Response({"error": "Invalid email or password."},
                        status=status.HTTP_401_UNAUTHORIZED)
    if not user.check_password(password):
        return Response({"error": "Invalid email or password."},
                        status=status.HTTP_401_UNAUTHORIZED)
    return Response({"user": PublicUserSerializer(user).data, "token": issue_token(user)})


MIN_PASSWORD_LENGTH = 8


@api_view(["POST"])
def change_password(request):
    """Change the logged-in user's password.

    Needs the current password. Returns a fresh token; tokens issued before
    the change stop working, which signs out other sessions.
    """
    user = user_from_request(request)
    if user is None:
        return _unauthorized()
    current = request.data.get("current_password") or ""
    new = request.data.get("new_password") or ""
    if not user.check_password(current):
        return Response({"error": "Current password is incorrect."},
                        status=status.HTTP_400_BAD_REQUEST)
    if len(new) < MIN_PASSWORD_LENGTH:
        return Response({"error": f"New password must be at least {MIN_PASSWORD_LENGTH} characters."},
                        status=status.HTTP_400_BAD_REQUEST)
    if new == current:
        return Response({"error": "New password must be different from the current one."},
                        status=status.HTTP_400_BAD_REQUEST)
    user.set_password(new)
    user.save(update_fields=["password"])
    return Response({"message": "Password updated.", "token": issue_token(user)})


# ---------------------------------------------------------------------------
# Core: disease determination
# ---------------------------------------------------------------------------
@api_view(["POST"])
def analyze(request):
    """Run the RAG engine over the reported symptoms and return ranked results.

    Accepts (all but `symptoms` optional):
      user_id, symptoms (str or list), severity, duration, medical_history,
      patient_name
    A report is saved only when a valid token is sent; a user_id that does not
    belong to the token's user is rejected.
    Returns a JSON array of up to 3 matches sorted by match % (descending);
    element [0] is the primary match.
    """
    data = request.data
    user = user_from_request(request)
    user_id = data.get("user_id")
    if user_id and not user:
        return _unauthorized()
    if user_id and not _same_user(user, user_id):
        return _forbidden()

    symptoms = data.get("symptoms", "")
    if isinstance(symptoms, list):
        symptoms = ", ".join(str(s) for s in symptoms)
    symptoms = (symptoms or "").strip()

    if not symptoms:
        return Response({"error": "No symptoms provided."},
                        status=status.HTTP_400_BAD_REQUEST)

    severity = (data.get("severity") or "").strip().lower() or None
    duration = (data.get("duration") or "").strip() or None
    medical_history = (data.get("medical_history") or "").strip()
    patient_name = (data.get("patient_name") or "").strip()

    engine = get_engine()
    results = engine.diagnose(
        symptoms_text=symptoms,
        severity=severity,
        duration=duration,
        medical_history=medical_history,
        top_k=3,
    )

    if not results:
        return Response([], status=status.HTTP_200_OK)

    # Top 3 suggestions, highest match % first.
    results = sorted(results, key=lambda r: r["score"], reverse=True)[:3]

    # Optional LLM rewrite of the top result's description (RAG generation step).
    top = results[0]
    llm_text = generate_explanation(
        symptoms, top["disease"], top["description"], top["precautions"]
    )
    if llm_text:
        top["description"] = llm_text

    # Persist the primary result so history/diet pages can read it back.
    # Anonymous assessments (no token) are returned but not saved.
    if user:
        Report.objects.create(
            user=user,
            patient_name=patient_name or user.name,
            input_symptoms=symptoms,
            severity=severity or "",
            duration=duration or "",
            medical_history=medical_history,
            disease_name=top["disease"],
            score=top["score"],
            risk=top["risk"],
            description=top["description"],
            diet=top["diet"],
            specialist=top["specialist"],
            precautions=top["precautions"],
            matched_symptoms=top["matched_symptoms"],
        )

    return Response(results, status=status.HTTP_200_OK)


# ---------------------------------------------------------------------------
# Reports (history + diet plan)
# ---------------------------------------------------------------------------
@api_view(["GET"])
def reports(request, user_id):
    user = user_from_request(request)
    if not user:
        return _unauthorized()
    if not _same_user(user, user_id):
        return _forbidden()
    qs = Report.objects.filter(user=user)  # already ordered newest-first
    return Response(ReportSerializer(qs, many=True).data)


# ---------------------------------------------------------------------------
# Family members
# ---------------------------------------------------------------------------
@api_view(["GET", "POST", "DELETE"])
def family(request):
    user = user_from_request(request)
    if not user:
        return _unauthorized()

    if request.method == "GET":
        user_id = request.query_params.get("user_id")
        if user_id and not _same_user(user, user_id):
            return _forbidden()
        qs = FamilyMember.objects.filter(user=user)
        return Response(FamilyMemberSerializer(qs, many=True).data)

    if request.method == "POST":
        if request.data.get("user") and not _same_user(user, request.data.get("user")):
            return _forbidden()
        data = request.data.copy() if hasattr(request.data, "copy") else dict(request.data)
        data["user"] = user.id
        serializer = FamilyMemberSerializer(data=data)
        if serializer.is_valid():
            serializer.save()
            return Response(serializer.data, status=status.HTTP_201_CREATED)
        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

    # DELETE
    member_id = request.data.get("member_id")
    deleted, _ = FamilyMember.objects.filter(id=member_id, user=user).delete()
    if deleted:
        return Response({"status": "deleted"}, status=status.HTTP_200_OK)
    return Response({"error": "Member not found."}, status=status.HTTP_404_NOT_FOUND)
