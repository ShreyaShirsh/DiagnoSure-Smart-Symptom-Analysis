"""Tests for DiagnoSure. Run with:  python manage.py test api

The engine tests use the TF-IDF backend so they are fast and do not need the
sentence-transformers download. No test calls a real LLM API.
"""
import os

os.environ["DIAGNOSURE_FORCE_TFIDF"] = "1"

from unittest import mock, skipUnless

from django.test import TestCase

from .auth import issue_token
from .engine import llm_explainer
from .engine import rag_engine
from .engine.rag_engine import get_engine
from .models import AppUser, FamilyMember, Report


def _installed(module):
    try:
        __import__(module)
        return True
    except ImportError:
        return False


class EngineTests(TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.engine = get_engine()

    def top(self, text, **kw):
        return self.engine.diagnose(text, top_k=3, **kw)

    def test_paraphrased_symptoms_find_the_right_condition(self):
        cases = {
            "pain behind my eyes with a rash and high fever": "Dengue Fever",
            "burning when I pee and I need to go all the time": "Urinary Tract Infection (UTI)",
            "runny nose, sneezing and a mild sore throat": "Common Cold",
            "heartburn after meals and sour taste in my mouth": "Acid Reflux (GERD)",
        }
        for text, disease in cases.items():
            with self.subTest(text=text):
                self.assertEqual(self.top(text)[0]["disease"], disease)

    def test_results_are_sorted_by_the_hybrid_score(self):
        results = self.top("high fever, severe headache, pain behind the eyes, joint pain, rash")
        blended = [rag_engine._W_SEMANTIC * r["semantic_similarity"] + rag_engine._W_OVERLAP * r["symptom_overlap"]
                   for r in results]
        self.assertEqual(blended, sorted(blended, reverse=True))
        self.assertAlmostEqual(sum(r["score"] for r in results), 100, delta=0.5)

    def test_matched_symptoms_only_list_what_was_described(self):
        dengue = self.top("pain behind my eyes with a rash and high fever")[0]
        self.assertIn("pain behind eyes", dengue["matched_symptoms"])
        self.assertIn("skin rash", dengue["matched_symptoms"])
        # 'pain' alone must not count as 'joint pain' or 'muscle pain'
        self.assertNotIn("joint pain", dengue["matched_symptoms"])
        self.assertNotIn("muscle pain", dengue["matched_symptoms"])

    def test_everyday_wording_finds_diabetes(self):
        top = self.top("I pee a lot, always thirsty, blurry vision")[0]
        self.assertEqual(top["disease"], "Type 2 Diabetes")
        self.assertIn("frequent urination", top["matched_symptoms"])

    def test_need_to_go_all_the_time_is_frequent_urination(self):
        top = self.top("burning when I pee and I need to go all the time")[0]
        self.assertEqual(top["disease"], "Urinary Tract Infection (UTI)")
        self.assertIn("frequent urination", top["matched_symptoms"])
        # "burning when I pee" alone is not frequent urination
        alone = self.top("burning when I pee")[0]
        self.assertNotIn("frequent urination", alone["matched_symptoms"])

    def test_group_specific_conditions_need_the_group_mentioned(self):
        names = lambda text: [r["disease"] for r in self.top(text)]
        self.assertNotIn("Gestational Diabetes", names("I pee a lot, always thirsty, blurry vision"))
        self.assertEqual(names("I am pregnant, always thirsty and pee a lot")[0], "Gestational Diabetes")
        self.assertNotIn("Appendicitis in Children", names("severe pain in lower right abdomen, fever, vomiting"))
        self.assertEqual(names("my child has stomach pain moving to the lower right, vomiting and fever")[0],
                         "Appendicitis in Children")

    def test_one_shared_word_is_not_a_match(self):
        # Blood in urine is also a core kidney-stone symptom, so UTI only has
        # to be among the top 3 here; what matters is which symptoms it matched.
        results = self.top("burning when I pee and there is blood in my urine")
        uti = next(r for r in results if r["disease"] == "Urinary Tract Infection (UTI)")
        self.assertIn("burning urination", uti["matched_symptoms"])
        self.assertNotIn("cloudy urine", uti["matched_symptoms"])
        self.assertIn("blood in urine", uti["red_flags_detected"])

    def test_everyday_word_forms_still_match(self):
        covid = self.top("lost my sense of taste and smell")[0]
        self.assertEqual(covid["disease"], "COVID-19")
        self.assertIn("loss of taste", covid["matched_symptoms"])
        asthma = self.top("short of breath and wheezing")
        self.assertIn("shortness of breath", next(r for r in asthma if r["disease"] == "Asthma")["matched_symptoms"])

    def test_risk_rises_with_severity_and_duration(self):
        q = "runny nose sneezing sore throat"
        risk = lambda **kw: self.engine.diagnose(q, top_k=1, **kw)[0]["risk"]
        self.assertEqual(risk(), "Low")
        self.assertEqual(risk(severity="severe"), "Moderate")
        self.assertEqual(risk(duration="more-2weeks"), "Moderate")
        self.assertEqual(risk(severity="severe", duration="1-2weeks"), "High")

    def test_red_flag_forces_high_risk(self):
        dengue = self.top("high fever, pain behind the eyes, rash, my gums are bleeding", severity="mild")[0]
        self.assertEqual(dengue["disease"], "Dengue Fever")
        self.assertIn("bleeding gums", dengue["red_flags_detected"])
        self.assertEqual(dengue["risk"], "High")

    def test_red_flags_need_every_key_word(self):
        for r in self.top("urine is dark yellow"):
            self.assertEqual(r["red_flags_detected"], [])

    def test_empty_input_returns_nothing(self):
        self.assertEqual(self.engine.diagnose("   "), [])


@skipUnless(_installed("langchain_core"), "langchain-core not installed")
class LLMLayerTests(TestCase):
    ARGS = ("fever, rash", "Dengue Fever", "A mosquito-borne viral infection.", ["Rest", "Hydrate"])

    def fake(self, reply):
        from langchain_core.language_models.fake_chat_models import FakeListChatModel
        return FakeListChatModel(responses=[reply])

    def test_off_by_default(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("DIAGNOSURE_USE_LLM", None)
            self.assertIsNone(llm_explainer.generate_explanation(*self.ARGS))

    @mock.patch.dict(os.environ, {"DIAGNOSURE_USE_LLM": "1"})
    def test_uses_model_reply(self):
        with mock.patch.object(llm_explainer, "_build_llm", return_value=self.fake("Dengue fits. See a doctor soon.")):
            self.assertEqual(llm_explainer.generate_explanation(*self.ARGS), "Dengue fits. See a doctor soon.")

    @mock.patch.dict(os.environ, {"DIAGNOSURE_USE_LLM": "1"})
    def test_adds_doctor_advice_if_missing(self):
        with mock.patch.object(llm_explainer, "_build_llm", return_value=self.fake("Dengue fits your symptoms.")):
            text = llm_explainer.generate_explanation(*self.ARGS)
        self.assertTrue(text.endswith(llm_explainer.DOCTOR_ADVICE))

    @mock.patch.dict(os.environ, {"DIAGNOSURE_USE_LLM": "1"})
    def test_falls_back_when_the_model_fails(self):
        with mock.patch.object(llm_explainer, "_build_llm", return_value=self.fake("x")), \
                mock.patch("langchain_core.language_models.fake_chat_models.FakeListChatModel._call",
                           side_effect=RuntimeError("model retired")), \
                self.assertLogs("api.engine.llm_explainer", level="WARNING"):
            self.assertIsNone(llm_explainer.generate_explanation(*self.ARGS))

    @skipUnless(_installed("langchain_anthropic"), "langchain-anthropic not installed")
    @mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "sk-test-not-real"})
    def test_claude_branch_uses_a_current_model_without_temperature(self):
        os.environ.pop("OPENAI_API_KEY", None)
        os.environ.pop("DIAGNOSURE_LLM_MODEL", None)
        llm = llm_explainer._build_llm()
        self.assertEqual(llm.model, llm_explainer.DEFAULT_ANTHROPIC_MODEL)
        self.assertNotIn("temperature", llm._get_request_payload([("human", "hi")]))


class APITests(TestCase):
    def setUp(self):
        self.alice = self.make_user("Alice", "alice@example.test")
        self.bob = self.make_user("Bob", "bob@example.test")

    def make_user(self, name, email):
        user = AppUser(name=name, email=email)
        user.set_password("pw-123456")
        user.save()
        return user

    def auth(self, user):
        return {"HTTP_AUTHORIZATION": "Bearer " + issue_token(user)}

    def post(self, url, data, **headers):
        return self.client.post(url, data, content_type="application/json", **headers)

    def test_change_password(self):
        old_headers = self.auth(self.alice)
        url = "/api/password/"
        self.assertEqual(self.post(url, {"current_password": "pw-123456", "new_password": "new-pass-99"}).status_code, 401)
        r = self.post(url, {"current_password": "wrong", "new_password": "new-pass-99"}, **old_headers)
        self.assertEqual(r.status_code, 400)
        self.assertIn("incorrect", r.json()["error"])
        self.assertEqual(self.post(url, {"current_password": "pw-123456", "new_password": "short"}, **old_headers).status_code, 400)
        self.assertEqual(self.post(url, {"current_password": "pw-123456", "new_password": "pw-123456"}, **old_headers).status_code, 400)

        r = self.post(url, {"current_password": "pw-123456", "new_password": "new-pass-99"}, **old_headers)
        self.assertEqual(r.status_code, 200)
        new_token = r.json()["token"]
        # Old password no longer logs in, the new one does.
        self.assertEqual(self.post("/api/login/", {"email": "alice@example.test", "password": "pw-123456"}).status_code, 401)
        self.assertEqual(self.post("/api/login/", {"email": "alice@example.test", "password": "new-pass-99"}).status_code, 200)
        # Tokens issued before the change are signed out; the new token works.
        self.assertEqual(self.client.get(f"/api/reports/{self.alice.id}/", **old_headers).status_code, 401)
        self.assertEqual(self.client.get(f"/api/reports/{self.alice.id}/", HTTP_AUTHORIZATION="Bearer " + new_token).status_code, 200)
        # Bob is unaffected.
        self.assertEqual(self.client.get(f"/api/reports/{self.bob.id}/", **self.auth(self.bob)).status_code, 200)

    def test_register_and_login_returns_a_token(self):
        r = self.post("/api/user/", {"name": "Cara", "email": "cara@example.test", "password": "pw-123456"})
        self.assertEqual(r.status_code, 201)
        self.assertNotIn("password", r.json())
        r = self.post("/api/login/", {"email": "CARA@example.test", "password": "pw-123456"})
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json()["token"])
        self.assertEqual(self.post("/api/login/", {"email": "cara@example.test", "password": "nope"}).status_code, 401)

    def test_email_case_does_not_matter(self):
        # Registered with a capital letter (as phone keyboards do), logs in lowercase.
        r = self.post("/api/user/", {"name": "Dev", "email": " Dev@Example.test", "password": "pw-123456"})
        self.assertEqual(r.status_code, 201)
        self.assertEqual(r.json()["email"], "dev@example.test")
        self.assertEqual(self.post("/api/login/", {"email": "dev@example.test", "password": "pw-123456"}).status_code, 200)
        # The same address in another case is not a second account.
        r = self.post("/api/user/", {"name": "Dev", "email": "DEV@example.test", "password": "pw-123456"})
        self.assertEqual(r.status_code, 400)

    def test_old_mixed_case_account_can_still_log_in(self):
        user = AppUser(name="Old", email="Old.User@Example.test")
        user.set_password("pw-123456")
        user.save()
        self.assertEqual(self.post("/api/login/", {"email": "old.user@example.test", "password": "pw-123456"}).status_code, 200)

    def test_reports_need_a_token_and_only_show_your_own(self):
        url = f"/api/reports/{self.alice.id}/"
        self.assertEqual(self.client.get(url).status_code, 401)
        self.assertEqual(self.client.get(url, HTTP_AUTHORIZATION="Bearer forged").status_code, 401)
        self.assertEqual(self.client.get(url, **self.auth(self.bob)).status_code, 403)
        self.assertEqual(self.client.get(url, **self.auth(self.alice)).status_code, 200)

    def test_expired_token_is_rejected(self):
        with mock.patch("api.auth.TOKEN_MAX_AGE", -1):
            r = self.client.get(f"/api/reports/{self.alice.id}/", **self.auth(self.alice))
        self.assertEqual(r.status_code, 401)

    def test_analyze_saves_only_for_the_logged_in_user(self):
        body = {"symptoms": "runny nose sneezing", "patient_name": "Mum"}
        self.assertEqual(self.post("/api/analyze/", body).status_code, 200)
        self.assertEqual(Report.objects.count(), 0)  # anonymous: not saved

        r = self.post("/api/analyze/", dict(body, user_id=self.alice.id), **self.auth(self.alice))
        self.assertEqual(r.status_code, 200)
        report = Report.objects.get()
        self.assertEqual((report.user, report.patient_name), (self.alice, "Mum"))
        history = self.client.get(f"/api/reports/{self.alice.id}/", **self.auth(self.alice)).json()
        self.assertEqual(history[0]["patient_name"], "Mum")

        r = self.post("/api/analyze/", dict(body, user_id=self.alice.id), **self.auth(self.bob))
        self.assertEqual(r.status_code, 403)  # cannot save into someone else's history
        self.assertEqual(self.post("/api/analyze/", dict(body, user_id=self.alice.id)).status_code, 401)

    def test_analyze_returns_risk_and_red_flags(self):
        r = self.post("/api/analyze/", {"symptoms": "high fever, pain behind the eyes, rash, bleeding gums"})
        top = r.json()[0]
        self.assertEqual(top["risk"], "High")
        self.assertIn("bleeding gums", top["red_flags_detected"])
        self.assertEqual(self.post("/api/analyze/", {"symptoms": ""}).status_code, 400)

    def test_family_members_are_private(self):
        self.assertEqual(self.client.get("/api/family/").status_code, 401)
        r = self.post("/api/family/", {"user": self.alice.id, "name": "Mom", "relation": "Mother", "age": 50},
                      **self.auth(self.alice))
        self.assertEqual(r.status_code, 201)
        member_id = r.json()["id"]
        self.assertEqual(len(self.client.get(f"/api/family/?user_id={self.alice.id}", **self.auth(self.alice)).json()), 1)
        self.assertEqual(self.client.get(f"/api/family/?user_id={self.alice.id}", **self.auth(self.bob)).status_code, 403)
        self.assertEqual(self.client.get("/api/family/", **self.auth(self.bob)).json(), [])
        # Bob cannot add to or delete from Alice's family
        self.assertEqual(self.post("/api/family/", {"user": self.alice.id, "name": "X", "relation": "Y", "age": 1},
                                   **self.auth(self.bob)).status_code, 403)
        r = self.client.delete("/api/family/", {"member_id": member_id}, content_type="application/json", **self.auth(self.bob))
        self.assertEqual(r.status_code, 404)
        self.assertTrue(FamilyMember.objects.filter(id=member_id).exists())
        r = self.client.delete("/api/family/", {"member_id": member_id}, content_type="application/json", **self.auth(self.alice))
        self.assertEqual(r.status_code, 200)

    def test_llm_text_replaces_only_the_top_description(self):
        with mock.patch("api.views.generate_explanation", return_value="LLM text. Please see a doctor."):
            results = self.post("/api/analyze/", {"symptoms": "runny nose sneezing sore throat"}).json()
        self.assertEqual(results[0]["description"], "LLM text. Please see a doctor.")
        self.assertNotEqual(results[1]["description"], "LLM text. Please see a doctor.")

    def test_frontend_pages_are_served(self):
        for page in ("/", "/login.html", "/history.html", "/account.html", "/common.js", "/theme.js", "/theme.css"):
            with self.subTest(page=page):
                self.assertEqual(self.client.get(page).status_code, 200)
