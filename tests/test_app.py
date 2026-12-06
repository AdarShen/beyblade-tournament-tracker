import json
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

import app.core as core_module
import app.database as db_module
import app.main as main_module
from app.database import Base, get_db
from app.meta_sync import parse_beywatch_payload
from app.models import (
    ClubEvent,
    ClubMatch,
    DeckCombo,
    MetaCombo,
    MetaSyncInfo,
    Part,
    Player,
    Round,
    RoundScore,
    SparringSession,
    Tournament,
    User,
    UserPart,
)


def tearDownModule() -> None:
    db_module.engine.dispose()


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
        core_module._login_failures.clear()
        core_module.APP_PASSWORD = ""
        core_module.INVITE_CODE = ""
        self.client = TestClient(main_module.app)

        with self.SessionTesting() as db:
            db.add_all(
                [
                    Part(name="Wizard Rod", category="blade", line="UX", weight_g=35.4, owned=True),
                    Part(name="Phoenix Wing", category="blade", line="BX", weight_g=38.1, owned=True),
                    Part(name="9-60", category="ratchet", line="BX", weight_g=6.1, owned=True),
                    Part(name="3-60", category="ratchet", line="BX", weight_g=6.3, owned=True),
                    Part(name="Ball", category="bit", line="BX", weight_g=2.0, owned=True),
                    Part(name="Rush", category="bit", line="BX", weight_g=2.1, owned=True),
                    Part(name="Perseus", category="lock_chip", line="CX", weight_g=4.0, owned=True),
                    Part(name="Dark", category="main_blade", line="CX", weight_g=28.0, owned=True),
                    Part(name="Bumper", category="assist_blade", line="CX", weight_g=5.0, owned=True),
                ]
            )
            db.commit()

    def tearDown(self) -> None:
        self.client.close()
        main_module.app.dependency_overrides.clear()
        core_module._login_failures.clear()
        core_module.APP_PASSWORD = ""
        core_module.INVITE_CODE = ""
        self.engine.dispose()

    def test_health_pwa_and_pages_render(self) -> None:
        self.assertEqual(self.client.get("/health").json(), {"status": "ok"})
        manifest = self.client.get("/manifest.webmanifest")
        self.assertEqual(manifest.status_code, 200)
        self.assertEqual(manifest.json()["short_name"], "BX Ledger")
        icon = self.client.get("/icon.svg")
        self.assertEqual(icon.status_code, 200)
        self.assertIn("<svg", icon.text)

        self.assertEqual(self.client.get("/").status_code, 200)
        self.assertEqual(self.client.get("/parts").status_code, 200)
        self.assertEqual(self.client.get("/analytics").status_code, 200)
        self.assertEqual(self.client.get("/parts/sync-wiki/status").status_code, 200)

    def test_tournament_create_and_edit_with_notes(self) -> None:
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
        tid = int(resp_ok.headers["location"].rsplit("/", 1)[-1])

        # Edit placement and notes
        resp_edit = self.client.post(
            f"/tournaments/{tid}/edit",
            data={
                "name": "Winter Cup Final",
                "event_date": "2026-12-05",
                "format_type": "3on3",
                "placement": "1. Lik",
                "notes": "Xtreme stadium hizliydi",
            },
            follow_redirects=True,
        )
        self.assertEqual(resp_edit.status_code, 200)
        self.assertIn("Winter Cup Final", resp_edit.text)
        self.assertIn("1. Lik", resp_edit.text)
        self.assertIn("Xtreme stadium hizliydi", resp_edit.text)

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

        resp_dup = self.client.post(
            "/parts",
            data={"name": "Custom Blade", "category": "blade", "line": "UX"},
            follow_redirects=True,
        )
        self.assertIn("zaten kayıtlı", resp_dup.text)

        resp_search = self.client.get("/parts", params={"q": "A&B"})
        self.assertIn("q=A%26B", resp_search.text)

        # Edit custom part + compact owned toggle + delete unused part
        with self.SessionTesting() as db:
            custom_id = db.query(Part).filter_by(name="Custom Blade").one().id

        r_compact = self.client.post(f"/parts/{custom_id}/toggle-owned", data={"compact": "1"})
        self.assertEqual(r_compact.status_code, 200)
        self.assertIn("px-2 py-0.5 text-[11px]", r_compact.text)

        r_edit_bad = self.client.post(
            f"/parts/{custom_id}/edit",
            data={"name": "Custom Blade", "category": "blade", "image_url": "javascript:alert(1)"},
            follow_redirects=True,
        )
        self.assertIn("http://", r_edit_bad.text)

        r_edit_ok = self.client.post(
            f"/parts/{custom_id}/edit",
            data={
                "name": "Custom Blade V2",
                "category": "blade",
                "line": "UX",
                "weight_g": "37.10",
                "image_url": "https://example.com/v2.png",
            },
            follow_redirects=True,
        )
        self.assertIn("Custom Blade V2", r_edit_ok.text)

        r_del_ok = self.client.post(f"/parts/{custom_id}/delete", follow_redirects=True)
        self.assertIn("silindi", r_del_ok.text)
        with self.SessionTesting() as db:
            self.assertIsNone(db.get(Part, custom_id))

    def test_deck_copy_reorder_duplicate_warning_and_exports(self) -> None:
        t1_id = int(
            self.client.post(
                "/tournaments",
                data={"name": "Cup 1", "event_date": "2026-12-05", "format_type": "3on3"},
                follow_redirects=False,
            ).headers["location"].rsplit("/", 1)[-1]
        )
        t2_id = int(
            self.client.post(
                "/tournaments",
                data={"name": "Cup 2", "event_date": "2026-12-06", "format_type": "3on3"},
                follow_redirects=False,
            ).headers["location"].rsplit("/", 1)[-1]
        )

        # Add two combos to t1 sharing 9-60 to trigger 3on3 duplicate part warning
        self.client.post(
            f"/tournaments/{t1_id}/combos",
            data={"line_type": "BX_UX", "blade_name": "Wizard Rod", "ratchet_name": "9-60", "bit_name": "Ball"},
        )
        self.client.post(
            f"/tournaments/{t1_id}/combos",
            data={"line_type": "BX_UX", "blade_name": "Phoenix Wing", "ratchet_name": "9-60", "bit_name": "Rush"},
        )

        t1_html = self.client.get(f"/tournaments/{t1_id}").text
        self.assertIn("3on3 Kural Uyarısı", t1_html)
        self.assertIn("9-60 (2x)", t1_html)

        # Reorder combos (move second combo up)
        with self.SessionTesting() as db:
            combos_before = (
                db.query(DeckCombo)
                .filter_by(tournament_id=t1_id)
                .order_by(DeckCombo.slot_order.asc())
                .all()
            )
            self.assertEqual([c.display_name for c in combos_before], ["Wizard Rod 9-60 Ball", "Phoenix Wing 9-60 Rush"])
            second_id = combos_before[1].id

        self.client.post(f"/tournaments/{t1_id}/combos/{second_id}/move", data={"direction": "up"})
        with self.SessionTesting() as db:
            combos_after = (
                db.query(DeckCombo)
                .filter_by(tournament_id=t1_id)
                .order_by(DeckCombo.slot_order.asc())
                .all()
            )
            self.assertEqual([c.display_name for c in combos_after], ["Phoenix Wing 9-60 Rush", "Wizard Rod 9-60 Ball"])

        # Self-copy must be rejected
        r_self_copy = self.client.post(
            f"/tournaments/{t1_id}/copy-deck",
            data={"source_tournament_id": str(t1_id)},
            follow_redirects=True,
        )
        self.assertIn("Aynı turnuvadan deste kopyalanamaz", r_self_copy.text)

        # Part used in combo cannot be deleted
        with self.SessionTesting() as db:
            used_pid = db.query(Part).filter_by(name="Wizard Rod").one().id
        r_del_used = self.client.post(f"/parts/{used_pid}/delete", follow_redirects=True)
        self.assertIn("kullanıldığı için silinemez", r_del_used.text)

        # Copy deck from t1 into t2
        r_copy = self.client.post(
            f"/tournaments/{t2_id}/copy-deck",
            data={"source_tournament_id": str(t1_id)},
            follow_redirects=False,
        )
        self.assertEqual(r_copy.status_code, 303)
        with self.SessionTesting() as db:
            t2_combos = db.query(DeckCombo).filter_by(tournament_id=t2_id).all()
            self.assertEqual(len(t2_combos), 2)

        # Add round + score to t1 and test JSON & CSV exports
        self.client.post(
            f"/tournaments/{t1_id}/rounds",
            data={"label": "Swiss 1", "result": "win", "opponent": "Rakip"},
        )
        with self.SessionTesting() as db:
            rnd = db.query(Round).filter_by(tournament_id=t1_id).one()
            r_id = rnd.id
        self.client.post(
            f"/tournaments/{t1_id}/scores",
            data={"round_id": str(r_id), "combo_id": str(second_id), "field": "taken", "value": "3"},
        )

        # Edit round label and opponent without losing scores
        r_edit_rnd = self.client.post(
            f"/tournaments/{t1_id}/rounds/{r_id}/edit",
            data={"label": "Çeyrek Final", "opponent": "Yeni Rakip"},
            follow_redirects=True,
        )
        self.assertEqual(r_edit_rnd.status_code, 200)
        self.assertIn("Çeyrek Final", r_edit_rnd.text)
        self.assertIn("Yeni Rakip", r_edit_rnd.text)
        with self.SessionTesting() as db:
            preserved = db.query(RoundScore).filter_by(round_id=r_id, deck_combo_id=second_id).one()
            self.assertEqual(preserved.taken, 3)

        r_json = self.client.get("/export/json")
        self.assertEqual(r_json.status_code, 200)
        data = json.loads(r_json.text)
        self.assertEqual(len(data["tournaments"]), 2)
        self.assertGreaterEqual(len(data["parts"]), 9)

        r_csv = self.client.get("/export/csv")
        self.assertEqual(r_csv.status_code, 200)
        self.assertIn("Phoenix Wing 9-60 Rush", r_csv.text)
        self.assertIn("Çeyrek Final", r_csv.text)

    def test_combo_edit_preserves_scores_and_cross_tournament_score_blocked(self) -> None:
        t1_id = int(
            self.client.post(
                "/tournaments",
                data={"name": "Cup 1", "event_date": "2026-12-05"},
                follow_redirects=False,
            ).headers["location"].rsplit("/", 1)[-1]
        )
        t2_id = int(
            self.client.post(
                "/tournaments",
                data={"name": "Cup 2", "event_date": "2026-12-06"},
                follow_redirects=False,
            ).headers["location"].rsplit("/", 1)[-1]
        )

        self.client.post(
            f"/tournaments/{t1_id}/combos",
            data={"line_type": "BX_UX", "blade_name": "Wizard Rod", "ratchet_name": "9-60", "bit_name": "Ball"},
        )

        r_bad_line = self.client.post(
            f"/tournaments/{t1_id}/combos",
            data={"line_type": "INVALID", "blade_name": "Wizard Rod", "bit_name": "Ball"},
            follow_redirects=True,
        )
        self.assertIn("Geçersiz seri tipi", r_bad_line.text)

        self.client.post(
            f"/tournaments/{t1_id}/rounds",
            data={"label": "Arda'nın Maçı", "result": "win", "opponent": "Rakip"},
        )

        with self.SessionTesting() as db:
            combo_id = db.query(DeckCombo).filter_by(tournament_id=t1_id).one().id
            round_id = db.query(Round).filter_by(tournament_id=t1_id).one().id

        page_html = self.client.get(f"/tournaments/{t1_id}").text
        self.assertIn('data-label="Arda&#39;nın Maçı"', page_html)

        r_score = self.client.post(
            f"/tournaments/{t1_id}/scores",
            data={"round_id": str(round_id), "combo_id": str(combo_id), "field": "taken", "value": "4"},
        )
        self.assertEqual(r_score.status_code, 200)
        self.assertIn('id="grand-taken" hx-swap-oob="true">4<', r_score.text)

        r_cross = self.client.post(
            f"/tournaments/{t2_id}/scores",
            data={"round_id": str(round_id), "combo_id": str(combo_id), "field": "taken", "value": "9"},
        )
        self.assertEqual(r_cross.status_code, 404)

        self.client.post(
            f"/tournaments/{t1_id}/combos/{combo_id}/edit",
            data={
                "line_type": "CX",
                "lock_chip_name": "Perseus",
                "main_blade_name": "Dark",
                "assist_blade_name": "Bumper",
                "ratchet_name": "9-60",
                "bit_name": "Rush",
            },
        )

        with self.SessionTesting() as db:
            updated_combo = db.get(DeckCombo, combo_id)
            score = db.query(RoundScore).filter_by(round_id=round_id, deck_combo_id=combo_id).one()
            self.assertEqual(updated_combo.display_name, "Perseus Dark Bumper 9-60 Rush")
            self.assertEqual(score.taken, 4)

        r_toggle = self.client.post(f"/tournaments/{t1_id}/rounds/{round_id}/toggle")
        self.assertEqual(r_toggle.status_code, 200)
        self.assertIn("opacity-80", r_toggle.text)
        self.assertIn("0G - 1M", r_toggle.text)
        self.assertIn('id="kpi-win-rate"', r_toggle.text)

        r_parts_cx = self.client.get("/parts", params={"category": "cx"})
        self.assertIn("Perseus", r_parts_cx.text)
        self.assertNotIn("Wizard Rod", r_parts_cx.text)

        r_analytics = self.client.get("/analytics")
        self.assertIn("tournamentTrendChart", r_analytics.text)

    def test_auth_secure_cookie_pwa_public_and_rate_limiting(self) -> None:
        with patch.object(core_module, "APP_PASSWORD", "secret123"):
            # PWA manifest, icon, service worker and compiled static CSS stay public
            self.assertEqual(self.client.get("/manifest.webmanifest").status_code, 200)
            self.assertEqual(self.client.get("/icon.svg").status_code, 200)
            sw = self.client.get("/sw.js")
            self.assertEqual(sw.status_code, 200)
            ver = core_module.get_asset_version()
            self.assertIn(f"bx-ledger-{ver}", sw.text)
            self.assertIn(f"/static/app.css?v={ver}", sw.text)
            self.assertIn(f"/static/tournament.js?v={ver}", sw.text)
            self.assertIn("/static/vendor/htmx.min.js", sw.text)
            self.assertIn("/static/vendor/chart.umd.min.js", sw.text)
            css = self.client.get("/static/app.css")
            self.assertEqual(css.status_code, 200)
            self.assertIn("--accent", css.text)
            self.assertEqual(self.client.get("/static/tournament.js").status_code, 200)
            self.assertEqual(self.client.get("/static/vendor/htmx.min.js").status_code, 200)
            self.assertEqual(self.client.get("/static/vendor/chart.umd.min.js").status_code, 200)

            r_unauth = self.client.get("/", follow_redirects=False)
            self.assertEqual(r_unauth.status_code, 303)
            self.assertEqual(r_unauth.headers["location"], "/login")

            r_htmx = self.client.get("/", headers={"HX-Request": "true"}, follow_redirects=False)
            self.assertEqual(r_htmx.status_code, 401)
            self.assertEqual(r_htmx.headers["HX-Redirect"], "/login")

            r_https = self.client.post(
                "/login",
                data={"password": "secret123", "remember": "1"},
                headers={"x-forwarded-proto": "https", "x-forwarded-for": "10.0.0.1"},
                follow_redirects=False,
            )
            self.assertEqual(r_https.status_code, 303)
            set_cookie = r_https.headers.get("set-cookie", "")
            self.assertIn("Secure", set_cookie)
            self.assertIn("HttpOnly", set_cookie)
            self.assertIn("Max-Age=2592000", set_cookie)

            # Without remember=1 -> session cookie (no Max-Age)
            r_session = self.client.post(
                "/login",
                data={"password": "secret123"},
                headers={"x-forwarded-proto": "https", "x-forwarded-for": "10.0.0.2"},
                follow_redirects=False,
            )
            self.assertEqual(r_session.status_code, 303)
            self.assertNotIn("Max-Age", r_session.headers.get("set-cookie", ""))

            for _ in range(core_module.LOGIN_RATE_LIMIT_MAX):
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

    def test_finish_tracking_and_h2h_analytics(self) -> None:
        tid = int(
            self.client.post(
                "/tournaments",
                data={"name": "Finish Cup", "event_date": "2026-12-05", "format_type": "3on3"},
                follow_redirects=False,
            ).headers["location"].rsplit("/", 1)[-1]
        )
        self.client.post(
            f"/tournaments/{tid}/combos",
            data={"line_type": "BX_UX", "blade_name": "Wizard Rod", "ratchet_name": "9-60", "bit_name": "Ball"},
        )
        self.client.post(
            f"/tournaments/{tid}/rounds",
            data={"label": "Swiss 1", "result": "win", "opponent": "Ahmet"},
        )
        self.client.post(
            f"/tournaments/{tid}/rounds",
            data={"label": "Swiss 2", "result": "loss", "opponent": "ahmet"},
        )

        with self.SessionTesting() as db:
            combo_id = db.query(DeckCombo).filter_by(tournament_id=tid).one().id
            rounds = db.query(Round).filter_by(tournament_id=tid).order_by(Round.round_order.asc()).all()
            r1_id, r2_id = rounds[0].id, rounds[1].id

        # Record +3 Xtreme and +1 Spin taken in Round 1 -> total 4
        r_x = self.client.post(
            f"/tournaments/{tid}/scores/finish",
            data={"round_id": str(r1_id), "combo_id": str(combo_id), "side": "taken", "finish_type": "xtreme", "delta": "1"},
        )
        self.assertEqual(r_x.status_code, 200)
        self.assertEqual(r_x.json()["value"], 3)
        self.assertEqual(r_x.json()["finishes"]["xtreme"], 1)

        r_s = self.client.post(
            f"/tournaments/{tid}/scores/finish",
            data={"round_id": str(r1_id), "combo_id": str(combo_id), "side": "taken", "finish_type": "spin", "delta": "1"},
        )
        self.assertEqual(r_s.json()["value"], 4)

        # Undo Spin (-1) -> back to 3
        r_undo = self.client.post(
            f"/tournaments/{tid}/scores/finish",
            data={"round_id": str(r1_id), "combo_id": str(combo_id), "side": "taken", "finish_type": "spin", "delta": "-1"},
        )
        self.assertEqual(r_undo.json()["value"], 3)
        self.assertEqual(r_undo.json()["finishes"]["spin"], 0)

        # Record 2 Burst given in Round 2 -> 4 given points (100% Burst)
        self.client.post(
            f"/tournaments/{tid}/scores/finish",
            data={"round_id": str(r2_id), "combo_id": str(combo_id), "side": "given", "finish_type": "burst", "delta": "1"},
        )
        r_b2 = self.client.post(
            f"/tournaments/{tid}/scores/finish",
            data={"round_id": str(r2_id), "combo_id": str(combo_id), "side": "given", "finish_type": "burst", "delta": "1"},
        )
        self.assertEqual(r_b2.json()["value"], 4)
        self.assertEqual(r_b2.json()["finishes"]["burst"], 2)

        # Invalid finish type rejected
        r_bad = self.client.post(
            f"/tournaments/{tid}/scores/finish",
            data={"round_id": str(r1_id), "combo_id": str(combo_id), "side": "taken", "finish_type": "mega", "delta": "1"},
        )
        self.assertEqual(r_bad.status_code, 400)

        # Verify Analytics shows Finish Breakdown & merged H2H Opponent ("Ahmet" + "ahmet" = 2 matches, 1G-1M, 50.0%)
        an_html = self.client.get("/analytics").text
        self.assertIn("Finish Tipi Dağılımı", an_html)
        self.assertIn("Verilen Burst: 2 (%100.0)", an_html)
        self.assertIn("Rakiplere Karşı Performans (H2H)", an_html)
        self.assertIn("1G-1M", an_html)
        self.assertIn("%50.0", an_html)

        # Verify mobile bottom nav & finish pad present on tournament page
        t_html = self.client.get(f"/tournaments/{tid}").text
        self.assertIn("bx-mobile-nav", t_html)
        self.assertIn("qs-cnt-xtreme", t_html)
        self.assertIn("1X", t_html)

    def test_meta_parser_inventory_matching_and_quick_add(self) -> None:
        # Test SvelteKit devalue payload parsing
        sample_payload = {
            "nodes": [
                {"type": "data", "data": [{"namePref": 1}, "tt"]},
                {
                    "type": "data",
                    "data": [
                        {"scope": 1, "combos": 6},
                        {"tournaments": 2, "entries": 3, "comboSlots": 4, "lastDate": 5},
                        100,
                        300,
                        900,
                        "2026-12-05",
                        [7],
                        {"combo": 8, "games": 20, "wins": 21, "conversion": 22, "pickRate": 23, "tier": 24, "rank": 25},
                        {"id": 9, "displayName": 10, "blade": 11, "ratchet": 15, "bit": 17, "lockchip": -1, "overblade": -1, "assist": -1},
                        "wizard-rod-9-60-ball",
                        "Wizard Rod 9-60B",
                        {"name": 12, "nameHasbro": 13, "type": 14, "line": 19, "image": -1},
                        "Wizard Rod",
                        "Wand Wizard",
                        "stamina",
                        {"name": 16},
                        "9-60",
                        {"name": 18},
                        "Ball",
                        "UX",
                        50,
                        20,
                        0.4,
                        0.12,
                        "X",
                        1,
                    ],
                },
            ]
        }
        scope, parsed = parse_beywatch_payload(sample_payload)
        self.assertEqual(scope["tournaments"], 100)
        self.assertEqual(len(parsed), 1)
        self.assertEqual(parsed[0]["display_name"], "Wizard Rod 9-60B")
        self.assertEqual(parsed[0]["conversion"], 40.0)

        # Seed MetaCombo rows: 1 ready (owned parts) + 1 one_away (missing Hexa)
        with self.SessionTesting() as db:
            db.add(MetaSyncInfo(id=1, tournaments_count=100, entries_count=300, combo_slots_count=900, last_event_date="2026-12-05"))
            db.add_all(
                [
                    MetaCombo(
                        external_id="wizard-rod-9-60-ball",
                        display_name="Wizard Rod 9-60B",
                        line_type="BX_UX",
                        blade_name="Wizard Rod",
                        blade_alt_name="Wand Wizard",
                        ratchet_name="9-60",
                        bit_name="Ball",
                        games=50,
                        wins=20,
                        conversion=40.0,
                        tier="X",
                        rank=1,
                    ),
                    MetaCombo(
                        external_id="wizard-rod-9-60-hexa",
                        display_name="Wizard Rod 9-60H",
                        line_type="BX_UX",
                        blade_name="Wizard Rod",
                        ratchet_name="9-60",
                        bit_name="Hexa",
                        games=40,
                        wins=15,
                        conversion=37.5,
                        tier="S",
                        rank=2,
                    ),
                ]
            )
            db.commit()

        # Check /meta readiness filters (check filtered table body specifically since Strategy Card lists upgrade samples above)
        r_ready = self.client.get("/meta", params={"readiness": "ready"})
        self.assertEqual(r_ready.status_code, 200)
        tbody_ready = r_ready.text.split("<tbody", 1)[1]
        self.assertIn("Wizard Rod 9-60B", tbody_ready)
        self.assertNotIn("Wizard Rod 9-60H", tbody_ready)

        r_one = self.client.get("/meta", params={"readiness": "one_away"})
        self.assertEqual(r_one.status_code, 200)
        tbody_one = r_one.text.split("<tbody", 1)[1]
        self.assertIn("Wizard Rod 9-60H", tbody_one)
        self.assertNotIn("Wizard Rod 9-60B", tbody_one)

        self.assertEqual(self.client.get("/meta/sync/status").status_code, 200)

        # 1-click add MetaCombo (including creating missing 'Hexa' part cleanly) into a tournament
        tid = int(
            self.client.post(
                "/tournaments",
                data={"name": "Meta Cup", "event_date": "2026-12-06"},
                follow_redirects=False,
            ).headers["location"].rsplit("/", 1)[-1]
        )
        with self.SessionTesting() as db:
            mc_hexa_id = db.query(MetaCombo).filter_by(external_id="wizard-rod-9-60-hexa").one().id

        r_add = self.client.post(
            f"/meta/{mc_hexa_id}/add-to-tournament",
            data={"tournament_id": str(tid)},
            follow_redirects=False,
        )
        self.assertEqual(r_add.status_code, 303)
        self.assertEqual(r_add.headers["location"], f"/tournaments/{tid}")

        with self.SessionTesting() as db:
            added_combo = db.query(DeckCombo).filter_by(tournament_id=tid).one()
            self.assertEqual(added_combo.display_name, "Wizard Rod 9-60 Hexa")
            hexa_part = db.query(Part).filter_by(name="Hexa").one()
            self.assertEqual(hexa_part.source, "meta")

        # Test Strategy Pack: Personal Score vs Global Meta, Upgrade Suggestions & Recommended 3on3 Launch
        with self.SessionTesting() as db:
            # Add extra owned parts so we can form 2 disjoint ready combos + 2 one_away combos missing Low Rush
            db.add(
                MetaCombo(
                    external_id="phoenix-wing-3-60-rush",
                    display_name="Phoenix Wing 3-60R",
                    line_type="BX_UX",
                    blade_name="Phoenix Wing",
                    ratchet_name="3-60",
                    bit_name="Rush",
                    games=60,
                    wins=25,
                    conversion=41.7,
                    tier="X",
                    rank=2,
                )
            )
            db.add(
                MetaCombo(
                    external_id="phoenix-wing-3-60-low-rush",
                    display_name="Phoenix Wing 3-60LR",
                    line_type="BX_UX",
                    blade_name="Phoenix Wing",
                    ratchet_name="3-60",
                    bit_name="Low Rush",
                    games=70,
                    wins=30,
                    conversion=42.9,
                    tier="X",
                    rank=3,
                )
            )
            db.add(
                MetaCombo(
                    external_id="wizard-rod-9-60-low-rush",
                    display_name="Wizard Rod 9-60LR",
                    line_type="BX_UX",
                    blade_name="Wizard Rod",
                    ratchet_name="9-60",
                    bit_name="Low Rush",
                    games=55,
                    wins=22,
                    conversion=40.0,
                    tier="S",
                    rank=4,
                )
            )
            db.commit()

        # Play Wizard Rod 9-60 Ball in a tournament and score +5 so personal badge shows on /meta
        self.client.post(
            f"/tournaments/{tid}/combos",
            data={"line_type": "BX_UX", "blade_name": "Wizard Rod", "ratchet_name": "9-60", "bit_name": "Ball"},
        )
        self.client.post(
            f"/tournaments/{tid}/rounds",
            data={"label": "Swiss 1", "result": "win"},
        )
        with self.SessionTesting() as db:
            wr_combo = db.query(DeckCombo).filter_by(tournament_id=tid, display_name="Wizard Rod 9-60 Ball").one()
            rnd = db.query(Round).filter_by(tournament_id=tid).one()
            wr_cid, r_id = wr_combo.id, rnd.id
        self.client.post(
            f"/tournaments/{tid}/scores",
            data={"round_id": str(r_id), "combo_id": str(wr_cid), "field": "taken", "value": "5"},
        )

        meta_html = self.client.get("/meta").text
        self.assertIn("Önerilen 3on3 Deste", meta_html)
        self.assertIn("Hangi Parçayı Almalıyım?", meta_html)
        self.assertIn("Low Rush", meta_html)
        self.assertIn("+2 kombo", meta_html)
        self.assertIn("2 X/S-Tier", meta_html)
        self.assertIn("+5", meta_html)

        # Launch a new 3on3 tournament directly from recommended combos
        with self.SessionTesting() as db:
            mc1 = db.query(MetaCombo).filter_by(external_id="wizard-rod-9-60-ball").one().id
            mc2 = db.query(MetaCombo).filter_by(external_id="phoenix-wing-3-60-rush").one().id
        r_launch = self.client.post(
            "/meta/create-recommended-deck",
            data={"meta_ids": [str(mc1), str(mc2)], "tournament_name": "Auto Meta 3on3"},
            follow_redirects=False,
        )
        self.assertEqual(r_launch.status_code, 303)
        new_tid = int(r_launch.headers["location"].rsplit("/", 1)[-1])
        with self.SessionTesting() as db:
            new_t = db.get(Tournament, new_tid)
            self.assertEqual(new_t.name, "Auto Meta 3on3")
            new_combos = db.query(DeckCombo).filter_by(tournament_id=new_tid).all()
            self.assertEqual(len(new_combos), 2)

    def test_sparring_synergy_filters_and_json_restore(self) -> None:
        # 1. Sparring session CRUD + finish counters
        r_sp_create = self.client.post(
            "/sparring",
            data={"combo_a": "Wizard Rod 9-60B", "combo_b": "Phoenix Wing 3-60R", "notes": "10 mac testi"},
            follow_redirects=False,
        )
        self.assertEqual(r_sp_create.status_code, 303)
        with self.SessionTesting() as db:
            sp_id = db.query(SparringSession).one().id

        r_a = self.client.post(
            f"/sparring/{sp_id}/finish",
            data={"side": "a", "finish_type": "xtreme", "delta": "1"},
        )
        self.assertEqual(r_a.status_code, 200)
        self.assertEqual(r_a.json()["a"]["pts"], 3)
        self.assertEqual(r_a.json()["total_matches"], 1)

        r_b = self.client.post(
            f"/sparring/{sp_id}/finish",
            data={"side": "b", "finish_type": "burst", "delta": "1"},
        )
        self.assertEqual(r_b.json()["b"]["pts"], 2)
        self.assertEqual(r_b.json()["a"]["win_pct"], 50.0)

        sp_html = self.client.get("/sparring").text
        self.assertIn("Wizard Rod 9-60B", sp_html)
        self.assertIn("10 mac testi", sp_html)

        self.client.post(f"/sparring/{sp_id}/delete", follow_redirects=False)
        with self.SessionTesting() as db:
            self.assertIsNone(db.get(SparringSession, sp_id))

        # 2. Inventory unweighed filter
        self.client.post(
            "/parts",
            data={"name": "Unweighed Bit", "category": "bit", "line": "UX", "owned": "1"},
            follow_redirects=False,
        )
        r_unw = self.client.get("/parts", params={"owned_only": "1", "unweighed": "1"})
        self.assertEqual(r_unw.status_code, 200)
        self.assertIn("Unweighed Bit", r_unw.text)
        self.assertNotIn("Wizard Rod", r_unw.text)

        # 3. Home format & search filters + Analytics Synergies
        tid1 = int(
            self.client.post(
                "/tournaments",
                data={"name": "Alpha 3on3", "event_date": "2026-12-05", "format_type": "3on3"},
                follow_redirects=False,
            ).headers["location"].rsplit("/", 1)[-1]
        )
        self.client.post(
            "/tournaments",
            data={"name": "Beta Duel", "event_date": "2026-12-06", "format_type": "1v1"},
            follow_redirects=False,
        )
        r_fmt = self.client.get("/", params={"fmt": "1v1"})
        self.assertIn("Beta Duel", r_fmt.text)
        self.assertNotIn("Alpha 3on3", r_fmt.text)

        # Add combo + round + score in tid1 to populate Synergy tables
        self.client.post(
            f"/tournaments/{tid1}/combos",
            data={"line_type": "BX_UX", "blade_name": "Wizard Rod", "ratchet_name": "9-60", "bit_name": "Ball"},
        )
        self.client.post(f"/tournaments/{tid1}/rounds", data={"label": "Swiss 1", "result": "win"})
        with self.SessionTesting() as db:
            cid = db.query(DeckCombo).filter_by(tournament_id=tid1).one().id
            rid = db.query(Round).filter_by(tournament_id=tid1).one().id
        self.client.post(
            f"/tournaments/{tid1}/scores",
            data={"round_id": str(rid), "combo_id": str(cid), "field": "taken", "value": "3"},
        )
        an_html = self.client.get("/analytics").text
        self.assertIn("Blade + Bit Sinerjileri", an_html)
        self.assertIn("Wizard Rod + Ball", an_html)
        self.assertIn("9-60 + Ball", an_html)

        # 4. JSON Backup Restore (idempotent merge)
        backup_payload = {
            "parts": [
                {"name": "Unweighed Bit", "category": "bit", "line": "UX", "weight_g": 2.45, "owned": True},
                {"name": "Imported Blade", "category": "blade", "line": "UX", "weight_g": 36.8, "owned": True},
            ],
            "tournaments": [
                {
                    "name": "Restored Cup",
                    "event_date": "2026-11-20",
                    "format_type": "3on3",
                    "placement": "1. Lik",
                    "combos": [
                        {
                            "id": 99,
                            "slot_order": 1,
                            "line_type": "BX_UX",
                            "display_name": "Imported Blade 9-60 Ball",
                            "parts": [
                                {"role": "blade", "part_name": "Imported Blade"},
                                {"role": "ratchet", "part_name": "9-60"},
                                {"role": "bit", "part_name": "Ball"},
                            ],
                        }
                    ],
                    "rounds": [
                        {
                            "round_order": 1,
                            "label": "Final",
                            "is_win": True,
                            "opponent": "Rakip",
                            "scores": [{"deck_combo_id": 99, "taken": 4, "given": 1, "xtreme_taken": 1, "spin_taken": 1}],
                        }
                    ],
                }
            ],
        }
        raw_json = json.dumps(backup_payload).encode("utf-8")
        r_imp1 = self.client.post(
            "/import/json",
            data={"include_tournaments": "1"},
            files={"backup_file": ("backup.json", raw_json, "application/json")},
            follow_redirects=True,
        )
        self.assertEqual(r_imp1.status_code, 200)
        self.assertIn("1 yeni turnuva eklendi", r_imp1.text)

        # Importing same backup again must not duplicate Restored Cup
        r_imp2 = self.client.post(
            "/import/json",
            data={"include_tournaments": "1"},
            files={"backup_file": ("backup.json", raw_json, "application/json")},
            follow_redirects=True,
        )
        self.assertIn("0 yeni turnuva eklendi", r_imp2.text)

        with self.SessionTesting() as db:
            restored_bit = db.query(Part).filter_by(name="Unweighed Bit").one()
            up_bit = db.query(UserPart).filter_by(part_id=restored_bit.id).one()
            self.assertEqual(up_bit.weight_g, 2.45)
            restored_t = db.query(Tournament).filter_by(name="Restored Cup").one()
            self.assertEqual(restored_t.placement, "1. Lik")

    def test_club_league_players_leaderboard_and_filters(self) -> None:
        # Add two club players
        self.client.post("/league/players", data={"name": "Arda", "tag": "ARD", "color": "#76E600"})
        self.client.post("/league/players", data={"name": "Mehmet", "tag": "MHM", "color": "#00D4FF"})

        with self.SessionTesting() as db:
            arda_id = db.query(Player).filter_by(name="Arda").one().id
            mehmet_id = db.query(Player).filter_by(name="Mehmet").one().id

        # Create assigned tournaments + 1 unassigned
        t_arda = int(
            self.client.post(
                "/tournaments",
                data={"name": "Arda Cup", "event_date": "2026-12-05", "format_type": "3on3", "placement": "1. Lik", "player_id": str(arda_id)},
                follow_redirects=False,
            ).headers["location"].rsplit("/", 1)[-1]
        )
        t_mehmet = int(
            self.client.post(
                "/tournaments",
                data={"name": "Mehmet Cup", "event_date": "2026-12-06", "format_type": "3on3", "player_id": str(mehmet_id)},
                follow_redirects=False,
            ).headers["location"].rsplit("/", 1)[-1]
        )
        self.client.post(
            "/tournaments",
            data={"name": "Legacy Cup", "event_date": "2026-11-01", "format_type": "3on3"},
            follow_redirects=False,
        )

        # Add a winning round for Arda
        self.client.post(
            f"/tournaments/{t_arda}/combos",
            data={"line_type": "BX_UX", "blade_name": "Wizard Rod", "ratchet_name": "9-60", "bit_name": "Ball"},
        )
        self.client.post(f"/tournaments/{t_arda}/rounds", data={"label": "Final", "result": "win"})
        with self.SessionTesting() as db:
            cid = db.query(DeckCombo).filter_by(tournament_id=t_arda).one().id
            rid = db.query(Round).filter_by(tournament_id=t_arda).one().id
        self.client.post(
            f"/tournaments/{t_arda}/scores",
            data={"round_id": str(rid), "combo_id": str(cid), "field": "taken", "value": "4"},
        )

        # Assign unassigned Legacy Cup to Mehmet
        r_assign = self.client.post("/league/assign-unassigned", data={"player_id": str(mehmet_id)}, follow_redirects=True)
        self.assertEqual(r_assign.status_code, 200)
        self.assertIn("1 atanmamış turnuva Mehmet", r_assign.text)

        # Check league leaderboard & Home / Analytics player filtering
        league_html = self.client.get("/league").text
        self.assertIn("Kulüp Liderlik Tablosu", league_html)
        self.assertIn("Arda", league_html)
        self.assertIn("Mehmet", league_html)
        self.assertIn("Wizard Rod 9-60 Ball", league_html)

        home_arda = self.client.get("/", params={"player_id": str(arda_id)}).text
        self.assertIn("Arda Cup", home_arda)
        self.assertNotIn("Mehmet Cup", home_arda)
        self.assertIn(f"player_id={arda_id}", home_arda)

        an_mehmet = self.client.get("/analytics", params={"player_id": str(mehmet_id)}).text
        self.assertIn("Mehmet Cup", an_mehmet)
        self.assertNotIn("Arda Cup", an_mehmet)

        # Deleting a player preserves their tournaments
        self.client.post(f"/league/players/{mehmet_id}/delete", follow_redirects=False)
        with self.SessionTesting() as db:
            self.assertIsNone(db.get(Player, mehmet_id))
            kept = db.get(Tournament, t_mehmet)
            self.assertIsNotNone(kept)
            self.assertIsNone(kept.player_id)

    def test_v2_full_backup_export_and_idempotent_restore(self) -> None:
        self.client.post("/league/players", data={"name": "Ege", "tag": "EGE", "color": "#FF6B00"})
        with self.SessionTesting() as db:
            ege_id = db.query(Player).filter_by(name="Ege").one().id
        self.client.post(
            "/tournaments",
            data={"name": "Ege Cup", "event_date": "2026-12-06", "format_type": "3on3", "player_id": str(ege_id)},
            follow_redirects=False,
        )
        self.client.post(
            "/sparring",
            data={"combo_a": "Wizard Rod 9-60B", "combo_b": "Phoenix Wing 3-60R", "notes": "Yedek testi"},
            follow_redirects=False,
        )
        with self.SessionTesting() as db:
            sp_id = db.query(SparringSession).one().id
        self.client.post(f"/sparring/{sp_id}/finish", data={"side": "a", "finish_type": "over", "delta": "1"})

        exported = self.client.get("/export/json").json()
        self.assertEqual(exported["schema_version"], 3)
        self.assertEqual(len(exported["players"]), 1)
        self.assertEqual(exported["players"][0]["name"], "Ege")
        self.assertEqual(exported["tournaments"][0]["player_name"], "Ege")
        self.assertEqual(len(exported["sparring_sessions"]), 1)
        self.assertEqual(exported["sparring_sessions"][0]["a_over"], 1)

        # Clear players, tournaments, sparring and restore cleanly from exported JSON
        with self.SessionTesting() as db:
            db.query(Tournament).delete()
            db.query(Player).delete()
            db.query(SparringSession).delete()
            db.commit()

        raw = json.dumps(exported).encode("utf-8")
        r_res = self.client.post(
            "/import/json",
            data={"include_tournaments": "1"},
            files={"backup_file": ("v2.json", raw, "application/json")},
            follow_redirects=True,
        )
        self.assertEqual(r_res.status_code, 200)
        self.assertIn("1 oyuncu", r_res.text)
        self.assertIn("1 test maçı", r_res.text)

        # Second import must be idempotent (no duplicates)
        self.client.post(
            "/import/json",
            data={"include_tournaments": "1"},
            files={"backup_file": ("v2.json", raw, "application/json")},
            follow_redirects=True,
        )
        with self.SessionTesting() as db:
            self.assertEqual(db.query(Player).count(), 1)
            self.assertEqual(db.query(Tournament).count(), 1)
            self.assertEqual(db.query(SparringSession).count(), 1)
            t = db.query(Tournament).one()
            self.assertIsNotNone(t.player_id)
            self.assertEqual(db.get(Player, t.player_id).name, "Ege")

    def test_combo_lab_simulator_and_tournament_launch(self) -> None:
        r_lab = self.client.get("/lab")
        self.assertEqual(r_lab.status_code, 200)
        self.assertIn("Kombo Laboratuvarı", r_lab.text)
        self.assertIn("Wizard Rod", r_lab.text)

        # Empty submission redirects with friendly error
        r_empty = self.client.post(
            "/lab/create-tournament",
            data={"tournament_name": "Empty Lab", "event_date": "2026-12-06"},
            follow_redirects=True,
        )
        self.assertIn("en az 1 eksiksiz kombo", r_empty.text)

        # Launch a 3on3 tournament with 2 BX/UX combos + 1 CX combo
        r_create = self.client.post(
            "/lab/create-tournament",
            data={
                "tournament_name": "Lab Test 3on3",
                "event_date": "2026-12-06",
                "format_type": "3on3",
                "slot_1_line_type": "BX_UX",
                "slot_1_blade": "Wizard Rod",
                "slot_1_ratchet": "9-60",
                "slot_1_bit": "Ball",
                "slot_2_line_type": "BX_UX",
                "slot_2_blade": "Phoenix Wing",
                "slot_2_ratchet": "3-60",
                "slot_2_bit": "Rush",
                "slot_3_line_type": "CX",
                "slot_3_lock_chip": "Perseus",
                "slot_3_main_blade": "Dark",
                "slot_3_assist_blade": "Bumper",
                "slot_3_ratchet": "9-60",
                "slot_3_bit": "Ball",
            },
            follow_redirects=False,
        )
        self.assertEqual(r_create.status_code, 303)
        tid = int(r_create.headers["location"].rsplit("/", 1)[-1])

        with self.SessionTesting() as db:
            combos = db.query(DeckCombo).filter_by(tournament_id=tid).order_by(DeckCombo.slot_order.asc()).all()
            self.assertEqual(len(combos), 3)
            self.assertEqual(combos[0].display_name, "Wizard Rod 9-60 Ball")
            self.assertEqual(combos[1].display_name, "Phoenix Wing 3-60 Rush")
            self.assertEqual(combos[2].display_name, "Perseus Dark Bumper 9-60 Ball")

        # Pre-loading Lab from that tournament renders cleanly
        r_from = self.client.get("/lab", params={"from_tournament": str(tid)})
        self.assertEqual(r_from.status_code, 200)
        self.assertIn("Perseus", r_from.text)

    def test_club_swiss_and_round_robin_runner(self) -> None:
        # Create 3 club players (odd count tests BYE handling in both Swiss & Round-Robin!)
        for pname in ("Arda", "Can", "Deniz"):
            self.client.post("/league/players", data={"name": pname})
        with self.SessionTesting() as db:
            pids = [str(p.id) for p in db.query(Player).order_by(Player.name.asc()).all()]

        # 1. Swiss Event with 3 players
        r_sw = self.client.post(
            "/league/events",
            data={
                "name": "Cumartesi Swiss",
                "event_date": "2026-12-06",
                "format_type": "swiss",
                "points_to_win": "4",
                "player_ids": pids,
            },
            follow_redirects=False,
        )
        self.assertEqual(r_sw.status_code, 303)
        sw_id = int(r_sw.headers["location"].rsplit("/", 1)[-1])

        with self.SessionTesting() as db:
            r1_matches = db.query(ClubMatch).filter_by(event_id=sw_id, round_num=1).all()
            self.assertEqual(len(r1_matches), 2)
            bye_matches = [m for m in r1_matches if m.is_bye]
            real_matches = [m for m in r1_matches if not m.is_bye]
            self.assertEqual(len(bye_matches), 1)
            self.assertEqual(len(real_matches), 1)
            self.assertTrue(bye_matches[0].completed)
            r1_mid = real_matches[0].id
            r1_pair = frozenset((real_matches[0].participant_a_id, real_matches[0].participant_b_id))
            r1_bye_pid = bye_matches[0].participant_a_id

        # Trying next round before R1 real match is scored must not create R2
        self.client.post(f"/league/events/{sw_id}/next-round", follow_redirects=False)
        with self.SessionTesting() as db:
            self.assertEqual(db.query(ClubMatch).filter_by(event_id=sw_id, round_num=2).count(), 0)

        # Record R1 match result (4-2)
        self.client.post(
            f"/league/events/{sw_id}/matches/{r1_mid}",
            data={"score_a": "4", "score_b": "2"},
            follow_redirects=False,
        )

        # Generate Swiss Round 2 — must give BYE to a different player and avoid R1 rematch
        self.client.post(f"/league/events/{sw_id}/next-round", follow_redirects=False)
        with self.SessionTesting() as db:
            r2_matches = db.query(ClubMatch).filter_by(event_id=sw_id, round_num=2).all()
            self.assertEqual(len(r2_matches), 2)
            r2_bye = [m for m in r2_matches if m.is_bye][0]
            r2_real = [m for m in r2_matches if not m.is_bye][0]
            self.assertNotEqual(r2_bye.participant_a_id, r1_bye_pid)
            self.assertNotEqual(frozenset((r2_real.participant_a_id, r2_real.participant_b_id)), r1_pair)

        ev_html = self.client.get(f"/league/events/{sw_id}").text
        self.assertIn("Cumartesi Swiss", ev_html)
        self.assertIn("Canlı Puan Tablosu", ev_html)
        self.assertIn("BYE", ev_html)

        # Toggle complete + delete
        self.client.post(f"/league/events/{sw_id}/toggle-status", follow_redirects=False)
        with self.SessionTesting() as db:
            self.assertEqual(db.get(ClubEvent, sw_id).status, "completed")

        # 2. Round-Robin Event with 3 players -> 3 rounds, every pair plays once
        r_rr = self.client.post(
            "/league/events",
            data={
                "name": "Pazar Round Robin",
                "event_date": "2026-12-06",
                "format_type": "round_robin",
                "points_to_win": "4",
                "player_ids": pids,
            },
            follow_redirects=False,
        )
        self.assertEqual(r_rr.status_code, 303)
        rr_id = int(r_rr.headers["location"].rsplit("/", 1)[-1])
        with self.SessionTesting() as db:
            rr_matches = db.query(ClubMatch).filter_by(event_id=rr_id).all()
            real_pairs = {
                frozenset((m.participant_a_id, m.participant_b_id))
                for m in rr_matches
                if not m.is_bye and m.participant_b_id is not None
            }
            # 3 players -> 3 unique matchups + 3 byes across 3 rounds
            self.assertEqual(len(real_pairs), 3)
            self.assertEqual(sum(1 for m in rr_matches if m.is_bye), 3)

        # Delete events cleanly
        self.client.post(f"/league/events/{sw_id}/delete", follow_redirects=False)
        self.client.post(f"/league/events/{rr_id}/delete", follow_redirects=False)
        with self.SessionTesting() as db:
            self.assertEqual(db.query(ClubEvent).count(), 0)

    def test_security_headers_gzip_wishlist_usage_counter_and_club_backup(self) -> None:
        # 1. Security headers + Static Cache-Control + GZip compression
        r_home = self.client.get("/", headers={"Accept-Encoding": "gzip"})
        self.assertEqual(r_home.status_code, 200)
        self.assertEqual(r_home.headers.get("x-content-type-options"), "nosniff")
        self.assertEqual(r_home.headers.get("x-frame-options"), "DENY")
        self.assertEqual(r_home.headers.get("referrer-policy"), "strict-origin-when-cross-origin")
        self.assertEqual(r_home.headers.get("content-encoding"), "gzip")

        r_css = self.client.get("/static/app.css")
        self.assertEqual(r_css.status_code, 200)
        self.assertIn("max-age=86400", r_css.headers.get("cache-control", ""))

        # 2. Wishlist toggle via /meta/wishlist-part (creates missing part) & /parts?wishlist=1
        r_meta_wl = self.client.post(
            "/meta/wishlist-part",
            data={"name": "Low Rush", "role": "bit"},
            headers={"HX-Request": "true"},
        )
        self.assertEqual(r_meta_wl.status_code, 200)
        self.assertIn("★ Listede", r_meta_wl.text)

        r_wl_page = self.client.get("/parts", params={"wishlist": "1"})
        self.assertEqual(r_wl_page.status_code, 200)
        self.assertIn("Low Rush", r_wl_page.text)
        self.assertNotIn("Wizard Rod", r_wl_page.text)

        # Marking a wishlisted part as owned automatically clears wishlist (in UserPart)
        with self.SessionTesting() as db:
            lr_id = db.query(Part).filter_by(name="Low Rush").one().id
        self.client.post(f"/parts/{lr_id}/toggle-owned")
        with self.SessionTesting() as db:
            up_lr = db.query(UserPart).filter_by(part_id=lr_id).one()
            self.assertTrue(up_lr.owned)
            self.assertFalse(up_lr.wishlist)

        # Toggle wishlist directly on /parts/{id}/toggle-wishlist
        r_wl_tog = self.client.post(f"/parts/{lr_id}/toggle-wishlist")
        self.assertEqual(r_wl_tog.status_code, 200)
        self.assertIn("★", r_wl_tog.text)

        # 3. PartMatcher batch safety when two MetaCombos share a brand-new missing part
        with self.SessionTesting() as db:
            mc_a = MetaCombo(
                external_id="dup-a",
                display_name="Wizard Rod 9-60 Elevate",
                line_type="BX_UX",
                blade_name="Wizard Rod",
                ratchet_name="9-60",
                bit_name="Elevate",
                games=30,
                wins=12,
                conversion=40.0,
                tier="S",
                rank=5,
            )
            mc_b = MetaCombo(
                external_id="dup-b",
                display_name="Phoenix Wing 3-60 Elevate",
                line_type="BX_UX",
                blade_name="Phoenix Wing",
                ratchet_name="3-60",
                bit_name="Elevate",
                games=25,
                wins=10,
                conversion=40.0,
                tier="A",
                rank=6,
            )
            db.add_all([mc_a, mc_b])
            db.commit()
            mc_a_id, mc_b_id = mc_a.id, mc_b.id

        r_batch = self.client.post(
            "/meta/create-recommended-deck",
            data={"meta_ids": [str(mc_a_id), str(mc_b_id)], "tournament_name": "Shared Missing Part Cup"},
            follow_redirects=False,
        )
        self.assertEqual(r_batch.status_code, 303)
        batch_tid = int(r_batch.headers["location"].rsplit("/", 1)[-1])

        # 4. Usage counter shows active tournament rounds on /parts
        self.client.post(f"/tournaments/{batch_tid}/rounds", data={"label": "R1", "result": "win"})
        with self.SessionTesting() as db:
            first_cid = db.query(DeckCombo).filter_by(tournament_id=batch_tid).first().id
            rnd_id = db.query(Round).filter_by(tournament_id=batch_tid).one().id
        self.client.post(
            f"/tournaments/{batch_tid}/scores",
            data={"round_id": str(rnd_id), "combo_id": str(first_cid), "field": "taken", "value": "3"},
        )
        parts_html = self.client.get("/parts").text
        self.assertIn("1 tur", parts_html)

        # 5. Club Event JSON export & idempotent restore
        for pname in ("Kaan", "Berk"):
            self.client.post("/league/players", data={"name": pname})
        with self.SessionTesting() as db:
            pids = [str(p.id) for p in db.query(Player).filter(Player.name.in_(["Kaan", "Berk"])).all()]
        r_ev = self.client.post(
            "/league/events",
            data={"name": "Backup Swiss", "event_date": "2026-12-06", "format_type": "swiss", "player_ids": pids},
            follow_redirects=False,
        )
        ev_id = int(r_ev.headers["location"].rsplit("/", 1)[-1])
        with self.SessionTesting() as db:
            mid = db.query(ClubMatch).filter_by(event_id=ev_id).one().id
        self.client.post(f"/league/events/{ev_id}/matches/{mid}", data={"score_a": "4", "score_b": "1"})

        exported = self.client.get("/export/json").json()
        self.assertEqual(len(exported["club_events"]), 1)
        self.assertEqual(exported["club_events"][0]["name"], "Backup Swiss")

        with self.SessionTesting() as db:
            db.query(ClubMatch).delete()
            db.query(ClubEvent).delete()
            db.commit()

        raw = json.dumps(exported).encode("utf-8")
        r_imp = self.client.post(
            "/import/json",
            data={"include_tournaments": "1"},
            files={"backup_file": ("v3.json", raw, "application/json")},
            follow_redirects=True,
        )
        self.assertIn("1 kulüp turnuvası", r_imp.text)
        # Re-importing must be idempotent
        self.client.post(
            "/import/json",
            data={"include_tournaments": "1"},
            files={"backup_file": ("v3.json", raw, "application/json")},
            follow_redirects=True,
        )
        with self.SessionTesting() as db:
            self.assertEqual(db.query(ClubEvent).count(), 1)
            restored_m = db.query(ClubMatch).one()
            self.assertEqual(restored_m.score_a, 4)
            self.assertTrue(restored_m.completed)

    def test_multi_user_isolation_invite_register_admin_csrf_and_finish_sync(self) -> None:
        # 1. CSRF Origin rejection on cross-site POST
        r_csrf = self.client.post(
            "/tournaments",
            data={"name": "Evil Cup", "event_date": "2026-12-06"},
            headers={"Origin": "https://evil.example", "Host": "testserver"},
        )
        self.assertEqual(r_csrf.status_code, 403)

        # 2. Manual score edit clears mismatched phantom finishes
        tid_sync = int(
            self.client.post(
                "/tournaments",
                data={"name": "Sync Cup", "event_date": "2026-12-06"},
                follow_redirects=False,
            ).headers["location"].rsplit("/", 1)[-1]
        )
        self.client.post(
            f"/tournaments/{tid_sync}/combos",
            data={"line_type": "BX_UX", "blade_name": "Wizard Rod", "ratchet_name": "9-60", "bit_name": "Ball"},
        )
        self.client.post(f"/tournaments/{tid_sync}/rounds", data={"label": "R1", "result": "win"})
        with self.SessionTesting() as db:
            cid = db.query(DeckCombo).filter_by(tournament_id=tid_sync).one().id
            rid = db.query(Round).filter_by(tournament_id=tid_sync).one().id
        # Record +3 Xtreme, then overwrite score manually to 1 -> xtreme_taken must reset to 0
        self.client.post(
            f"/tournaments/{tid_sync}/scores/finish",
            data={"round_id": str(rid), "combo_id": str(cid), "side": "taken", "finish_type": "xtreme", "delta": "1"},
        )
        self.client.post(
            f"/tournaments/{tid_sync}/scores",
            data={"round_id": str(rid), "combo_id": str(cid), "field": "taken", "value": "1"},
        )
        with self.SessionTesting() as db:
            sc = db.query(RoundScore).filter_by(round_id=rid, deck_combo_id=cid).one()
            self.assertEqual(sc.taken, 1)
            self.assertEqual(sc.xtreme_taken, 0)

        # 3. Enable Multi-User Auth (APP_PASSWORD + INVITE_CODE)
        with patch.object(core_module, "APP_PASSWORD", "adminpass"), patch.object(core_module, "INVITE_CODE", "BXCLUB26"):
            # Admin logs in -> existing Sync Cup & Wizard Rod (35.4g) belong to Admin!
            admin_client = TestClient(main_module.app)
            friend_client = TestClient(main_module.app)
            try:
                r_adm_login = admin_client.post(
                    "/login",
                    data={"username": "admin", "password": "adminpass"},
                    follow_redirects=False,
                )
                self.assertEqual(r_adm_login.status_code, 303)
                self.assertIn("Sync Cup", admin_client.get("/").text)

                # Friend tries wrong invite code -> rejected
                r_bad_inv = friend_client.post(
                    "/register",
                    data={
                        "invite_code": "WRONG",
                        "username": "mehmet",
                        "display_name": "Mehmet",
                        "password": "password123",
                    },
                    follow_redirects=True,
                )
                self.assertIn("Davet kodu geçersiz", r_bad_inv.text)

                # Friend registers with valid invite code -> auto logged in
                r_reg = friend_client.post(
                    "/register",
                    data={
                        "invite_code": "BXCLUB26",
                        "username": "mehmet",
                        "display_name": "Mehmet",
                        "tag": "MHM",
                        "color": "#00D4FF",
                        "password": "password123",
                    },
                    follow_redirects=False,
                )
                self.assertEqual(r_reg.status_code, 303)

                # Isolation: Friend does NOT see Admin's Sync Cup and gets 404 on Admin's tournament
                self.assertNotIn("Sync Cup", friend_client.get("/").text)
                self.assertEqual(friend_client.get(f"/tournaments/{tid_sync}").status_code, 404)

                # Isolation: Friend weighs their OWN Wizard Rod at 35.12g; Admin keeps 35.40g!
                with self.SessionTesting() as db:
                    wr_id = db.query(Part).filter_by(name="Wizard Rod").one().id
                friend_client.post(f"/parts/{wr_id}/toggle-owned")
                friend_client.post(f"/parts/{wr_id}/weight", data={"weight_g": "35.12"})

                self.assertIn("35.12", friend_client.get("/parts", params={"q": "Wizard Rod"}).text)
                self.assertIn("35.40", admin_client.get("/parts", params={"q": "Wizard Rod"}).text)

                # Friend creates own tournament -> both appear in shared Club League!
                friend_client.post(
                    "/tournaments",
                    data={"name": "Mehmet Open", "event_date": "2026-12-06"},
                    follow_redirects=False,
                )
                self.assertNotIn("Mehmet Open", admin_client.get("/").text)
                league_html = admin_client.get("/league").text
                self.assertIn("Mehmet", league_html)
                self.assertIn("Admin", league_html)

                # Non-admin blocked from /admin (403); Admin creates a 3rd user & toggles active
                self.assertEqual(friend_client.get("/admin").status_code, 403)
                self.assertEqual(admin_client.get("/admin").status_code, 200)
                admin_client.post(
                    "/admin/users",
                    data={
                        "username": "can",
                        "display_name": "Can",
                        "password": "canpassword",
                    },
                    follow_redirects=False,
                )
                with self.SessionTesting() as db:
                    mehmet_u = db.query(User).filter_by(username="mehmet").one()
                    mehmet_uid = mehmet_u.id
                    self.assertIsNotNone(db.query(User).filter_by(username="can").one())

                # Friend updates own profile & password on /account
                r_acc = friend_client.post(
                    "/account/profile",
                    data={"display_name": "Mehmet X", "tag": "MHX", "color": "#FF6B00"},
                    follow_redirects=True,
                )
                self.assertIn("Mehmet X", r_acc.text)

                # Admin deactivates Mehmet -> Mehmet loses access immediately
                admin_client.post(f"/admin/users/{mehmet_uid}/toggle-active", follow_redirects=False)
                r_deact = friend_client.get("/", follow_redirects=False)
                self.assertEqual(r_deact.status_code, 303)
                self.assertEqual(r_deact.headers["location"], "/login")
            finally:
                admin_client.close()
                friend_client.close()


if __name__ == "__main__":
    unittest.main()
