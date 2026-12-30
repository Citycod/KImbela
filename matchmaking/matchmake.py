from flask import (
    Flask,
    url_for,
    redirect,
    render_template,
    request,
    flash,
    Blueprint,
    session,
    current_app,
    jsonify,
    abort,
)

from models import (
    MatchmakingPackage,
    MatchmakingRequest,
    MatchmakingLike,
    MatchmakingView,
    User,
    FriendRequest,
    friendship,
    MatchmakingPayments,
)
from datetime import datetime, timedelta
import humanize
from sqlalchemy import and_, event, exists, func, or_
from flask_wtf.csrf import generate_csrf
from werkzeug.security import check_password_hash
from flask_login import login_user, logout_user, login_required, current_user
import cloudinary.uploader, os
from dotenv import load_dotenv
import requests, json
from extensions import db, bcrypt
from werkzeug.utils import secure_filename
from utils.age_policy import validate_preferred_age_range, adult_cutoff
import cloudinary.uploader
import cloudinary.utils

from time_utils import utcnow
# from scheduler import (
#     manual_trigger_matchmaking_expiry_check,
#     manual_trigger_expired_matchmaking_check,
# )
import logging, secrets, re
from payments.payment_service import MatchmakingPaymentService
from payments.browse_access import (
    MATCHMAKING_ACCESS_DAYS,
    MATCHMAKING_ACCESS_PRICE_USD,
    BrowseAccessPaymentService,
    complete_browse_payment,
    find_browse_payment,
    get_matchmaking_access_map,
    get_matchmaking_access_status,
    has_matchmaking_access,
    record_browse_payment_status,
)
from payments.pricing import PROFILE_BOOST_PRICE_USD, format_usd
from resend_mail import Message
from extensions import mail

load_dotenv()

env_path = os.path.join(os.path.dirname(__file__), ".env")
load_dotenv(dotenv_path=env_path)

# Cloudinary config
import cloudinary

cloudinary.config(
    cloud_name=os.getenv("CLOUDINARY_CLOUD_NAME"),
    api_key=os.getenv("CLOUDINARY_API_KEY"),
    api_secret=os.getenv("CLOUDINARY_API_SECRET"),
    secure=True,
)

match = Blueprint("match", __name__)


def _require_debug_access():
    """Restrict debug endpoints to admins when explicitly enabled."""
    if not current_user.is_authenticated:
        abort(404)
    if not current_user.is_super_admin:
        abort(404)
    if not current_app.config.get("ENABLE_DEBUG_ROUTES"):
        abort(404)
logger = logging.getLogger(__name__)
logger.setLevel(logging.DEBUG)


# Helper functions
def calculate_age(dob):
    """Calculate age from date of birth"""
    if not dob:
        return 0
    today = utcnow().date()
    return today.year - dob.year - ((today.month, today.day) < (dob.month, dob.day))


def subtract_years(date_value, years):
    """Subtract years from a date while handling leap-day edge cases."""
    try:
        return date_value.replace(year=date_value.year - years)
    except ValueError:
        return date_value.replace(month=2, day=28, year=date_value.year - years)


def _bounded_int_arg(*names, minimum=None, maximum=None, default=None):
    """Return the first valid, bounded integer query argument."""
    for name in names:
        raw_value = request.args.get(name)
        if raw_value in (None, ""):
            continue
        try:
            value = int(raw_value)
        except (TypeError, ValueError):
            continue
        if minimum is not None and value < minimum:
            continue
        if maximum is not None and value > maximum:
            continue
        return value
    return default


def _preferred_age_range(data):
    """Return a validated, user-selected adult preferred age range."""
    if not isinstance(data, dict):
        return None, None, "Preferred age values are required."
    return validate_preferred_age_range(data.get("min_age"), data.get("max_age"))


def _matchmaking_browse_filters():
    """Normalize Browse query parameters while retaining legacy API names."""
    min_age = _bounded_int_arg("age_min", "min_age", minimum=18, maximum=120)
    max_age = _bounded_int_arg("age_max", "max_age", minimum=18, maximum=120)
    if min_age is not None and max_age is not None and min_age > max_age:
        min_age = max_age = None

    gender_aliases = {
        "male": "Male",
        "female": "Female",
        "other": "Other",
        "non-binary": "Non-binary",
    }
    gender = gender_aliases.get(
        request.args.get("gender", "").strip().lower(), ""
    )

    requested_sort = request.args.get(
        "sort", request.args.get("sort_by", "recommended")
    )
    sort_aliases = {
        "recent": "recent",
        "recently_active": "recent",
        "recommended": "recommended",
        "newest": "newest",
        "age_asc": "age_asc",
        "age_desc": "age_desc",
        # Retain the pre-existing API options for external callers.
        "oldest": "oldest",
        "popular": "popular",
        "ending": "ending",
    }

    return {
        "page": _bounded_int_arg("page", minimum=1, default=1),
        "per_page": _bounded_int_arg("per_page", minimum=1, maximum=48, default=12),
        "search": request.args.get("search", "").strip()[:100],
        "min_age": min_age,
        "max_age": max_age,
        "gender": gender,
        "country": request.args.get("country", "").strip()[:50],
        "state": request.args.get("state", "").strip()[:50],
        "city": request.args.get("city", "").strip()[:50],
        "sort": sort_aliases.get(
            (requested_sort or "").strip().lower(), "recommended"
        ),
    }


def allowed_file(filename, allowed_extensions=None):
    """Check if file extension is allowed"""
    if allowed_extensions is None:
        allowed_extensions = {"png", "jpg", "jpeg", "gif", "webp"}
    return "." in filename and filename.rsplit(".", 1)[1].lower() in allowed_extensions


def get_matchmaking_ngn_rate():
    return 1.0


# Main Routes
@match.route("/requests", methods=["GET", "POST"])
@login_required
def requests():
    """Main matchmaking requests page"""
    packages = MatchmakingPackage.query.filter_by(is_active=True).all()
    return render_template(
        "requests.html",
        packages=packages,
        matchmaking_ngn_rate=get_matchmaking_ngn_rate(),
        profile_boost_price_usd=format_usd(PROFILE_BOOST_PRICE_USD),
    )


@match.route("/view_requests", methods=["GET"])
@login_required
def view_requests():
    """Show the Find Your Match experience before or after payment."""
    access = get_matchmaking_access_status(current_user.id)
    return render_template(
        "view_requests.html",
        has_matchmaking_access=access["active"],
        matchmaking_access_expires_at=access["expires_at"],
        matchmaking_access_price_usd=MATCHMAKING_ACCESS_PRICE_USD,
        matchmaking_access_days=MATCHMAKING_ACCESS_DAYS,
    )


@match.route("/create")
@login_required
def create_request():
    """Page to create a new matchmaking request"""
    packages = MatchmakingPackage.query.filter_by(is_active=True).all()
    return render_template(
        "requests.html",
        packages=packages,
        matchmaking_ngn_rate=get_matchmaking_ngn_rate(),
        profile_boost_price_usd=format_usd(PROFILE_BOOST_PRICE_USD),
    )


# API Routes
@match.route("/api/requests", methods=["GET"])
@login_required
def get_requests():
    """API endpoint to get matchmaking requests with filtering and pagination"""
    try:
        filters = _matchmaking_browse_filters()

        current_app.logger.info(
            f"Fetching requests for user {current_user.id} with filters: "
            f"search='{filters['search']}', age={filters['min_age']}-{filters['max_age']}, "
            f"gender='{filters['gender']}', location={filters['country']}/"
            f"{filters['state']}/{filters['city']}, sort='{filters['sort']}'"
        )

        from payments.preview_free_mode import preview_free_mode
        active_payment_statuses = ["completed", "preview_free"] if preview_free_mode() else ["completed"]
        # Base query: only active, verified, and non-expired requests
        query = MatchmakingRequest.query.filter(
            MatchmakingRequest.status == "active",
            MatchmakingRequest.payment_status.in_(active_payment_statuses),
            MatchmakingRequest.end_date > utcnow(),
        )

        # Join with User table to access profile details (age/gender)
        query = query.join(User, MatchmakingRequest.user_id == User.id).options(
            db.joinedload(MatchmakingRequest.user),
            db.joinedload(MatchmakingRequest.package),
        )

        # A block in either direction makes the request ineligible to this viewer.
        user_blocks = User._blocked_users
        blocked_pair = exists().where(
            or_(
                and_(
                    user_blocks.c.blocker_id == current_user.id,
                    user_blocks.c.blocked_id == User.id,
                ),
                and_(
                    user_blocks.c.blocker_id == User.id,
                    user_blocks.c.blocked_id == current_user.id,
                ),
            )
        )
        query = query.filter(~blocked_pair)

        # Apply text search
        if filters["search"]:
            search_pattern = f"%{filters['search']}%"
            query = query.filter(
                db.or_(
                    MatchmakingRequest.about_you.ilike(search_pattern),
                    MatchmakingRequest.ideal_partner.ilike(search_pattern),
                    MatchmakingRequest.your_interests.ilike(search_pattern),
                    MatchmakingRequest.partner_interests.ilike(search_pattern),
                )
            )

        # Age range filter (on user's age, not partner preferences)
        if filters["min_age"] is not None or filters["max_age"] is not None:
            today = utcnow().date()
            if filters["min_age"] is not None:
                max_dob = subtract_years(today, filters["min_age"])
                query = query.filter(User.dob <= max_dob)
            if filters["max_age"] is not None:
                min_dob = subtract_years(
                    today, filters["max_age"] + 1
                ) + timedelta(days=1)
                query = query.filter(User.dob >= min_dob)

        # Gender filter - filter by user's gender, not preferences
        if filters["gender"]:
            query = query.filter(User.gender == filters["gender"])

        # Location filters apply to the displayed profile, not its partner wish-list.
        if filters["country"]:
            query = query.filter(User.country.ilike(filters["country"]))
        if filters["state"]:
            query = query.filter(User.state.ilike(filters["state"]))
        if filters["city"]:
            query = query.filter(User.city.ilike(filters["city"]))

        # Keep the previous newest-first default and add deterministic tie-breakers.
        sort_by = filters["sort"]
        if sort_by == "recent":
            query = query.order_by(User.last_seen.desc(), MatchmakingRequest.id.desc())
        elif sort_by == "oldest":
            query = query.order_by(
                MatchmakingRequest.created_at.asc(), MatchmakingRequest.id.asc()
            )
        elif sort_by == "popular":
            query = query.order_by(
                MatchmakingRequest.likes.desc(), MatchmakingRequest.id.desc()
            )
        elif sort_by == "ending":
            query = query.order_by(
                MatchmakingRequest.end_date.asc(), MatchmakingRequest.id.desc()
            )
        elif sort_by == "age_asc":
            query = query.order_by(User.dob.desc(), MatchmakingRequest.id.desc())
        elif sort_by == "age_desc":
            query = query.order_by(User.dob.asc(), MatchmakingRequest.id.desc())
        else:  # recommended and newest intentionally preserve the old default order
            query = query.order_by(
                MatchmakingRequest.created_at.desc(), MatchmakingRequest.id.desc()
            )

        # Pagination
        pagination = query.paginate(
            page=filters["page"], per_page=filters["per_page"], error_out=False
        )

        request_ids = [item.id for item in pagination.items]
        liked_request_ids = set()
        viewed_request_ids = set()
        if request_ids:
            liked_request_ids = {
                request_id
                for (request_id,) in db.session.query(MatchmakingLike.request_id)
                .filter(
                    MatchmakingLike.user_id == current_user.id,
                    MatchmakingLike.request_id.in_(request_ids),
                )
                .all()
            }
            viewed_request_ids = {
                request_id
                for (request_id,) in db.session.query(MatchmakingView.request_id)
                .filter(
                    MatchmakingView.user_id == current_user.id,
                    MatchmakingView.request_id.in_(request_ids),
                )
                .all()
            }

        requests_data = []
        for req in pagination.items:
            # Skip own request for view tracking
            if req.user_id != current_user.id and req.id not in viewed_request_ids:
                db.session.add(
                    MatchmakingView(user_id=current_user.id, request_id=req.id)
                )
                req.views = (req.views or 0) + 1

            # Calculate age of the request owner
            is_privileged_viewer = (
                req.user_id == current_user.id
                or bool(getattr(current_user, "is_admin", False) or getattr(current_user, "is_super_admin", False))
            )
            if req.user and req.user.dob:
                if getattr(req.user, "show_age_on_profile", True):
                    age = calculate_age(req.user.dob)
                else:
                    age = None
            else:
                age = "N/A"

            # Days remaining
            days_remaining = max(0, (req.end_date - utcnow()).days)

            # Parse interests
            interests = req.get_your_interests()

            # Is this the current user's own request?
            is_own_request = req.user_id == current_user.id

            requests_data.append(
                {
                    "id": req.id,
                    "user": {
                        "id": req.user.id,
                        "full_name": req.user.full_name,
                        "age": age,
                        "location": f"{req.user.city or ''}, {req.user.state or ''}, {req.user.country or ''}".strip(
                            ", "
                        ),
                        "profile_pic": req.user.profile_pic
                        or url_for("static", filename="assets/img/default-avatar.png"),
                        "country": req.user.country,
                        "state": req.user.state,
                        "city": req.user.city,
                        "gender": req.user.gender,
                    },
                    "about_you": req.about_you or "",
                    "ideal_partner": req.ideal_partner or "",
                    "partner_preferences": {
                        "min_age": req.min_age,
                        "max_age": req.max_age,
                        "gender": req.partner_gender or "any",
                        "ethnicity": req.partner_ethnicity or "",
                        "religion": req.partner_religion or "",
                        "partner_country": req.partner_country,
                        "partner_state": req.partner_state,
                        "partner_city": req.partner_city,
                    },
                    "interests": interests,
                    "lifestyles": req.get_lifestyles(),
                    "image": req.image,
                    "views": req.views or 0,
                    "likes": req.likes or 0,
                    "matches": req.matches or 0,
                    "created_at": (
                        req.created_at.strftime("%Y-%m-%d") if req.created_at else ""
                    ),
                    "expires_in": days_remaining,
                    "package": req.package.name if req.package else "Basic",
                    "is_liked": req.id in liked_request_ids,
                    "is_own_request": is_own_request,
                }
            )

        # Commit view increments
        db.session.commit()

        return jsonify(
            {
                "success": True,
                "requests": requests_data,
                "total": pagination.total,
                "pages": pagination.pages,
                "has_next": pagination.has_next,
                "has_prev": pagination.has_prev,
                "page": pagination.page,
                "sort": sort_by,
            }
        )

    except Exception as e:
        db.session.rollback()
        current_app.logger.error(
            f"Error fetching matchmaking requests: {str(e)}", exc_info=True
        )
        return jsonify({"success": False, "error": "Failed to load requests"}), 500


def _discovery_interests(user):
    raw_interests = (user.interests or "").strip()
    if not raw_interests:
        return []
    try:
        parsed = json.loads(raw_interests)
        if isinstance(parsed, list):
            return [str(item).strip() for item in parsed if str(item).strip()][:8]
    except (TypeError, ValueError):
        pass
    return [item.strip() for item in raw_interests.split(",") if item.strip()][:8]


@match.route("/api/browse/users", methods=["GET"])
@login_required
def browse_users():
    """Paginated platform discovery, deliberately separate from paid requests."""
    try:
        if not has_matchmaking_access(current_user):
            return (
                jsonify(
                    {
                        "success": False,
                        "error": "Find Your Match access is required",
                        "code": "browse_access_required",
                        "price_usd": str(MATCHMAKING_ACCESS_PRICE_USD),
                        "duration_days": MATCHMAKING_ACCESS_DAYS,
                        "payment_url": url_for("match.start_browse_access_payment"),
                    }
                ),
                402,
            )

        filters = _matchmaking_browse_filters()
        today = utcnow().date()
        adult_cutoff = subtract_years(today, 18)
        blocks = User._blocked_users
        blocked_pair = exists().where(
            or_(
                and_(
                    blocks.c.blocker_id == current_user.id,
                    blocks.c.blocked_id == User.id,
                ),
                and_(
                    blocks.c.blocker_id == User.id,
                    blocks.c.blocked_id == current_user.id,
                ),
            )
        )

        query = User.query.filter(
            User.id != current_user.id,
            User.is_active.is_(True),
            or_(User.is_admin.is_(False), User.is_admin.is_(None)),
            or_(User.is_super_admin.is_(False), User.is_super_admin.is_(None)),
            or_(User.is_ai_persona.is_(False), User.is_ai_persona.is_(None)),
            User.dob.isnot(None),
            User.dob <= adult_cutoff,
            User.first_name.isnot(None),
            User.last_name.isnot(None),
            User.gender.isnot(None),
            User.country.isnot(None),
            User.city.isnot(None),
            ~blocked_pair,
        )

        if filters["search"]:
            search_pattern = f"%{filters['search']}%"
            query = query.filter(
                or_(
                    User.first_name.ilike(search_pattern),
                    User.last_name.ilike(search_pattern),
                    User.bio.ilike(search_pattern),
                    User.about_me.ilike(search_pattern),
                    User.interests.ilike(search_pattern),
                )
            )

        if filters["min_age"] is not None:
            query = query.filter(User.dob <= subtract_years(today, filters["min_age"]))
        if filters["max_age"] is not None:
            minimum_dob = subtract_years(today, filters["max_age"] + 1) + timedelta(days=1)
            query = query.filter(User.dob >= minimum_dob)
        if filters["gender"]:
            query = query.filter(User.gender == filters["gender"])
        if filters["country"]:
            query = query.filter(User.country == filters["country"])
        if filters["state"]:
            query = query.filter(User.state == filters["state"])
        if filters["city"]:
            query = query.filter(User.city == filters["city"])

        if filters["sort"] == "recent":
            query = query.order_by(User.last_seen.desc(), User.id.desc())
        elif filters["sort"] == "age_asc":
            query = query.order_by(User.dob.desc(), User.id.desc())
        elif filters["sort"] == "age_desc":
            query = query.order_by(User.dob.asc(), User.id.desc())
        else:
            query = query.order_by(User.created_at.desc(), User.id.desc())

        pagination = query.paginate(
            page=filters["page"],
            per_page=filters["per_page"],
            error_out=False,
        )
        candidate_ids = [candidate.id for candidate in pagination.items]
        relationship_states = {candidate_id: "none" for candidate_id in candidate_ids}

        if candidate_ids:
            friend_rows = (
                db.session.query(friendship.c.user_id, friendship.c.friend_id)
                .filter(
                    or_(
                        and_(
                            friendship.c.user_id == current_user.id,
                            friendship.c.friend_id.in_(candidate_ids),
                        ),
                        and_(
                            friendship.c.friend_id == current_user.id,
                            friendship.c.user_id.in_(candidate_ids),
                        ),
                    )
                )
                .all()
            )
            for user_id, friend_id in friend_rows:
                other_id = friend_id if user_id == current_user.id else user_id
                relationship_states[other_id] = "friends"

            pending_rows = FriendRequest.query.filter(
                FriendRequest.status == "pending",
                or_(
                    and_(
                        FriendRequest.sender_id == current_user.id,
                        FriendRequest.receiver_id.in_(candidate_ids),
                    ),
                    and_(
                        FriendRequest.receiver_id == current_user.id,
                        FriendRequest.sender_id.in_(candidate_ids),
                    ),
                ),
            ).all()
            for pending in pending_rows:
                other_id = (
                    pending.receiver_id
                    if pending.sender_id == current_user.id
                    else pending.sender_id
                )
                if relationship_states[other_id] == "friends":
                    continue
                if pending.sender_id == current_user.id:
                    relationship_states[pending.receiver_id] = "sent"
                else:
                    relationship_states[pending.sender_id] = "received"

        users_data = []
        for candidate in pagination.items:
            location = ", ".join(
                part for part in (candidate.city, candidate.state, candidate.country) if part
            )
            relationship = relationship_states[candidate.id]
            is_privileged_candidate = (
                current_user.id == candidate.id
                or bool(getattr(current_user, "is_admin", False) or getattr(current_user, "is_super_admin", False))
            )
            candidate_age = (
                calculate_age(candidate.dob)
                if (candidate.dob and getattr(candidate, "show_age_on_profile", True))
                else None
            )
            users_data.append(
                {
                    "id": candidate.id,
                    "public_id": candidate.public_id,
                    "full_name": candidate.full_name,
                    "age": candidate_age,
                    "gender": candidate.gender,
                    "country": candidate.country,
                    "state": candidate.state,
                    "city": candidate.city,
                    "location": location,
                    "profile_pic": candidate.profile_pic
                    or url_for("static", filename="assets/img/default-avatar.png"),
                    "bio": candidate.bio or candidate.about_me or "",
                    "interests": _discovery_interests(candidate),
                    "last_seen": candidate.last_seen.isoformat()
                    if candidate.last_seen
                    else None,
                    "created_at": candidate.created_at.isoformat()
                    if candidate.created_at
                    else None,
                    "relationship": relationship,
                    "profile_url": url_for(
                        "user.view_profile", user_identifier=candidate.public_id
                    ),
                    "message_url": url_for(
                        "user.user_dashboard", chat=candidate.id
                    )
                    if relationship == "friends"
                    else None,
                }
            )

        return jsonify(
            {
                "success": True,
                "users": users_data,
                "total": pagination.total,
                "pages": pagination.pages,
                "has_next": pagination.has_next,
                "has_prev": pagination.has_prev,
                "page": pagination.page,
                "sort": filters["sort"],
            }
        )
    except Exception:
        db.session.rollback()
        current_app.logger.exception("Failed to load Browse discovery users")
        return jsonify({"success": False, "error": "Failed to load matches"}), 500


@match.route("/api/admin/matchmaking/users", methods=["GET"])
@login_required
def admin_matchmaking_users():
    """Bounded, non-sensitive directory for matchmaking administration."""
    if not (current_user.is_admin or current_user.is_super_admin):
        return jsonify({"success": False, "error": "Access denied"}), 403

    page = _bounded_int_arg("page", minimum=1, default=1)
    per_page = _bounded_int_arg("per_page", minimum=1, maximum=100, default=25)
    search = request.args.get("search", "").strip()[:100]
    status = request.args.get("status", "all").strip().lower()
    role = request.args.get("role", "all").strip().lower()
    gender = request.args.get("gender", "").strip()[:20]
    country = request.args.get("country", "").strip()[:50]
    state = request.args.get("state", "").strip()[:50]
    city = request.args.get("city", "").strip()[:50]
    sort = request.args.get("sort", "newest").strip().lower()
    eligible_only = request.args.get("eligible", "").strip().lower() in {
        "1",
        "true",
        "yes",
    }

    query = User.query
    if search:
        pattern = f"%{search}%"
        query = query.filter(
            or_(
                User.first_name.ilike(pattern),
                User.last_name.ilike(pattern),
                User.email.ilike(pattern),
            )
        )
    if status == "active":
        query = query.filter(User.is_active.is_(True))
    elif status == "inactive":
        query = query.filter(or_(User.is_active.is_(False), User.is_active.is_(None)))
    if role == "admin":
        query = query.filter(or_(User.is_admin.is_(True), User.is_super_admin.is_(True)))
    elif role == "ai":
        query = query.filter(User.is_ai_persona.is_(True))
    elif role == "user":
        query = query.filter(
            or_(User.is_admin.is_(False), User.is_admin.is_(None)),
            or_(User.is_super_admin.is_(False), User.is_super_admin.is_(None)),
            or_(User.is_ai_persona.is_(False), User.is_ai_persona.is_(None)),
        )
    if gender:
        query = query.filter(func.lower(User.gender) == gender.lower())
    if country:
        query = query.filter(User.country == country)
    if state:
        query = query.filter(User.state == state)
    if city:
        query = query.filter(User.city == city)

    adult_cutoff = subtract_years(utcnow().date(), 18)
    if eligible_only:
        query = query.filter(
            User.is_active.is_(True),
            or_(User.is_admin.is_(False), User.is_admin.is_(None)),
            or_(User.is_super_admin.is_(False), User.is_super_admin.is_(None)),
            or_(User.is_ai_persona.is_(False), User.is_ai_persona.is_(None)),
            User.dob.isnot(None),
            User.dob <= adult_cutoff,
            User.first_name.isnot(None),
            User.last_name.isnot(None),
            User.gender.isnot(None),
            User.country.isnot(None),
            User.city.isnot(None),
        )

    if sort == "recent":
        query = query.order_by(User.last_seen.desc().nullslast(), User.id.desc())
    elif sort == "name":
        query = query.order_by(
            func.lower(User.last_name).asc(),
            func.lower(User.first_name).asc(),
            User.id.asc(),
        )
    else:
        sort = "newest"
        query = query.order_by(User.created_at.desc().nullslast(), User.id.desc())

    pagination = query.paginate(page=page, per_page=per_page, error_out=False)
    user_ids = [candidate.id for candidate in pagination.items]
    access_by_user = get_matchmaking_access_map(user_ids)
    active_boosts = {}
    if user_ids:
        from payments.preview_free_mode import preview_free_mode
        active_payment_statuses = ["completed", "preview_free"] if preview_free_mode() else ["completed"]
        active_boosts = dict(
            db.session.query(MatchmakingRequest.user_id, func.count(MatchmakingRequest.id))
            .filter(
                MatchmakingRequest.user_id.in_(user_ids),
                MatchmakingRequest.status == "active",
                MatchmakingRequest.payment_status.in_(active_payment_statuses),
                MatchmakingRequest.end_date > utcnow(),
            )
            .group_by(MatchmakingRequest.user_id)
            .all()
        )

    users = []
    for candidate in pagination.items:
        access = access_by_user[candidate.id]
        profile_complete = all(
            (
                candidate.dob,
                candidate.first_name,
                candidate.last_name,
                candidate.gender,
                candidate.country,
                candidate.city,
            )
        )
        users.append(
            {
                "id": candidate.id,
                "public_id": candidate.public_id,
                "full_name": candidate.full_name,
                "email": candidate.email,
                "age": calculate_age(candidate.dob) if candidate.dob else None,
                "gender": candidate.gender,
                "city": candidate.city,
                "state": candidate.state,
                "country": candidate.country,
                "profile_pic": candidate.profile_pic,
                "is_active": bool(candidate.is_active),
                "is_admin": bool(candidate.is_admin),
                "is_super_admin": bool(candidate.is_super_admin),
                "is_ai_persona": bool(candidate.is_ai_persona),
                "profile_complete": profile_complete,
                "matchmaking_access_active": access["active"],
                "matchmaking_access_expires_at": (
                    access["expires_at"].isoformat() if access["expires_at"] else None
                ),
                "active_profile_boosts": active_boosts.get(candidate.id, 0),
                "created_at": (
                    candidate.created_at.isoformat() if candidate.created_at else None
                ),
                "last_seen": candidate.last_seen.isoformat() if candidate.last_seen else None,
            }
        )

    return jsonify(
        {
            "success": True,
            "users": users,
            "total": pagination.total,
            "pages": pagination.pages,
            "page": pagination.page,
            "has_next": pagination.has_next,
            "has_prev": pagination.has_prev,
            "sort": sort,
        }
    )


@match.route("/api/browse/access/payment", methods=["POST"])
@login_required
def start_browse_access_payment():
    """Create the fixed-price checkout for shared matchmaking access."""
    result = BrowseAccessPaymentService().create_payment(current_user)
    if result.get("success"):
        return jsonify(result)
    return jsonify(result), 502


@match.route("/browse/payment-callback", methods=["GET"])
@login_required
def browse_payment_callback():
    """Verify payment before granting the shared matchmaking entitlement."""
    callback_status = (request.args.get("status") or "").strip().lower()
    tx_ref = request.args.get("tx_ref")
    transaction_id = request.args.get("transaction_id")
    transaction = find_browse_payment(tx_ref)

    if not transaction or transaction.user_id != current_user.id:
        flash("Matchmaking access payment was not found.", "error")
        return redirect(url_for("match.view_requests"))
    if transaction.status == "completed":
        flash("Find Your Match is already unlocked.", "success")
        return redirect(url_for("match.view_requests"))

    service = BrowseAccessPaymentService()
    verification = service.resolve_flutterwave_verification(
        tx_ref=tx_ref,
        transaction_id=transaction_id,
    )
    verification_data = verification.get("data", {}) or {"status": callback_status}
    verified_status = (
        verification.get("verified_status") or callback_status or ""
    ).strip().lower()

    if verification.get("success") and verified_status in {
        "successful",
        "completed",
    }:
        if complete_browse_payment(transaction, verification_data):
            flash("Find Your Match is unlocked for 30 days.", "success")
        else:
            flash("Your payment could not be verified. Please contact support.", "error")
    elif callback_status in {"successful", "completed"}:
        record_browse_payment_status(transaction, verification_data, "pending")
        flash("Your matchmaking access payment is awaiting verification.", "info")
    elif verified_status in {"pending", "processing"}:
        record_browse_payment_status(
            transaction,
            verification_data,
            verified_status,
        )
        flash("Your matchmaking access payment is still pending.", "info")
    else:
        record_browse_payment_status(
            transaction,
            verification_data,
            verified_status or "failed",
        )
        flash("Matchmaking access payment was not completed.", "error")

    return redirect(url_for("match.view_requests"))


@match.route("/api/requests/<int:request_id>")
@login_required
def get_request_detail(request_id):
    """Get detailed information for a specific matchmaking request"""
    try:
        req = MatchmakingRequest.query.get_or_404(request_id)

        # Track view
        view = MatchmakingView.query.filter_by(
            user_id=current_user.id, request_id=req.id
        ).first()

        if not view:
            view = MatchmakingView(user_id=current_user.id, request_id=req.id)
            db.session.add(view)
            req.views += 1
            db.session.commit()

        # Check if current user liked this request
        is_liked = (
            MatchmakingLike.query.filter_by(
                user_id=current_user.id, request_id=req.id
            ).first()
            is not None
        )

        is_privileged_req = (
            current_user.id == req.user_id
            or bool(getattr(current_user, "is_admin", False) or getattr(current_user, "is_super_admin", False))
        )
        owner_age = (
            calculate_age(req.user.dob)
            if (req.user and req.user.dob and getattr(req.user, "show_age_on_profile", True))
            else None
        )

        request_data = {
            "id": req.id,
            "user": {
                "id": req.user.id,
                "full_name": req.user.full_name,
                "age": owner_age,
                "location": f"{req.user.city}, {req.user.country}",
                "profile_pic": req.user.profile_pic,
                "about_me": req.user.about_me,
                "occupation": req.user.occupation,
                "education": req.user.educational_level,
            },
            "about_you": req.about_you,
            "ideal_partner": req.ideal_partner,
            "partner_preferences": {
                "min_age": req.min_age,
                "max_age": req.max_age,
                "gender": req.partner_gender,
                "ethnicity": req.partner_ethnicity,
                "religion": req.partner_religion,
                "partner_country": req.partner_country,
                "partner_state": req.partner_state,
                "partner_city": req.partner_city,
            },
            "interests": req.get_your_interests(),
            "partner_interests": req.get_partner_interests(),
            "lifestyles": req.get_lifestyles(),
            "target_countries": req.get_target_countries(),
            "image": req.image,
            "views": req.views,
            "likes": req.likes,
            "matches": req.matches,
            "created_at": req.created_at.strftime("%B %d, %Y"),
            "expires_in": (req.end_date - utcnow()).days,
            "package": req.package.name,
            "is_liked": is_liked,
            "is_own_request": req.user_id == current_user.id,
        }

        return jsonify({"success": True, "request": request_data})

    except Exception as e:
        current_app.logger.error(
            f"Error fetching matchmaking request {request_id}: {str(e)}"
        )
        return (
            jsonify({"success": False, "error": "Failed to load request details"}),
            500,
        )


@match.route("/create-request", methods=["POST"])
@login_required
def create_matchmaking_request():
    """Create a new matchmaking request with payment integration"""
    try:
        if current_user.is_ai_persona:
            return jsonify({"success": False, "error": "AI profiles cannot create matchmaking requests"}), 403
        data = request.get_json(silent=True) or {}
        if not data:
            current_app.logger.warning(
                "⚠️ [MATCH CREATE] Empty request body for user %s",
                current_user.id,
            )
            return jsonify({"success": False, "error": "No data provided"}), 400

        # Handle both direct data and nested request_data
        if "request_data" in data:
            request_data = data["request_data"]
            package_id = data.get("package_id")
        else:
            request_data = data
            package_id = data.get("package_id")

        min_age, max_age, age_error = _preferred_age_range(request_data)
        if age_error:
            return jsonify({"success": False, "error": age_error}), 400

        current_app.logger.info(
            "🟡 [MATCH CREATE] User %s payload summary: package_id=%s, has_about=%s, has_ideal=%s, partner_country=%r, partner_state=%r, partner_city=%r, has_image=%s",
            current_user.id,
            package_id,
            bool((request_data.get("about_you") or "").strip()),
            bool((request_data.get("ideal_partner") or "").strip()),
            (request_data.get("partner_country") or "").strip(),
            (request_data.get("partner_state") or "").strip(),
            (request_data.get("partner_city") or "").strip(),
            bool(request_data.get("image")),
        )

        # Validate package
        if not package_id:
            current_app.logger.warning(
                "⚠️ [MATCH CREATE] Missing package_id for user %s",
                current_user.id,
            )
            return jsonify({"success": False, "error": "Package ID is required"}), 400

        package = MatchmakingPackage.query.get(package_id)
        if not package:
            current_app.logger.warning(
                "⚠️ [MATCH CREATE] Invalid package_id=%s for user %s",
                package_id,
                current_user.id,
            )
            return jsonify({"success": False, "error": "Invalid package selected"}), 400

        # Check for existing active request
        existing_request = MatchmakingRequest.query.filter_by(
            user_id=current_user.id, status="active"
        ).first()

        if existing_request:
            if (
                existing_request.end_date
                and existing_request.end_date <= utcnow()
            ):
                existing_request.status = "expired"
                db.session.commit()
            else:
                days_remaining = (
                    (existing_request.end_date - utcnow()).days
                    if existing_request.end_date
                    else 0
                )
                current_app.logger.warning(
                    "⚠️ [MATCH CREATE] Active request already exists for user %s: request_id=%s, days_remaining=%s",
                    current_user.id,
                    existing_request.id,
                    days_remaining,
                )
                return (
                    jsonify(
                        {
                            "success": False,
                            "error": "You already have an active matchmaking request",
                            "existing_request": {
                                "id": existing_request.id,
                                "status": existing_request.status,
                                "end_date": (
                                    existing_request.end_date.isoformat()
                                    if existing_request.end_date
                                    else None
                                ),
                                "days_remaining": days_remaining,
                                "package": (
                                    existing_request.package.name
                                    if existing_request.package
                                    else "Unknown"
                                ),
                            },
                        }
                    ),
                    400,
                )

        # Validate required text fields
        required_text_fields = ["about_you", "ideal_partner"]
        for field in required_text_fields:
            if not request_data.get(field) or not request_data[field].strip():
                current_app.logger.warning(
                    "⚠️ [MATCH CREATE] Missing required field '%s' for user %s",
                    field,
                    current_user.id,
                )
                return (
                    jsonify(
                        {
                            "success": False,
                            "error": f"{field.replace('_', ' ').title()} is required",
                        }
                    ),
                    400,
                )

        # Extract new location fields
        partner_country = request_data.get("partner_country", "").strip()
        partner_state = request_data.get("partner_state", "").strip()
        partner_city = request_data.get("partner_city", "").strip()

        # Optional: Validate that at least country is selected
        if not partner_country:
            current_app.logger.warning(
                "⚠️ [MATCH CREATE] Missing preferred country for user %s",
                current_user.id,
            )
            return (
                jsonify(
                    {"success": False, "error": "Please select a preferred country"}
                ),
                400,
            )

        # Create new request
        new_request = MatchmakingRequest(
            user_id=current_user.id,
            package_id=package.id,
            # Basic preferences
            min_age=min_age,
            max_age=max_age,
            partner_gender=request_data.get("partner_gender", "any"),
            partner_ethnicity=request_data.get("partner_ethnicity", ""),
            partner_religion=request_data.get("partner_religion", ""),
            # Interests & Lists
            partner_interests=json.dumps(request_data.get("partner_interests", [])),
            your_interests=json.dumps(request_data.get("your_interests", [])),
            lifestyles=json.dumps(request_data.get("lifestyles", [])),
            # NEW: Precise location preferences
            partner_country=partner_country,
            partner_state=partner_state or None,  # Can be empty if not applicable
            partner_city=partner_city or None,  # Optional
            # Backward compatibility: keep old multi-country field if sent
            target_countries=json.dumps(request_data.get("countries", [])),
            # Text fields
            about_you=request_data["about_you"].strip(),
            ideal_partner=request_data["ideal_partner"].strip(),
            # Image
            image=request_data.get("image"),
            # Status
            status="pending",
            payment_status="pending",
            payment_gateway="flutterwave",
        )

        db.session.add(new_request)
        db.session.flush()
        from utils.matchmaking_boosts import set_boost_group_consent

        set_boost_group_consent(
            new_request.id,
            False,
        )
        db.session.commit()

        current_app.logger.info(
            "✅ [MATCH CREATE] Request created for user %s: request_id=%s, package_id=%s",
            current_user.id,
            new_request.id,
            package.id,
        )

        current_app.logger.info(
            f"Matchmaking request created - User: {current_user.id}, "
            f"Request ID: {new_request.id}, "
            f"Location: {partner_city}, {partner_state}, {partner_country}"
        )

        return jsonify(
            {
                "success": True,
                "request_id": new_request.id,
                "message": "Matchmaking request created successfully! Proceeding to payment...",
            }
        )

    except Exception as e:
        db.session.rollback()
        current_app.logger.error(
            f"Error creating matchmaking request: {str(e)}", exc_info=True
        )
        return (
            jsonify(
                {
                    "success": False,
                    "error": "Failed to create matchmaking request. Please try again.",
                }
            ),
            500,
        )


@match.route("/initiate-matchmaking-payment", methods=["POST"])
@login_required
def initiate_matchmaking_payment():
    """Initiate payment for a matchmaking request using dedicated service"""
    try:
        if current_user.is_ai_persona:
            return jsonify({"success": False, "error": "AI profiles cannot purchase matchmaking boosts"}), 403
        data = request.get_json(silent=True) or {}

        # Required fields for matchmaking
        request_id = data.get("request_id")
        currency = data.get("currency", "USD").upper()
        gateway = (data.get("gateway") or "flutterwave").lower()
        package_id = data.get("campaign_id")  # This comes from frontend as campaign_id

        if not request_id or not package_id:
            print(
                "🔴 [INITIATE MATCHMAKING PAYMENT] Request ID and Package ID are required"
            )
            return (
                jsonify(
                    {
                        "success": False,
                        "error": "Request ID and Package ID are required",
                    }
                ),
                400,
            )

        # Load matchmaking request with package
        matchmaking_request = MatchmakingRequest.query.options(
            db.joinedload(MatchmakingRequest.package)
        ).get(request_id)

        if not matchmaking_request:
            print(
                f"🔴 [INITIATE MATCHMAKING PAYMENT] Matchmaking request not found: {request_id}"
            )
            return (
                jsonify({"success": False, "error": "Matchmaking request not found"}),
                404,
            )

        if matchmaking_request.user_id != current_user.id:
            print(
                f"🔴 [INITIATE MATCHMAKING PAYMENT] Unauthorized access to request {request_id}"
            )
            return (
                jsonify({"success": False, "error": "Unauthorized access to request"}),
                403,
            )

        if matchmaking_request.payment_status == "completed":
            print(
                f"🔴 [INITIATE MATCHMAKING PAYMENT] Request already paid: {request_id}"
            )
            return jsonify({"success": False, "error": "Request already paid"}), 400

        # Verify package matches
        if str(matchmaking_request.package_id) != str(package_id):
            print(
                f"🔴 [INITIATE MATCHMAKING PAYMENT] Package mismatch: request has {matchmaking_request.package_id}, got {package_id}"
            )
            return jsonify({"success": False, "error": "Package mismatch"}), 400

        # The package controls the existing boost duration/features, but its
        # legacy database price is not authoritative for new checkouts.
        package = matchmaking_request.package
        if not package:
            print(
                f"🔴 [INITIATE MATCHMAKING PAYMENT] Package not found for request {request_id}"
            )
            return jsonify({"success": False, "error": "Package not found"}), 404

        print(
            f"🟡 [INITIATE MATCHMAKING PAYMENT] Found package: {package.name}"
        )

        # Use dedicated MatchmakingPaymentService
        payment_service = MatchmakingPaymentService()

        print(
            f"🟡 [INITIATE MATCHMAKING PAYMENT] Calling create_matchmaking_payment..."
        )
        result = payment_service.create_matchmaking_payment(
            user=current_user,
            matchmaking_request=matchmaking_request,
            package=package,
            currency=currency,
            gateway=gateway,
        )

        if result.get("success"):
            payment_url = result.get("payment_url")
            payment_id = result.get("payment_id")
            gateway_reference = result.get("gateway_reference")
            if not payment_url or not payment_id or not gateway_reference:
                current_app.logger.error(
                    "Profile boost checkout initialization returned incomplete persisted state"
                )
                return jsonify({
                    "success": False,
                    "error": "Payment checkout could not be initialized safely",
                }), 502
            print(
                f"✅ [INITIATE MATCHMAKING PAYMENT] Payment initiated successfully for request {request_id}"
            )
            return jsonify(result)
        else:
            error_msg = result.get("error", "Payment initiation failed")
            print(
                f"🔴 [INITIATE MATCHMAKING PAYMENT] Payment initiation failed: {error_msg}"
            )
            return jsonify({"success": False, "error": error_msg}), 400

    except Exception as e:
        print(f"🔴 [INITIATE MATCHMAKING PAYMENT] Exception: {str(e)}")
        import traceback

        print(f"🔴 [INITIATE MATCHMAKING PAYMENT] Traceback: {traceback.format_exc()}")
        return jsonify({
            "success": False,
            "error": "Payment checkout is temporarily unavailable",
        }), 500


@match.route("/matchmaking/payment-callback")
@login_required
def payment_callback():
    """Verify Flutterwave server-side and present the resulting Boost state."""
    try:
        status = (request.args.get("status") or "").strip().lower()
        tx_ref = (request.args.get("tx_ref") or "").strip()
        transaction_id = request.args.get("transaction_id")
        if not tx_ref:
            return render_template(
                "matchmaking_payment_result.html",
                payment_state="failed",
                message="The payment reference is missing, so this payment could not be verified.",
                expires_at=None,
            ), 400

        payment_service = MatchmakingPaymentService()
        matchmaking_payment = payment_service.get_payment_by_reference(tx_ref)
        if not matchmaking_payment or matchmaking_payment.user_id != current_user.id:
            return render_template(
                "matchmaking_payment_result.html",
                payment_state="failed",
                message="This payment could not be found for your account.",
                expires_at=None,
            ), 404

        verification_result = payment_service.resolve_flutterwave_verification(
            tx_ref=tx_ref, transaction_id=transaction_id
        )
        flutterwave_data = verification_result.get("data", {}) or {}
        verified_status = (
            verification_result.get("verified_status") or ""
        ).strip().lower()

        if verification_result.get("success") and verified_status in {
            "successful",
            "completed",
        }:
            success = payment_service.handle_matchmaking_payment_success(
                matchmaking_payment, flutterwave_data
            )
            if success:
                return render_template(
                    "matchmaking_payment_result.html",
                    payment_state="successful",
                    message="Your Profile Boost is active.",
                    expires_at=matchmaking_payment.matchmaking_request.end_date,
                )
            current_app.logger.error(
                "Verified profile boost could not be activated: payment_id=%s",
                matchmaking_payment.id,
            )
            return render_template(
                "matchmaking_payment_result.html",
                payment_state="failed",
                message="The payment was verified, but the Profile Boost could not be activated safely.",
                expires_at=None,
            ), 409

        if verification_result.get("success") and verified_status in {
            "pending", "processing"
        }:
            matchmaking_payment.gateway_status = verified_status or status
            matchmaking_payment.gateway_metadata = (
                payment_service.merge_matchmaking_gateway_metadata(
                    matchmaking_payment, flutterwave_data
                )
            )
            matchmaking_payment.updated_at = utcnow()
            db.session.commit()
            return render_template(
                "matchmaking_payment_result.html",
                payment_state="pending",
                message="Flutterwave is still processing this payment. The Boost will activate only after verification succeeds.",
                expires_at=None,
            )

        if verification_result.get("success"):
            payment_service.handle_matchmaking_payment_failure(
                matchmaking_payment, flutterwave_data
            )
            cancelled = status in {"cancelled", "canceled", "session_expired"}
            return render_template(
                "matchmaking_payment_result.html",
                payment_state="cancelled" if cancelled else "failed",
                message=(
                    "No payment was completed. You can safely try again."
                    if cancelled
                    else "Flutterwave did not verify this payment as successful. You can safely retry."
                ),
                expires_at=None,
            )

        # A provider/network verification failure is not proof of payment
        # failure. Keep the record pending for webhook or later reconciliation.
        current_app.logger.warning(
            "Profile boost verification is pending: payment_id=%s category=%s",
            matchmaking_payment.id,
            type(verification_result.get("error")).__name__,
        )
        return render_template(
            "matchmaking_payment_result.html",
            payment_state="pending",
            message="The payment could not be confirmed yet. It remains pending and can be checked again safely.",
            expires_at=None,
        ), 202

    except Exception as e:
        db.session.rollback()
        current_app.logger.exception("Profile boost payment callback failed")
        return render_template(
            "matchmaking_payment_result.html",
            payment_state="pending",
            message="The payment status could not be checked yet. Please return to Boost and try the status check again.",
            expires_at=None,
        ), 503


@match.route("/api/matchmaking/payments/<int:payment_id>/status")
@login_required
def matchmaking_payment_status(payment_id):
    """Reconcile one owned Boost payment with verified server state."""
    if current_user.is_ai_persona:
        return jsonify({"success": False, "error": "Forbidden"}), 403

    payment_service = MatchmakingPaymentService()
    payment = payment_service.get_payment_by_id(payment_id)
    if payment is None or payment.user_id != current_user.id:
        return jsonify({"success": False, "error": "Payment not found"}), 404

    if payment.status != "completed" or payment.payment_status != "paid":
        verification = payment_service.resolve_flutterwave_verification(
            tx_ref=payment.gateway_reference
        )
        verified_status = (verification.get("verified_status") or "").lower()
        provider_data = verification.get("data", {}) or {}
        if verification.get("success") and payment_service.is_success_status(
            verified_status
        ):
            payment_service.handle_matchmaking_payment_success(payment, provider_data)
        elif verification.get("success") and payment_service.is_failure_status(
            verified_status
        ):
            payment_service.handle_matchmaking_payment_failure(payment, provider_data)
        elif verification.get("success") and payment_service.is_pending_status(
            verified_status
        ):
            payment.gateway_status = verified_status
            payment.gateway_metadata = payment_service.merge_matchmaking_gateway_metadata(
                payment, provider_data
            )
            payment.updated_at = utcnow()
            db.session.commit()

    db.session.refresh(payment)
    request_row = payment.matchmaking_request
    active = bool(
        payment.status == "completed"
        and payment.payment_status == "paid"
        and request_row
        and request_row.status == "active"
    )
    return jsonify({
        "success": True,
        "state": "successful" if active else (
            "failed" if payment.status == "failed" else "pending"
        ),
        "active": active,
        "expires_at": (
            request_row.end_date.isoformat()
            if active and request_row.end_date
            else None
        ),
    })


# Interaction Routes
@match.route("/api/requests/<int:request_id>/like", methods=["POST"])
@login_required
def like_request(request_id):
    """Like or unlike a matchmaking request"""
    try:
        req = MatchmakingRequest.query.get_or_404(request_id)

        # Check if user is trying to like their own request
        if req.user_id == current_user.id:
            return (
                jsonify(
                    {"success": False, "error": "You cannot like your own request"}
                ),
                400,
            )

        existing_like = MatchmakingLike.query.filter_by(
            user_id=current_user.id, request_id=request_id
        ).first()

        if existing_like:
            # Unlike
            db.session.delete(existing_like)
            req.likes = max(0, req.likes - 1)
            liked = False
        else:
            # Like
            new_like = MatchmakingLike(user_id=current_user.id, request_id=request_id)
            db.session.add(new_like)
            req.likes += 1
            liked = True

            # Create notification for the request owner
            if req.user_id != current_user.id:
                req.user.create_notification(
                    actor=current_user,
                    notification_type="matchmaking_like",
                    entity_id=request_id,
                    entity_type="matchmaking_request",
                    custom_message=f"{current_user.full_name} liked your matchmaking request",
                )

        db.session.commit()

        return jsonify({"success": True, "liked": liked, "like_count": req.likes})

    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"Error liking request {request_id}: {str(e)}")
        return jsonify({"success": False, "error": "Failed to process like"}), 500


@match.route("/api/requests/<int:request_id>/message", methods=["POST"])
@login_required
def send_message(request_id):
    """Send a message to the owner of a matchmaking request"""
    try:
        data = request.get_json()
        message_content = data.get("message", "").strip()

        if not message_content:
            return jsonify({"success": False, "error": "Message cannot be empty"}), 400

        req = MatchmakingRequest.query.get_or_404(request_id)

        # Check if user is messaging themselves
        if req.user_id == current_user.id:
            return (
                jsonify({"success": False, "error": "You cannot message yourself"}),
                400,
            )

        # Check if users are blocked
        if not current_user.can_interact_with(req.user):
            return (
                jsonify({"success": False, "error": "You cannot message this user"}),
                400,
            )

        # Create notification
        req.user.create_notification(
            actor=current_user,
            notification_type="matchmaking_message",
            entity_id=request_id,
            entity_type="matchmaking_request",
            custom_message=f"{current_user.full_name} sent you a message about your matchmaking request: {message_content}",
        )

        # Increment matches count
        req.matches += 1
        db.session.commit()

        return jsonify({"success": True, "message": "Message sent successfully!"})

    except Exception as e:
        db.session.rollback()
        current_app.logger.error(
            f"Error sending message to request {request_id}: {str(e)}"
        )
        return jsonify({"success": False, "error": "Failed to send message"}), 500


# User Management Routes
@match.route("/my-requests")
@login_required
def my_requests():
    """Get current user's matchmaking requests"""
    try:
        requests = (
            MatchmakingRequest.query.filter_by(user_id=current_user.id)
            .order_by(MatchmakingRequest.created_at.desc())
            .all()
        )

        requests_data = []
        for req in requests:
            requests_data.append(
                {
                    "id": req.id,
                    "about_you": req.about_you,
                    "ideal_partner": req.ideal_partner,
                    "views": req.views,
                    "likes": req.likes,
                    "matches": req.matches,
                    "status": req.status,
                    "created_at": req.created_at.strftime("%B %d, %Y"),
                    "end_date": req.end_date.strftime("%B %d, %Y"),
                    "package": req.package.name,
                    "is_active": req.status == "active"
                    and req.end_date > utcnow(),
                }
            )

        return jsonify({"success": True, "requests": requests_data})

    except Exception as e:
        current_app.logger.error(f"Error fetching user requests: {str(e)}")
        return jsonify({"success": False, "error": "Failed to load your requests"}), 500


@match.route("/api/my-active-request")
@login_required
def get_my_active_request():
    """Get current user's active matchmaking request"""
    try:
        active_request = MatchmakingRequest.query.filter_by(
            user_id=current_user.id, status="active"
        ).first()

        if not active_request:
            return jsonify({"success": True, "has_active_request": False})

        # Calculate days remaining
        days_remaining = (active_request.end_date - utcnow()).days
        days_remaining = max(0, days_remaining)

        return jsonify(
            {
                "success": True,
                "has_active_request": True,
                "request": {
                    "id": active_request.id,
                    "about_you": active_request.about_you,
                    "ideal_partner": active_request.ideal_partner,
                    "package": (
                        active_request.package.name
                        if active_request.package
                        else "Basic"
                    ),
                    "created_at": active_request.created_at.strftime("%Y-%m-%d"),
                    "end_date": active_request.end_date.strftime("%Y-%m-%d"),
                    "days_remaining": days_remaining,
                    "views": active_request.views or 0,
                    "likes": active_request.likes or 0,
                    "matches": active_request.matches or 0,
                    "status": active_request.status,
                },
            }
        )

    except Exception as e:
        current_app.logger.error(f"Error fetching active request: {str(e)}")
        return (
            jsonify({"success": False, "error": "Failed to fetch active request"}),
            500,
        )


@match.route("/api/requests/<int:request_id>/deactivate", methods=["POST"])
@login_required
def deactivate_request(request_id):
    """Deactivate a matchmaking request"""
    try:
        request_to_deactivate = MatchmakingRequest.query.filter_by(
            id=request_id, user_id=current_user.id
        ).first_or_404()

        if request_to_deactivate.status != "active":
            return jsonify({"success": False, "error": "Request is not active"}), 400

        request_to_deactivate.status = "inactive"
        db.session.commit()

        return jsonify({"success": True, "message": "Request deactivated successfully"})

    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"Error deactivating request {request_id}: {str(e)}")
        return jsonify({"success": False, "error": "Failed to deactivate request"}), 500


@match.route("/api/requests/<int:request_id>/extend", methods=["POST"])
@login_required
def extend_request(request_id):
    """Extend a matchmaking request by purchasing additional time"""
    try:
        data = request.get_json()
        extension_days = data.get("extension_days", 30)

        request_to_extend = MatchmakingRequest.query.filter_by(
            id=request_id, user_id=current_user.id
        ).first_or_404()

        if request_to_extend.status != "active":
            return (
                jsonify({"success": False, "error": "Cannot extend inactive request"}),
                400,
            )

        # Extend the end date
        request_to_extend.end_date += timedelta(days=extension_days)
        db.session.commit()

        return jsonify(
            {
                "success": True,
                "message": f"Request extended by {extension_days} days",
                "new_end_date": request_to_extend.end_date.strftime("%Y-%m-%d"),
            }
        )

    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"Error extending request {request_id}: {str(e)}")
        return jsonify({"success": False, "error": "Failed to extend request"}), 500


@match.route("/api/requests/<int:request_id>/update-image", methods=["POST"])
@login_required
def update_request_image(request_id):
    """Update the featured image of an active matchmaking request"""
    try:
        req = MatchmakingRequest.query.get_or_404(request_id)
        
        if req.user_id != current_user.id:
            return jsonify({"success": False, "error": "Unauthorized"}), 403
            
        data = request.get_json()
        if not data or "image_url" not in data:
            return jsonify({"success": False, "error": "Missing image_url"}), 400
            
        req.image = data["image_url"]
        db.session.commit()
        
        return jsonify({
            "success": True,
            "message": "Image updated successfully",
            "image_url": req.image
        })
        
    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"Error updating image for request {request_id}: {str(e)}")
        return jsonify({"success": False, "error": "Failed to update image"}), 500



@match.route("/api/requests/<int:request_id>/edit", methods=["PUT", "POST"])
@login_required
def edit_matchmaking_request(request_id):
    """Edit an existing active matchmaking request"""
    try:
        req = MatchmakingRequest.query.get_or_404(request_id)

        # Authorization: only the owner can edit
        if req.user_id != current_user.id:
            return jsonify({"success": False, "error": "Unauthorized"}), 403

        # Only allow editing active requests
        if req.status != "active" or (req.end_date and req.end_date <= utcnow()):
            return jsonify({"success": False, "error": "Only active requests can be edited"}), 400

        data = request.get_json()
        if not data:
            return jsonify({"success": False, "error": "No data provided"}), 400

        # ── Editable text fields ──
        if "about_you" in data:
            val = (data["about_you"] or "").strip()
            if not val:
                return jsonify({"success": False, "error": "About You cannot be empty"}), 400
            req.about_you = val

        if "ideal_partner" in data:
            val = (data["ideal_partner"] or "").strip()
            if not val:
                return jsonify({"success": False, "error": "Ideal Partner cannot be empty"}), 400
            req.ideal_partner = val

        # ── Image ──
        if "image" in data:
            req.image = data["image"]  # URL or None to remove

        # ── Interests / Lifestyles (JSON lists) ──
        if "your_interests" in data:
            req.your_interests = json.dumps(data["your_interests"] if isinstance(data["your_interests"], list) else [])

        if "partner_interests" in data:
            req.partner_interests = json.dumps(data["partner_interests"] if isinstance(data["partner_interests"], list) else [])

        if "lifestyles" in data:
            req.lifestyles = json.dumps(data["lifestyles"] if isinstance(data["lifestyles"], list) else [])

        # ── Partner preferences ──
        if "min_age" in data or "max_age" in data:
            age_data = {
                "min_age": data.get("min_age", req.min_age),
                "max_age": data.get("max_age", req.max_age),
            }
            min_age, max_age, age_error = _preferred_age_range(age_data)
            if age_error:
                return jsonify({"success": False, "error": age_error}), 400
            req.min_age = min_age
            req.max_age = max_age
        if "partner_gender" in data:
            req.partner_gender = data["partner_gender"]
        if "partner_ethnicity" in data:
            req.partner_ethnicity = data["partner_ethnicity"]
        if "partner_religion" in data:
            req.partner_religion = data["partner_religion"]

        # ── Location preferences ──
        if "partner_country" in data:
            req.partner_country = (data["partner_country"] or "").strip() or None
        if "partner_state" in data:
            req.partner_state = (data["partner_state"] or "").strip() or None
        if "partner_city" in data:
            req.partner_city = (data["partner_city"] or "").strip() or None

        db.session.commit()

        current_app.logger.info(
            "✅ [MATCH EDIT] Request %s updated by user %s",
            request_id, current_user.id,
        )

        return jsonify({
            "success": True,
            "message": "Matchmaking request updated successfully!",
        })

    except Exception as e:
        db.session.rollback()
        current_app.logger.error(
            f"Error editing matchmaking request {request_id}: {str(e)}", exc_info=True
        )
        return jsonify({"success": False, "error": "Failed to update request"}), 500


# Utility Routes
@match.route("/upload-image", methods=["POST"])
@login_required
def upload_image():
    """Handle image upload for matchmaking requests"""
    try:
        if "image" not in request.files:
            return jsonify({"success": False, "error": "No image file provided"}), 400

        file = request.files["image"]
        if file.filename == "":
            return jsonify({"success": False, "error": "No image selected"}), 400

        # Define allowed image extensions
        image_extensions = {"png", "jpg", "jpeg", "gif", "webp"}

        if file and allowed_file(file.filename, image_extensions):
            # Upload to Cloudinary
            result = cloudinary.uploader.upload(
                file,
                folder="kimbela/matchmaking",
                transformation=[
                    {"width": 400, "height": 400, "crop": "fill"},
                    {"quality": "auto", "fetch_format": "auto"},
                ],
            )

            return jsonify({"success": True, "image_url": result["secure_url"]})
        else:
            return (
                jsonify(
                    {
                        "success": False,
                        "error": "Invalid file type. Please upload an image (PNG, JPG, JPEG, GIF, WEBP)",
                    }
                ),
                400,
            )

    except Exception as e:
        current_app.logger.error(f"Image upload error: {str(e)}")
        return jsonify({"success": False, "error": "Failed to upload image"}), 500


@match.route("/packages")
@login_required
def get_packages():
    """Get available matchmaking packages"""
    try:
        packages = MatchmakingPackage.query.filter_by(is_active=True).all()

        packages_data = []
        for package in packages:
            packages_data.append(
                {
                    "id": package.id,
                    "name": package.name,
                    "description": package.description,
                    "price": float(PROFILE_BOOST_PRICE_USD),
                    "duration_days": package.duration_days,
                    "features": package.features.split(",") if package.features else [],
                }
            )

        return jsonify({"success": True, "packages": packages_data})

    except Exception as e:
        current_app.logger.error(f"Error fetching packages: {str(e)}")
        return jsonify({"success": False, "error": "Failed to load packages"}), 500


@match.route("/stats")
@login_required
def get_stats():
    """Get matchmaking statistics"""
    try:
        total_requests = MatchmakingRequest.query.filter_by(status="active").count()
        total_matches = (
            db.session.query(db.func.sum(MatchmakingRequest.matches)).scalar() or 0
        )
        new_this_week = MatchmakingRequest.query.filter(
            MatchmakingRequest.created_at >= utcnow() - timedelta(days=7)
        ).count()

        user_requests = MatchmakingRequest.query.filter_by(
            user_id=current_user.id
        ).count()
        user_likes = MatchmakingLike.query.filter_by(user_id=current_user.id).count()

        return jsonify(
            {
                "success": True,
                "stats": {
                    "total_requests": total_requests,
                    "total_matches": total_matches,
                    "new_this_week": new_this_week,
                    "user_requests": user_requests,
                    "user_likes": user_likes,
                },
            }
        )

    except Exception as e:
        current_app.logger.error(f"Error fetching stats: {str(e)}")
        return jsonify({"success": False, "error": "Failed to load statistics"}), 500


# Payment Management Routes
@match.route("/api/my-payments")
@login_required
def get_my_payments():
    """Get current user's matchmaking payment history"""
    try:
        payment_service = MatchmakingPaymentService()
        payments = payment_service.get_user_payments(current_user.id)

        payments_data = [payment.to_dict() for payment in payments]

        return jsonify({"success": True, "payments": payments_data})

    except Exception as e:
        current_app.logger.error(f"Error fetching user payments: {str(e)}")
        return (
            jsonify({"success": False, "error": "Failed to fetch payment history"}),
            500,
        )


@match.route("/api/payments/<int:payment_id>")
@login_required
def get_payment_details(payment_id):
    """Get matchmaking payment details"""
    try:
        payment = MatchmakingPayments.query.filter_by(
            id=payment_id, user_id=current_user.id
        ).first_or_404()

        return jsonify({"success": True, "payment": payment.to_dict()})

    except Exception as e:
        current_app.logger.error(f"Error fetching payment {payment_id}: {str(e)}")
        return (
            jsonify({"success": False, "error": "Failed to fetch payment details"}),
            500,
        )


# Debug Routes
@match.route("/debug/requests")
def debug_requests():
    """Debug endpoint to check requests in database"""
    _require_debug_access()
    requests = MatchmakingRequest.query.all()
    result = []
    for req in requests:
        result.append(
            {
                "id": req.id,
                "user_id": req.user_id,
                "status": req.status,
                "about_you": req.about_you[:50] if req.about_you else None,
                "created_at": req.created_at.isoformat() if req.created_at else None,
                "end_date": req.end_date.isoformat() if req.end_date else None,
                "is_active": req.status == "active"
                and (req.end_date is None or req.end_date > utcnow()),
            }
        )
    return jsonify(result)


@match.route("/debug/all-requests")
@login_required
def debug_all_requests():
    """Debug endpoint to see ALL matchmaking requests"""
    _require_debug_access()
    all_requests = MatchmakingRequest.query.all()
    current_time = utcnow()

    result = {
        "current_time": current_time.isoformat(),
        "current_user_id": current_user.id,
        "total_requests": len(all_requests),
        "requests": [],
    }

    for req in all_requests:
        is_active = req.status == "active" and (
            req.end_date is None or req.end_date > current_time
        )
        result["requests"].append(
            {
                "id": req.id,
                "user_id": req.user_id,
                "status": req.status,
                "payment_status": req.payment_status,
                "about_you": (
                    req.about_you[:100] + "..."
                    if req.about_you and len(req.about_you) > 100
                    else req.about_you
                ),
                "end_date": req.end_date.isoformat() if req.end_date else None,
                "is_active": is_active,
                "is_current_user": req.user_id == current_user.id,
                "days_remaining": (
                    (req.end_date - current_time).days
                    if req.end_date and req.end_date > current_time
                    else 0
                ),
                "package": req.package.name if req.package else "No package",
            }
        )

    return jsonify(result)


@match.route("/debug/flutterwave-keys")
def debug_flutterwave_keys():
    """Debug endpoint to check Flutterwave configuration"""
    _require_debug_access()
    import os

    keys_info = {
        "FLW_PUBLIC_KEY": os.getenv("FLW_PUBLIC_KEY"),
        "FLW_SECRET_KEY": os.getenv("FLW_SECRET_KEY"),
        "FLUTTERWAVE_PUBLIC_KEY": os.getenv("FLUTTERWAVE_PUBLIC_KEY"),
        "FLUTTERWAVE_SECRET_KEY": os.getenv("FLUTTERWAVE_SECRET_KEY"),
        "keys_found": {
            "FLW_PUBLIC_KEY": bool(os.getenv("FLW_PUBLIC_KEY")),
            "FLW_SECRET_KEY": bool(os.getenv("FLW_SECRET_KEY")),
            "FLUTTERWAVE_PUBLIC_KEY": bool(os.getenv("FLUTTERWAVE_PUBLIC_KEY")),
            "FLUTTERWAVE_SECRET_KEY": bool(os.getenv("FLUTTERWAVE_SECRET_KEY")),
        },
    }
    return jsonify(keys_info)


@match.route("/test-payment-with-keys")
@login_required
def test_payment_with_keys():
    """Test payment service with actual keys"""
    _require_debug_access()
    try:
        print("🟡 [TEST PAYMENT] Starting test payment route...")

        # RE-IMPORT requests to ensure it's the module, not a function
        import requests as http_requests

        print(f"🔍 [DEBUG] requests module type: {type(http_requests)}")

        # Step 1: Create payment service
        print("🟡 [TEST PAYMENT] Step 1: Creating MatchmakingPaymentService...")
        payment_service = MatchmakingPaymentService()
        print("✅ [TEST PAYMENT] Step 1: Payment service created successfully")

        # Step 2: Prepare headers
        print("🟡 [TEST PAYMENT] Step 2: Preparing request headers...")
        secret_key = payment_service.flutterwave_secret_key
        headers = {
            "Authorization": f"Bearer {secret_key}",
            "Content-Type": "application/json",
        }

        # Step 3: Make the API request using the re-imported module
        print("🟡 [TEST PAYMENT] Step 3: Making API request to Flutterwave...")
        test_response = http_requests.get(
            f"{payment_service.flutterwave_base_url}/banks/NG",
            headers=headers,
            timeout=10,
        )
        print(
            f"✅ [TEST PAYMENT] Step 3: API request completed - Status: {test_response.status_code}"
        )

        return jsonify(
            {
                "success": True,
                "keys_configured": True,
                "test_api_status": test_response.status_code,
                "test_api_message": (
                    "API connection successful"
                    if test_response.status_code == 200
                    else f"API returned {test_response.status_code}"
                ),
                "public_key_prefix": payment_service.flutterwave_public_key[:20]
                + "...",
                "secret_key_prefix": payment_service.flutterwave_secret_key[:20]
                + "...",
            }
        )

    except Exception as e:
        print(f"🔴 [TEST PAYMENT] Exception: {str(e)}")
        import traceback

        print(f"🔴 [TEST PAYMENT] Traceback: {traceback.format_exc()}")
        return (
            jsonify({"success": False, "error": str(e), "keys_configured": False}),
            500,
        )


@match.route("/test-payment-service")
@login_required
def test_payment_service():
    """Test if payment service is working"""
    _require_debug_access()
    try:
        service = MatchmakingPaymentService()

        return jsonify(
            {
                "success": True,
                "service_initialized": True,
                "public_key_configured": service.flutterwave_public_key is not None,
                "secret_key_configured": service.flutterwave_secret_key is not None,
                "environment_variables": {
                    "FLW_PUBLIC_KEY": os.getenv("FLW_PUBLIC_KEY") is not None,
                    "FLW_SECRET_KEY": os.getenv("FLW_SECRET_KEY") is not None,
                    "FLUTTERWAVE_PUBLIC_KEY": os.getenv("FLUTTERWAVE_PUBLIC_KEY")
                    is not None,
                    "FLUTTERWAVE_SECRET_KEY": os.getenv("FLUTTERWAVE_SECRET_KEY")
                    is not None,
                },
            }
        )
    except Exception as e:
        return (
            jsonify({"success": False, "error": str(e), "service_initialized": False}),
            500,
        )


# Admin Routes
@match.route("/admin/trigger-matchmaking-expiry-check", methods=["POST"])
@login_required
def admin_trigger_matchmaking_expiry():
    """Manually trigger matchmaking expiry check (admin only)"""
    try:
        success = manual_trigger_matchmaking_expiry_check()

        if success:
            flash("Matchmaking expiry check completed successfully!", "success")
        else:
            flash("Matchmaking expiry check completed with issues", "warning")

        return jsonify({"success": success})

    except Exception as e:
        current_app.logger.error(f"Manual matchmaking expiry trigger error: {str(e)}")
        return jsonify({"success": False, "error": str(e)}), 500


@match.route("/admin/trigger-expired-matchmaking", methods=["POST"])
@login_required
def admin_trigger_expired_matchmaking():
    """Manually trigger expired matchmaking check (admin only)"""
    try:
        expired_count = manual_trigger_expired_matchmaking_check()
        flash(f"Marked {expired_count} matchmaking requests as expired", "success")
        return jsonify({"success": True, "expired_count": expired_count})

    except Exception as e:
        current_app.logger.error(f"Manual expired matchmaking trigger error: {str(e)}")
        return jsonify({"success": False, "error": str(e)}), 500
