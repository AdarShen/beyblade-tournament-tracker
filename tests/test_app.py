import os
import unittest
from unittest.mock import patch

# Isolate test import from any local .env PostgreSQL/password config
os.environ["DATABASE_URL"] = "sqlite:///:memory:"
os.environ["APP_PASSWORD"] = ""

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.main as main_module
from app.database import Base, get_db
from app.models import DeckCombo, Part, Round, RoundScore, Tournament


class BeybladeTrackerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.engine = create_engine(
            "sqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(bind=self.engine)
        self.SessionTesting = sessionmaker(autocommit=False, autoflush=False, bind=self.engine)

        def override_get_db():
            db = self.SessionTesting()
            try:
                yield db
            finally:
                db.close()

        main_module.app.dependency_overrides[get_db] = override_get_db
        main_module._login_failures.clear()
        main_module.APP_PASSWORD = ""
        self.client = TestClient(main_module.app)

        # Seed a few parts
        with self.SessionTesting() as db:
            db.add_all(
                [
                    Part(name="Wizard Rod", category="blade", line="UX", weight_g=35.4, owned=True),
                    Part(name="Phoenix Wing", category="blade", line="BX", weight_g=38.1, owned=True),
                    Part(name="9-60", category="ratchet", line="BX", weight_g=6.1, owned=True),
                    Part(name="Ball", category="bit", line="BX", weight_g=2.0, owned=True),
                    Part(name="Rush", category="bit", line="BX", weight_g=2.1, owned=True),
                    Part(name="Perseus", category="lock_chip", line="CX", weight_g=4.0, owned=True),
                    Part(name="Dark", category="main_blade", line="CX", weight_g=28.0, owned=True),
                    Part(name="Bumper", category="assist_blade", line="CX", weight_g=5.0, owned=True),
                ]
            )
            db.commit()

    def tearDown(self) -> None:
        main_module.app.dependency_overrides.clear()
        main_module._login_failures.clear()
        main_module.APP_PASSWORD = ""
        self.engine.dispose()

    def test_health_and_pages_render(self) -> None:
        self.assertEqual(self.client.get("/health").json(), {"status": "ok"})
        self.assertEqual(self.client.get("/").status_code, 200)
        self.assertEqual(self.client.get("/parts").status_code, 200)
        self.assertEqual(self.client.get("/analytics").status_code, 200)

    def test_tournament_validation(self) -> None:
        resp_bad_date = self.client.post(
            "/tournaments",
            data={"name": "Test Cup", "event_date": "not-a-date", "format_type": "3on3"},
        )
        self.assertEqual(resp_bad_date.status_code, 400)

        resp_empty_name = self.client.post(
            "/tournaments",
            data={"name": "   ", "event_date": "2026-12-05", "format_type": "3on3"},
        )
        self.assertEqual(resp_empty_name.status_code, 400)

        resp_ok = self.client.post(
            "/tournaments",
            data={"name": "Winter Cup", "event_date": "2026-12-05", "format_type": "3on3"},
            follow_redirects=False,
        )
        self.assertEqual(resp_ok.status_code, 303)
        self.assertTrue(resp_ok.headers["location"].startswith("/tournaments/"))

    def test_part_validation_and_safe_image_url(self) -> None:
        resp_unsafe = self.client.post(
            "/parts",
            data={
                "name": "Bad Part",
                "category": "blade",
                "line": "BX",
                "image_url": "javascript:alert(1)",
            },
            follow_redirects=True,
        )
        self.assertEqual(resp_unsafe.status_code, 200)
        self.assertIn("http://", resp_unsafe.text)

        with self.SessionTesting() as db:
            bad = db.query(Part).filter_by(name="Bad Part").first()
            self.assertIsNone(bad)

        resp_good = self.client.post(
            "/parts",
            data={
                "name": "Custom Blade",
                "category": "blade",
                "line": "UX",
                "weight_g": "36,25",
                "image_url": "https://example.com/blade.png",
                "owned": "1",
            },
            follow_redirects=True,
        )
        self.assertEqual(resp_good.status_code, 200)
        self.assertIn("Custom Blade", resp_good.text)

        # Duplicate part should show message rather than silent failure
        resp_dup = self.client.post(
            "/parts",
            data={"name": "Custom Blade", "category": "blade", "line": "UX"},
            follow_redirects=True,
        )
        self.assertIn("zaten kayıtlı", resp_dup.text)

        # Query string encoding check
        resp_search = self.client.get("/parts", params={"q": "A&B"})
        self.assertIn("q=A%26B", resp_search.text)

    def test_combo_edit_preserves_scores_and_cross_tournament_score_blocked(self) -> None:
        # Create two tournaments
        t1_loc = self.client.post(
            "/tournaments",
            data={"name": "Cup 1", "event_date": "2026-12-05"},
            follow_redirects=False,
        ).headers["location"]
        t1_id = int(t1_loc.rsplit("/", 1)[-1])

        t2_loc = self.client.post(
            "/tournaments",
            data={"name": "Cup 2", "event_date": "2026-12-06"},
            follow_redirects=False,
        ).headers["location"]
        t2_id = int(t2_loc.rsplit("/", 1)[-1])

        # Add BX combo to t1
        r_add = self.client.post(
            f"/tournaments/{t1_id}/combos",
            data={"line_type": "BX_UX", "blade_name": "Wizard Rod", "ratchet_name": "9-60", "bit_name": "Ball"},
            follow_redirects=False,
        )
        self.assertEqual(r_add.status_code, 303)

        # Invalid line_type rejected cleanly
        r_bad_line = self.client.post(
            f"/tournaments/{t1_id}/combos",
            data={"line_type": "INVALID", "blade_name": "Wizard Rod", "bit_name": "Ball"},
            follow_redirects=True,
        )
        self.assertIn("Geçersiz seri tipi", r_bad_line.text)

        # Add round with apostrophe in label
        self.client.post(
            f"/tournaments/{t1_id}/rounds",
            data={"label": "Arda'nın Maçı", "result": "win", "opponent": "Rakip"},
            follow_redirects=False,
        )

        with self.SessionTesting() as db:
            combo = db.query(DeckCombo).filter_by(tournament_id=t1_id).one()
            rnd = db.query(Round).filter_by(tournament_id=t1_id).one()
            combo_id = combo.id
            round_id = rnd.id

        # Check safe data-label attribute in HTML
        page_html = self.client.get(f"/tournaments/{t1_id}").text
        self.assertIn('data-label="Arda&#39;nın Maçı"', page_html)

        # Update score in t1 (valid)
        r_score = self.client.post(
            f"/tournaments/{t1_id}/scores",
            data={"round_id": str(round_id), "combo_id": str(combo_id), "field": "taken", "value": "4"},
        )
        self.assertEqual(r_score.status_code, 200)
        self.assertIn('id="grand-taken" hx-swap-oob="true">4<', r_score.text)

        # Attempt cross-tournament score update using t2_id (must be rejected with 404)
        r_cross = self.client.post(
            f"/tournaments/{t2_id}/scores",
            data={"round_id": str(round_id), "combo_id": str(combo_id), "field": "taken", "value": "9"},
        )
        self.assertEqual(r_cross.status_code, 404)

        # Edit combo to CX and verify RoundScore is still intact
        r_edit = self.client.post(
            f"/tournaments/{t1_id}/combos/{combo_id}/edit",
            data={
                "line_type": "CX",
                "lock_chip_name": "Perseus",
                "main_blade_name": "Dark",
                "assist_blade_name": "Bumper",
                "ratchet_name": "9-60",
                "bit_name": "Rush",
            },
            follow_redirects=False,
        )
        self.assertEqual(r_edit.status_code, 303)

        with self.SessionTesting() as db:
            updated_combo = db.get(DeckCombo, combo_id)
            score = db.query(RoundScore).filter_by(round_id=round_id, deck_combo_id=combo_id).one()
            self.assertEqual(updated_combo.display_name, "Perseus Dark Bumper 9-60 Rush")
            self.assertEqual(score.taken, 4)

        # Toggle round result matches template badge class & updates KPI OOB
        r_toggle = self.client.post(f"/tournaments/{t1_id}/rounds/{round_id}/toggle")
        self.assertEqual(r_toggle.status_code, 200)
        self.assertIn("opacity-80", r_toggle.text)
        self.assertIn("0G - 1M", r_toggle.text)
        self.assertIn('id="kpi-win-rate"', r_toggle.text)

        # Verify Home, Parts CX filter, and Analytics render enriched visuals cleanly
        r_home = self.client.get("/")
        self.assertEqual(r_home.status_code, 200)
        self.assertIn("En İyi Kombo", r_home.text)

        r_parts_cx = self.client.get("/parts", params={"category": "cx"})
        self.assertEqual(r_parts_cx.status_code, 200)
        self.assertIn("Perseus", r_parts_cx.text)
        self.assertNotIn("Wizard Rod", r_parts_cx.text)

        r_analytics = self.client.get("/analytics")
        self.assertEqual(r_analytics.status_code, 200)
        self.assertIn("tournamentTrendChart", r_analytics.text)
        self.assertIn("Üstün Tur %", r_analytics.text)

    def test_auth_secure_cookie_and_rate_limiting(self) -> None:
        with patch.object(main_module, "APP_PASSWORD", "secret123"):
            # Unauthenticated redirect
            r_unauth = self.client.get("/", follow_redirects=False)
            self.assertEqual(r_unauth.status_code, 303)
            self.assertEqual(r_unauth.headers["location"], "/login")

            # HTMX unauthenticated returns 401 with HX-Redirect
            r_htmx = self.client.get("/", headers={"HX-Request": "true"}, follow_redirects=False)
            self.assertEqual(r_htmx.status_code, 401)
            self.assertEqual(r_htmx.headers["HX-Redirect"], "/login")

            # HTTPS login sets Secure cookie
            r_https = self.client.post(
                "/login",
                data={"password": "secret123"},
                headers={"x-forwarded-proto": "https", "x-forwarded-for": "10.0.0.1"},
                follow_redirects=False,
            )
            self.assertEqual(r_https.status_code, 303)
            set_cookie = r_https.headers.get("set-cookie", "")
            self.assertIn("Secure", set_cookie)
            self.assertIn("HttpOnly", set_cookie)

            # Rate limiting after 10 failures from a single IP
            for _ in range(main_module.LOGIN_RATE_LIMIT_MAX):
                r_fail = self.client.post(
                    "/login",
                    data={"password": "wrong"},
                    headers={"x-forwarded-for": "10.0.0.99"},
                    follow_redirects=False,
                )
                self.assertEqual(r_fail.status_code, 303)

            r_limited = self.client.post(
                "/login",
                data={"password": "secret123"},
                headers={"x-forwarded-for": "10.0.0.99"},
                follow_redirects=False,
            )
            self.assertEqual(r_limited.status_code, 429)


if __name__ == "__main__":
    unittest.main()
