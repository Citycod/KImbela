"""Tests for data-driven, preference-aware match percentage calculation."""

from datetime import date, timedelta
from types import SimpleNamespace
import uuid

from extensions import db
from models import MatchmakingPackage, MatchmakingRequest, User
from time_utils import utcnow
from users.user import calculate_match_score


def _user_ns(**overrides):
    defaults = dict(
        id=None,
        dob=date(1995, 1, 1),
        city="Lagos",
        state="Lagos",
        country="Nigeria",
        gender="Female",
        interests="cooking, music, travel",
        religion="Christianity",
        educational_level="Bachelor's",
        marital_status="Single",
        ethnicity="Yoruba",
    )
    defaults.update(overrides)
    age_val = defaults.pop("age", None)
    if age_val is not None:
        defaults["age"] = age_val
    else:
        dob = defaults.get("dob")
        if dob is not None:
            today = utcnow().date()
            defaults["age"] = (
                today.year
                - dob.year
                - ((today.month, today.day) < (dob.month, dob.day))
            )
        else:
            defaults["age"] = None
    return SimpleNamespace(**defaults)


def test_matching_profiles_without_explicit_preferences_score_high():
    viewer = _user_ns(
        id=1,
        interests="cooking, music, travel",
        city="Lagos",
        state="Lagos",
        country="Nigeria",
        age=30,
    )
    target = _user_ns(
        id=2,
        interests="cooking, music, travel",
        city="Lagos",
        state="Lagos",
        country="Nigeria",
        age=31,
    )

    score = calculate_match_score(viewer, target)
    assert score == 100


def test_mismatching_profiles_receive_zero_without_artificial_floor():
    viewer = _user_ns(
        id=1,
        interests="chess, astronomy",
        city="Lagos",
        state="Lagos",
        country="Nigeria",
        age=24,
    )
    target = _user_ns(
        id=2,
        interests="football, baking",
        city="London",
        state="Greater London",
        country="United Kingdom",
        age=55,
    )

    score = calculate_match_score(viewer, target)
    assert score == 0


def test_sensitive_attributes_not_treated_as_automatic_advantages():
    viewer_a = _user_ns(
        id=1,
        interests="reading, hiking",
        city="Abuja",
        state="FCT",
        country="Nigeria",
        age=30,
        religion="Christianity",
        educational_level="PhD",
        marital_status="Single",
    )
    same_sensitive = _user_ns(
        id=2,
        interests="reading, hiking",
        city="Abuja",
        state="FCT",
        country="Nigeria",
        age=30,
        religion="Christianity",
        educational_level="PhD",
        marital_status="Single",
    )
    different_sensitive = _user_ns(
        id=3,
        interests="reading, hiking",
        city="Abuja",
        state="FCT",
        country="Nigeria",
        age=30,
        religion="Islam",
        educational_level="High School",
        marital_status="Divorced",
    )

    assert calculate_match_score(viewer_a, same_sensitive) == calculate_match_score(
        viewer_a, different_sensitive
    )


def test_incomplete_profiles_return_none_instead_of_misleading_percentage():
    viewer = _user_ns(
        id=1,
        interests="music, reading",
        city="Lagos",
        state="Lagos",
        country="Nigeria",
        age=29,
    )
    incomplete_target = _user_ns(
        id=2,
        interests=None,
        city="Lagos",
        state="Lagos",
        country="Nigeria",
        age=29,
        bio="Hello",
        occupation="Engineer",
    )
    signup_only_target = _user_ns(
        id=3,
        interests=None,
        city="Lagos",
        state=None,
        country="Nigeria",
        age=None,
    )

    assert calculate_match_score(viewer, incomplete_target) is None
    assert calculate_match_score(viewer, signup_only_target) is None
    assert calculate_match_score(viewer, viewer) is None
    assert calculate_match_score(None, viewer) is None


def test_explicit_matchmaking_preferences_drive_score_in_db(db):
    token = uuid.uuid4().hex[:8]
    pkg = MatchmakingPackage(
        name=f"Pkg-{token}",
        description="Test",
        price=10.0,
        duration_days=30,
        features="Test",
    )
    db.session.add(pkg)
    db.session.flush()

    viewer = User(
        first_name="Viewer",
        last_name=token,
        email=f"viewer-{token}@example.com",
        phone_number=f"+23480{token[:7]}",
        city="Abuja",
        state="FCT",
        country="Nigeria",
        dob=date(1990, 1, 1),
        gender="Male",
        interests="tech",
        religion="Christianity",
        is_active=True,
    )
    viewer.set_password("StrongPass123!")

    ideal_target = User(
        first_name="Ideal",
        last_name=token,
        email=f"ideal-{token}@example.com",
        phone_number=f"+23481{token[:7]}",
        city="Ikeja",
        state="Lagos",
        country="Nigeria",
        dob=date(1996, 1, 1),
        gender="Female",
        interests="cooking, travel",
        religion="Islam",
        ethnicity="Igbo",
        is_active=True,
    )
    ideal_target.set_password("StrongPass123!")

    mismatch_target = User(
        first_name="Mismatch",
        last_name=token,
        email=f"mismatch-{token}@example.com",
        phone_number=f"+23482{token[:7]}",
        city="London",
        state="London",
        country="United Kingdom",
        dob=date(1970, 1, 1),
        gender="Male",
        interests="gaming",
        religion="Buddhism",
        ethnicity="Other",
        is_active=True,
    )
    mismatch_target.set_password("StrongPass123!")

    db.session.add_all([viewer, ideal_target, mismatch_target])
    db.session.flush()

    prefs = MatchmakingRequest(
        user_id=viewer.id,
        package_id=pkg.id,
        min_age=25,
        max_age=35,
        partner_gender="Female",
        partner_religion="Islam",
        partner_ethnicity="Igbo",
        partner_interests='["cooking", "travel"]',
        partner_country="Nigeria",
        partner_state="Lagos",
        partner_city="Ikeja",
        about_you="About me",
        ideal_partner="Ideal",
        status="active",
        end_date=utcnow() + timedelta(days=10),
    )
    db.session.add(prefs)
    db.session.commit()

    assert calculate_match_score(viewer, ideal_target) == 100
    assert calculate_match_score(viewer, mismatch_target) == 0


def test_missing_preferences_and_partial_location_still_score_consistently():
    viewer = _user_ns(
        id=1,
        interests="cooking, music, travel, art",
        city="Lagos",
        state="Lagos",
        country="Nigeria",
        age=30,
    )
    same_state_partial = _user_ns(
        id=2,
        interests="cooking, music",
        city="Lekki",
        state="Lagos",
        country="Nigeria",
        age=33,
    )

    score = calculate_match_score(viewer, same_state_partial)
    # Interests: 2/4 = 0.5 * 40 = 20; Location same state: 0.65 * 30 = 19.5; Age diff 3: 1.0 * 20 = 20
    # Total = 59.5 / 90 = 66%
    assert score == 66
