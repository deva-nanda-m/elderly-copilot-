"""
Comprehensive test suite for Elder Account Profile and Editable Caregiver Details feature.
Validates:
1. Updating elder profile (PUT /api/auth/profile) with name, DOB, age, gender, phone, address, language.
2. Gender validation & handling (male, female, other, prefer_not_to_say, unset/null).
3. Updating caregiver details (PUT /api/auth/caregiver) with name, relationship, phone, email.
4. Isolation: Editing linked caregiver details does not alter caregiver login credentials.
5. Record protection: 403 Forbidden when attempting to modify another elder's profile.
6. Offline sync processing for UPDATE_PROFILE and UPDATE_CAREGIVER actions.
7. Dynamic system prompt generation for Kunchu respecting gender (male -> അപ്പൂപ്പാ, female -> അമ്മൂമ്മേ, unset/neutral -> gender-neutral Malayalam).
"""

import os
import sys
import unittest

CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
if CURRENT_DIR not in sys.path:
    sys.path.insert(0, CURRENT_DIR)

from fastapi.testclient import TestClient
from main import app, _build_personalized_system_prompt
from backend.database.mongodb import get_central_db


class TestElderProfileAndCaregiver(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app)

    def _create_elder_account(self, name="പരീക്ഷണ അപ്പൂപ്പൻ", gender=None):
        unique = os.urandom(4).hex()
        signup_payload = {
            "name": name,
            "login_identifier": f"elder_{unique}",
            "password": "Password123!",
            "preferred_language": "ml",
            "gender": gender,
        }
        res = self.client.post("/api/auth/signup", json=signup_payload)
        self.assertEqual(res.status_code, 201)
        data = res.json()
        token = data["access_token"]
        elder_id = data["elder"]["elder_id"]
        return elder_id, token, signup_payload["login_identifier"]

    def test_01_update_elder_profile_fields(self):
        """Verify updating all elder profile fields persistently."""
        elder_id, token, _ = self._create_elder_account()
        headers = {"Authorization": f"Bearer {token}"}

        update_payload = {
            "name": "ശങ്കരൻ നായർ",
            "gender": "male",
            "date_of_birth": "1948-06-15",
            "age": 78,
            "phone_number": "9847012345",
            "preferred_language": "ml",
            "address": "ശാന്തി ഭവൻ, കോട്ടയം",
        }

        put_res = self.client.put("/api/auth/profile", json=update_payload, headers=headers)
        self.assertEqual(put_res.status_code, 200, put_res.text)
        updated_data = put_res.json()

        self.assertEqual(updated_data["name"], "ശങ്കരൻ നായർ")
        self.assertEqual(updated_data["gender"], "male")
        self.assertEqual(updated_data["date_of_birth"], "1948-06-15")
        self.assertEqual(updated_data["age"], 78)
        self.assertEqual(updated_data["phone_number"], "9847012345")
        self.assertEqual(updated_data["address"], "ശാന്തി ഭവൻ, കോട്ടയം")

        # Verify persistent fetch via GET /api/auth/me
        me_res = self.client.get("/api/auth/me", headers=headers)
        self.assertEqual(me_res.status_code, 200)
        me_data = me_res.json()
        self.assertEqual(me_data["name"], "ശങ്കരൻ നായർ")
        self.assertEqual(me_data["gender"], "male")
        self.assertEqual(me_data["age"], 78)
        self.assertEqual(me_data["phone_number"], "9847012345")

    def test_02_gender_switching_and_unsetting(self):
        """Verify gender can be female, other, prefer_not_to_say, or cleared to unset."""
        elder_id, token, _ = self._create_elder_account()
        headers = {"Authorization": f"Bearer {token}"}

        # Switch to female
        r1 = self.client.put("/api/auth/profile", json={"gender": "female"}, headers=headers)
        self.assertEqual(r1.status_code, 200)
        self.assertEqual(r1.json()["gender"], "female")

        # Switch to other
        r2 = self.client.put("/api/auth/profile", json={"gender": "other"}, headers=headers)
        self.assertEqual(r2.status_code, 200)
        self.assertEqual(r2.json()["gender"], "other")

        # Switch to prefer_not_to_say
        r3 = self.client.put("/api/auth/profile", json={"gender": "prefer_not_to_say"}, headers=headers)
        self.assertEqual(r3.status_code, 200)
        self.assertEqual(r3.json()["gender"], "prefer_not_to_say")

        # Clear to unset / null
        r4 = self.client.put("/api/auth/profile", json={"gender": None}, headers=headers)
        self.assertEqual(r4.status_code, 200)
        self.assertIsNone(r4.json().get("gender"))

    def test_03_update_caregiver_details(self):
        """Verify updating linked caregiver contact details."""
        elder_id, token, _ = self._create_elder_account()
        headers = {"Authorization": f"Bearer {token}"}

        cg_payload = {
            "caregiver_name": "അഞ്ജലി കൃഷ്ണൻ",
            "caregiver_relationship": "മകൾ (Daughter)",
            "caregiver_phone": "9447123456",
            "caregiver_email": "anjali@example.com",
        }

        put_res = self.client.put("/api/auth/caregiver", json=cg_payload, headers=headers)
        self.assertEqual(put_res.status_code, 200, put_res.text)
        updated_data = put_res.json()

        self.assertEqual(updated_data["caregiver_name"], "അഞ്ജലി കൃഷ്ണൻ")
        self.assertEqual(updated_data["caregiver_relationship"], "മകൾ (Daughter)")
        self.assertEqual(updated_data["caregiver_phone"], "9447123456")
        self.assertEqual(updated_data["caregiver_email"], "anjali@example.com")

        # Fetch /me to confirm persistence
        me_res = self.client.get("/api/auth/me", headers=headers)
        self.assertEqual(me_res.status_code, 200)
        self.assertEqual(me_res.json()["caregiver_name"], "അഞ്ജലി കൃഷ്ണൻ")
        self.assertEqual(me_res.json()["caregiver_phone"], "9447123456")

    def test_04_caregiver_account_isolation(self):
        """Verify updating linked caregiver details does not affect caregiver account credentials or login."""
        db = get_central_db()
        elder_id, elder_token, login_id = self._create_elder_account("Elder Test")
        elder_headers = {"Authorization": f"Bearer {elder_token}"}

        # Elder edits their caregiver contact info
        put_cg = self.client.put("/api/auth/caregiver", json={
            "caregiver_name": "അഞ്ജലി",
            "caregiver_phone": "9876543210",
            "caregiver_email": "caregiver@example.com",
            "caregiver_relationship": "മകൾ",
        }, headers=elder_headers)
        self.assertEqual(put_cg.status_code, 200)

        # Verify elder's credentials remain untouched and intact
        elder_doc = db.get_elder_by_id(elder_id)
        self.assertEqual(elder_doc.login_identifier, login_id)

        # Verify login remains functional
        login_res = self.client.post("/api/auth/login", json={
            "login_identifier": login_id,
            "password": "Password123!",
        })
        self.assertEqual(login_res.status_code, 200)

    def test_05_profile_isolation_and_protection(self):
        """Verify an elder cannot modify another elder's profile directly."""
        elder1_id, token1, _ = self._create_elder_account("Elder One")
        elder2_id, token2, _ = self._create_elder_account("Elder Two")

        # Elder 1 tries to update Elder 2's profile
        attack_res = self.client.put(
            f"/api/elders/{elder2_id}/profile",
            json={"name": "Hacked Name"},
            headers={"Authorization": f"Bearer {token1}"},
        )
        self.assertEqual(attack_res.status_code, 403)

    def test_06_sync_batch_with_profile_and_caregiver_updates(self):
        """Verify offline sync queue processing of update_profile and update_caregiver."""
        elder_id, token, _ = self._create_elder_account()
        headers = {"Authorization": f"Bearer {token}"}

        op1_id = f"op_prof_sync_{os.urandom(4).hex()}"
        op2_id = f"op_cg_sync_{os.urandom(4).hex()}"

        batch_payload = {
            "elder_id": elder_id,
            "operations": [
                {
                    "operation_id": op1_id,
                    "elder_id": elder_id,
                    "action": "update_profile",
                    "entity_id": elder_id,
                    "data": {
                        "name": "സിങ്ക് ചെയ്ത പേര്",
                        "gender": "male",
                        "age": 75,
                    },
                    "client_timestamp": "2026-10-11T12:00:00Z",
                    "status": "pending",
                },
                {
                    "operation_id": op2_id,
                    "elder_id": elder_id,
                    "action": "update_caregiver",
                    "entity_id": elder_id,
                    "data": {
                        "caregiver_name": "സിങ്ക് കെയർഗിവർ",
                        "caregiver_phone": "9898989898",
                    },
                    "client_timestamp": "2026-10-11T12:01:00Z",
                    "status": "pending",
                },
            ],
        }

        sync_res = self.client.post("/api/sync", json=batch_payload, headers=headers)
        self.assertEqual(sync_res.status_code, 200)
        res_data = sync_res.json()
        self.assertIn(op1_id, res_data["synced_operations"])
        self.assertIn(op2_id, res_data["synced_operations"])

        # Verify applied
        me_res = self.client.get("/api/auth/me", headers=headers)
        self.assertEqual(me_res.status_code, 200)
        self.assertEqual(me_res.json()["name"], "സിങ്ക് ചെയ്ത പേര്")
        self.assertEqual(me_res.json()["caregiver_name"], "സിങ്ക് കെയർഗിവർ")

    def test_07_kunchu_system_prompt_gender_awareness(self):
        """Verify dynamic system prompt generated for Kunchu respects gender rules."""
        # 1. Male elder
        m_id, m_tok, _ = self._create_elder_account("രാഘവൻ", gender="male")
        prompt_male, _, _ = _build_personalized_system_prompt(m_id)
        self.assertIn("അപ്പൂപ്പാ", prompt_male)
        self.assertNotIn("രാഘവൻ", prompt_male)
        self.assertIn("Gender: Male", prompt_male)
        self.assertIn("Under NO circumstances should you call or address the elder by their personal name", prompt_male)

        # 2. Female elder
        f_id, f_tok, _ = self._create_elder_account("സരസ്വതി", gender="female")
        prompt_female, _, _ = _build_personalized_system_prompt(f_id)
        self.assertIn("അമ്മൂമ്മേ", prompt_female)
        self.assertNotIn("സരസ്വതി", prompt_female)
        self.assertIn("Gender: Female", prompt_female)
        self.assertIn("Under NO circumstances should you call or address the elder by their personal name", prompt_female)

        # 3. Neutral / unset elder
        u_id, u_tok, _ = self._create_elder_account("കുമാരൻ", gender=None)
        prompt_neutral, _, _ = _build_personalized_system_prompt(u_id)
        self.assertIn("CRITICAL REQUIREMENT: Do NOT assume or guess whether the elder is a grandfather or grandmother", prompt_neutral)
        self.assertIn("Strictly DO NOT call them 'അപ്പൂപ്പാ' or 'അമ്മൂമ്മേ'", prompt_neutral)
        self.assertIn("respectful gender-neutral forms", prompt_neutral)


if __name__ == "__main__":
    unittest.main()
