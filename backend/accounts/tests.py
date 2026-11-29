"""Auth, roles and admin-approval flow (FR-01, FR-10)."""
from datetime import timedelta

from django.core.files.storage import default_storage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone
from rest_framework import status
from rest_framework.authtoken.models import Token
from rest_framework.test import APITestCase

from .models import User
from auditlog.models import AuditLog
from labs.models import LabResult, LabTestType
from records.models import Category, Condition, MedicalFile
from sharing.models import DoctorNote, Share


def make_user(email, password, role=User.Role.PATIENT, status_=User.Status.ACTIVE, **kw):
    u = User(username=email, email=email, role=role, status=status_, **kw)
    u.set_password(password)
    u.save()
    return u


def auth(client, user):
    token, _ = Token.objects.get_or_create(user=user)
    client.credentials(HTTP_AUTHORIZATION=f"Token {token.key}")


class AuthTests(APITestCase):
    def test_patient_registers_and_gets_token(self):
        r = self.client.post("/api/auth/register/", {
            "email": "p@example.com", "full_name": "Pat One",
            "password": "secret123", "role": "patient",
        }, format="json")
        self.assertEqual(r.status_code, status.HTTP_201_CREATED)
        self.assertIn("token", r.data)
        self.assertEqual(r.data["role"], "patient")
        self.assertEqual(r.data["status"], "active")

    def test_register_ignores_role_and_always_creates_patient(self):
        r = self.client.post("/api/auth/register/", {
            "email": "sneaky@example.com", "full_name": "Sneaky",
            "password": "secret123", "role": "admin",
            "specialty": "Cardiology", "license_number": "EG-1",
        }, format="json")
        self.assertEqual(r.status_code, status.HTTP_201_CREATED)
        u = User.objects.get(email="sneaky@example.com")
        self.assertEqual(u.role, "patient")
        self.assertEqual(u.status, "active")
        self.assertEqual(u.specialty, "")
        self.assertFalse(u.must_change_password)

    def test_admin_creates_doctor_who_must_change_password(self):
        admin = make_user("a@example.com", "secret123", User.Role.ADMIN)
        auth(self.client, admin)
        r = self.client.post("/api/admin/users/create_doctor/", {
            "email": "Doc@Example.com", "full_name": "Doc One",
            "password": "Temp12345", "specialty": "Endocrinology", "license_number": "EG-1",
        }, format="json")
        self.assertEqual(r.status_code, status.HTTP_201_CREATED, r.data)
        self.assertEqual(r.data["role"], "doctor")
        self.assertEqual(r.data["status"], "active")
        self.assertTrue(r.data["must_change_password"])
        self.assertNotIn("password", r.data)

        # doctor logs in with the temporary password: allowed, flagged
        self.client.credentials()
        r = self.client.post("/api/auth/login/", {
            "email": "doc@example.com", "password": "Temp12345"}, format="json")
        self.assertEqual(r.status_code, status.HTTP_200_OK)
        self.assertEqual(r.data["user"]["role"], "doctor")
        self.assertTrue(r.data["user"]["must_change_password"])
        self.client.credentials(HTTP_AUTHORIZATION="Token " + r.data["token"])

        # everything except me / change-password / logout is locked
        r = self.client.get("/api/notifications/")
        self.assertEqual(r.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(r.data["code"], "password_change_required")
        self.assertEqual(self.client.get("/api/auth/me/").status_code, status.HTTP_200_OK)

        # wrong current password and unchanged password are refused
        r = self.client.post("/api/auth/change-password/", {
            "current_password": "nope", "new_password": "Brand-new-1"}, format="json")
        self.assertEqual(r.status_code, status.HTTP_400_BAD_REQUEST)
        r = self.client.post("/api/auth/change-password/", {
            "current_password": "Temp12345", "new_password": "Temp12345"}, format="json")
        self.assertEqual(r.status_code, status.HTTP_400_BAD_REQUEST)
        r = self.client.post("/api/auth/change-password/", {
            "current_password": "Temp12345", "new_password": "short"}, format="json")
        self.assertEqual(r.status_code, status.HTTP_400_BAD_REQUEST)

        r = self.client.post("/api/auth/change-password/", {
            "current_password": "Temp12345", "new_password": "Brand-new-1"}, format="json")
        self.assertEqual(r.status_code, status.HTTP_200_OK, r.data)
        self.assertFalse(r.data["user"]["must_change_password"])
        self.client.credentials(HTTP_AUTHORIZATION="Token " + r.data["token"])
        self.assertEqual(self.client.get("/api/notifications/").status_code, status.HTTP_200_OK)

        # old password is dead, new one works
        self.client.credentials()
        r = self.client.post("/api/auth/login/", {
            "email": "doc@example.com", "password": "Temp12345"}, format="json")
        self.assertEqual(r.status_code, status.HTTP_401_UNAUTHORIZED)
        r = self.client.post("/api/auth/login/", {
            "email": "doc@example.com", "password": "Brand-new-1"}, format="json")
        self.assertEqual(r.status_code, status.HTTP_200_OK)
        self.assertFalse(r.data["user"]["must_change_password"])

    def test_create_doctor_is_admin_only_and_validated(self):
        payload = {"email": "d3@example.com", "full_name": "Doc Three",
                   "password": "Temp12345", "specialty": "Cardiology", "license_number": "L-3"}
        patient = make_user("p@example.com", "secret123")
        auth(self.client, patient)
        r = self.client.post("/api/admin/users/create_doctor/", payload, format="json")
        self.assertEqual(r.status_code, status.HTTP_403_FORBIDDEN)
        self.client.credentials()
        r = self.client.post("/api/admin/users/create_doctor/", payload, format="json")
        self.assertEqual(r.status_code, status.HTTP_401_UNAUTHORIZED)

        admin = make_user("a@example.com", "secret123", User.Role.ADMIN)
        auth(self.client, admin)
        r = self.client.post("/api/admin/users/create_doctor/", dict(payload, license_number=""), format="json")
        self.assertEqual(r.status_code, status.HTTP_400_BAD_REQUEST)
        r = self.client.post("/api/admin/users/create_doctor/", dict(payload, password="short"), format="json")
        self.assertEqual(r.status_code, status.HTTP_400_BAD_REQUEST)
        r = self.client.post("/api/admin/users/create_doctor/", dict(payload, email="P@example.com"), format="json")
        self.assertEqual(r.status_code, status.HTTP_400_BAD_REQUEST)  # email already used
        self.assertFalse(User.objects.filter(email="d3@example.com").exists())

    def test_password_reset_clears_forced_change(self):
        u = make_user("d4@example.com", "Temp12345", User.Role.DOCTOR, must_change_password=True)
        from .models import PasswordResetToken
        t = PasswordResetToken.objects.create(user=u)
        r = self.client.post("/api/auth/password-reset/confirm/", {
            "token": str(t.token), "password": "Another-pass-1"}, format="json")
        self.assertEqual(r.status_code, status.HTTP_200_OK)
        u.refresh_from_db()
        self.assertFalse(u.must_change_password)

    def test_login_rejects_bad_password(self):
        make_user("p@example.com", "secret123")
        r = self.client.post("/api/auth/login/", {
            "email": "p@example.com", "password": "wrong-pass",
        }, format="json")
        self.assertEqual(r.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_deactivated_user_blocked_even_with_valid_token(self):
        u = make_user("p@example.com", "secret123", status_=User.Status.DEACTIVATED)
        auth(self.client, u)
        r = self.client.get("/api/auth/me/")
        self.assertEqual(r.status_code, status.HTTP_403_FORBIDDEN)

    def test_admin_user_list_requires_admin(self):
        patient = make_user("p@example.com", "secret123")
        auth(self.client, patient)
        self.assertEqual(self.client.get("/api/admin/users/").status_code,
                         status.HTTP_403_FORBIDDEN)

    def test_admin_can_deactivate_and_reactivate(self):
        admin = make_user("a@example.com", "secret123", User.Role.ADMIN)
        target = make_user("p@example.com", "secret123")
        auth(self.client, admin)
        r = self.client.post(f"/api/admin/users/{target.pk}/deactivate/")
        self.assertEqual(r.data["status"], "deactivated")
        r = self.client.post(f"/api/admin/users/{target.pk}/activate/")
        self.assertEqual(r.data["status"], "active")


class AdminDeleteAccountTests(APITestCase):
    """FR-10: an admin can delete an account, with safeguards and cleanup."""

    def setUp(self):
        self.admin = make_user(
            "admin@example.com", "secret123", User.Role.ADMIN, full_name="Admin One"
        )
        self.category = Category.objects.create(name="Lab Report")
        self.condition = Condition.objects.create(name="Diabetes")

    def make_patient_with_data(self):
        patient = make_user("pat@example.com", "secret123", full_name="Pat One")
        record = MedicalFile.objects.create(
            owner=patient,
            title="Blood test",
            file=SimpleUploadedFile(
                "blood.pdf", b"%PDF-1.4 minimal\n%%EOF%%", content_type="application/pdf"
            ),
            category=self.category,
            condition=self.condition,
            record_date=timezone.localdate(),
        )
        doctor = make_user(
            "doc@example.com", "secret123", User.Role.DOCTOR, full_name="Doc One"
        )
        share = Share.objects.create(
            patient=patient,
            doctor=doctor,
            expires_on=timezone.localdate() + timedelta(days=7),
        )
        share.files.add(record)
        note = DoctorNote.objects.create(
            doctor=doctor, medical_file=record, text="Looks fine."
        )
        test_type = LabTestType.objects.create(name="HbA1c", code="HBA1C", unit="%")
        LabResult.objects.create(
            patient=patient, test_type=test_type, value=5.4,
            measured_at=timezone.localdate(),
        )
        return patient, doctor, record, share, note

    def test_deleting_a_patient_removes_files_shares_and_lab_results(self):
        patient, _doctor, record, share, note = self.make_patient_with_data()
        file_name = record.file.name
        auth(self.client, self.admin)

        r = self.client.delete(f"/api/admin/users/{patient.pk}/delete_account/")

        self.assertEqual(r.status_code, status.HTTP_204_NO_CONTENT)
        self.assertFalse(User.objects.filter(pk=patient.pk).exists())
        self.assertFalse(MedicalFile.objects.filter(owner_id=patient.pk).exists())
        self.assertFalse(Share.objects.filter(pk=share.pk).exists())
        self.assertFalse(LabResult.objects.filter(patient_id=patient.pk).exists())
        self.assertFalse(DoctorNote.objects.filter(pk=note.pk).exists())
        self.assertFalse(default_storage.exists(file_name))

        entry = AuditLog.objects.filter(action="delete").first()
        self.assertIsNotNone(entry)
        self.assertIn("pat@example.com", entry.details)
        self.assertIsNone(entry.target_user)

    def test_deleting_a_doctor_removes_their_shares_and_notes(self):
        patient, doctor, record, share, note = self.make_patient_with_data()
        auth(self.client, self.admin)

        r = self.client.delete(f"/api/admin/users/{doctor.pk}/delete_account/")

        self.assertEqual(r.status_code, status.HTTP_204_NO_CONTENT)
        self.assertFalse(User.objects.filter(pk=doctor.pk).exists())
        self.assertFalse(Share.objects.filter(pk=share.pk).exists())
        self.assertFalse(DoctorNote.objects.filter(pk=note.pk).exists())
        # the patient and their file stay
        self.assertTrue(MedicalFile.objects.filter(pk=record.pk).exists())

    def test_admin_cannot_delete_their_own_account(self):
        auth(self.client, self.admin)

        r = self.client.delete(f"/api/admin/users/{self.admin.pk}/delete_account/")

        self.assertEqual(r.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("own account", r.data["detail"])
        self.assertTrue(User.objects.filter(pk=self.admin.pk).exists())

    def test_last_administrator_cannot_be_deleted(self):
        staff = make_user("staff@example.com", "secret123", is_staff=True)
        auth(self.client, staff)

        r = self.client.delete(f"/api/admin/users/{self.admin.pk}/delete_account/")

        self.assertEqual(r.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("last administrator", r.data["detail"])
        self.assertTrue(User.objects.filter(pk=self.admin.pk).exists())

    def test_another_admin_can_be_deleted_when_an_admin_remains(self):
        second = make_user("admin2@example.com", "secret123", User.Role.ADMIN)
        auth(self.client, self.admin)

        r = self.client.delete(f"/api/admin/users/{second.pk}/delete_account/")

        self.assertEqual(r.status_code, status.HTTP_204_NO_CONTENT)
        self.assertFalse(User.objects.filter(pk=second.pk).exists())

    def test_patients_cannot_delete_accounts(self):
        patient, _doctor, _record, _share, _note = self.make_patient_with_data()
        other = make_user("pat2@example.com", "secret123")
        auth(self.client, patient)

        r = self.client.delete(f"/api/admin/users/{other.pk}/delete_account/")

        self.assertEqual(r.status_code, status.HTTP_403_FORBIDDEN)
        self.assertTrue(User.objects.filter(pk=other.pk).exists())


class AdminStatsTests(APITestCase):
    def setUp(self):
        self.admin = User.objects.create_user(
            username="sa@example.com", email="sa@example.com",
            password="secret123", role=User.Role.ADMIN,
        )
        token, _ = Token.objects.get_or_create(user=self.admin)
        self.client.credentials(HTTP_AUTHORIZATION=f"Token {token.key}")

    def test_stats_include_engagement_and_appointments(self):
        from django.utils import timezone
        from datetime import timedelta
        from appointments.models import Appointment
        patient = User.objects.create_user(
            username="sp@example.com", email="sp@example.com",
            password="secret123", role=User.Role.PATIENT,
        )
        doctor = User.objects.create_user(
            username="sd@example.com", email="sd@example.com",
            password="secret123", role=User.Role.DOCTOR, status=User.Status.ACTIVE,
        )
        Appointment.objects.create(
            patient=patient, doctor=doctor,
            scheduled_at=timezone.now() + timedelta(days=1),
        )
        r = self.client.get("/api/admin/users/stats/")
        self.assertEqual(r.status_code, status.HTTP_200_OK)
        for key in ("files_total", "storage_bytes", "categories", "shares_active",
                    "appointments", "appointments_upcoming", "views_7d", "downloads_7d", "logins_7d"):
            self.assertIn(key, r.data, key)
        self.assertEqual(r.data["appointments"], {"pending": 1})
        self.assertEqual(r.data["appointments_upcoming"], 1)

    def test_stats_reject_non_admin(self):
        patient = User.objects.create_user(
            username="sp2@example.com", email="sp2@example.com",
            password="secret123", role=User.Role.PATIENT,
        )
        token, _ = Token.objects.get_or_create(user=patient)
        self.client.credentials(HTTP_AUTHORIZATION=f"Token {token.key}")
        r = self.client.get("/api/admin/users/stats/")
        self.assertIn(r.status_code, (status.HTTP_403_FORBIDDEN, status.HTTP_401_UNAUTHORIZED))
