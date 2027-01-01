from utils.profile_choices import MARITAL_STATUSES, EDUCATIONAL_LEVELS
from flask import (
    Flask,
    has_request_context,
    url_for,
    redirect,
    render_template,
    request,
    flash,
    Blueprint,
    session,
    current_app,
    g,
    abort,
    make_response,
)
from datetime import date
import ipaddress
import re
from urllib.parse import urlparse, urljoin, urlunparse
from sqlalchemy.orm import aliased, joinedload
from sqlalchemy import and_, exists, false, func, or_

from models import (
    MatchmakingPackage,
    MatchmakingRequest,
    MatchmakingLike,
    MatchmakingView,
    User,
    Message as ChatMessage,
    SponsoredAd,
    AdCampaign,
    BirthdayNotification,
    UserSession,
)
from payments.pricing import PROFILE_BOOST_PRICE_USD
from ads.security import safe_destination_url, safe_media_url
from ads.delivery import eligible_campaigns, pick
from ads.tracking import record_ad_event

from datetime import datetime, timezone
import humanize

from datetime import datetime
import humanize

from sqlalchemy import event
from flask_wtf.csrf import generate_csrf
from werkzeug.security import check_password_hash
from werkzeug.exceptions import NotFound

from flask_login import login_user, logout_user, login_required, current_user
import bleach
import cloudinary.uploader, os
from datetime import datetime, timedelta
from dotenv import load_dotenv
import os, requests, json
from extensions import db, bcrypt
from werkzeug.utils import secure_filename

import cloudinary.uploader
import cloudinary.utils

from time_utils import utcnow
from utils.age_policy import (
    adult_cutoff,
    calculate_age as policy_calculate_age,
    validate_account_dob,
    MIN_ACCOUNT_AGE,
    MIN_PLAUSIBLE_DOB,
)
from utils.group_description import sanitize_group_description
from utils.matchmaking_group import (
    can_open_group_landing,
    can_create_group_post as group_post_allowed,
    can_join_group as group_join_allowed,
    can_view_group,
    can_view_post,
    configured_matchmaking_group_id,
    is_group_member,
    is_private_group_post,
    is_matchmaking_group,
    is_matchmaking_post,
)
from utils.group_post_service import (
    GroupPostCreationError,
    create_group_post as create_group_post_for_author,
)
from utils.social_preview import is_public_post_share_request
# from scheduler import (
#     manual_trigger_matchmaking_expiry_check,
#     manual_trigger_expired_matchmaking_check,
# )
from extensions import db, bcrypt, mail, socketio

from flask import (
    Blueprint,
    render_template,
    redirect,
    url_for,
    request,
    flash,
    jsonify,
    send_file,
)
import logging, secrets, re
from models import (
    User,
    Post,
    Comment,
    Like,
    FriendRequest,
    friendship,
    Notification,
    NotificationType,
    Group,
    GroupNotificationPreference,
    SponsoredAd,
    ReportedContent,
    group_members,
    ReportedContent,
    Country,
    State,
    City,
    Reaction,
    # ReportedPost,
)

from flask_login import login_user, logout_user, login_required, current_user

from extensions import db
from extensions import cache as app_cache
from extensions import cache as app_cache
from werkzeug.security import generate_password_hash, check_password_hash
from datetime import datetime, timedelta
from io import BytesIO
import mimetypes

import random
from extensions import db, login_manager, mail
import string
from dotenv import load_dotenv

from flask import jsonify, request
from random import sample
from datetime import datetime
from payments.payment_service import PaymentService
from flask_caching import Cache
from extensions import csrf
from extensions import limiter

cache = Cache()


def safe_cache_delete(cache_key):
    try:
        app_cache.delete(cache_key)
    except Exception as exc:
        try:
            current_app.logger.warning(
                "Cache delete skipped for %s: %s", cache_key, exc
            )
        except Exception:
            pass


def safe_cache_get(cache_key):
    try:
        return app_cache.get(cache_key)
    except Exception as exc:
        try:
            current_app.logger.warning(
                "Cache get skipped for %s: %s", cache_key, exc
            )
        except Exception:
            pass
        return None


def safe_cache_set(cache_key, value, timeout=300):
    try:
        app_cache.set(cache_key, value, timeout=timeout)
    except Exception as exc:
        try:
            current_app.logger.warning(
                "Cache set skipped for %s: %s", cache_key, exc
            )
        except Exception:
            pass


def resolve_user_by_identifier(user_identifier):
    user = User.query.filter_by(public_id=user_identifier).first()
    if user:
        return user

    if str(user_identifier).isdigit():
        return User.query.get_or_404(int(user_identifier))

    abort(404)


def resolve_post_by_identifier(post_identifier):
    post = Post.query.filter_by(public_id=post_identifier).first()
    if post:
        return post

    if str(post_identifier).isdigit():
        return Post.query.get_or_404(int(post_identifier))

    abort(404)


def _resolved_base_url(base_url=None):
    resolved = (
        base_url if base_url is not None else current_app.config.get("BASE_URL")
    )
    resolved = (resolved or "").rstrip("/")
    if resolved:
        return resolved
    return (request.url_root or "").rstrip("/")


def _absolute_share_url(raw_url, base_url=None):
    if not raw_url:
        return None

    base_url = _resolved_base_url(base_url)

    if raw_url.startswith(("http://", "https://")):
        if base_url:
            parsed_raw = urlparse(raw_url)
            parsed_base = urlparse(base_url)
            raw_host = (parsed_raw.hostname or "").lower()
            base_host = (parsed_base.hostname or "").lower()
            if (
                raw_host
                and base_host
                and raw_host.removeprefix("www.") == base_host.removeprefix("www.")
                and parsed_raw.scheme == "https"
                and parsed_base.scheme == "https"
            ):
                path = parsed_raw.path or ""
                if path.startswith("/uploads/"):
                    path = path.replace("/uploads/", "/public/uploads/", 1)
                return urlunparse(
                    (
                        parsed_base.scheme,
                        parsed_base.netloc,
                        path,
                        parsed_raw.params,
                        parsed_raw.query,
                        parsed_raw.fragment,
                    )
                )
        return raw_url

    if raw_url.startswith("/uploads/"):
        raw_url = raw_url.replace("/uploads/", "/public/uploads/", 1)

    root_url = f"{base_url}/" if base_url else request.url_root
    return urljoin(root_url, raw_url.lstrip("/"))


def _social_preview_image_url(raw_url, base_url=None):
    absolute_url = _absolute_share_url(raw_url, base_url=base_url)
    if not absolute_url:
        return None

    parsed_url = urlparse(absolute_url)
    hostname = (parsed_url.hostname or "").strip().lower()
    if parsed_url.scheme != "https" or not hostname:
        return None
    if (
        hostname == "localhost"
        or "." not in hostname
        or hostname.endswith((".localhost", ".local", ".internal", ".lan"))
    ):
        return None
    try:
        if not ipaddress.ip_address(hostname).is_global:
            return None
    except ValueError:
        pass

    cloudinary_marker = "/image/upload/"
    if "res.cloudinary.com" in absolute_url and cloudinary_marker in absolute_url:
        return absolute_url.replace(
            cloudinary_marker,
            "/image/upload/f_jpg,q_auto,w_1200,h_630,c_fill,g_auto/",
            1,
        )

    return absolute_url


def build_post_share_meta(post, base_url=None, share_url=None):
    preview_post = post.shared_post or post
    fallback_image = url_for("static", filename="assets/img/kim.png")
    candidate_image = preview_post.image or preview_post.gif or post.image or post.gif

    title_author = preview_post.author if preview_post.author else post.author
    description_source = bleach.clean(
        (
            post.content
            or preview_post.content
            or f"See {title_author.full_name}'s post on Kimbela."
        ),
        tags=[],
        strip=True,
    )
    description_source = " ".join(description_source.split())
    if not description_source:
        description_source = f"See {title_author.full_name}'s post on Kimbela."
    description = (
        description_source[:197].rstrip() + "..."
        if len(description_source) > 200
        else description_source
    )
    absolute_image_url = _social_preview_image_url(candidate_image, base_url=base_url)
    using_fallback_image = absolute_image_url is None
    if using_fallback_image:
        absolute_image_url = _social_preview_image_url(
            fallback_image, base_url=base_url
        )
    image_type, _ = mimetypes.guess_type(absolute_image_url or "")
    using_cloudinary_image = bool(
        absolute_image_url and "res.cloudinary.com" in absolute_image_url
    )
    if using_cloudinary_image:
        image_type = "image/jpeg"

    image_width = None
    image_height = None
    if using_fallback_image and absolute_image_url:
        image_width, image_height = "687", "363"
    elif using_cloudinary_image:
        image_width, image_height = "1200", "630"

    target_url = share_url or url_for(
        "user.view_shared_post", post_identifier=post.public_id
    )
    return {
        "title": f"Post by {title_author.full_name} - Kimbela",
        "description": description,
        "url": _absolute_share_url(
            target_url,
            base_url=base_url,
        ),
        "image": absolute_image_url,
        "image_type": image_type,
        "image_width": image_width,
        "image_height": image_height,
    }


def build_private_post_share_meta(post, base_url=None, share_url=None):
    """Expose only the intentional post share excerpt for restricted groups."""
    return build_post_share_meta(post, base_url=base_url, share_url=share_url)


def get_groups_data_for_user(user_id):
    cache_key = f"user_groups_public_v2:{user_id}"
    cached = safe_cache_get(cache_key)
    if cached is not None:
        return _with_current_public_group_counts(cached)

    def is_alumni_married_group(name):
        normalized = (name or "").strip().lower()
        return "alumni" in normalized and "married" in normalized

    member_group_ids = {
        row[0]
        for row in db.session.query(group_members.c.group_id)
        .filter(group_members.c.user_id == user_id)
        .all()
    }
    viewer = db.session.get(User, user_id)
    groups_query = Group.query.filter(Group.is_active.is_(True))
    protected_group_id = configured_matchmaking_group_id()
    if protected_group_id is not None:
        groups_query = groups_query.filter(Group.id != protected_group_id)
    if not (
        viewer
        and (viewer.is_admin or viewer.is_super_admin)
    ):
        public_group_clause = Group.is_private.is_(False)
        if protected_group_id is not None:
            public_group_clause = and_(
                public_group_clause,
                Group.id != protected_group_id,
            )
        discovery_clauses = [public_group_clause, Group.id.in_(member_group_ids)]
        groups_query = groups_query.filter(or_(*discovery_clauses))
        if protected_group_id is not None:
            groups_query = groups_query.filter(Group.id != protected_group_id)
    groups = sorted(
        groups_query.all(),
        key=lambda group: (
            is_alumni_married_group(group.name),
            group.name.lower(),
        ),
    )
    if not groups:
        safe_cache_set(cache_key, [], timeout=60)
        return []

    groups_data = []
    for group in groups:
        groups_data.append(
            {
                "id": group.id,
                "name": group.name,
                "cover_pic": group.image
                or "https://via.placeholder.com/100x100/3B82F6/FFFFFF?text=Group",
                "member_count_label": group.public_member_count_label,
                "is_member": group.id in member_group_ids,
                "unread_count": 0,
            }
        )

    safe_cache_set(cache_key, groups_data, timeout=60)
    return groups_data


def _group_member_counts(group_ids):
    """Return authoritative membership counts for a bounded set of groups."""
    group_ids = list(group_ids)
    if not group_ids:
        return {}

    return {
        group_id: count
        for group_id, count in (
            db.session.query(
                group_members.c.group_id,
                func.count(group_members.c.user_id),
            )
            .filter(group_members.c.group_id.in_(group_ids))
            .group_by(group_members.c.group_id)
            .all()
        )
    }


def _with_current_public_group_counts(groups_data):
    """Refresh administrator-controlled public labels without exposing totals."""
    group_ids = [group["id"] for group in groups_data]
    display_counts = {
        group_id: display_count
        for group_id, display_count in (
            db.session.query(Group.id, Group.display_member_count)
            .filter(Group.id.in_(group_ids))
            .all()
        )
    }
    refreshed = []
    for group_data in groups_data:
        safe_group_data = {
            key: value for key, value in group_data.items() if key != "member_count"
        }
        safe_group_data["member_count_label"] = Group.format_public_member_count(
            display_counts.get(group_data["id"])
        )
        refreshed.append(safe_group_data)
    return refreshed


def format_group_member_count(count):
    """Format a real group membership count without implying false precision."""
    count = max(int(count or 0), 0)
    if count < 100:
        display = str(count)
    elif count < 1000:
        display = f"{(count // 100) * 100}+"
    else:
        thousands = (count // 100) / 10
        display = f"{thousands:.1f}".rstrip("0").rstrip(".") + "K+"
    return f"{display} {'member' if count == 1 else 'members'}"


def _is_matchmaking_group(group):
    """Compatibility wrapper around the centralized stable-ID policy."""
    return is_matchmaking_group(group)


def _can_create_group_post(group, user_account):
    return group_post_allowed(group, user_account)


def _can_owner_manage_post(post, user_account):
    """Central owner policy for feed and group edit/delete endpoints."""
    if post is None or post.author_id != user_account.id:
        return False
    if post.author and post.author.is_ai_persona:
        # AI moderation has a separate, super-admin-only route.
        return False
    if post.group_id is None:
        return True

    group = db.session.get(Group, post.group_id)
    if group is None or not group.is_active:
        return False
    if not can_view_group(group, user_account) or not is_group_member(
        group, user_account
    ):
        return False
    if group.is_private or is_matchmaking_post(post):
        return group_post_allowed(group, user_account)
    return True


def _can_owner_delete_post(post, user_account):
    """Allow an owner to remove their group content without granting post creation."""
    if post is None or post.author_id != user_account.id:
        return False
    if post.author and post.author.is_ai_persona:
        # AI moderation has a separate, super-admin-only route.
        return False
    if post.group_id is None:
        return True

    group = db.session.get(Group, post.group_id)
    return bool(
        group
        and group.is_active
        and can_view_group(group, user_account)
        and is_group_member(group, user_account)
    )


def _exclude_protected_shared_sources(query):
    """Exclude legacy wrappers whose shared source belongs to a protected group."""
    source_post = aliased(Post)
    protected_conditions = [Group.is_private.is_(True)]
    protected_group_id = configured_matchmaking_group_id()
    if protected_group_id is not None:
        protected_conditions.append(Group.id == protected_group_id)
    protected_source_exists = exists().where(
        and_(
            source_post.id == Post.shared_post_id,
            source_post.group_id == Group.id,
            or_(*protected_conditions),
        )
    )
    return query.filter(~protected_source_exists)


load_dotenv()

env_path = os.path.join(os.path.dirname(__file__), ".env")
load_dotenv(dotenv_path=env_path)

# config.py or top of app.py
import cloudinary

cloudinary.config(
    cloud_name=os.getenv("CLOUDINARY_CLOUD_NAME"),
    api_key=os.getenv("CLOUDINARY_API_KEY"),
    api_secret=os.getenv("CLOUDINARY_API_SECRET"),
    secure=True,
)

user = Blueprint("user", __name__)


@user.get("/api/locations/countries")
def get_countries():
    rows = Country.query.with_entities(Country.id, Country.name).order_by(
        Country.name
    )
    return jsonify([{"id": r.id, "name": r.name} for r in rows])


@user.get("/api/locations/states")
def get_states():
    country_id = request.args.get("country_id", type=int)
    if not country_id:
        return jsonify([])
    rows = (
        State.query.with_entities(State.id, State.name)
        .filter_by(country_id=country_id)
        .order_by(State.name)
    )
    return jsonify([{"id": r.id, "name": r.name} for r in rows])


@user.get("/api/locations/cities")
def get_cities():
    state_id = request.args.get("state_id", type=int)
    if not state_id:
        return jsonify([])
    rows = (
        City.query.with_entities(City.id, City.name)
        .filter_by(state_id=state_id)
        .order_by(City.name)
    )
    return jsonify([{"id": r.id, "name": r.name} for r in rows])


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


# Add this function to create a timeago filter
def timeago_filter(dt):
    if dt is None:
        return "Never"

    # Make sure dt is a datetime object
    if isinstance(dt, str):
        try:
            dt = datetime.fromisoformat(dt.replace("Z", "+00:00"))
        except:
            return "Unknown"

    now = utcnow()
    return humanize.naturaltime(now - dt)


def is_strong_password(password):
    if len(password) < 8:
        return False
    if not re.search(r"[a-z]", password):
        return False
    if not re.search(r"[A-Z]", password):
        return False
    if not re.search(r"\d", password):
        return False
    if not re.search(r"[!@#$%^&*(),.?\":{}|<>]", password):
        return False
    return True


def calculate_age(birth_date):
    if not birth_date:
        return 0
    age = policy_calculate_age(birth_date)
    return age if age is not None else 0


@user.route("/")
@user.route("/index", methods=["GET", "POST"])
def index():
    from models import Testimonial

    published = (
        Testimonial.query.filter_by(is_published=True)
        .order_by(Testimonial.sort_order.asc(), Testimonial.id.asc())
        .all()
    )
    testimonials = []
    seen_quotes = set()
    for item in published:
        key = (item.author_name.strip().casefold(), item.quote.strip().casefold())
        if key not in seen_quotes:
            seen_quotes.add(key)
            testimonials.append(item)
    return render_template("index.html", testimonials=testimonials)


@user.get("/install")
def install_app():
    """Public, database-independent PWA installation guide."""
    return render_template("install.html")


@user.get("/pwa/launch")
def pwa_launch():
    """PWA start_url entry screen showing branded splash before routing by auth state."""
    raw_next = (request.args.get("next") or "").strip()
    safe_next = (
        raw_next
        if raw_next.startswith("/") and not raw_next.startswith("//") and "\\" not in raw_next
        else None
    )

    is_authenticated = bool(getattr(current_user, "is_authenticated", False))
    if is_authenticated:
        if safe_next:
            destination = safe_next
        elif getattr(current_user, "is_super_admin", False):
            destination = url_for("admin.admin_dashboard")
        elif getattr(current_user, "is_admin", False):
            destination = url_for("admin.admin_reports")
        else:
            destination = url_for("user.user_dashboard")
    else:
        destination = (
            url_for("auth.login", next=safe_next)
            if safe_next
            else url_for("auth.login")
        )

    response = make_response(
        render_template(
            "pwa_splash.html",
            destination=destination,
            is_authenticated=is_authenticated,
        )
    )
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    response.headers["Pragma"] = "no-cache"
    response.headers["Expires"] = "0"
    response.headers["Vary"] = "Cookie"
    return response


def timeago(dt):
    now = utcnow()
    diff = now - dt
    if diff.days > 0:
        return f"{diff.days}d ago"
    hours = diff.seconds // 3600
    if hours > 0:
        return f"{hours}h ago"
    mins = diff.seconds // 60
    return f"{mins}m ago" if mins > 0 else "just now"

    app.jinja_env.filters["timeago"] = timeago


# Run this once to create sample packages
def create_sample_packages():
    packages = [
        MatchmakingPackage(
            name="Basic",
            description="Perfect for casual matchmaking",
            price=float(PROFILE_BOOST_PRICE_USD),
            duration_days=7,
            features="Basic Profile Listing,7 Days Duration,Basic Matching,Limited Visibility",
        ),
        MatchmakingPackage(
            name="Standard",
            description="Great for serious connections",
            price=float(PROFILE_BOOST_PRICE_USD),
            duration_days=14,
            features="Enhanced Profile Listing,14 Days Duration,Advanced Matching,Priority Placement,Message Responses",
        ),
        MatchmakingPackage(
            name="Premium",
            description="Maximum visibility and matches",
            price=float(PROFILE_BOOST_PRICE_USD),
            duration_days=30,
            features="Premium Profile Listing,30 Days Duration,Advanced Matching,Top Placement,Unlimited Messages,Personal Matchmaker",
        ),
        MatchmakingPackage(
            name="Elite",
            description="For exclusive matchmaking",
            price=float(PROFILE_BOOST_PRICE_USD),
            duration_days=60,
            features="Elite Profile Listing,60 Days Duration,VIP Matching,Featured Placement,Unlimited Messages,Dedicated Matchmaker,Background Verification",
        ),
    ]

    for package in packages:
        db.session.add(package)

    db.session.commit()


from sqlalchemy import select, func, exists, and_
from sqlalchemy.orm import joinedload, contains_eager
from flask_caching import Cache

from werkzeug.exceptions import RequestEntityTooLarge

from werkzeug.exceptions import RequestEntityTooLarge


def _birthday_local_date(account):
    """Return the calendar date shown to this member for birthday alerts."""
    import pytz

    try:
        local_zone = pytz.timezone(account.timezone or "UTC")
    except (pytz.UnknownTimeZoneError, AttributeError):
        local_zone = pytz.UTC
    return datetime.now(pytz.UTC).astimezone(local_zone).date()


@user.route("/api/birthdays/today")
@login_required
def get_today_birthdays():
    """Get all visible members with birthdays today."""
    from scheduler import (
        eligible_birthday_people,
        birthday_people_on,
        ensure_birthday_notification,
        observed_birthday_date,
    )

    today = _birthday_local_date(current_user)
    candidates = birthday_people_on(today)
    birthday_users = eligible_birthday_people(current_user, today, candidates)
    notification_by_user_id = {}
    for friend in birthday_users:
        row, _ = ensure_birthday_notification(current_user, friend, today, candidates)
        notification_by_user_id[friend.id] = row
    if current_user.dob and observed_birthday_date(current_user.dob, today.year) == today:
        ensure_birthday_notification(current_user, current_user, today, candidates)

    birthday_friends = []
    for friend in birthday_users:
        notification = notification_by_user_id.get(friend.id)
        birthday_friends.append(
                {
                    "id": friend.id,
                    "name": friend.full_name,
                    "avatar": friend.profile_pic
                    or url_for("static", filename="assets/img/default-avatar.png"),
                    "age": (today.year - friend.dob.year) if friend.show_age_on_profile else None,
                    "is_seen": bool(notification and notification.is_seen),
                    "is_wished": bool(notification and notification.is_wished),
                    "is_pending": bool(notification and not notification.is_wished),
                }
            )

    visible_birthday_user_ids = {friend.id for friend in birthday_users}
    unread_count = sum(
        1
        for birthday_user_id, notification in notification_by_user_id.items()
        if current_user.birthday_notifications_enabled
        if birthday_user_id in visible_birthday_user_ids
        and not notification.is_seen
        and not notification.is_wished
    )
    return jsonify(
        {
            "success": True,
            "birthdays": birthday_friends,
            "count": unread_count,
            "unread_count": unread_count,
        }
    )


@user.route("/api/birthdays/upcoming")
@login_required
def get_upcoming_birthdays_api():
    """Get upcoming birthdays (next 7 days)"""
    upcoming = get_upcoming_birthdays(current_user.id, days_ahead=7)

    birthdays_data = []
    for item in upcoming:
        birthdays_data.append(
            {
                "id": item["friend"].id,
                "name": item["friend"].full_name,
                "avatar": item["friend"].profile_pic
                or url_for("static", filename="assets/img/default-avatar.png"),
                "days_until": item["days_until"],
                "birthday_date": item["birthday_date"].isoformat(),
                "age": item["age"],
            }
        )

    return jsonify({"success": True, "birthdays": birthdays_data})


@user.route("/api/birthday/wish", methods=["POST"])
@login_required
def send_birthday_wish():
    """Resolve one birthday action and send at most one birthday message."""
    try:
        if not request.is_json:
            return (
                jsonify(
                    {"success": False, "error": "Content-Type must be application/json"}
                ),
                400,
            )

        data = request.get_json()
        if not data:
            return jsonify({"success": False, "error": "No data provided"}), 400

        friend_id = data.get("friend_id")
        message = data.get("message", "Happy Birthday! 🎉").strip()

        if not friend_id:
            return jsonify({"success": False, "error": "Friend ID is required"}), 400

        try:
            friend_id = int(friend_id)
        except (ValueError, TypeError):
            return jsonify({"success": False, "error": "Invalid friend ID format"}), 400

        friend = db.session.get(User, friend_id)

        if not friend:
            return jsonify({"success": False, "error": "Friend not found"}), 404

        today = _birthday_local_date(current_user)
        from scheduler import observed_birthday_date

        if not friend.dob or observed_birthday_date(friend.dob, today.year) != today:
            return jsonify({"success": False, "error": "This birthday is not today"}), 400
        if not friend.is_active or friend.id == current_user.id or not current_user.can_interact_with(friend):
            return jsonify({"success": False, "error": "Birthday member is unavailable"}), 403

        from scheduler import ensure_birthday_notification

        notification, _ = ensure_birthday_notification(current_user, friend, today)

        if notification and notification.is_wished:
            notification.is_seen = True
            db.session.commit()
            return jsonify(
                {
                    "success": True,
                    "message": "Birthday wish already sent.",
                    "notification_id": notification.id,
                    "friend_name": friend.full_name,
                    "is_wished": True,
                    "duplicate": True,
                }
            )

        notification.is_wished = True
        notification.is_seen = True
        notification.wish_message = message
        notification.wished_at = utcnow()

        birthday_message = ChatMessage(
            sender_id=current_user.id,
            receiver_id=friend.id,
            content=f"🎂 {message}",
            timestamp=utcnow(),
            status="sent",
            message_type="birthday_wish",
            message_data={
                "is_birthday_wish": True,
                "original_message": message,
                "wish_sent_at": utcnow().isoformat(),
                "friend_name": friend.full_name,
                "wisher_name": current_user.full_name,
            },
        )
        db.session.add(birthday_message)
        db.session.flush()
        db.session.commit()

        return jsonify(
            {
                "success": True,
                "message": "Birthday wish sent! 🎉",
                "message_id": birthday_message.id,
                "notification_id": notification.id,
                "timestamp": utcnow().isoformat(),
                "friend_name": friend.full_name,
                "is_wished": True,
                "duplicate": False,
            }
        )

    except Exception:
        db.session.rollback()
        current_app.logger.exception(
            "Birthday wish failed for user %s and birthday user %s",
            current_user.id,
            friend_id if "friend_id" in locals() else None,
        )
        return (
            jsonify(
                {
                    "success": False,
                    "error": "Failed to send birthday wish",
                }
            ),
            500,
        )


@user.route("/api/birthday/notifications/mark_seen", methods=["POST"])
@login_required
def mark_birthday_notifications_seen():
    """Mark birthday notifications as seen"""
    try:
        rows = BirthdayNotification.query.filter_by(
            user_id=current_user.id,
            birthday_date=_birthday_local_date(current_user),
            is_seen=False,
        ).all()
        notification_ids = [row.notification_id for row in rows if row.notification_id]
        for row in rows:
            row.is_seen = True
        if notification_ids:
            Notification.query.filter(
                Notification.user_id == current_user.id,
                Notification.id.in_(notification_ids),
            ).update({"is_read": True}, synchronize_session=False)
        db.session.commit()
        if notification_ids:
            invalidate_notification_cache(current_user.id)
        return jsonify({"success": True})

    except Exception as e:
        db.session.rollback()
        return jsonify({"success": False, "error": str(e)}), 500


DASHBOARD_AD_PLACEMENTS = {
    "top_banner": "dashboard-top",
    "sidebar_banner": "dashboard-sidebar",
    "vertical_banner": "dashboard-vertical",
    "spotlight_banner": "dashboard-spotlight",
}


def get_dashboard_reaction_data(post_ids, user_id):
    """Bulk-load reaction totals, type breakdowns, and viewer state."""
    post_ids = list(dict.fromkeys(post_ids))
    if not post_ids:
        return {}, {}, {}

    reaction_counts_by_post_id = {}
    reaction_types_by_post_id = {}
    reaction_rows = (
        db.session.query(
            Reaction.post_id,
            Reaction.reaction_type,
            func.count(Reaction.id),
        )
        .filter(Reaction.post_id.in_(post_ids))
        .group_by(Reaction.post_id, Reaction.reaction_type)
        .all()
    )
    for post_id, reaction_type, count in reaction_rows:
        reaction_counts_by_post_id[post_id] = (
            reaction_counts_by_post_id.get(post_id, 0) + count
        )
        reaction_types_by_post_id.setdefault(post_id, {})[reaction_type] = count

    current_user_reaction_by_post_id = dict(
        db.session.query(Reaction.post_id, Reaction.reaction_type)
        .filter(
            Reaction.user_id == user_id,
            Reaction.post_id.in_(post_ids),
        )
        .all()
    )

    return (
        reaction_counts_by_post_id,
        reaction_types_by_post_id,
        current_user_reaction_by_post_id,
    )


GROUP_POSTS_BATCH_SIZE = 10


def _group_post_template_data(posts, viewer):
    post_ids = [post.id for post in posts]
    (
        reaction_counts_by_post_id,
        _,
        current_user_reaction_by_post_id,
    ) = get_dashboard_reaction_data(post_ids, viewer.id)
    comment_counts_by_post_id = {}
    comments_by_post_id = {post_id: [] for post_id in post_ids}
    if post_ids:
        comment_counts_by_post_id = dict(
            db.session.query(Comment.post_id, func.count(Comment.id))
            .filter(Comment.post_id.in_(post_ids))
            .group_by(Comment.post_id)
            .all()
        )
        ranked_comments = (
            db.session.query(
                Comment.id.label("comment_id"),
                func.row_number()
                .over(
                    partition_by=Comment.post_id,
                    order_by=(Comment.created_at.asc(), Comment.id.asc()),
                )
                .label("position"),
            )
            .filter(Comment.post_id.in_(post_ids))
            .subquery()
        )
        visible_comments = (
            Comment.query.join(
                ranked_comments,
                ranked_comments.c.comment_id == Comment.id,
            )
            .options(joinedload(Comment.author))
            .filter(ranked_comments.c.position <= 100)
            .order_by(Comment.post_id.asc(), Comment.created_at.asc(), Comment.id.asc())
            .all()
        )
        for comment in visible_comments:
            comments_by_post_id[comment.post_id].append(comment)
    return {
        "reaction_counts_by_post_id": reaction_counts_by_post_id,
        "current_user_reaction_by_post_id": current_user_reaction_by_post_id,
        "comments_by_post_id": comments_by_post_id,
        "comment_counts_by_post_id": comment_counts_by_post_id,
    }


def get_group_post_batch(
    group,
    viewer,
    cursor=None,
    limit=GROUP_POSTS_BATCH_SIZE,
    page=1,
):
    """Load one bounded group-post batch and its template data."""
    limit = max(1, min(int(limit or GROUP_POSTS_BATCH_SIZE), 20))
    query = _exclude_protected_shared_sources(
        Post.query.filter(Post.group_id == group.id)
    )
    if cursor:
        query = query.filter(Post.id < cursor)

    query = (
        query.options(
            joinedload(Post.author),
        )
        .order_by(Post.created_at.desc(), Post.id.desc())
    )
    if not cursor and page and page > 1:
        query = query.offset((page - 1) * limit)
    rows = query.limit(limit + 1).all()
    has_more = len(rows) > limit
    posts = [post for post in rows[:limit] if can_view_post(post, viewer)]
    template_data = _group_post_template_data(posts, viewer)
    return {
        "posts": posts,
        "has_more": has_more,
        "next_cursor": posts[-1].id if posts and has_more else None,
        **template_data,
    }


def get_dashboard_friend_request_states(user_id, suggestion_ids, friend_ids):
    """Bulk-load the existing request/friend state for dashboard suggestions."""
    suggestion_ids = list(dict.fromkeys(suggestion_ids))
    if not suggestion_ids:
        return {}

    pending_rows = (
        db.session.query(FriendRequest.sender_id, FriendRequest.receiver_id)
        .filter(
            FriendRequest.status == "pending",
            or_(
                and_(
                    FriendRequest.sender_id == user_id,
                    FriendRequest.receiver_id.in_(suggestion_ids),
                ),
                and_(
                    FriendRequest.receiver_id == user_id,
                    FriendRequest.sender_id.in_(suggestion_ids),
                ),
            ),
        )
        .all()
    )
    sent_ids = {
        receiver_id
        for sender_id, receiver_id in pending_rows
        if sender_id == user_id
    }
    received_ids = {
        sender_id
        for sender_id, receiver_id in pending_rows
        if receiver_id == user_id
    }
    friend_ids = set(friend_ids)

    states = {}
    for suggestion_id in suggestion_ids:
        if suggestion_id in sent_ids:
            states[suggestion_id] = "sent"
        elif suggestion_id in received_ids:
            states[suggestion_id] = "received"
        elif suggestion_id in friend_ids:
            states[suggestion_id] = "friends"
        else:
            states[suggestion_id] = "none"
    return states


def get_dashboard_banner_campaigns(current_time, viewer=None):
    viewer = viewer if viewer is not None else (
        current_user if getattr(current_user, "is_authenticated", False) else None
    )
    candidates = eligible_campaigns(viewer, DASHBOARD_AD_PLACEMENTS.values(), current_time)
    by_placement = {}
    for key, placement in DASHBOARD_AD_PLACEMENTS.items():
        chosen = pick([ad for ad in candidates if ad.placement == placement], 1)
        if chosen: by_placement[key] = chosen[0]
    return by_placement


def get_active_sponsored_items_for_user(viewer, current_time=None):
    """Return interleaved active ad campaigns and verified matchmaking profile boosts.

    Requirements:
    - Paid campaigns verified (payment_status in ('paid', 'completed') unless testing)
    - Campaign active date range and placement
    - Campaign demographic/geographic targeting matching viewer
    - Profile boosts strictly verified via featured_boosts_for_viewer (MatchmakingPayments completed & paid)
    - Clearly distinguishable badge: 'Sponsored' for ads, 'Sponsored Profile' for boosts
    - Excludes ordinary profiles
    - Respects viewer blocking, privacy (show_age_on_profile), and age restrictions
    """
    if not viewer or not getattr(viewer, "is_authenticated", False):
        return []

    current_time = current_time or utcnow()
    items = []
    seen_ids = set()

    viewer_age = None
    if viewer.dob:
        viewer_age = current_time.year - viewer.dob.year - (
            (current_time.month, current_time.day) < (viewer.dob.month, viewer.dob.day)
        )

    # 1. Eligible Ad Campaigns
    campaigns = pick(eligible_campaigns(viewer, ["sponsored"], current_time), 10000)

    matched_campaigns = []
    for ad in campaigns:
        sponsor_name = "Sponsored Partner"
        if ad.user:
            sponsor_name = (
                getattr(ad.user, "business_name", None)
                or ad.user.full_name
                or "Sponsored Partner"
            )

        matched_campaigns.append(
            {
                "id": f"ad_{ad.id}",
                "raw_id": ad.id,
                "item_type": "campaign",
                "title": ad.title or "Special Offer",
                "description": ad.description or "",
                "image_url": safe_media_url(ad.image)
                or "https://via.placeholder.com/600x300/4F46E5/FFFFFF?text=Sponsored+Ad",
                "target_url": safe_destination_url(ad.target_url),
                "call_to_action": ad.call_to_action or "Learn More",
                "badge": "Sponsored",
                "sponsor_name": sponsor_name,
                "is_boost": False,
                "placement": ad.placement or "sponsored",
            }
        )

    fallback_items = []
    if not matched_campaigns:
        from ads.delivery import feed_candidates
        candidates = feed_candidates(viewer, current_time)
        matched_campaigns = [item for item in candidates if item.get("kind") == "campaign"]
        fallback_items = [item for item in candidates if item.get("kind") != "campaign"]

    # 2. Verified Boost Profiles
    from utils.matchmaking_boosts import featured_boosts_for_viewer

    boost_page = featured_boosts_for_viewer(viewer, now=current_time, per_page=6)
    if boost_page.pages > 1:
        selected_page = random.randint(1, boost_page.pages)
        if selected_page != 1:
            boost_page = featured_boosts_for_viewer(
                viewer, now=current_time, page=selected_page, per_page=6
            )
    boosted_items = []
    if boost_page and boost_page.items:
        for boost in boost_page.items:
            user = boost.user
            if not user:
                continue

            u_age = None
            if user.dob and getattr(user, "show_age_on_profile", True):
                u_age = current_time.year - user.dob.year - (
                    (current_time.month, current_time.day)
                    < (user.dob.month, user.dob.day)
                )

            loc_parts = [p for p in (user.city, user.country) if p]
            location = ", ".join(loc_parts)

            boosted_items.append(
                {
                    "id": f"boost_{boost.id}",
                    "raw_id": boost.id,
                    "item_type": "boost_profile",
                    "title": f"{user.first_name} {user.last_name}",
                    "description": boost.about_you
                    or user.bio
                    or user.about_me
                    or f"Connect with {user.first_name} on Kimbela.",
                    "image_url": boost.image
                    or user.profile_pic
                    or (
                        url_for(
                            "static", filename="assets/img/default-avatar.png"
                        )
                        if has_request_context()
                        else "/static/assets/img/default-avatar.png"
                    ),
                    "target_url": (
                        url_for("user.view_profile", user_identifier=user.public_id)
                        if has_request_context()
                        else f"/profile/{user.public_id}"
                    ),
                    "call_to_action": "View Profile",
                    "badge": "Sponsored Profile",
                    "sponsor_name": "Kimbela Matchmaking",
                    "is_boost": True,
                    "user_id": user.id,
                    "age": u_age,
                    "gender": user.gender,
                    "location": location,
                }
            )

    primary_items, secondary_items = matched_campaigns or fallback_items, boosted_items
    if boosted_items and not matched_campaigns:
        # Verified boosts get the first sponsored slot only when no paid campaign qualifies.
        primary_items, secondary_items = boosted_items, fallback_items

    c_idx, b_idx = 0, 0
    while c_idx < len(primary_items) or b_idx < len(secondary_items):
        if c_idx < len(primary_items):
            item = primary_items[c_idx]
            if item["id"] not in seen_ids:
                seen_ids.add(item["id"])
                items.append(item)
            c_idx += 1
        if b_idx < len(secondary_items):
            item = secondary_items[b_idx]
            if item["id"] not in seen_ids:
                seen_ids.add(item["id"])
                items.append(item)
            b_idx += 1

    return items


def get_group_sponsored_items_for_user(group, viewer, current_time=None):
    """Use the home-feed boost selection in accessible group feeds."""
    if is_matchmaking_group(group):
        return []
    items = get_active_sponsored_items_for_user(viewer, current_time)
    if group.is_private:
        return [item for item in items if item["is_boost"]]
    return items


def _parse_interest_tokens(interests_field):
    if not interests_field:
        return set()
    raw = str(interests_field).strip()
    if not raw:
        return set()
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, list):
            return {str(item).strip().lower() for item in parsed if str(item).strip()}
    except (TypeError, ValueError):
        pass
    return {item.strip().lower() for item in raw.split(",") if item.strip()}


_WILDCARD_PREFERENCES = {
    "",
    "any",
    "all",
    "both",
    "none",
    "no preference",
    "no_preference",
    "prefer not to say",
}


def _normalize_preference_value(value):
    text_val = (str(value).strip().lower() if value is not None else "")
    if text_val in _WILDCARD_PREFERENCES:
        return ""
    return text_val


def _get_active_matchmaking_preferences(viewer):
    """Return explicit active MatchmakingRequest preferences for viewer, if any."""
    if not viewer:
        return None
    explicit = getattr(viewer, "matchmaking_preferences", None)
    if explicit is not None:
        return explicit

    viewer_id = getattr(viewer, "id", None)
    if viewer_id is None:
        return None

    try:
        from flask import has_app_context
        from models import MatchmakingRequest

        if not has_app_context():
            return None

        now = utcnow()
        return (
            MatchmakingRequest.query.filter(
                MatchmakingRequest.user_id == viewer_id,
                MatchmakingRequest.status == "active",
                or_(
                    MatchmakingRequest.end_date.is_(None),
                    MatchmakingRequest.end_date > now,
                ),
            )
            .order_by(MatchmakingRequest.id.desc())
            .first()
        )
    except Exception:
        return None


def _extract_user_age(account):
    age_val = getattr(account, "age", None)
    if callable(age_val):
        age_val = age_val()
    return age_val if isinstance(age_val, (int, float)) and age_val > 0 else None


def _parse_pref_interest_tokens(prefs, attr_name):
    if not prefs:
        return set()
    getter = getattr(prefs, f"get_{attr_name}", None)
    raw = getter() if callable(getter) else getattr(prefs, attr_name, None)
    if isinstance(raw, (list, tuple, set)):
        return {str(item).strip().lower() for item in raw if str(item).strip()}
    return _parse_interest_tokens(raw)


def calculate_match_score(viewer, target, viewer_preferences=None):
    """Calculate an explainable, normalized compatibility score (0-100).

    - Scores only criteria where both the reference (explicit preference or
      viewer profile signal) and the target's corresponding profile value exist.
    - Never adds an artificial minimum floor or flat bonus.
    - Never treats religion, ethnicity, marital status, or education as
      automatic compatibility advantages; religion/ethnicity/gender are only
      scored when explicitly specified in MatchmakingRequest preferences.
    - Returns None when there are fewer than 2 comparable criteria or no
      substantive matching signal (interests or explicit preferences).
    """
    if not viewer or not target:
        return None

    viewer_id = getattr(viewer, "id", None)
    target_id = getattr(target, "id", None)
    if viewer_id is not None and target_id is not None and viewer_id == target_id:
        return None

    prefs = (
        viewer_preferences
        if viewer_preferences is not None
        else _get_active_matchmaking_preferences(viewer)
    )

    earned_weight = 0.0
    available_weight = 0.0
    comparable_signals = 0
    has_substantive_signal = False

    # 1. Interests (weight 40): prefer explicit partner_interests, else viewer vs target
    pref_interests = _parse_pref_interest_tokens(prefs, "partner_interests")
    viewer_interests = _parse_interest_tokens(
        getattr(viewer, "interests", None)
    ) or _parse_pref_interest_tokens(prefs, "your_interests")
    target_interests = _parse_interest_tokens(getattr(target, "interests", None))

    if pref_interests and target_interests:
        ratio = len(pref_interests & target_interests) / len(pref_interests)
        earned_weight += 40.0 * ratio
        available_weight += 40.0
        comparable_signals += 1
        has_substantive_signal = True
    elif viewer_interests and target_interests:
        union = viewer_interests | target_interests
        ratio = len(viewer_interests & target_interests) / len(union)
        earned_weight += 40.0 * ratio
        available_weight += 40.0
        comparable_signals += 1
        has_substantive_signal = True

    # 2. Location (weight 30): explicit partner location preference, else viewer vs target
    t_city = (getattr(target, "city", None) or "").strip().lower()
    t_state = (getattr(target, "state", None) or "").strip().lower()
    t_country = (getattr(target, "country", None) or "").strip().lower()

    p_city = _normalize_preference_value(getattr(prefs, "partner_city", None)) if prefs else ""
    p_state = _normalize_preference_value(getattr(prefs, "partner_state", None)) if prefs else ""
    p_country = _normalize_preference_value(getattr(prefs, "partner_country", None)) if prefs else ""

    if p_city or p_state or p_country:
        loc_comparable = True
        if p_country and t_country and p_country != t_country:
            loc_ratio = 0.0
        elif p_city:
            if t_city == p_city and (not p_state or not t_state or t_state == p_state):
                loc_ratio = 1.0
            elif p_state and t_state == p_state:
                loc_ratio = 0.6
            elif p_country and t_country == p_country:
                loc_ratio = 0.3
            elif t_city or t_state or t_country:
                loc_ratio = 0.0
            else:
                loc_comparable = False
        elif p_state:
            if t_state == p_state:
                loc_ratio = 1.0
            elif p_country and t_country == p_country:
                loc_ratio = 0.4
            elif t_state or t_country:
                loc_ratio = 0.0
            else:
                loc_comparable = False
        else:
            if t_country == p_country:
                loc_ratio = 1.0
            elif t_country:
                loc_ratio = 0.0
            else:
                loc_comparable = False

        if loc_comparable:
            earned_weight += 30.0 * loc_ratio
            available_weight += 30.0
            comparable_signals += 1
            has_substantive_signal = True
    else:
        v_city = (getattr(viewer, "city", None) or "").strip().lower()
        v_state = (getattr(viewer, "state", None) or "").strip().lower()
        v_country = (getattr(viewer, "country", None) or "").strip().lower()

        loc_comparable = True
        if v_country and t_country and v_country != t_country:
            loc_ratio = 0.0
        elif v_city and t_city:
            if v_city == t_city and (not v_state or not t_state or v_state == t_state):
                loc_ratio = 1.0
            elif v_state and t_state and v_state == t_state:
                loc_ratio = 0.65
            elif v_country and t_country and v_country == t_country:
                loc_ratio = 0.35
            else:
                loc_ratio = 0.0
        elif v_state and t_state:
            if v_state == t_state:
                loc_ratio = 1.0
            elif v_country and t_country and v_country == t_country:
                loc_ratio = 0.35
            else:
                loc_ratio = 0.0
        elif v_country and t_country:
            loc_ratio = 1.0 if v_country == t_country else 0.0
        else:
            loc_comparable = False

        if loc_comparable:
            earned_weight += 30.0 * loc_ratio
            available_weight += 30.0
            comparable_signals += 1

    # 3. Age (weight 20): explicit min_age/max_age preference, else neutral age proximity
    t_age = _extract_user_age(target)
    p_min_age = getattr(prefs, "min_age", None) if prefs else None
    p_max_age = getattr(prefs, "max_age", None) if prefs else None

    if t_age is not None and (p_min_age is not None or p_max_age is not None):
        gap = 0
        if p_min_age is not None and t_age < p_min_age:
            gap = p_min_age - t_age
        elif p_max_age is not None and t_age > p_max_age:
            gap = t_age - p_max_age

        if gap == 0:
            age_ratio = 1.0
        elif gap <= 2:
            age_ratio = 0.4
        elif gap <= 5:
            age_ratio = 0.15
        else:
            age_ratio = 0.0

        earned_weight += 20.0 * age_ratio
        available_weight += 20.0
        comparable_signals += 1
        has_substantive_signal = True
    else:
        v_age = _extract_user_age(viewer)
        if v_age is not None and t_age is not None:
            age_diff = abs(v_age - t_age)
            if age_diff <= 3:
                age_ratio = 1.0
            elif age_diff <= 6:
                age_ratio = 0.75
            elif age_diff <= 10:
                age_ratio = 0.5
            elif age_diff <= 15:
                age_ratio = 0.25
            else:
                age_ratio = 0.0

            earned_weight += 20.0 * age_ratio
            available_weight += 20.0
            comparable_signals += 1

    # 4. Explicit-only MatchmakingRequest preferences (gender, religion, ethnicity)
    if prefs is not None:
        p_gender = _normalize_preference_value(getattr(prefs, "partner_gender", None))
        t_gender = _normalize_preference_value(getattr(target, "gender", None))
        if p_gender and t_gender:
            earned_weight += 15.0 if p_gender == t_gender else 0.0
            available_weight += 15.0
            comparable_signals += 1
            has_substantive_signal = True

        p_religion = _normalize_preference_value(getattr(prefs, "partner_religion", None))
        t_religion = _normalize_preference_value(getattr(target, "religion", None))
        if p_religion and t_religion:
            earned_weight += 10.0 if p_religion == t_religion else 0.0
            available_weight += 10.0
            comparable_signals += 1
            has_substantive_signal = True

        p_ethnicity = _normalize_preference_value(getattr(prefs, "partner_ethnicity", None))
        t_ethnicity = _normalize_preference_value(getattr(target, "ethnicity", None))
        if p_ethnicity and t_ethnicity:
            earned_weight += 10.0 if p_ethnicity == t_ethnicity else 0.0
            available_weight += 10.0
            comparable_signals += 1
            has_substantive_signal = True

    if comparable_signals < 2 or not has_substantive_signal or available_weight <= 0:
        return None

    return int(round(max(0.0, min(100.0, (earned_weight / available_weight) * 100.0))))


PRESENCE_ONLINE_THRESHOLD_SECONDS = 300   # <= 5 minutes since last activity
PRESENCE_AWAY_THRESHOLD_SECONDS = 1800    # > 5 minutes and <= 30 minutes
PRESENCE_ACTIVITY_REFRESH_SECONDS = 60    # Refresh DB last_seen every 60s of active use


def _to_naive_utc(dt):
    """Normalize aware or naive datetimes to naive UTC for consistent comparisons."""
    if dt is None:
        return None
    if dt.tzinfo is not None:
        return dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def get_user_presence_status(user, now=None):
    """Return 'online', 'away', or 'offline' using UTC timestamps and active session state.

    Thresholds:
    - 'online': is_active and is_online are True, last_seen is present, and age <= 300s (5m)
    - 'away': is_active and is_online are True, last_seen is present, and 300s < age <= 1800s (30m)
    - 'offline': missing/stale (>30m) last_seen, inactive account, logged out, or disconnected
    """
    if not user:
        return "offline"
    if not getattr(user, "is_active", True):
        return "offline"
    if not getattr(user, "is_online", False):
        return "offline"

    last_seen = _to_naive_utc(getattr(user, "last_seen", None))
    if last_seen is None:
        return "offline"

    now_utc = _to_naive_utc(now if now is not None else utcnow())
    diff_seconds = (now_utc - last_seen).total_seconds()
    if diff_seconds < 0:
        diff_seconds = 0.0

    if diff_seconds <= PRESENCE_ONLINE_THRESHOLD_SECONDS:
        return "online"
    if diff_seconds <= PRESENCE_AWAY_THRESHOLD_SECONDS:
        return "away"
    return "offline"


def is_user_online(user, now=None):
    """Return True only when computed presence status is 'online'."""
    return get_user_presence_status(user, now=now) == "online"


@user.route("/user_dashboard", methods=["GET", "POST"])
@login_required
def user_dashboard():
    """Main dashboard route with full support for images, videos, and GIPHY GIFs"""

    # ===== POST REQUEST =====
    if request.method == "POST":
        if (
            request.headers.get("X-Requested-With") == "XMLHttpRequest"
            and request.headers.get("X-File-Upload") == "true"
        ):
            if request.headers.get("X-Upload-Progress") == "stream":
                from flask import Response, stream_with_context

                media_file = request.files.get("media")
                from utils.video_service import is_video_upload

                if is_video_upload(media_file):
                    def upload_events():
                        # Multipart parsing has completed before the first event.
                        yield '{"state":"uploaded"}\n'
                        yield '{"state":"processing"}\n'
                        result = current_app.make_response(handle_ajax_post_upload())
                        yield result.get_data(as_text=True).strip() + "\n"

                    response = Response(
                        stream_with_context(upload_events()),
                        content_type="application/x-ndjson",
                    )
                    response.headers["X-Accel-Buffering"] = "no"
                    response.headers["Cache-Control"] = "no-store"
                    return response
            return handle_ajax_post_upload()  # Your existing handler, if any

        try:
            post_content = request.form.get("post_content", "").strip()
            media_file = request.files.get("media")
            gif_url = request.form.get("gif_url", "").strip()  # From hidden input
            post_location = request.form.get("post_location", "").strip()
            from utils.feed_post_service import (
                FeedPostCreationError,
                create_feed_post,
            )

            try:
                new_post = create_feed_post(
                    author=current_user,
                    content=post_content,
                    media_file=media_file,
                    gif_url=gif_url,
                    location=post_location,
                )
            except FeedPostCreationError as exc:
                flash(exc.user_message, exc.category)
                return redirect(url_for("user.user_dashboard"))

            print(f"Post created successfully! ID: {new_post.id}")
            if new_post.image:
                print(f"→ Image: {new_post.image}")
            if new_post.video:
                print(f"→ Video: {new_post.video}")
            if new_post.gif:
                print(f"→ GIF: {new_post.gif}")

            flash("Your post was created successfully!", "success")
            return redirect(url_for("user.user_dashboard"))

        except RequestEntityTooLarge:
            flash("File is too large! Maximum size is 100MB.", "danger")
            return redirect(url_for("user.user_dashboard"))
        except Exception as e:
            db.session.rollback()
            print(f"Error creating post: {e}")
            flash("An error occurred. Please try again.", "danger")
            return redirect(url_for("user.user_dashboard"))

    # ===== GET REQUEST =====
    import time
    timings = {}
    
    t0 = time.time()
    user_id = current_user.id
    cursor = request.args.get("cursor", type=int)
    limit = request.args.get("limit", 10, type=int)

    posts, next_cursor, has_more = get_visible_posts_optimized(
        user_id, cursor=cursor, limit=limit
    )
    timings['get_visible_posts_optimized'] = time.time() - t0

    is_ajax_request = request.headers.get("X-Requested-With") == "XMLHttpRequest"
    post_ids = [post.id for post in posts]
    reaction_counts_by_post_id = {}
    reaction_types_by_post_id = {}
    current_user_reaction_by_post_id = {}
    if not is_ajax_request:
        (
            reaction_counts_by_post_id,
            reaction_types_by_post_id,
            current_user_reaction_by_post_id,
        ) = get_dashboard_reaction_data(post_ids, user_id)

    current_user_liked_post_ids = {
        post.id
        for post in posts
        if any(like.user_id == user_id for like in post.likes)
    }

    # Friends
    t0 = time.time()
    friend_query = text(
        """
        SELECT friend_id FROM friendship WHERE user_id = :user_id
        UNION
        SELECT user_id FROM friendship WHERE friend_id = :user_id
    """
    )
    friend_ids_result = db.session.execute(friend_query, {"user_id": user_id})
    friend_ids = {row[0] for row in friend_ids_result}

    blocked_query = text(
        """
        SELECT blocked_id FROM user_blocks WHERE blocker_id = :user_id
        UNION
        SELECT blocker_id FROM user_blocks WHERE blocked_id = :user_id
    """
    )
    blocked_ids_result = db.session.execute(blocked_query, {"user_id": user_id})
    blocked_ids = {row[0] for row in blocked_ids_result}

    friends = []
    current_time_presence = utcnow()
    if friend_ids:
        friends = (
            User.query.filter(User.id.in_(friend_ids), ~User.id.in_(blocked_ids))
            .order_by(User.last_seen.desc())
            .limit(20)
            .all()
        )
        for friend in friends:
            friend.presence_status = get_user_presence_status(
                friend, current_time_presence
            )
    timings['friends_queries'] = time.time() - t0

    # People you may know (suggestions)
    t0 = time.time()
    suggestions_query = User.query.filter(
        User.id != user_id,
        ~User.id.in_(friend_ids),
        ~User.id.in_(blocked_ids),
        User.is_active == True,
    )
    t_suggestions_count_start = time.time()
    eligible_count = suggestions_query.count()
    timings['suggestions_query.count()'] = time.time() - t_suggestions_count_start
    
    random_five = []
    if eligible_count > 0:
        offset = random.randint(0, max(eligible_count - 5, 0))
        random_five = suggestions_query.offset(offset).limit(5).all()
        friend_request_state_by_user_id = get_dashboard_friend_request_states(
            user_id,
            [suggested_user.id for suggested_user in random_five],
            friend_ids,
        )
        viewer_preferences = _get_active_matchmaking_preferences(current_user)
        for suggested_user in random_five:
            suggested_user.friend_request_status = (
                friend_request_state_by_user_id[suggested_user.id]
            )
            suggested_user.match_score = calculate_match_score(
                current_user, suggested_user, viewer_preferences=viewer_preferences
            )
            suggested_user.presence_status = get_user_presence_status(
                suggested_user, current_time_presence
            )
    timings['suggestions_full_block'] = time.time() - t0

    # Groups (cached, for initial HTML render)
    t0 = time.time()
    groups_data = get_groups_data_for_user(current_user.id)
    timings['get_groups_data_for_user'] = time.time() - t0

    # Sponsored items (ads & boosts)
    t0 = time.time()
    current_time = utcnow()
    sponsored_items = get_active_sponsored_items_for_user(current_user, current_time)
    timings['sponsored_ads_query'] = time.time() - t0

    def get_video_mime(url):
        if not url:
            return ""
        lower = url.split("?")[0].lower()
        if lower.endswith(".webm"):
            return "video/webm"
        if lower.endswith(".mov"):
            return "video/quicktime"
        if lower.endswith(".m4v"):
            return "video/mp4"
        if lower.endswith(".mp4"):
            return "video/mp4"
        return ""

    dashboard_ads = {}
    for key, banner_ad in get_dashboard_banner_campaigns(current_time, current_user).items():
        placement = DASHBOARD_AD_PLACEMENTS[key]
        media_url = (
            safe_media_url(banner_ad.image)
            or "https://via.placeholder.com/1200x600/0f172a/ffffff?text=Kimbela+Ad"
        )
        video_mime = get_video_mime(media_url)
        media_type = (
            "video"
            if placement
            in ["dashboard-sidebar", "dashboard-vertical", "dashboard-spotlight"]
            and video_mime
            else "image"
        )
        dashboard_ads[key] = {
            "id": banner_ad.id,
            "title": banner_ad.title or "Featured Offer",
            "description": banner_ad.description or "",
            "call_to_action": banner_ad.call_to_action or "Learn More",
            "image_url": media_url,
            "media_type": media_type,
            "video_mime": video_mime,
            "target_url": safe_destination_url(banner_ad.target_url),
        }

    ads_data = [
        {
            "id": item["raw_id"],
            "title": item["title"],
            "description": item["description"],
            "image_url": item["image_url"],
            "target_url": item["target_url"],
            "call_to_action": item["call_to_action"],
            "advertiser_name": item["sponsor_name"],
            "is_boost": item["is_boost"],
            "badge": item["badge"],
                    "placement": item.get("placement"),
        }
        for item in sponsored_items
    ]

    # AJAX partial posts
    if is_ajax_request:
        posts_html = render_template(
            "_posts_partial.html",
            posts=posts,
            current_user=current_user,
            current_user_liked_post_ids=current_user_liked_post_ids,
            default_avatar=url_for("static", filename="assets/img/default-avatar.png"),
            sponsored_items=sponsored_items,
            feed_offset=max(0, request.args.get("feed_offset", 0, type=int) or 0),
        )
        return jsonify(
            {
                "success": True,
                "posts": posts_html,
                "next_cursor": next_cursor,
                "has_more": has_more,
                "count": len(posts),
                "sponsored_ads": ads_data,
                "sponsored_items": ads_data,
            }
        )

    # Add birthday notifications to the context
    from scheduler import eligible_birthday_people, birthday_people_on

    today = _birthday_local_date(current_user)
    birthday_friends_today = eligible_birthday_people(
        current_user, today, birthday_people_on(today)
    )
    visible_birthday_ids = [friend.id for friend in birthday_friends_today]
    visible_birthday_ids.append(current_user.id)
    birthday_notifications = BirthdayNotification.query.filter(
        BirthdayNotification.user_id == current_user.id,
        BirthdayNotification.birthday_date == today,
        BirthdayNotification.birthday_user_id.in_(visible_birthday_ids),
        BirthdayNotification.is_seen == False,
    ).all()

    # Get upcoming birthdays (next 7 days)
    upcoming_birthdays = get_upcoming_birthdays(current_user.id, days_ahead=7)

    # Full page render
    return render_template(
        "user_dashboard.html",
        initial_posts=posts,
        next_cursor=next_cursor,
        birthday_notifications=birthday_notifications,
        birthday_friends_today=birthday_friends_today,
        upcoming_birthdays=upcoming_birthdays,
        has_more=has_more,
        current_user=current_user,
        friends=friends,
        random_five=random_five,
        groups_data=groups_data,
        sponsored_ads=ads_data,
        sponsored_items=sponsored_items,
        dashboard_ads=dashboard_ads,
        reaction_counts_by_post_id=reaction_counts_by_post_id,
        reaction_types_by_post_id=reaction_types_by_post_id,
        current_user_reaction_by_post_id=current_user_reaction_by_post_id,
        csrf_token=generate_csrf(),
        default_avatar=url_for("static", filename="assets/img/default-avatar.png"),
    )


def handle_ajax_post_upload():
    """Handle AJAX post upload for dashboard posts."""
    try:
        post_content = request.form.get("post_content", "").strip()
        media_file = request.files.get("media")
        gif_url = request.form.get("gif_url", "").strip()
        location = request.form.get("post_location", "").strip()
        emoji_data = request.form.get("emoji_data", "{}")

        # Parse emoji data
        try:
            emoji_info = json.loads(emoji_data)
        except Exception:
            emoji_info = {}

        from utils.feed_post_service import (
            FeedPostCreationError,
            create_feed_post,
        )

        try:
            new_post = create_feed_post(
                author=current_user,
                content=post_content,
                media_file=media_file,
                gif_url=gif_url,
                emoji_data=emoji_info,
                location=location,
                image_transformations=[
                    {"width": 800, "crop": "limit"},
                    {"quality": "auto", "fetch_format": "auto"},
                ],
                gif_transformations=[
                    {"width": 800, "crop": "limit"},
                    {"quality": "auto", "fetch_format": "gif"},
                ],
            )
        except FeedPostCreationError as exc:
            legacy_messages = {
                "empty_post": "Please add some content or media to your post.",
                "file_too_large": "File too large! Maximum size is 100MB",
                "media_upload_failed": (
                    "Failed to upload media. The file might be corrupted."
                ),
            }
            return jsonify(
                {
                    "success": False,
                    "error": legacy_messages.get(exc.code, exc.user_message),
                }
            )

        image_url = new_post.image
        video_url = new_post.video

        # Process content for display
        processed_content = process_emoji_content(post_content, emoji_data)

        # Prepare response data
        response_data = {
            "success": True,
            "message": "Post created successfully!",
            "post_id": new_post.id,
            "post_public_id": new_post.public_id,
            "post_content": processed_content,
            "image_url": image_url,
            "video_url": video_url,
            "gif_url": new_post.gif,
            "location": new_post.location,
            "author_name": current_user.full_name,
            "author_avatar": current_user.profile_pic
            or url_for("static", filename="assets/img/default-avatar.png"),
            "created_at": new_post.created_at.isoformat(),
            "created_at_formatted": new_post.created_at.strftime("%b %d at %I:%M %p"),
        }

        return jsonify(response_data)

    except RequestEntityTooLarge:
        db.session.rollback()
        return jsonify(
            {"success": False, "error": "File is too large! Maximum size is 100MB."}
        ), 413
    except Exception:
        db.session.rollback()
        media_file = locals().get("media_file")
        media_type = getattr(media_file, "content_type", None)
        from utils.video_service import is_video_upload
        is_video = is_video_upload(media_file)
        current_app.logger.exception(
            "AJAX post upload failed: user_id=%s path=%s content_length=%s media_type=%s video=%s",
            current_user.id,
            request.path,
            request.content_length,
            media_type,
            is_video,
        )
        return jsonify(
            {
                "success": False,
                "error": (
                    "We couldn't process your video. Please retry the upload."
                    if is_video else "We couldn't create your post. Please try again."
                ),
            }
        ), 500


def process_emoji_content(content, emoji_data):
    """
    Process post content to replace emoji/sticker/GIF placeholders with HTML
    """
    if not content or not emoji_data:
        return content

    try:
        emoji_info = json.loads(emoji_data)

        # Process stickers
        stickers = emoji_info.get("stickers", [])
        for sticker in stickers:
            placeholder = f"[sticker:{sticker.get('name', 'sticker')}]"
            replacement = f'<img src="{sticker.get("value", "")}" alt="{sticker.get("name", "sticker")}" class="inline-sticker h-6 w-6 align-middle" data-sticker-name="{sticker.get("name", "sticker")}">'
            content = content.replace(placeholder, replacement)

        # Process GIFs
        gifs = emoji_info.get("gifs", [])
        for gif in gifs:
            placeholder = f"[gif:{gif.get('name', 'gif')}]"
            replacement = f'<img src="{gif.get("value", "")}" alt="{gif.get("name", "gif")}" class="inline-gif max-h-60 rounded-lg my-2 mx-auto" data-gif-name="{gif.get("name", "gif")}">'
            content = content.replace(placeholder, replacement)

        # Process emojis (they're already in the text as Unicode)
        emojis = emoji_info.get("emojis", [])
        for emoji in emojis:
            # Emojis are already inserted as Unicode characters
            # We can add a data attribute for tracking
            emoji_char = emoji.get("value", "")
            emoji_name = emoji.get("name", "emoji")
            if emoji_char in content:
                # Wrap emoji with span for styling if needed
                content = content.replace(
                    emoji_char,
                    f'<span class="inline-emoji" data-emoji-name="{emoji_name}" title="{emoji_name}">{emoji_char}</span>',
                )

    except Exception as e:
        print(f"Error processing emoji content: {e}")

    return content


@user.route("/api/emojis/popular", methods=["GET"])
@login_required
def get_popular_emojis():
    """Get popular emojis for the picker"""
    popular_emojis = [
        {"emoji": "😂", "name": "Face with Tears of Joy"},
        {"emoji": "❤️", "name": "Red Heart"},
        {"emoji": "😍", "name": "Smiling Face with Heart-Eyes"},
        {"emoji": "🤣", "name": "Rolling on the Floor Laughing"},
        {"emoji": "😊", "name": "Smiling Face with Smiling Eyes"},
        {"emoji": "🙏", "name": "Folded Hands"},
        {"emoji": "😘", "name": "Face Blowing a Kiss"},
        {"emoji": "🥰", "name": "Smiling Face with Hearts"},
        {"emoji": "😭", "name": "Loudly Crying Face"},
        {"emoji": "😁", "name": "Beaming Face with Smiling Eyes"},
        {"emoji": "👍", "name": "Thumbs Up"},
        {"emoji": "😅", "name": "Grinning Face with Sweat"},
        {"emoji": "👏", "name": "Clapping Hands"},
        {"emoji": "😎", "name": "Smiling Face with Sunglasses"},
        {"emoji": "🎉", "name": "Party Popper"},
        {"emoji": "🔥", "name": "Fire"},
        {"emoji": "💯", "name": "Hundred Points"},
        {"emoji": "✨", "name": "Sparkles"},
        {"emoji": "🌟", "name": "Glowing Star"},
        {"emoji": "🎈", "name": "Balloon"},
    ]

    return jsonify({"success": True, "emojis": popular_emojis})


@user.route("/api/stickers", methods=["GET"])
@login_required
def get_stickers():
    """Get available stickers"""
    # In production, you'd fetch these from your database
    stickers = [
        {
            "id": 1,
            "name": "Happy Face",
            "url": "https://cdn.jsdelivr.net/npm/twemoji@14.0.2/assets/svg/1f600.svg",
            "category": "smileys",
        },
        {
            "id": 2,
            "name": "Heart Eyes",
            "url": "https://cdn.jsdelivr.net/npm/twemoji@14.0.2/assets/svg/1f60d.svg",
            "category": "smileys",
        },
        {
            "id": 3,
            "name": "Thumbs Up",
            "url": "https://cdn.jsdelivr.net/npm/twemoji@14.0.2/assets/svg/1f44d.svg",
            "category": "gestures",
        },
        {
            "id": 4,
            "name": "Red Heart",
            "url": "https://cdn.jsdelivr.net/npm/twemoji@14.0.2/assets/svg/2764.svg",
            "category": "hearts",
        },
        {
            "id": 5,
            "name": "Fire",
            "url": "https://cdn.jsdelivr.net/npm/twemoji@14.0.2/assets/svg/1f525.svg",
            "category": "objects",
        },
    ]

    return jsonify({"success": True, "stickers": stickers})


@user.route("/api/gifs/trending", methods=["GET"])
@login_required
def get_trending_gifs():
    """Get trending GIFs (using GIPHY proxy)"""
    try:
        # Use GIPHY API (you need to add your API key to .env)
        giphy_api_key = os.getenv(
            "GIPHY_API_KEY", "dc6zaTOxFJmzC"
        )  # Default public beta key

        response = requests.get(
            f"https://api.giphy.com/v1/gifs/trending",
            params={"api_key": giphy_api_key, "limit": 20, "rating": "g"},
        )

        if response.status_code == 200:
            data = response.json()
            gifs = []

            for gif in data.get("data", []):
                gifs.append(
                    {
                        "id": gif.get("id"),
                        "title": gif.get("title", "GIF"),
                        "url": gif.get("images", {}).get("fixed_height", {}).get("url"),
                        "preview_url": gif.get("images", {})
                        .get("fixed_height_small", {})
                        .get("url"),
                        "width": gif.get("images", {})
                        .get("fixed_height", {})
                        .get("width"),
                        "height": gif.get("images", {})
                        .get("fixed_height", {})
                        .get("height"),
                    }
                )

            return jsonify({"success": True, "gifs": gifs})
        else:
            return jsonify({"success": False, "error": "Failed to fetch GIFs"})

    except Exception as e:
        print(f"Error fetching GIFs: {e}")
        return jsonify({"success": False, "error": str(e)})


@user.route("/api/gifs/search", methods=["GET"])
@login_required
def search_gifs():
    """Search for GIFs"""
    try:
        query = request.args.get("q", "")
        if not query:
            return jsonify({"success": False, "error": "Search query required"})

        giphy_api_key = os.getenv("GIPHY_API_KEY", "dc6zaTOxFJmzC")

        response = requests.get(
            f"https://api.giphy.com/v1/gifs/search",
            params={"api_key": giphy_api_key, "q": query, "limit": 20, "rating": "g"},
        )

        if response.status_code == 200:
            data = response.json()
            gifs = []

            for gif in data.get("data", []):
                gifs.append(
                    {
                        "id": gif.get("id"),
                        "title": gif.get("title", query),
                        "url": gif.get("images", {}).get("fixed_height", {}).get("url"),
                        "preview_url": gif.get("images", {})
                        .get("fixed_height_small", {})
                        .get("url"),
                    }
                )

            return jsonify({"success": True, "gifs": gifs})
        else:
            return jsonify({"success": False, "error": "Failed to search GIFs"})

    except Exception as e:
        print(f"Error searching GIFs: {e}")
        return jsonify({"success": False, "error": str(e)})


def get_visible_posts_optimized(user_id, cursor=None, limit=10):
    """Get posts visible to the user with pagination support"""
    from sqlalchemy import text

    # Simple query to get post IDs with pagination
    # Get limit+1 to check if there are more posts
    query = text(
        """
        SELECT p.id 
        FROM posts p
        WHERE p.author_id NOT IN (
            -- Users blocked by current user
            SELECT blocked_id 
            FROM user_blocks 
            WHERE blocker_id = :user_id
            UNION
            -- Users who blocked current user
            SELECT blocker_id 
            FROM user_blocks 
            WHERE blocked_id = :user_id
        )
        AND p.group_id IS NULL
        AND NOT EXISTS (
            SELECT 1
            FROM posts source_post
            JOIN groups source_group ON source_group.id = source_post.group_id
            WHERE source_post.id = p.shared_post_id
              AND (
                  source_group.is_private = TRUE
                  OR (
                      :protected_group_id IS NOT NULL
                      AND source_group.id = :protected_group_id
                  )
              )
        )
        {cursor_clause}
        ORDER BY p.created_at DESC
        LIMIT :limit + 1  -- Get one extra to check if there are more
    """.format(
            cursor_clause="AND p.id < :cursor" if cursor else ""
        )
    )

    params = {
        "user_id": user_id,
        "limit": limit,
        "protected_group_id": configured_matchmaking_group_id(),
    }
    if cursor:
        params["cursor"] = cursor

    result = db.session.execute(query, params)
    rows = result.fetchall()

    # Check if we have more posts than requested
    has_more = len(rows) > limit

    # Take only the requested limit (slice the results)
    post_ids = [row[0] for row in rows[:limit]]

    # Get next cursor (ID of the last post for next page)
    next_cursor = post_ids[-1] if post_ids else None

    # Fetch posts with relationships
    posts = []
    if post_ids:
        posts = (
            Post.query.options(
                joinedload(Post.author),
                joinedload(Post.comments).joinedload(Comment.author),
                joinedload(Post.likes),
                joinedload(Post.shared_post).joinedload(Post.author),
            )
            .filter(Post.id.in_(post_ids))
            .order_by(Post.created_at.desc())
            .all()
        )
        viewer = db.session.get(User, user_id)
        posts = [post for post in posts if can_view_post(post, viewer)]

    return posts, next_cursor, has_more


# Add this temporarily to see query performance

# ===== OPTIMIZED HELPER FUNCTIONS =====


def get_posts_with_pagination(user_id, cursor=None, limit=10):
    """
    Optimized function to get posts with pagination
    """
    # Get blocked users in a separate query
    user = User.query.options(
        joinedload(User.blocked_users), joinedload(User.blocked_by)
    ).get(user_id)

    blocked_ids = {u.id for u in user.blocked_users}
    blocked_ids.update(u.id for u in user.blocked_by)

    query = Post.query.options(
        joinedload(Post.author),
        joinedload(Post.comments).joinedload(Comment.author),
        joinedload(Post.shared_post).joinedload(Post.author),
    ).filter(
        ~Post.author_id.in_(list(blocked_ids)),
        Post.group_id.is_(None)
    )  # Convert to list for IN clause
    query = _exclude_protected_shared_sources(query)

    if cursor:
        query = query.filter(Post.id < cursor)

    # Get posts and count likes efficiently
    posts = query.order_by(Post.created_at.desc()).limit(limit + 1).all()
    posts = [post for post in posts if can_view_post(post, user)]

    # Prefetch likes count in batch
    if posts:
        post_ids = [p.id for p in posts]

        # Single query to get all likes counts
        from sqlalchemy import select, func

        likes_query = (
            select(Like.post_id, func.count(Like.id).label("likes_count"))
            .where(Like.post_id.in_(post_ids))
            .group_by(Like.post_id)
        )

        likes_counts = {
            row[0]: row[1] for row in db.session.execute(likes_query).fetchall()
        }

        # Attach likes count to each post
        for post in posts:
            post.likes_count = likes_counts.get(post.id, 0)

    # Check if there are more posts
    has_more = len(posts) > limit
    posts = posts[:limit]
    next_cursor = posts[-1].id if posts else None

    return posts, next_cursor, has_more


def get_user_friends(user_id):
    """
    Optimized function to get user's friends without the warning
    """
    # Get blocked users
    user = User.query.get(user_id)
    blocked_ids = {u.id for u in user.blocked_users}
    blocked_ids.update(u.id for u in user.blocked_by)

    # Fix the SQLAlchemy warning by using explicit select
    from sqlalchemy import select

    # Create explicit subqueries instead of using .subquery() directly
    friends_as_user = select(friendship.c.friend_id).where(
        friendship.c.user_id == user_id
    )

    friends_as_friend = select(friendship.c.user_id).where(
        friendship.c.friend_id == user_id
    )

    # Combine using union_all with scalar_subquery
    friend_ids_query = friends_as_user.union_all(friends_as_friend).scalar_subquery()

    # Main query
    friends = (
        User.query.filter(User.id.in_(friend_ids_query))
        .filter(~User.id.in_(list(blocked_ids)))
        .all()
    )

    return friends


def get_friend_suggestions(user_id):
    """
    Optimized function to get friend suggestions
    """
    # Get blocked users
    user = User.query.get(user_id)
    blocked_ids = {u.id for u in user.blocked_users}
    blocked_ids.update(u.id for u in user.blocked_by)

    # Get friend IDs using explicit select
    from sqlalchemy import select

    friends_as_user = select(friendship.c.friend_id).where(
        friendship.c.user_id == user_id
    )

    friends_as_friend = select(friendship.c.user_id).where(
        friendship.c.friend_id == user_id
    )

    friend_ids_query = friends_as_user.union_all(friends_as_friend).scalar_subquery()

    # Get suggestions (not friends, not blocked, not self)
    eligible_users = (
        User.query.filter(User.id != user_id)
        .filter(~User.id.in_(friend_ids_query))
        .filter(~User.id.in_(list(blocked_ids)))
    )

    # Get count and random suggestions efficiently
    count = eligible_users.count()

    if count <= 3:
        return eligible_users.all()

    # Get 3 random users using OFFSET method (more efficient than ORDER BY RANDOM())
    offset = random.randint(0, count - 3)
    return eligible_users.offset(offset).limit(3).all()


# ===== CACHE CLEARING ON POST CREATION =====


@user.route("/clear_dashboard_cache", methods=["POST"])
@login_required
def clear_dashboard_cache():
    """Clear dashboard cache when user creates a new post"""
    safe_cache_delete(f"user_dashboard_{current_user.id}")
    return jsonify({"success": True})


# @user.route("/user_dashboard", methods=["GET", "POST"])
# @login_required
# def user_dashboard():
#     if request.method == "POST":
#         # Handle post creation here
#         post_content = request.form.get("post_content")
#         media_file = request.files.get("media")

#         if post_content or (media_file and media_file.filename != ""):
#             image_url = None
#             video_url = None

#             if (
#                 media_file
#                 and media_file.filename != ""
#                 and allowed_file(media_file.filename)
#             ):
#                 try:
#                     resource_type = "auto"
#                     if media_file.content_type.startswith("video"):
#                         resource_type = "video"

#                     result = cloudinary.uploader.upload(
#                         media_file,
#                         folder="kimbela/posts",
#                         resource_type=resource_type,
#                         transformation=[
#                             {"width": 800, "crop": "limit"},
#                             {"quality": "auto", "fetch_format": "auto"},
#                         ],
#                     )

#                     if media_file.content_type.startswith("video"):
#                         video_url = result["secure_url"]
#                     else:
#                         image_url = result["secure_url"]

#                 except Exception as e:
#                     print(f"Media upload error: {e}")
#                     flash("Failed to upload media.", "danger")

#             # Create post
#             new_post = Post(
#                 content=post_content or "",
#                 image=image_url,
#                 video=video_url,
#                 author_id=current_user.id,
#                 created_at=utcnow(),
#             )
#             db.session.add(new_post)
#             db.session.commit()
#             flash("Post created!", "success")

#         return redirect(url_for("user.user_dashboard"))

#     # ====== OPTIMIZED GET REQUEST ======

#     # Get cursor for infinite scroll (last post ID)
#     cursor = request.args.get("cursor", type=int)
#     limit = request.args.get("limit", 10, type=int)

#     # Get current user's blocked users IDs
#     blocked_user_ids = [user.id for user in current_user.blocked_users]
#     blocker_ids = [user.id for user in current_user.blocked_by]

#     # Build posts query with proper relationships eager loaded
#     # Only load relationships that actually exist in your Post model
#     posts_query = Post.query.options(
#         joinedload(Post.author),  # Eager load author
#         joinedload(Post.comments).joinedload(
#             Comment.author
#         ),  # Eager load comments with their authors
#         # Remove joinedload(Post.likes) if it's not a relationship
#         # Remove joinedload(Post.post_reactions) if it's not a relationship
#     )

#     # Filter out posts from blocked users and users who blocked current user
#     posts_query = posts_query.filter(
#         ~Post.author_id.in_(blocked_user_ids), ~Post.author_id.in_(blocker_ids)
#     )

#     # Apply cursor-based pagination
#     if cursor:
#         # For infinite scroll: get posts older than the cursor
#         posts_query = posts_query.filter(Post.id < cursor)

#     # Order and limit
#     posts = posts_query.order_by(Post.created_at.desc()).limit(limit).all()

#     # Get next cursor (ID of the last post for next page)
#     next_cursor = posts[-1].id if posts else None

#     # Check if there are more posts
#     if posts:
#         has_more = (
#             Post.query.filter(
#                 Post.id < posts[-1].id,
#                 ~Post.author_id.in_(blocked_user_ids),
#                 ~Post.author_id.in_(blocker_ids),
#             ).count()
#             > 0
#         )
#     else:
#         has_more = False

#     # 2. OPTIMIZED FRIENDS QUERY
#     # Get IDs of current user's friends
#     friend_ids = (
#         db.session.query(friendship.c.friend_id)
#         .filter(friendship.c.user_id == current_user.id)
#         .union_all(
#             db.session.query(friendship.c.user_id).filter(
#                 friendship.c.friend_id == current_user.id
#             )
#         )
#         .all()
#     )

#     friend_ids = [fid[0] for fid in friend_ids] if friend_ids else []

#     # Get actual friend objects (excluding blocked users)
#     if friend_ids:
#         friends = User.query.filter(
#             User.id.in_(friend_ids),
#             ~User.id.in_(blocked_user_ids),
#             ~User.id.in_(blocker_ids),
#         ).all()
#     else:
#         friends = []

#     # 3. OPTIMIZED SUGGESTIONS (Non-friends)
#     # Get users who are not friends, not blocked, and not blocking
#     non_friend_query = User.query.filter(
#         User.id != current_user.id,
#         ~User.id.in_(friend_ids) if friend_ids else True,
#         ~User.id.in_(blocked_user_ids),
#         ~User.id.in_(blocker_ids),
#     )

#     # Get only 3 random suggestions
#     random_five = non_friend_query.order_by(db.func.random()).limit(3).all()

#     # If this is an AJAX request for infinite scroll, return JSON
#     if request.headers.get("X-Requested-With") == "XMLHttpRequest":
#         # Render posts as HTML
#         posts_html = render_template(
#             "_posts_partial.html", posts=posts, current_user=current_user
#         )

#         return jsonify(
#             {
#                 "success": True,
#                 "posts": posts_html,
#                 "next_cursor": next_cursor,
#                 "has_more": has_more,
#                 "count": len(posts),
#             }
#         )

#     # Regular request - render full page
#     return render_template(
#         "user_dashboard.html",
#         initial_posts=posts,  # Initial batch of posts
#         next_cursor=next_cursor,
#         has_more=has_more,
#         current_user=current_user,
#         friends=friends,
#         random_five=random_five,
#         csrf_token=generate_csrf(),
#     )


def _with_notification_id(destination, notification_id):
    """Attach an owned notification id without disturbing an anchor."""
    if not notification_id:
        return destination
    base, separator, fragment = destination.partition("#")
    delimiter = "&" if "?" in base else "?"
    marked = f"{base}{delimiter}notification_id={int(notification_id)}"
    return f"{marked}{separator}{fragment}" if separator else marked


@user.before_request
def mark_linked_notification_read():
    """Resolve a notification when its authenticated deep link is followed."""
    if is_public_post_share_request(request):
        return None
    if request.method != "GET" or not current_user.is_authenticated:
        return None
    notification_id = request.args.get("notification_id", type=int)
    if not notification_id:
        return None
    updated = (
        Notification.query.filter_by(
            id=notification_id,
            user_id=current_user.id,
            is_read=False,
        )
        .update({"is_read": True}, synchronize_session=False)
    )
    if updated:
        db.session.commit()
        invalidate_notification_cache(current_user.id)
    return None


def _post_content_destination(post, *, anchor=None, notification_id=None):
    if post.group_id:
        destination = url_for(
            "user.group_detail",
            group_id=post.group_id,
            notification=1,
            focus_post=post.id,
            _anchor=anchor or f"post-{post.id}",
        )
    else:
        destination = url_for(
            "user.view_shared_post",
            post_identifier=post.public_id,
            notification=1,
            _anchor=anchor,
        )
    return _with_notification_id(destination, notification_id)


def _notify_post_like(post, actor):
    """Persist and deliver one lifetime like notification per actor/post pair."""
    if post.author_id == actor.id:
        return False

    existing = Notification.query.filter_by(
        user_id=post.author_id,
        actor_id=actor.id,
        type=NotificationType.POST_LIKE,
        entity_id=post.id,
    ).first()
    if existing:
        return False

    body = f"{actor.full_name} liked your post."
    try:
        notification = Notification(
            user_id=post.author_id,
            actor_id=actor.id,
            type=NotificationType.POST_LIKE,
            entity_id=post.id,
            entity_type="group_post" if post.group_id else "post",
            message=body,
        )
        db.session.add(notification)
        db.session.commit()
    except Exception:
        db.session.rollback()
        current_app.logger.exception(
            "Failed to persist like notification for post %s", post.id
        )
        return False

    try:
        from utils.push_service import send_push_notification

        send_push_notification(
            post.author_id,
            {
                "title": "New like",
                "body": body,
                "url": _post_content_destination(
                    post,
                    notification_id=notification.id,
                ),
                "avatar": actor.profile_pic
                or url_for("static", filename="assets/img/default-avatar.png"),
                "event_type": "like",
                "tag": f"social-like-{post.id}-{actor.id}",
                "renotify": True,
            },
        )
    except Exception:
        current_app.logger.exception(
            "Failed to send like push for post %s", post.id
        )
    return True


@user.route("/like_post/<int:post_id>", methods=["POST"])
@login_required
def like_post(post_id):
    post = Post.query.get_or_404(post_id)
    if not can_view_post(post, current_user):
        return jsonify({"error": "Group access required"}), 403

    existing_like = Like.query.filter_by(
        user_id=current_user.id, post_id=post_id
    ).first()

    if existing_like:
        db.session.delete(existing_like)
        liked = False
    else:
        new_like = Like(user_id=current_user.id, post_id=post_id)
        db.session.add(new_like)
        liked = True

    db.session.commit()
    if liked:
        _notify_post_like(post, current_user)
    like_count = Like.query.filter_by(post_id=post_id).count()
    return jsonify(likes=like_count, liked=liked)


@user.route("/repost/<post_identifier>", methods=["POST"])
@login_required
def repost_post(post_identifier):
    original_post = resolve_post_by_identifier(post_identifier)
    if not can_view_post(original_post, current_user):
        return jsonify(success=False, error="Group access required"), 403
    if is_private_group_post(original_post):
        return jsonify(success=False, error="Private group posts cannot be reposted"), 403

    existing_repost = Post.query.filter_by(
        author_id=current_user.id,
        shared_post_id=original_post.id,
        share_type="repost",
    ).first()
    if existing_repost:
        return jsonify(success=False, error="You already reposted this post."), 400

    new_post = Post(
        content="",
        author_id=current_user.id,
        shared_post_id=original_post.id,
        share_type="repost",
    )
    db.session.add(new_post)

    if original_post.author_id != current_user.id:
        original_post.author.create_notification(
            actor=current_user,
            notification_type=NotificationType.POST_SHARE,
            entity_id=original_post.id,
            entity_type="post",
        )

    db.session.commit()
    safe_cache_delete(f"user_dashboard_{current_user.id}")
    safe_cache_delete(f"posts_feed_{current_user.id}")
    return jsonify(success=True, post_id=new_post.id, post_public_id=new_post.public_id)


@user.route("/share_post/<post_identifier>", methods=["POST"])
@login_required
def share_post(post_identifier):
    original_post = resolve_post_by_identifier(post_identifier)
    if not can_view_post(original_post, current_user):
        return jsonify(success=False, error="Group access required"), 403
    if is_private_group_post(original_post):
        return jsonify(success=False, error="Private group posts cannot be shared"), 403
    payload = request.get_json(silent=True) or request.form
    content = (payload.get("content") or "").strip()

    existing_share = Post.query.filter_by(
        author_id=current_user.id,
        shared_post_id=original_post.id,
        share_type="share",
    ).first()
    if existing_share:
        return jsonify(success=False, error="You already shared this post."), 400

    new_post = Post(
        content=content,
        author_id=current_user.id,
        shared_post_id=original_post.id,
        share_type="share",
    )
    db.session.add(new_post)

    if original_post.author_id != current_user.id:
        original_post.author.create_notification(
            actor=current_user,
            notification_type=NotificationType.POST_SHARE,
            entity_id=original_post.id,
            entity_type="post",
        )

    db.session.commit()
    safe_cache_delete(f"user_dashboard_{current_user.id}")
    safe_cache_delete(f"posts_feed_{current_user.id}")
    return jsonify(success=True, post_id=new_post.id, post_public_id=new_post.public_id)


# Delete Post
@user.route("/delete_post/<int:post_id>", methods=["POST"])
@login_required
def delete_post(post_id):
    post = Post.query.get_or_404(post_id)
    if not _can_owner_delete_post(post, current_user):
        return jsonify(error="Unauthorized"), 403
    try:
        from utils.post_deletion import delete_post_safely

        delete_post_safely(post, current_user)
    except Exception:
        current_app.logger.exception("Post deletion failed for post %s", post_id)
        return jsonify(error="Unable to delete post"), 500
    safe_cache_delete(f"user_dashboard_{current_user.id}")
    safe_cache_delete(f"posts_feed_{current_user.id}")
    return jsonify(success=True, post_id=post_id)


# Edit Post
@user.route("/edit_post", methods=["POST"])
@login_required
def edit_post():
    post_id = request.form.get("post_id")
    post = Post.query.get_or_404(post_id)
    if not _can_owner_manage_post(post, current_user):
        return jsonify(error="Unauthorized"), 403
    content = request.form.get("content", "").strip()
    if not content:
        return jsonify(error="Content cannot be empty"), 400
    post.content = content
    db.session.commit()
    return jsonify(success=True)


# Add Comment
# In your add_comment route
def _current_group_member_ids(group):
    return {
        member_id
        for (member_id,) in group.members.with_entities(User.id).all()
    }


def _eligible_group_social_recipient_ids(group, actor_id):
    member_ids = _current_group_member_ids(group)
    member_ids.discard(actor_id)
    if not member_ids:
        return set()

    blocks = User._blocked_users
    blocked_pairs = (
        db.session.query(blocks.c.blocker_id, blocks.c.blocked_id)
        .filter(
            or_(
                and_(
                    blocks.c.blocker_id == actor_id,
                    blocks.c.blocked_id.in_(member_ids),
                ),
                and_(
                    blocks.c.blocked_id == actor_id,
                    blocks.c.blocker_id.in_(member_ids),
                ),
            )
        )
        .all()
    )
    blocked_member_ids = {
        blocked_id if blocker_id == actor_id else blocker_id
        for blocker_id, blocked_id in blocked_pairs
    }
    return member_ids - blocked_member_ids


GROUP_NOTIFICATION_LEVELS = {"all", "highlights", "muted"}
DEFAULT_GROUP_NOTIFICATION_LEVEL = "highlights"


def _group_notification_levels(group_id, recipient_ids):
    levels = {
        user_id: DEFAULT_GROUP_NOTIFICATION_LEVEL for user_id in recipient_ids
    }
    if not recipient_ids:
        return levels
    rows = (
        db.session.query(
            GroupNotificationPreference.user_id,
            GroupNotificationPreference.level,
        )
        .filter(
            GroupNotificationPreference.group_id == group_id,
            GroupNotificationPreference.user_id.in_(recipient_ids),
        )
        .all()
    )
    for user_id, level in rows:
        if level in GROUP_NOTIFICATION_LEVELS:
            levels[user_id] = level
    return levels


def _group_notification_level(group_id, user_id):
    level = (
        db.session.query(GroupNotificationPreference.level)
        .filter_by(group_id=group_id, user_id=user_id)
        .scalar()
    )
    return level if level in GROUP_NOTIFICATION_LEVELS else DEFAULT_GROUP_NOTIFICATION_LEVEL


def _is_highlight_group_post(group, actor):
    return bool(
        actor.is_admin
        or actor.is_super_admin
        or group.created_by == actor.id
    )


def _notify_group_post_members(group, post, actor):
    recipient_ids = _eligible_group_social_recipient_ids(group, actor.id)
    if not recipient_ids:
        return

    notification_levels = _group_notification_levels(group.id, recipient_ids)
    is_highlight = _is_highlight_group_post(group, actor)
    in_app_recipient_ids = {
        user_id
        for user_id, level in notification_levels.items()
        if level == "all" or (is_highlight and level == "highlights")
    }

    body = f"{actor.full_name} posted in {group.name}."
    if in_app_recipient_ids:
        try:
            db.session.add_all(
                Notification(
                    user_id=user_id,
                    actor_id=actor.id,
                    type=NotificationType.NEW_POST,
                    entity_id=post.id,
                    entity_type="group_post",
                    message=body,
                )
                for user_id in in_app_recipient_ids
            )
            db.session.commit()
        except Exception:
            db.session.rollback()
            current_app.logger.exception(
                "Failed to persist group post notifications for post %s",
                post.id,
            )

def _comment_social_targets(post, comment, actor, parent_comment=None):
    """Return one notification plan per eligible recipient for this comment."""
    is_group_comment = post.group_id is not None
    destination = (
        url_for(
            "user.group_detail",
            group_id=post.group_id,
            notification=1,
            focus_post=post.id,
            focus_comment=comment.id,
            _anchor=f"comment-{comment.id}",
        )
        if is_group_comment
        else url_for(
            "user.view_shared_post",
            post_identifier=post.public_id,
            notification=1,
            _anchor=f"comment-{comment.id}",
        )
    )

    targets = {}
    notification_entity_type = (
        f"group_comment:{post.id}"
        if is_group_comment
        else f"comment:{post.id}"
    )
    if post.author_id != actor.id:
        targets[post.author_id] = {
            "user": post.author,
            "title": "New group Chime" if is_group_comment else "New Chime",
            "body": (
                f"{actor.full_name} chimed on your group post."
                if is_group_comment
                else f"{actor.full_name} chimed on your post."
            ),
            "entity_id": comment.id,
            "entity_type": notification_entity_type,
            "event_type": "chime",
        }

    if parent_comment and parent_comment.author_id != actor.id:
        targets[parent_comment.author_id] = {
            "user": parent_comment.author,
            "title": "New group Chime reply" if is_group_comment else "New Chime reply",
            "body": (
                f"{actor.full_name} replied to your group Chime."
                if is_group_comment
                else f"{actor.full_name} replied to your Chime."
            ),
            "entity_id": comment.id,
            "entity_type": notification_entity_type,
            "event_type": "reply",
        }

    if is_group_comment:
        group = db.session.get(Group, post.group_id)
        if not group:
            return {}, destination
        member_ids = _current_group_member_ids(group)
        if actor.id not in member_ids:
            return {}, destination
        targets = {
            user_id: target
            for user_id, target in targets.items()
            if user_id in member_ids
        }

    return {
        user_id: target
        for user_id, target in targets.items()
        if target["user"].can_interact_with(actor)
    }, destination


def _persist_social_notifications(targets, actor_id):
    if not targets:
        return {}

    try:
        notifications = {
            user_id: Notification(
                user_id=user_id,
                actor_id=actor_id,
                type=NotificationType.NEW_COMMENT,
                entity_id=target["entity_id"],
                entity_type=target["entity_type"],
                message=target["body"],
            )
            for user_id, target in targets.items()
        }
        db.session.add_all(notifications.values())
        db.session.commit()
        return {
            user_id: notification.id
            for user_id, notification in notifications.items()
        }
    except Exception:
        db.session.rollback()
        current_app.logger.exception("Failed to persist social notifications")
        return {}


def _send_comment_social_pushes(
    targets,
    destination,
    post_id,
    actor,
    notification_ids,
):
    from utils.push_service import send_push_notification

    for user_id, target in targets.items():
        notification_id = notification_ids.get(user_id)
        if not notification_id:
            continue
        try:
            send_push_notification(
                user_id,
                {
                    "title": target["title"],
                    "body": target["body"],
                    "url": _with_notification_id(destination, notification_id),
                    "avatar": actor.profile_pic
                    or url_for("static", filename="assets/img/default-avatar.png"),
                    "event_type": target["event_type"],
                    "tag": f"social-post-{post_id}-chime-{target['entity_id']}",
                    "renotify": True,
                },
            )
        except Exception:
            current_app.logger.exception(
                "Failed to send social push to user %s",
                user_id,
            )


@user.route("/add_comment/<int:post_id>", methods=["POST"])
@login_required
def add_comment(post_id):
    post = Post.query.get_or_404(post_id)
    if not can_view_post(post, current_user):
        return jsonify(success=False, error="Group access required"), 403
    data = request.get_json(silent=True) or {}
    content = data.get("content", "").strip()

    if not content:
        return jsonify(success=False, error="Chime cannot be empty"), 400

    parent_comment = None
    parent_id = data.get("parent_id")
    if parent_id is not None:
        try:
            parent_id = int(parent_id)
        except (TypeError, ValueError):
            return jsonify(success=False, error="Invalid parent Chime"), 400
        parent_comment = Comment.query.filter_by(
            id=parent_id,
            post_id=post_id,
        ).first()
        if not parent_comment:
            return jsonify(success=False, error="Invalid parent Chime"), 400

    comment = Comment(
        content=content,
        author_id=current_user.id,
        post_id=post_id,
        parent_id=parent_comment.id if parent_comment else None,
    )
    db.session.add(comment)
    db.session.commit()

    targets, destination = _comment_social_targets(
        post,
        comment,
        current_user,
        parent_comment,
    )
    notification_ids = _persist_social_notifications(targets, current_user.id)
    _send_comment_social_pushes(
        targets,
        destination,
        post.id,
        current_user,
        notification_ids,
    )

    return jsonify(
        success=True,
        comment={
            "id": comment.id,
            "name": f"{current_user.first_name} {current_user.last_name}",
            "avatar": current_user.profile_pic
            or url_for("static", filename="assets/img/default-avatar.png"),
            "content": content,
            "parent_id": comment.parent_id,
            "created_at": comment.created_at.isoformat(),
            "created_at_formatted": comment.created_at.strftime(
                "%b %d, %Y at %I:%M %p"
            ),
            "created_at_short": comment.created_at.strftime("%b %d, %H:%M"),
        },
    )


@user.route("/get_comments/<int:post_id>")
@login_required
def get_comments(post_id):
    try:
        post = Post.query.get_or_404(post_id)
        if not can_view_post(post, current_user):
            return jsonify({"error": "Group access required"}), 403
        limit = request.args.get("limit", 20, type=int)

        # Get all comments or limit based on request
        if limit == 0:  # 0 means get all
            comments = (
                Comment.query.filter_by(post_id=post_id)
                .order_by(Comment.created_at.desc())
                .all()
            )
        else:
            comments = (
                Comment.query.filter_by(post_id=post_id)
                .order_by(Comment.created_at.desc())
                .limit(limit)
                .all()
            )

        comments_data = []
        for comment in comments:
            author = comment.author
            comments_data.append(
                {
                    "id": comment.id,
                    "content": comment.content,
                    "created_at": comment.created_at.strftime("%I:%M %p"),
                    "author_id": author.id,
                    "author_name": author.full_name,
                    "avatar": author.profile_pic
                    or url_for("static", filename="assets/img/default-avatar.png"),
                }
            )

        return jsonify({"comments": comments_data})

    except Exception as e:
        return jsonify({"error": str(e)}), 500


@user.route("/debug/notification_status")
@login_required
def debug_notification_status():
    """Check read status of notifications"""
    _require_debug_access()
    notifications = (
        Notification.query.filter_by(user_id=current_user.id)
        .order_by(Notification.created_at.desc())
        .all()
    )
    result = []
    for n in notifications:
        result.append(
            {
                "id": n.id,
                "type": n.type,
                "message": n.message,
                "is_read": n.is_read,
                "created_at": n.created_at.isoformat(),
            }
        )
    return jsonify(
        {
            "total": len(notifications),
            "unread": len([n for n in notifications if not n.is_read]),
            "read": len([n for n in notifications if n.is_read]),
            "notifications": result,
        }
    )


def allowed_file(filename):
    """Check if file extension is allowed"""
    allowed_extensions = {"png", "jpg", "jpeg", "gif", "webp", "bmp"}
    return "." in filename and filename.rsplit(".", 1)[1].lower() in allowed_extensions


def create_notification(user_id, actor_id, type_, message, entity_id=None):
    """Helper to create a notification safely"""
    notification = Notification(
        user_id=user_id,
        actor_id=actor_id,
        type=type_,
        message=message,
        entity_id=entity_id,
    )
    db.session.add(notification)
    db.session.commit()

    # Trigger push notification if the user is offline
    try:
        from models import User
        target_user = User.query.get(user_id)
        if target_user and not target_user.is_online:
            from utils.push_service import send_push_notification
            
            url = "/"
            if type_ == "message":
                url = url_for("user.user_dashboard", chat=actor_id)
            elif type_ in ["friend_request", "friend_accept"]:
                # In this context, actor_id is the person who sent the request
                actor = User.query.get(actor_id)
                if actor: url = f"/profile/{actor.public_id}"
            elif type_ in ["like", "comment", "repost"]: url = "/"
            elif type_ in ["group_invite", "group_post"]: url = "/groups"

            push_payload = {
                "title": "Kimbela",
                "body": message,
                "url": url
            }
            send_push_notification(user_id, push_payload)
    except Exception as e:
        print(f"[PUSH ERROR] Failed to send push from create_notification: {e}")


# In your add_friend route
# In your user.py, update the add_friend route:


@user.route("/add_friend/<int:user_id>", methods=["POST"])
@login_required
def add_friend(user_id):
    """Add a friend"""
    try:
        target_user = User.query.get(user_id)

        if not target_user:
            return jsonify({"success": False, "error": "User not found"}), 404

        if target_user.id == current_user.id:
            return jsonify(
                {"success": False, "error": "You cannot add yourself as a friend"}
            )

        if current_user.is_friend_with(target_user):
            return jsonify({"success": False, "error": "Already friends"})

        existing_request = FriendRequest.query.filter(
            (
                (FriendRequest.sender_id == current_user.id)
                & (FriendRequest.receiver_id == target_user.id)
            )
            | (
                (FriendRequest.sender_id == target_user.id)
                & (FriendRequest.receiver_id == current_user.id)
            )
        ).first()

        if existing_request:
            return jsonify({"success": False, "error": "Friend request already sent"})

        # Create friend request
        friend_request = FriendRequest(
            sender_id=current_user.id,
            receiver_id=target_user.id,
            status="pending",
            created_at=utcnow(),
        )

        db.session.add(friend_request)

        # IMPORTANT: Commit FIRST to get the friend_request.id
        db.session.commit()

        # NOW create notification
        notification = Notification(
            user_id=target_user.id,
            actor_id=current_user.id,
            type="friend_request",
            message=f"{current_user.full_name} sent you a friend request",
            entity_id=friend_request.id,  # Now this has a value
            created_at=utcnow(),
            is_read=False,
        )

        db.session.add(notification)
        db.session.commit()

        return jsonify({"success": True, "message": "Friend request sent successfully"})

    except Exception as e:
        db.session.rollback()
        print(f"Error adding friend: {e}")
        import traceback

        traceback.print_exc()
        return jsonify({"success": False, "error": str(e)}), 500


@user.route("/cancel_friend_request/<int:user_id>", methods=["POST"])
@login_required
def cancel_friend_request(user_id):
    """Cancel a pending friend request"""
    try:
        target_user = User.query.get(user_id)

        if not target_user:
            return jsonify({"success": False, "error": "User not found"}), 404

        # Find the pending friend request
        friend_request = FriendRequest.query.filter(
            (FriendRequest.sender_id == current_user.id)
            & (FriendRequest.receiver_id == target_user.id)
            & (FriendRequest.status == "pending")
        ).first()

        if not friend_request:
            return jsonify(
                {"success": False, "error": "No pending friend request found"}
            )

        # Delete the friend request
        db.session.delete(friend_request)

        # Also delete the notification if it exists
        notification = Notification.query.filter(
            Notification.actor_id == current_user.id,
            Notification.user_id == target_user.id,
            Notification.type == "friend_request",
            Notification.entity_id == friend_request.id,
        ).first()

        if notification:
            db.session.delete(notification)

        db.session.commit()

        return jsonify({"success": True, "message": "Friend request cancelled"})

    except Exception as e:
        db.session.rollback()
        print(f"Error cancelling friend request: {e}")
        import traceback

        traceback.print_exc()
        return jsonify({"success": False, "error": str(e)}), 500


@user.route("/api/ads/sponsored")
def get_sponsored_ads():
    try:
        current_time = utcnow()
        viewer = (
            current_user
            if getattr(current_user, "is_authenticated", False)
            else None
        )
        sponsored_items = get_active_sponsored_items_for_user(
            viewer, current_time
        )

        ads_data = []
        for item in sponsored_items:
            ads_data.append(
                {
                    "id": item["raw_id"],
                    "item_id": item["id"],
                    "item_type": item.get("item_type", "campaign"),
                    "title": item["title"],
                    "description": item["description"],
                    "image_url": item["image_url"],
                    "advertiser_name": item["sponsor_name"],
                    "cta_url": item["target_url"],
                    "cta_text": item["call_to_action"],
                    "is_boost": item.get("is_boost", False),
                    "badge": item.get("badge", "Sponsored"),
                    "age": item.get("age"),
                    "gender": item.get("gender"),
                    "location": item.get("location"),
                }
            )

        return jsonify(
            {
                "success": True,
                "ads": ads_data,
                "count": len(ads_data),
                "timestamp": current_time.isoformat(),
            }
        )

    except Exception as e:
        print(f"❌ [ERROR] in get_sponsored_ads: {str(e)}")
        import traceback

        traceback.print_exc()
        return jsonify({"success": False, "error": str(e), "ads": []}), 500


@user.route("/api/ads/<int:ad_id>/impression", methods=["POST"])
@login_required
@limiter.limit("120 per minute")
def track_ad_impression(ad_id):
    try:
        counted = record_ad_event(ad_id, current_user, "impression")
        return jsonify({"success": True, "counted": counted})
    except Exception:
        current_app.logger.exception("Ad impression tracking failed for %s", ad_id)
        return jsonify({"success": False, "error": "Could not record impression"}), 500


@user.route("/api/ads/<int:ad_id>/click", methods=["POST"])
@login_required
@limiter.limit("60 per minute")
def track_ad_click(ad_id):
    try:
        counted = record_ad_event(ad_id, current_user, "click")
        return jsonify({"success": True, "counted": counted})
    except Exception:
        current_app.logger.exception("Ad click tracking failed for %s", ad_id)
        return jsonify({"success": False, "error": "Could not record click"}), 500


@user.route("/api/feed-promotions/<ad_kind>/<int:ad_id>/<event_type>", methods=["POST"])
@login_required
@limiter.limit("120 per minute")
def track_feed_promotion(ad_kind, ad_id, event_type):
    from ads.feed_promotion_tracking import record_feed_promotion_event
    try:
        counted = record_feed_promotion_event(ad_kind, ad_id, current_user, event_type)
        return jsonify({"success": True, "counted": counted})
    except Exception:
        db.session.rollback()
        current_app.logger.exception("Feed promotion tracking failed")
        return jsonify({"success": False, "error": "Could not record event"}), 500


@user.route("/get_user_profile/<int:user_id>")
@login_required
def get_user_profile(user_id):
    user = User.query.get_or_404(user_id)

    if not user.is_visible_to(current_user):
        abort(403)

    friend_status = current_user.get_friend_request_status(
        user_id
    )  # 'none', 'sent', 'received', or 'friends'

    is_privileged_viewer = (
        current_user.id == user.id
        or bool(getattr(current_user, "is_admin", False) or getattr(current_user, "is_super_admin", False))
    )

    show_age = bool(getattr(user, "show_age_on_profile", True))
    user_age = user.age if current_user.id == user.id else user.public_age

    marital_status = (
        "Married" if user.marital_status == "Alumni" else user.marital_status
    )
    if marital_status == "Prefer not to say":
        marital_status = None

    # Create the response dictionary
    response_data = {
        "first_name": user.first_name,
        "last_name": user.last_name,
        # "email": user.email,
        "profile_pic": user.profile_pic
        or url_for("static", filename="assets/img/default-avatar.png"),
        "cover_pic": user.cover_pic,
        "bio": user.bio,
        "city": user.city,
        "country": user.country,
        "state": user.state,
        "gender": user.gender,
        "religion": user.religion,  # This should be included even if None
        "dob": user.dob.isoformat() if (user.dob and current_user.id == user.id) else None,
        "age": user_age,
        "show_age_on_profile": show_age,
        # "phone_number": user.phone_number,
        "marital_status": marital_status,
        "occupation": user.occupation,
        "educational_level": None if user.educational_level == "Prefer not to say" else user.educational_level,
        "ethnicity": user.ethnicity,
        "interests": user.interests,
        "public_id": user.public_id,
        "profile_url": url_for("user.view_profile", user_identifier=user.public_id),
        "friends_count": user.friends.count(),
        "friend_status": friend_status,  # 'none', 'sent', 'received', or 'friends'
    }

    return jsonify(response_data)


@user.route("/notifications")
@login_required
def get_notifications():
    # get 5 notifications
    notifications = (
        Notification.query.filter_by(user_id=current_user.id)
        .order_by(Notification.created_at.desc())
        .options(joinedload(Notification.actor))
        .limit(10)
        .all()
    )

    comment_ids = [
        n.entity_id
        for n in notifications
        if n.entity_id and (n.entity_type or "").split(":", 1)[0] in {"comment", "group_comment"}
    ]
    comments_by_id = {
        comment.id: comment
        for comment in Comment.query.filter(Comment.id.in_(comment_ids or [-1])).all()
    }
    fallback_post_ids = []
    for n in notifications:
        entity_type = n.entity_type or ""
        if ":" in entity_type:
            _, raw_post_id = entity_type.split(":", 1)
            if raw_post_id.isdigit():
                fallback_post_ids.append(int(raw_post_id))
        elif entity_type in {"post", "group_post"} and n.entity_id:
            fallback_post_ids.append(n.entity_id)
    fallback_post_ids.extend(comment.post_id for comment in comments_by_id.values())
    posts_by_id = {
        post.id: post
        for post in Post.query.filter(Post.id.in_(fallback_post_ids or [-1])).all()
    }

    def post_for_notification(notification):
        entity_type = notification.entity_type or ""
        entity_kind, _, raw_fallback_id = entity_type.partition(":")
        if entity_kind in {"comment", "group_comment"}:
            comment = comments_by_id.get(notification.entity_id)
            fallback_id = int(raw_fallback_id) if raw_fallback_id.isdigit() else None
            return posts_by_id.get(comment.post_id if comment else fallback_id)
        if entity_kind in {"post", "group_post"}:
            return posts_by_id.get(notification.entity_id)
        return None

    def destination_for(notification):
        entity_type = notification.entity_type or ""
        entity_kind, _, _ = entity_type.partition(":")
        post = post_for_notification(notification)
        if post:
            if entity_kind in {"comment", "group_comment"}:
                comment = comments_by_id.get(notification.entity_id)
                anchor = f"comment-{comment.id}" if comment else f"post-{post.id}"
                if post.group_id:
                    destination_kwargs = {
                        "group_id": post.group_id,
                        "notification": 1,
                        "focus_post": post.id,
                        "_anchor": anchor,
                    }
                    if comment:
                        destination_kwargs["focus_comment"] = comment.id
                    return url_for("user.group_detail", **destination_kwargs)
                return url_for(
                    "user.view_shared_post",
                    post_identifier=post.public_id,
                    notification=1,
                    _anchor=anchor,
                )
            if entity_kind in {"post", "group_post"}:
                if post.group_id:
                    return url_for(
                        "user.group_detail",
                        group_id=post.group_id,
                        notification=1,
                        focus_post=post.id,
                        _anchor=f"post-{post.id}",
                    )
                return url_for(
                    "user.view_shared_post",
                    post_identifier=post.public_id,
                    notification=1,
                )
        if notification.type in {
            NotificationType.FRIEND_REQUEST,
            NotificationType.FRIEND_ACCEPTED,
            NotificationType.PROFILE_UPDATE,
        } and notification.actor:
            return url_for(
                "user.view_profile",
                user_identifier=notification.actor.public_id,
            )
        return url_for("user.user_dashboard")

    friend_request_actor_ids = {
        notification.actor_id
        for notification in notifications
        if notification.type == NotificationType.FRIEND_REQUEST
    }
    pending_friend_request_actor_ids = set()
    if friend_request_actor_ids:
        pending_friend_request_actor_ids = {
            sender_id
            for (sender_id,) in (
                db.session.query(FriendRequest.sender_id)
                .filter(
                    FriendRequest.receiver_id == current_user.id,
                    FriendRequest.sender_id.in_(friend_request_actor_ids),
                    FriendRequest.status == "pending",
                )
                .all()
            )
        }

    result = []
    for n in notifications:
        related_post = post_for_notification(n)
        if related_post and not can_view_post(related_post, current_user):
            continue
        notification_data = {
            "id": n.id,
            "type": n.type,
            "message": n.message,
            "is_read": n.is_read,
            "created_at": n.created_at.isoformat(),
            "entity_id": n.entity_id,
            "actor_id": n.actor_id,  # Add actor_id (the sender's ID)
            "url": _with_notification_id(destination_for(n), n.id),
            "actionable": (
                n.actor_id in pending_friend_request_actor_ids
                if n.type == NotificationType.FRIEND_REQUEST
                else False
            ),
        }

        # Add actor information if it exists
        if n.actor:
            actor = n.actor
            if actor:
                notification_data["actor"] = {
                    "id": actor.id,
                    "name": f"{actor.first_name} {actor.last_name}",
                    "avatar": actor.profile_pic
                    or url_for("static", filename="assets/img/default-avatar.png"),
                }

        result.append(notification_data)

    updated = Notification.query.filter_by(
        user_id=current_user.id,
        is_read=False,
    ).update(
        {"is_read": True},
        synchronize_session=False,
    )
    if updated:
        db.session.commit()
        invalidate_notification_cache(current_user.id)

    return jsonify(result)


@user.route("/check_friend_status/<int:user_id>")
@login_required
def check_friend_status(user_id):
    """Check the friend request status between current user and target user"""
    friend_status = current_user.get_friend_request_status(user_id)
    return jsonify({"status": friend_status})


@user.route("/notifications/read", methods=["POST"])
@login_required
def mark_notifications_read():
    updated = Notification.query.filter_by(
        user_id=current_user.id, is_read=False
    ).update({"is_read": True}, synchronize_session=False)
    if updated:
        db.session.commit()
        invalidate_notification_cache(current_user.id)
    return jsonify(success=True, unread_count=0)


@user.route("/notifications/<int:notification_id>/read", methods=["POST"])
@login_required
def mark_notification_read(notification_id):
    notification = Notification.query.filter_by(
        id=notification_id, user_id=current_user.id
    ).first_or_404()
    if not notification.is_read:
        notification.is_read = True
        db.session.commit()
        invalidate_notification_cache(current_user.id)

    unread_count = (
        db.session.query(func.count(Notification.id))
        .filter(
            Notification.user_id == current_user.id,
            Notification.is_read.is_(False),
        )
        .scalar()
        or 0
    )
    return jsonify(success=True, unread_count=unread_count)


from flask_caching import Cache
from datetime import datetime, timedelta
from flask import current_app
from sqlalchemy import text

# Initialize cache (if not already done in extensions.py)
cache = Cache()


@user.route("/notifications/count")
@login_required
def get_unread_count():
    """Return the current user's unread normal-notification count."""
    try:
        count = (
            db.session.query(func.count(Notification.id))
            .filter(
                Notification.user_id == current_user.id,
                Notification.is_read.is_(False),
            )
            .scalar()
            or 0
        )
        return jsonify({"count": count})

    except Exception as e:
        print(f"Error in get_unread_count: {e}")
        return jsonify({"count": 0})


@user.route("/debug/notifications")
@login_required
def debug_notifications():
    """Debug notifications to see what's wrong"""
    _require_debug_access()
    from sqlalchemy import text

    user_id = current_user.id

    # Check database structure
    query = text(
        """
        SELECT column_name, data_type 
        FROM information_schema.columns 
        WHERE table_name = 'notifications'
    """
    )

    columns = db.session.execute(query).fetchall()

    # Check actual notifications
    notifications = (
        Notification.query.filter_by(user_id=user_id)
        .order_by(Notification.created_at.desc())
        .limit(10)
        .all()
    )

    # Check if any are unread
    unread = Notification.query.filter_by(user_id=user_id, is_read=False).count()

    return jsonify(
        {
            "user_id": user_id,
            "notification_columns": [dict(c) for c in columns],
            "total_notifications": Notification.query.filter_by(
                user_id=user_id
            ).count(),
            "unread_notifications": unread,
            "recent_notifications": [
                {
                    "id": n.id,
                    "type": n.type,
                    "message": n.message,
                    "is_read": n.is_read,
                    "created_at": n.created_at.isoformat(),
                    "actor_id": n.actor_id,
                }
                for n in notifications
            ],
            "has_is_read_column": any(c[0] == "is_read" for c in columns),
            "has_read_column": any(c[0] == "read" for c in columns),
        }
    )


@user.route("/debug/posts")
@login_required
def debug_posts():
    """Debug posts to see why they're not appearing"""
    _require_debug_access()

    # Check your Post model structure
    from sqlalchemy import text

    query = text(
        """
        SELECT column_name, data_type 
        FROM information_schema.columns 
        WHERE table_name = 'posts'
        ORDER BY ordinal_position
    """
    )

    columns = db.session.execute(query).fetchall()

    # Check recent posts
    recent_posts = Post.query.order_by(Post.created_at.desc()).limit(5).all()

    # Check YOUR recent posts
    my_posts = (
        Post.query.filter_by(author_id=current_user.id)
        .order_by(Post.created_at.desc())
        .limit(5)
        .all()
    )

    # Check blocked users
    blocked_ids = [u.id for u in current_user.blocked_users]
    blocker_ids = [u.id for u in current_user.blocked_by]

    return jsonify(
        {
            "post_columns": [dict(c) for c in columns],
            "my_recent_posts": [
                {
                    "id": p.id,
                    "content": (
                        p.content[:50] + "..."
                        if p.content and len(p.content) > 50
                        else p.content
                    ),
                    "author_id": p.author_id,
                    "created_at": p.created_at.isoformat(),
                    "has_image": bool(p.image),
                    "has_video": bool(p.video),
                }
                for p in my_posts
            ],
            "recent_global_posts": [
                {
                    "id": p.id,
                    "content": (
                        p.content[:50] + "..."
                        if p.content and len(p.content) > 50
                        else p.content
                    ),
                    "author_id": p.author_id,
                    "author_name": p.author.full_name if p.author else "Unknown",
                    "created_at": p.created_at.isoformat(),
                }
                for p in recent_posts
            ],
            "blocked_users": blocked_ids,
            "blocked_by": blocker_ids,
            "post_count": Post.query.count(),
            "my_post_count": Post.query.filter_by(author_id=current_user.id).count(),
        }
    )


@user.route("/get_blocked_users")
@login_required
def get_blocked_users():
    """Return blocked users with display details"""
    try:
        return jsonify(current_user.get_blocked_users_with_details())
    except Exception as e:
        print(f"Error fetching blocked users: {e}")
        return jsonify([]), 500


@user.route("/block_user/<int:user_id>", methods=["POST"])
@login_required
def block_user(user_id):
    """Block a user from interacting/seeing content"""
    if user_id == current_user.id:
        return jsonify({"success": False, "error": "You cannot block yourself"}), 400

    target_user = User.query.get_or_404(user_id)

    try:
        current_user.block(target_user)
        safe_cache_delete(f"user_dashboard_{current_user.id}")
        safe_cache_delete(f"user_dashboard_{target_user.id}")
        return jsonify({"success": True})
    except Exception as e:
        db.session.rollback()
        print(f"Error blocking user {user_id}: {e}")
        return jsonify({"success": False, "error": "Failed to block user"}), 500


@user.route("/unblock_user/<int:user_id>", methods=["POST"])
@login_required
def unblock_user(user_id):
    """Unblock a previously blocked user"""
    if user_id == current_user.id:
        return jsonify({"success": False, "error": "Invalid user"}), 400

    target_user = User.query.get_or_404(user_id)

    try:
        current_user.unblock(target_user)
        safe_cache_delete(f"user_dashboard_{current_user.id}")
        safe_cache_delete(f"user_dashboard_{target_user.id}")
        return jsonify({"success": True})
    except Exception as e:
        db.session.rollback()
        print(f"Error unblocking user {user_id}: {e}")
        return jsonify({"success": False, "error": "Failed to unblock user"}), 500


def compute_notification_count(user_id):
    """
    Efficiently compute unread notification count
    """
    from models import Notification  # Import here to avoid circular imports

    # Use direct SQL count for maximum performance
    count = (
        db.session.query(db.func.count(Notification.id))
        .filter(
            Notification.user_id == user_id,
            Notification.is_read == False,
            # Add time filter if you want to limit to recent notifications
            # Notification.created_at >= utcnow() - timedelta(days=30)
        )
        .scalar()
    )

    return count or 0


# ===== REAL-TIME UPDATES WITH SOCKET.IO =====
def notification_page_details(record):
    """Keep a saved row visible without disclosing a post the viewer cannot access."""
    kind, _, fallback = (record.entity_type or "").partition(":")
    if kind in {"post", "group_post", "comment", "group_comment"}:
        post_id = record.entity_id
        if kind in {"comment", "group_comment"}:
            comment = db.session.get(Comment, record.entity_id) if record.entity_id else None
            post_id = comment.post_id if comment else int(fallback) if fallback.isdigit() else None
        post = db.session.get(Post, post_id) if post_id else None
        if not post or not can_view_post(post, current_user):
            return {
                "message": "This notification is no longer available.",
                "actor_name": "Kimbela member",
                "actor_avatar": url_for("static", filename="assets/img/default-avatar.png"),
            }
    return {
        "message": record.message,
        "actor_name": record.actor.full_name if record.actor else "Kimbela member",
        "actor_avatar": (
            record.actor.profile_pic if record.actor and record.actor.profile_pic
            else url_for("static", filename="assets/img/default-avatar.png")
        ),
    }


@user.route("/notifications/all")
@login_required
def notifications_page():
    """Show the authenticated user's complete notification history."""
    before_id = request.args.get("before", type=int)
    query = Notification.query.filter_by(user_id=current_user.id)
    if before_id:
        cursor = Notification.query.filter_by(
            id=before_id, user_id=current_user.id
        ).first_or_404()
        query = query.filter(or_(
            Notification.created_at < cursor.created_at,
            and_(
                Notification.created_at == cursor.created_at,
                Notification.id < cursor.id,
            ),
        ))
    rows = (query.order_by(Notification.created_at.desc(), Notification.id.desc())
            .options(joinedload(Notification.actor)).limit(21).all())
    notifications = rows[:20]
    total = Notification.query.filter_by(user_id=current_user.id).count()
    unread = Notification.query.filter_by(
        user_id=current_user.id, is_read=False
    ).count()
    import pytz
    try:
        viewer_tz = pytz.timezone(current_user.timezone or "UTC")
    except pytz.UnknownTimeZoneError:
        viewer_tz = pytz.UTC
    display_times = {
        record.id: (record.created_at if record.created_at.tzinfo else
                    pytz.UTC.localize(record.created_at)).astimezone(viewer_tz)
        for record in notifications if record.created_at is not None
    }

    return render_template(
        "notifications.html",
        notifications=notifications,
        has_older=len(rows) > 20,
        older_cursor=notifications[-1].id if notifications else None,
        is_latest_page=not bool(before_id),
        notification_total=total,
        notification_unread=unread,
        notification_display_times=display_times,
        notification_details={record.id: notification_page_details(record)
                              for record in notifications},
        latest_notification_id=(db.session.query(func.max(Notification.id))
                                .filter(Notification.user_id == current_user.id)
                                .scalar() or 0),
    )


@user.route("/api/notifications/page-state")
@login_required
def notification_page_state():
    """Return new rows and current snapshots of visible rows for live updates."""
    after_id = max(0, request.args.get("after", 0, type=int))
    query = Notification.query.filter_by(user_id=current_user.id)
    records = (query.filter(Notification.id > after_id)
               .options(joinedload(Notification.actor))
               .order_by(Notification.id.asc()).limit(50).all())
    records.sort(key=lambda record: (record.created_at, record.id), reverse=True)
    total = Notification.query.filter_by(user_id=current_user.id).count()
    unread = Notification.query.filter_by(
        user_id=current_user.id, is_read=False
    ).count()
    known_ids = []
    for raw_id in request.args.get("known", "")[:1000].split(","):
        if raw_id.isdigit():
            known_ids.append(int(raw_id))
        if len(known_ids) >= 50:
            break
    known_ids = list(dict.fromkeys(known_ids))
    updates = (Notification.query.filter(
        Notification.user_id == current_user.id,
        Notification.id.in_(known_ids),
    ).options(joinedload(Notification.actor)).all() if known_ids else [])
    import pytz
    try:
        viewer_tz = pytz.timezone(current_user.timezone or "UTC")
    except pytz.UnknownTimeZoneError:
        viewer_tz = pytz.UTC

    def snapshot(record):
        when = record.created_at
        utc_time = (when if when.tzinfo else pytz.UTC.localize(when)) if when else None
        local_time = utc_time.astimezone(viewer_tz) if utc_time else None
        return {
            "id": record.id,
            **notification_page_details(record),
            "is_read": bool(record.is_read),
            "created_at": utc_time.astimezone(pytz.UTC).isoformat().replace("+00:00", "Z") if utc_time else None,
            "display_time": local_time.strftime("%b %d, %Y at %I:%M %p") if local_time else None,
            "display_time_iso": local_time.isoformat() if local_time else None,
            "url": url_for("user.open_notification", notification_id=record.id),
        }
    return jsonify({
        "total": total,
        "unread": unread,
        "notifications": [snapshot(record) for record in records],
        "updates": [snapshot(record) for record in updates],
    })


@user.route("/notifications/<int:notification_id>/open")
@login_required
def open_notification(notification_id):
    """Resolve one owned notification to its current authorized destination."""
    notification = Notification.query.filter_by(
        id=notification_id,
        user_id=current_user.id,
    ).first_or_404()

    if not notification.is_read:
        notification.is_read = True
        db.session.commit()
        invalidate_notification_cache(current_user.id)

    entity_kind, _, raw_fallback_id = (notification.entity_type or "").partition(":")
    post = None
    anchor = None

    if entity_kind in {"comment", "group_comment"}:
        comment = db.session.get(Comment, notification.entity_id)
        fallback_id = int(raw_fallback_id) if raw_fallback_id.isdigit() else None
        post_id = comment.post_id if comment else fallback_id
        post = db.session.get(Post, post_id) if post_id else None
        anchor = f"comment-{comment.id}" if comment else None
    elif entity_kind in {"post", "group_post"} and notification.entity_id:
        post = db.session.get(Post, notification.entity_id)

    if post and can_view_post(post, current_user):
        return redirect(
            _post_content_destination(
                post,
                anchor=anchor or f"post-{post.id}",
                notification_id=notification.id,
            )
        )

    if notification.type == "message" and notification.actor:
        return redirect(url_for(
            "user.user_dashboard", chat=notification.actor_id,
            notification_id=notification.id,
        ))

    if (
        notification.type
        in {
            NotificationType.FRIEND_REQUEST,
            NotificationType.FRIEND_ACCEPTED,
            NotificationType.PROFILE_UPDATE,
        }
        and notification.actor
    ):
        return redirect(
            url_for(
                "user.view_profile",
                user_identifier=notification.actor.public_id,
            )
        )

    return redirect(url_for("user.user_dashboard"))


# ===== SOCKET.IO EVENT FOR REAL-TIME UPDATES =====
@socketio.on("request_notification_count")
def handle_notification_count_request(data):
    """
    Handle real-time notification count requests via WebSocket
    """
    if not current_user.is_authenticated:
        return

    user_id = current_user.id
    cache_key = f"notification_count_{user_id}"

    # Get count (from cache or fresh)
    count = cache.get(cache_key)
    if count is None:
        count = compute_notification_count(user_id)
        cache.set(cache_key, count, timeout=30)

    # Send count to the specific user
    socketio.emit("notification_count_update", {"count": count}, room=f"user_{user_id}")


# ===== CACHE INVALIDATION TRIGGERS =====
def invalidate_notification_cache(user_id):
    """
    Call this whenever a new notification is created or marked read
    """
    cache_key = f"notification_count_{user_id}"
    safe_cache_delete(cache_key)

    # Also emit real-time update via Socket.IO
    socketio.emit(
        "notification_count_update",
        {"count": compute_notification_count(user_id)},
        room=f"user_{user_id}",
    )


# ===== EXAMPLE: TRIGGER CACHE INVALIDATION =====
# Add these to places where notifications change:


# 1. When creating a new notification:
def create_notification(user_id, message, type="info"):
    from models import Notification

    notification = Notification(
        user_id=user_id,
        message=message,
        type=type,
        read=False,
        created_at=utcnow(),
    )
    db.session.add(notification)
    db.session.commit()

    # Invalidate cache
    invalidate_notification_cache(user_id)

    return notification


# 2. When marking all notifications as read:
@user.route("/notifications/mark_all_read", methods=["POST"])
@login_required
def mark_all_read():
    updated = Notification.query.filter_by(
        user_id=current_user.id, is_read=False
    ).update(
        {"is_read": True}, synchronize_session=False
    )

    if updated:
        db.session.commit()
        invalidate_notification_cache(current_user.id)

    return jsonify({"success": True, "marked_read": updated, "unread_count": 0})


@user.route("/accept_friend_request/<int:user_id>", methods=["POST"])
@login_required
def accept_friend_request_route(user_id):
    data = request.get_json() or {}
    notification_id = data.get("notification_id")

    user = User.query.get_or_404(user_id)

    if current_user.accept_friend_request(user):
        # mark the notification as read
        if notification_id:
            noti = Notification.query.get(notification_id)
            if noti and noti.user_id == current_user.id:
                noti.is_read = True
                db.session.commit()
        return jsonify(success=True)

    return jsonify(success=False, error="Could not accept request")


@user.route("/decline_friend_request/<int:user_id>", methods=["POST"])
@login_required
def decline_friend_request_route(user_id):
    data = request.get_json() or {}
    notification_id = data.get("notification_id")

    user = User.query.get_or_404(user_id)

    if current_user.decline_friend_request(user):
        if notification_id:
            noti = Notification.query.get(notification_id)
            if noti and noti.user_id == current_user.id:
                noti.is_read = True
                db.session.commit()
        return jsonify(success=True)

    return jsonify(success=False, error="Could not decline request")


# Add this to your Flask routes
@user.route("/search")
@login_required
def search():
    query = request.args.get("q", "").strip()
    if not query or len(query) < 2:
        return jsonify({"users": [], "posts": []})

    blocked_ids = {u.id for u in current_user.blocked_users}
    blocked_ids.update(u.id for u in current_user.blocked_by)

    # Search users (exclude current user)
    users = (
        User.query.filter(
            db.and_(
                User.id != current_user.id,  # Exclude current user
                ~User.id.in_(list(blocked_ids)),
                db.or_(
                    User.first_name.ilike(f"%{query}%"),
                    User.last_name.ilike(f"%{query}%"),
                    User.email.ilike(f"%{query}%"),
                ),
            )
        )
        .limit(10)
        .all()
    )

    # Search posts (you can also exclude current user's posts if desired)
    posts = (
        Post.query.filter(
            Post.content.ilike(f"%{query}%"),
            ~Post.author_id.in_(list(blocked_ids)),
        )
        .join(User)
    )
    if not (current_user.is_admin or current_user.is_super_admin):
        protected_group_id = configured_matchmaking_group_id()
        viewer_is_member = exists().where(
            and_(
                group_members.c.group_id == Post.group_id,
                group_members.c.user_id == current_user.id,
            )
        )
        group_requires_membership = exists().where(
            and_(
                Group.id == Post.group_id,
                or_(
                    Group.is_private.is_(True),
                    Group.id == protected_group_id
                    if protected_group_id is not None
                    else false(),
                ),
            )
        )
        posts = posts.filter(
            or_(
                Post.group_id.is_(None),
                ~group_requires_membership,
                viewer_is_member,
            )
        )
    protected_group_id = configured_matchmaking_group_id()
    if protected_group_id is not None:
        posts = posts.filter(or_(Post.group_id.is_(None), Post.group_id != protected_group_id))
    posts = _exclude_protected_shared_sources(posts).limit(10).all()
    posts = [post for post in posts if can_view_post(post, current_user)]

    users_data = [
        {
            "id": user.id,
            "public_id": user.public_id,
            "first_name": user.first_name,
            "last_name": user.last_name,
            "profile_pic": user.profile_pic,
            "email": user.email,
        }
        for user in users
    ]

    posts_data = [
        {
            "id": post.id,
            "public_id": post.public_id,
            "content": post.content,
            "author_first_name": post.author.first_name,
            "author_last_name": post.author.last_name,
            "author_id": post.author.id,  # Add author ID for client-side filtering
            "created_at": post.created_at.isoformat(),
        }
        for post in posts
    ]

    return jsonify({"users": users_data, "posts": posts_data})


@user.route("/get_post/<int:post_id>")
def get_post(post_id):
    post = Post.query.get_or_404(post_id)
    if not can_view_post(post, current_user):
        return jsonify({"error": "Group access required"}), 403
    return jsonify(
        {
            "id": post.id,
            "public_id": post.public_id,
            "content": post.content,
            "image": post.image,
            "video": post.video,
            "location": post.location,
            "author_id": post.author.id,
            "author_first_name": post.author.first_name,
            "author_last_name": post.author.last_name,
            "author_profile_pic": post.author.profile_pic
            or url_for("static", filename="assets/img/default-avatar.png"),
            "created_at": post.created_at.isoformat(),
        }
    )


@user.route("/<int:user_id>", methods=["GET"])
@user.route("/profile", methods=["GET"])
@login_required
def profile(user_id=None):
    if user_id is not None:
        if user_id == current_user.id:
            args = request.args.to_dict()
            return redirect(url_for("user.profile", **args), code=301)
        target_user = User.query.get_or_404(user_id)
        args = request.args.to_dict()
        return redirect(
            url_for("user.view_profile", user_identifier=target_user.public_id, **args),
            code=301,
        )

    # Keep profile history bounded while preserving access to older posts.
    page = max(request.args.get("page", 1, type=int) or 1, 1)
    posts_query = _exclude_protected_shared_sources(
        Post.query.options(
            joinedload(Post.author),
            joinedload(Post.shared_post).joinedload(Post.author),
            joinedload(Post.comments).joinedload(Comment.author),
            joinedload(Post.likes),
        )
        .filter_by(author_id=current_user.id)
        .filter(Post.group_id.is_(None))
        .order_by(Post.created_at.desc())
    )
    post_pagination = posts_query.paginate(page=page, per_page=20, error_out=False)
    posts = post_pagination.items
    posts = [post for post in posts if can_view_post(post, current_user)]
    reaction_counts_by_post_id, _, _ = get_dashboard_reaction_data(
        [post.id for post in posts], current_user.id
    )

    # Load blocked users once, then filter the dynamic friends query in SQL.
    blocked_users = current_user.get_blocked_users()
    blocked_ids = [blocked_user.id for blocked_user in blocked_users]
    friends_query = current_user.friends
    if blocked_ids:
        friends_query = friends_query.filter(~User.id.in_(blocked_ids))
    friends = friends_query.all()

    return render_template(
        "profile.html",
        user=current_user,
        posts=posts,
        friends=friends,
        blocked_users=blocked_users,
        post_count=post_pagination.total,
        post_pagination=post_pagination,
        previous_posts_url=(
            url_for("user.profile", page=post_pagination.prev_num)
            if post_pagination.has_prev
            else None
        ),
        next_posts_url=(
            url_for("user.profile", page=post_pagination.next_num)
            if post_pagination.has_next
            else None
        ),
        reaction_counts_by_post_id=reaction_counts_by_post_id,
        datetime=datetime,
    )


@user.route("/profile/edit", methods=["GET", "POST"])
@user.route("/<int:user_id>/edit", methods=["GET", "POST"])
@login_required
def edit_profile(user_id=None):
    if user_id is not None:
        if user_id != current_user.id:
            abort(403)
        if request.method == "GET":
            return redirect(url_for("user.edit_profile"), code=301)

    profile_user = current_user

    religions = [
        "Islam",
        "Roman Catholic",
        "No religion / Atheist / Agnostic",
        "Hinduism",
        "Buddhism",
        "Pentecostal",
        "Traditional / Indigenous beliefs",
        "Orthodox Christian",
        "Charismatic",
        "Non-denominational churches",
        "Anglican",
        "Baptist",
        "Methodist",
        "Seventh-day Adventist",
        "Jehovah's Witness",
        "Latter-day Saints (Mormons)",
        "Sikhism",
        "Judaism",
        "Bahá'í Faith",
        "Jainism",
        "White Garment Churches",
        "Other",
    ]
    ethnicities = [
        "African",
        "African American",
        "Asian",
        "Caucasian",
        "Hispanic/Latino",
        "Native American",
        "Pacific Islander",
        "Middle Eastern",
        "Mixed Race",
        "Caribbean",
        "European",
        "South Asian",
        "East Asian",
        "Southeast Asian",
        "Indigenous Australian",
        "Maori",
        "Other",
    ]

    if request.method == "POST":
        try:
            profile_user.first_name = request.form.get(
                "first_name", profile_user.first_name
            )
            profile_user.last_name = request.form.get(
                "last_name", profile_user.last_name
            )
            profile_user.email = request.form.get("email", profile_user.email)
            profile_user.phone_number = request.form.get(
                "phone_number", profile_user.phone_number
            )
            profile_user.city = request.form.get("city", profile_user.city)
            profile_user.country = request.form.get("country", profile_user.country)
            profile_user.state = request.form.get("state", profile_user.state)
            profile_user.gender = request.form.get("gender", profile_user.gender)
            submitted_marital_status = request.form.get("marital_status")
            if submitted_marital_status is not None and submitted_marital_status.strip():
                if submitted_marital_status.strip() not in MARITAL_STATUSES:
                    raise ValueError("Invalid marital status")
                profile_user.marital_status = submitted_marital_status.strip()
            if "has_age_visibility_toggle" in request.form:
                profile_user.show_age_on_profile = (
                    request.form.get("show_age_on_profile") in ("1", "true", "True", "on")
                )
            elif "show_age_on_profile" in request.form:
                profile_user.show_age_on_profile = (
                    request.form.get("show_age_on_profile") in ("1", "true", "True", "on")
                )
            if "has_birthday_notifications_toggle" in request.form:
                profile_user.birthday_notifications_enabled = (
                    request.form.get("birthday_notifications_enabled") in ("1", "true", "True", "on")
                )

            if request.is_json:
                json_payload = request.get_json(silent=True) or {}
                if "marital_status" in json_payload:
                    val = json_payload.get("marital_status")
                    if val is not None and str(val).strip():
                        profile_user.marital_status = str(val).strip()
                if "show_age_on_profile" in json_payload:
                    profile_user.show_age_on_profile = bool(json_payload.get("show_age_on_profile"))
                if "birthday_notifications_enabled" in json_payload:
                    profile_user.birthday_notifications_enabled = bool(
                        json_payload.get("birthday_notifications_enabled")
                    )
            profile_user.interests = request.form.get(
                "interests", profile_user.interests
            )
            profile_user.bio = request.form.get("bio", profile_user.bio)
            profile_user.religion = request.form.get(
                "religion", profile_user.religion
            )
            profile_user.educational_level = request.form.get(
                "educational_level", profile_user.educational_level
            )
            profile_user.ethnicity = request.form.get(
                "ethnicity", profile_user.ethnicity
            )

            dob_str = (request.form.get("dob") or "").strip()
            if dob_str:
                try:
                    new_dob = datetime.strptime(dob_str, "%Y-%m-%d").date()
                    if new_dob != profile_user.dob:
                        is_valid, err_msg = validate_account_dob(new_dob)
                        if not is_valid:
                            flash(err_msg or "Invalid date of birth.", "danger")
                        else:
                            profile_user.dob = new_dob
                except ValueError:
                    flash("Invalid date format for date of birth.", "danger")

            if "profile_pic" in request.files:
                file = request.files["profile_pic"]
                if file and file.filename != "" and allowed_file(file.filename):
                    try:
                        result = cloudinary.uploader.upload(
                            file,
                            folder="kimbela/profiles",
                            transformation=[
                                {
                                    "width": 400,
                                    "height": 400,
                                    "crop": "fill",
                                    "gravity": "face",
                                },
                                {"quality": "auto", "fetch_format": "auto"},
                            ],
                        )
                        profile_user.profile_pic = result["secure_url"]
                        flash("Profile picture updated successfully!", "success")
                    except Exception as e:
                        print(f"Profile picture upload error: {e}")
                        flash("Failed to upload profile picture.", "danger")

            if "cover_pic" in request.files:
                file = request.files["cover_pic"]
                if file and file.filename != "" and allowed_file(file.filename):
                    try:
                        result = cloudinary.uploader.upload(
                            file,
                            folder="kimbela/covers",
                            transformation=[
                                {"width": 1200, "height": 400, "crop": "fill"},
                                {"quality": "auto", "fetch_format": "auto"},
                            ],
                        )
                        profile_user.cover_pic = result["secure_url"]
                        flash("Cover photo updated successfully!", "success")
                    except Exception as e:
                        print(f"Cover photo upload error: {e}")
                        flash("Failed to upload cover photo.", "danger")

            db.session.commit()
            flash("Profile updated successfully!", "success")
        except Exception as e:
            db.session.rollback()
            flash("An error occurred while updating your profile.", "danger")
            print(f"Profile update error: {e}")

        return redirect(url_for("user.profile"))

    max_dob = adult_cutoff(utcnow().date(), MIN_ACCOUNT_AGE).strftime("%Y-%m-%d")
    min_dob = MIN_PLAUSIBLE_DOB.strftime("%Y-%m-%d")
    return render_template(
        "edit_profile.html",
        user=profile_user,
        educational_levels=EDUCATIONAL_LEVELS,
        marital_statuses=MARITAL_STATUSES,
        religions=religions,
        ethnicities=ethnicities,
        max_dob=max_dob,
        min_dob=min_dob,
    )


@user.route("/logout")
@login_required
def logout():
    try:
        from socketio_events import (
            clear_socket_session_presence,
            has_other_active_presence,
        )

        session_id = session.get("user_session_id")
        if session_id:
            clear_socket_session_presence(current_user.id, session_id)
            UserSession.query.filter_by(
                session_id=session_id, user_id=current_user.id
            ).delete(synchronize_session=False)
        if not has_other_active_presence(
            current_user.id, exclude_session_id=session_id
        ):
            current_user.is_online = False
        db.session.commit()
    except Exception:
        db.session.rollback()
    session.clear()
    logout_user()
    return redirect(url_for("auth.login"))


@user.route("/forgot_password", methods=["GET", "POST"])
def forgot_password():
    return render_template("forgot_password.html")


@user.route("/about", methods=["GET", "POST"])
def about():
    # Keep the page source for a future launch while hiding it from visitors.
    return redirect(url_for("user.index"))


@user.route("/features", methods=["GET", "POST"])
def features():
    return render_template("features.html")


@user.route("/contact", methods=["GET", "POST"])
def contact():
    return render_template("contact.html")


@user.route("/terms", methods=["GET", "POST"])
def terms():
    return render_template("terms-of-service.html")


@user.route("/privacy", methods=["GET", "POST"])
def privacy():
    return render_template("privacy.html")


@user.route("/community-guidelines", methods=["GET", "POST"])
def community_guidelines():
    return render_template("community-guidelines.html")


@user.route("/acceptable-use-policy", methods=["GET", "POST"])
def acceptable_use_policy():
    return render_template("acceptable-use-policy.html")


@user.route("/marketplace-seller-terms", methods=["GET", "POST"])
def marketplace_seller_terms():
    return render_template("marketplace-seller-terms.html")


@user.route("/refund-billing-policy", methods=["GET", "POST"])
def refund_billing_policy():
    return render_template("refund-billing-policy.html")


@user.route("/cookie-policy", methods=["GET", "POST"])
def cookie_policy():
    return render_template("cookie-policy.html")


@user.route("/safety-tips", methods=["GET", "POST"])
def safety_tips():
    return render_template("safety-tips.html")


@user.route("/dispute-reporting", methods=["GET", "POST"])
def dispute_reporting():
    return render_template("dispute-reporting.html")


@user.route("/disclaimer", methods=["GET", "POST"])
def disclaimer():
    return render_template("disclaimer.html")


@user.route("/faq", methods=["GET", "POST"])
def faq():
    return render_template("faq.html")


@user.route("/explore_users")
@login_required
def explore_users():
    """Retire the legacy unfiltered directory in favor of paid discovery."""
    return redirect(url_for("match.view_requests"))

@user.route("/get_user_groups")
@login_required
def get_user_groups():
    """Get all groups for the dropdown with membership status"""
    try:
        groups_data = get_groups_data_for_user(current_user.id)
        return jsonify(groups_data)

    except Exception as e:
        print(f"❌ ERROR in get_user_groups: {str(e)}")
        import traceback

        traceback.print_exc()
        return jsonify({"error": str(e)}), 500


# ===== MESSAGING ROUTES =====


@user.route("/api/friends")
@login_required
def get_friends_api():
    """Get friends list for messaging"""
    try:
        friends = []
        for friend in current_user.friends:
            if current_user.can_interact_with(friend):
                friends.append(
                    {
                        "id": friend.id,
                        "name": friend.full_name,
                        "avatar": friend.profile_pic
                        or url_for("static", filename="assets/img/default-avatar.png"),
                        "online": is_user_online(friend),
                        "presence_status": get_user_presence_status(friend),
                        "unread_count": 0,  # You can implement this later
                    }
                )

        return jsonify(friends)
    except Exception as e:
        print(f"❌ Error getting friends: {e}")
        return jsonify({"error": str(e)}), 500


@user.route("/api/messages/<int:friend_id>")
@login_required
def get_messages_api(friend_id):
    """Get messages between current user and friend"""
    try:
        friend = User.query.get_or_404(friend_id)

        # Check if users are friends
        if not current_user.is_friend_with(friend):
            return jsonify({"error": "You must be friends to message"}), 403

        # Get messages
        from models import Message
        messages = (
            Message.query.filter(
                (
                    (Message.sender_id == current_user.id)
                    & (Message.receiver_id == friend_id)
                )
                | (
                    (Message.sender_id == friend_id)
                    & (Message.receiver_id == current_user.id)
                )
            )
            .order_by(Message.timestamp.asc())
            .all()
        )

        # Prepare response
        messages_data = []
        for msg in messages:
            messages_data.append(
                {
                    "id": msg.id,
                    "sender_id": msg.sender_id,
                    "receiver_id": msg.receiver_id,
                    "content": msg.content,
                    "timestamp": msg.timestamp.isoformat(),
                    "status": msg.status,
                    "sender_name": msg.sender.full_name,
                    "sender_avatar": msg.sender.profile_pic
                    or url_for("static", filename="assets/img/default-avatar.png"),
                }
            )

        return jsonify(messages_data)

    except Exception as e:
        print(f"❌ Error getting messages: {e}")
        return jsonify({"error": str(e)}), 500


# Add these routes to your auth blueprint
@user.route("/groups/user_groups")
@login_required
def user_groups():
    """Get user's groups for sidebar - alternative approach"""
    try:
        query = (
            Group.query.join(group_members, group_members.c.group_id == Group.id)
            .filter(
                group_members.c.user_id == current_user.id,
                Group.is_active.is_(True),
            )
        )
        protected_group_id = configured_matchmaking_group_id()
        if protected_group_id is not None:
            query = query.filter(Group.id != protected_group_id)
        groups = query.limit(10).all()

        return jsonify(
            [
                {
                    "id": group.id,
                    "name": group.name,
                    "image": group.image
                    or "https://images.unsplash.com/photo-1611262588024-d12430b98920?w=100&h=100&fit=crop",
                    "member_count_label": group.public_member_count_label,
                    "is_member": True,
                }
                for group in groups
            ]
        )
    except Exception as e:
        print(f"Error in user_groups: {e}")
        return jsonify([])





@user.route("/groups/<int:group_id>")
@login_required
def group_detail(group_id):
    """Get group page HTML"""
    group = db.session.get(Group, group_id)
    if group is None:
        if request.args.get("notification") == "1":
            return redirect(url_for("user.user_dashboard"))
        abort(404)

    if not can_open_group_landing(group, current_user):
        abort(403)

    # Check membership properly
    is_member = is_group_member(group, current_user)
    can_view_group_content = can_view_group(group, current_user)
    can_view_group_members = bool(
        current_user.is_admin or current_user.is_super_admin
    )
    member_count = group.members.count() if can_view_group_members else None
    can_create_group_post = _can_create_group_post(group, current_user)
    can_join_current_group = not is_member and group_join_allowed(group, current_user)
    group_notification_level = (
        _group_notification_level(group.id, current_user.id)
        if is_member
        else DEFAULT_GROUP_NOTIFICATION_LEVEL
    )

    paid_matchmaking_profiles = None
    protected_matchmaking_group = _is_matchmaking_group(group)
    if protected_matchmaking_group and can_view_group_content:
        from utils.matchmaking_boosts import visible_paid_matchmaking_profiles

        paid_matchmaking_profiles = visible_paid_matchmaking_profiles(
            current_user,
            group,
            page=request.args.get("boost_page", 1, type=int),
            per_page=12,
        )

    default_avatar = url_for("static", filename="assets/img/default-avatar.png")

    # Load the same bounded first batch used by the dashboard feed pattern.
    post_batch = {
        "posts": [],
        "has_more": False,
        "next_cursor": None,
        "reaction_counts_by_post_id": {},
        "current_user_reaction_by_post_id": {},
        "comments_by_post_id": {},
        "comment_counts_by_post_id": {},
    }
    if can_view_group_content:
        post_batch = get_group_post_batch(
            group,
            current_user,
            limit=GROUP_POSTS_BATCH_SIZE,
        )
        focus_post_id = request.args.get("focus_post", type=int)
        if focus_post_id and all(
            post.id != focus_post_id for post in post_batch["posts"]
        ):
            focus_post = (
                _exclude_protected_shared_sources(
                    Post.query.filter(
                        Post.id == focus_post_id,
                        Post.group_id == group.id,
                    )
                )
                .options(joinedload(Post.author))
                .first()
            )
            if focus_post and can_view_post(focus_post, current_user):
                focus_data = _group_post_template_data([focus_post], current_user)
                post_batch["posts"].insert(0, focus_post)
                for key, values in focus_data.items():
                    post_batch[key].update(values)

        focus_comment_id = request.args.get("focus_comment", type=int)
        rendered_post_ids = {post.id for post in post_batch["posts"]}
        if focus_comment_id and rendered_post_ids:
            focus_comment = (
                Comment.query.options(joinedload(Comment.author))
                .filter(
                    Comment.id == focus_comment_id,
                    Comment.post_id.in_(rendered_post_ids),
                )
                .first()
            )
            if focus_comment:
                visible_comments = post_batch["comments_by_post_id"].setdefault(
                    focus_comment.post_id,
                    [],
                )
                if all(comment.id != focus_comment.id for comment in visible_comments):
                    visible_comments.insert(0, focus_comment)

    from ads.delivery import group_feed_cadence
    group_ad_first, group_ad_every = group_feed_cadence()
    group_feed_ads = (
        get_group_sponsored_items_for_user(group, current_user, utcnow())
        if can_view_group_content and not protected_matchmaking_group
        else []
    )

    return render_template(
        "group_detail.html",
        group=group,
        group_description_html=sanitize_group_description(group.description),
        is_member=is_member,
        member_count=member_count,
        member_count_label=group.public_member_count_label,
        can_view_group_members=can_view_group_members,
        can_create_group_post=can_create_group_post,
        can_join_group=can_join_current_group,
        group_notification_level=group_notification_level,
        can_view_group_content=can_view_group_content,
        is_matchmaking_group=protected_matchmaking_group,
        paid_matchmaking_profiles=paid_matchmaking_profiles,
        group_feed_ads=group_feed_ads,
        group_feed_offset=0,
        feed_first_after=group_ad_first,
        feed_every=group_ad_every,
        **post_batch,
        current_user=current_user,
        default_avatar=default_avatar,
    )


def _group_notification_query(group_id, user_id):
    post_ids = select(Post.id).where(Post.group_id == group_id)
    comment_ids = select(Comment.id).where(Comment.post_id.in_(post_ids))
    return Notification.query.filter(
        Notification.user_id == user_id,
        or_(
            and_(
                Notification.entity_type.in_(("post", "group_post")),
                Notification.entity_id.in_(post_ids),
            ),
            and_(
                Notification.entity_type.like("group_comment:%"),
                Notification.entity_id.in_(comment_ids),
            ),
        ),
    )


def _group_notification_items(notifications):
    comment_ids = [
        notification.entity_id
        for notification in notifications
        if (notification.entity_type or "").startswith("group_comment:")
    ]
    comments_by_id = {
        comment.id: comment
        for comment in Comment.query.filter(Comment.id.in_(comment_ids or [-1])).all()
    }
    post_ids = {
        notification.entity_id
        for notification in notifications
        if notification.entity_type in {"post", "group_post"}
    }
    post_ids.update(
        comment.post_id for comment in comments_by_id.values()
    )
    posts_by_id = {
        post.id: post
        for post in Post.query.filter(Post.id.in_(post_ids or {-1})).all()
    }

    items = []
    for notification in notifications:
        comment = comments_by_id.get(notification.entity_id)
        post = (
            posts_by_id.get(comment.post_id)
            if comment
            else posts_by_id.get(notification.entity_id)
        )
        if not post:
            continue
        destination = _post_content_destination(
            post,
            anchor=(
                f"comment-{comment.id}"
                if comment
                else f"post-{post.id}"
            ),
            notification_id=notification.id,
        )
        if comment:
            destination = url_for(
                "user.group_detail",
                group_id=post.group_id,
                notification=1,
                focus_post=post.id,
                focus_comment=comment.id,
                notification_id=notification.id,
                _anchor=f"comment-{comment.id}",
            )
        items.append(
            {
                "id": notification.id,
                "message": notification.message,
                "created_at": notification.created_at,
                "actor": notification.actor,
                "url": destination,
            }
        )
    return items


@user.route("/groups/<int:group_id>/notifications")
@login_required
def group_notifications(group_id):
    group = Group.query.get_or_404(group_id)
    if not group.is_active or not is_group_member(group, current_user):
        abort(403)
    if not can_view_group(group, current_user):
        abort(403)

    page = max(request.args.get("page", 1, type=int) or 1, 1)
    pagination = (
        _group_notification_query(group.id, current_user.id)
        .options(joinedload(Notification.actor))
        .order_by(Notification.created_at.desc(), Notification.id.desc())
        .paginate(page=page, per_page=20, error_out=False)
    )
    notification_items = _group_notification_items(pagination.items)
    displayed_ids = [item["id"] for item in notification_items]
    if displayed_ids:
        Notification.query.filter(
            Notification.user_id == current_user.id,
            Notification.id.in_(displayed_ids),
            Notification.is_read.is_(False),
        ).update({"is_read": True}, synchronize_session=False)
        db.session.commit()

    return render_template(
        "group_notifications.html",
        group=group,
        notifications=notification_items,
        pagination=pagination,
    )


@user.route("/comments/<int:comment_id>/report", methods=["POST"])
@login_required
def report_comment(comment_id):
    """Report a comment"""
    comment = Comment.query.get_or_404(comment_id)
    if not can_view_post(comment.post, current_user):
        return jsonify({"success": False, "error": "Group access required"}), 403
    reason = request.form.get("report_reason")
    other_reason = request.form.get("other_reason", "")

    if not reason:
        return jsonify({"success": False, "error": "Please select a reason"})

    # Create reported content entry
    report = ReportedContent(
        reporter_id=current_user.id,
        reported_user_id=comment.author_id,
        content_type="comment",
        content_id=comment_id,
        reason=f"{reason}: {other_reason}".strip() if other_reason else reason,
        status="pending",
    )

    db.session.add(report)
    db.session.commit()

    return jsonify({"success": True})


# Add these routes to your auth blueprint


@user.route("/groups")
@login_required
def groups_page():
    """Main groups discovery page"""
    return render_template("groups.html")


@user.route("/groups/create", methods=["GET", "POST"])
@login_required
def create_group():
    """Create a new group"""
    if request.method == "POST":
        try:
            name = bleach.clean(request.form.get("name", "").strip(), strip=True)
            description = bleach.clean(request.form.get("description", "").strip(), strip=True)
            category = request.form.get("category", "social")
            is_private = request.form.get("is_private") == "true"

            if not name:
                return jsonify({"success": False, "error": "Group name is required"})

            group = Group(
                name=name,
                description=description,
                category=category,
                is_private=is_private,
                created_by=current_user.id,
                member_count=1,
            )

            # Handle group image
            if "image" in request.files:
                file = request.files["image"]
                if file and file.filename and allowed_file(file.filename):
                    try:
                        result = cloudinary.uploader.upload(
                            file,
                            folder="kimbela/groups",
                            transformation=[
                                {"width": 800, "height": 600, "crop": "limit"},
                                {"quality": "auto", "fetch_format": "auto"},
                            ],
                        )
                        group.image = result["secure_url"]
                    except Exception as e:
                        print("Group image upload failed:", e)

            db.session.add(group)

            # Add creator as first member
            group.members.append(current_user)
            db.session.flush()
            from utils.ai_group_membership import add_ai_users_to_group

            add_ai_users_to_group(group)
            db.session.commit()
            safe_cache_delete(f"user_groups_public_v2:{current_user.id}")

            return jsonify({"success": True, "group_id": group.id})

        except Exception as e:
            db.session.rollback()
            print("Create group error:", e)
            return jsonify({"success": False, "error": "Failed to create group"})

    return render_template("create_group.html")


@user.route("/groups/<int:group_id>/join", methods=["POST"])
@login_required
def join_group(group_id):
    """Join a group"""
    group = Group.query.get_or_404(group_id)

    if is_group_member(group, current_user):
        return jsonify({"success": False, "error": "Already a member"})

    if not group_join_allowed(group, current_user):
        return (
            jsonify(
                {
                    "success": False,
                    "error": "This private group requires an invitation",
                }
            ),
            403,
        )

    group.members.append(current_user)
    group.member_count = group.members.count()  # Use .count() instead of len()
    db.session.commit()
    safe_cache_delete(f"user_groups_public_v2:{current_user.id}")

    return jsonify({"success": True})


@user.route("/groups/<int:group_id>/notification-preference", methods=["POST"])
@login_required
def update_group_notification_preference(group_id):
    group = Group.query.get_or_404(group_id)
    if not is_group_member(group, current_user):
        return jsonify({"success": False, "error": "Group membership required"}), 403

    payload = request.get_json(silent=True) or request.form
    level = str(payload.get("level") or "").strip().lower()
    if level not in GROUP_NOTIFICATION_LEVELS:
        return jsonify({"success": False, "error": "Invalid notification level"}), 400

    preference = db.session.get(
        GroupNotificationPreference,
        (current_user.id, group.id),
    )
    if level == DEFAULT_GROUP_NOTIFICATION_LEVEL:
        if preference is not None:
            db.session.delete(preference)
    elif preference is None:
        db.session.add(
            GroupNotificationPreference(
                user_id=current_user.id,
                group_id=group.id,
                level=level,
            )
        )
    else:
        preference.level = level
    db.session.commit()

    return jsonify({"success": True, "level": level})


# Fix the leave_group rout
@user.route("/groups/<int:group_id>/leave", methods=["POST"])
@login_required
def leave_group(group_id):
    """Leave a group"""
    group = Group.query.get_or_404(group_id)

    if current_user not in group.members.all():  # Use .all() to check membership
        return jsonify({"success": False, "error": "Not a member"})

    group.members.remove(current_user)
    group.member_count = group.members.count()  # Use .count() instead of len()
    db.session.commit()
    safe_cache_delete(f"user_groups_public_v2:{current_user.id}")

    return jsonify({"success": True})


@user.route("/groups/<int:group_id>/post", methods=["POST"])
@login_required
def create_group_post(group_id):
    """Create a post in a group"""
    group = Group.query.get_or_404(group_id)

    if not is_group_member(group, current_user) and not _can_create_group_post(
        group, current_user
    ):
        return jsonify({"success": False, "error": "Must be a member to post"})

    if not _can_create_group_post(group, current_user):
        return (
            jsonify(
                {
                    "success": False,
                    "error": "Only administrators can post in this group",
                }
            ),
            403,
        )

    post_content = request.form.get("post_content", "").strip()
    media_file = request.files.get("media")

    try:
        post = create_group_post_for_author(
            author=current_user,
            group=group,
            content=post_content,
            media_file=media_file,
        )
        _notify_group_post_members(group, post, current_user)

        return jsonify(
            {
                "success": True,
                "post_id": post.id,
                "video_url": post.video,
                "image_url": post.image,
                "message": "Post created successfully!",
            }
        )
    except GroupPostCreationError as error:
        db.session.rollback()
        return (
            jsonify({"success": False, "error": error.user_message}),
            error.status_code,
        )
    except Exception:
        db.session.rollback()
        current_app.logger.exception("Group post creation failed for group %s", group_id)
        return jsonify({"success": False, "error": "Failed to create post"})


@user.route("/groups/<int:group_id>/posts")
@login_required
def get_group_posts(group_id):
    """Get the next bounded group-post batch for automatic infinite scroll."""
    group = Group.query.get_or_404(group_id)
    if not can_view_group(group, current_user):
        return jsonify({"error": "Group access required"}), 403
    cursor = request.args.get("cursor", type=int)
    limit = request.args.get("limit", GROUP_POSTS_BATCH_SIZE, type=int)
    page = max(request.args.get("page", 1, type=int) or 1, 1)
    batch = get_group_post_batch(
        group,
        current_user,
        cursor=cursor,
        limit=limit,
        page=page,
    )
    posts = batch["posts"]

    post_ids = [post.id for post in posts]
    like_counts = (
        dict(
            db.session.query(Like.post_id, func.count(Like.id))
            .filter(Like.post_id.in_(post_ids))
            .group_by(Like.post_id)
            .all()
        )
        if post_ids
        else {}
    )
    liked_post_ids = (
        {
            post_id
            for (post_id,) in (
                db.session.query(Like.post_id)
                .filter(
                    Like.user_id == current_user.id,
                    Like.post_id.in_(post_ids),
                )
                .all()
            )
        }
        if post_ids
        else set()
    )

    posts_data = []
    for post in posts:
        posts_data.append(
            {
                "id": post.id,
                "content": post.content,
                "image": post.image,
                "video": post.video,
                "created_at": post.created_at.isoformat(),
                "author": {
                    "id": post.author.id,
                    "name": post.author.full_name,
                    "avatar": post.author.profile_pic
                    or url_for("static", filename="assets/img/default-avatar.png"),
                },
                "likes_count": like_counts.get(post.id, 0),
                "comments_count": batch["comment_counts_by_post_id"].get(post.id, 0),
                "user_has_liked": post.id in liked_post_ids,
            }
        )

    from ads.delivery import group_feed_cadence
    group_ad_first, group_ad_every = group_feed_cadence()
    posts_html = render_template(
        "_group_posts_partial.html",
        group=group,
        sponsored_items=(
            get_group_sponsored_items_for_user(group, current_user, utcnow())
            if not is_matchmaking_group(group) else []
        ),
        feed_offset=max(0, request.args.get("seen", 0, type=int)),
        feed_first_after=group_ad_first,
        feed_every=group_ad_every,
        is_member=is_group_member(group, current_user),
        is_matchmaking_group=is_matchmaking_group(group),
        current_user=current_user,
        default_avatar=url_for("static", filename="assets/img/default-avatar.png"),
        **batch,
    )

    return jsonify(
        {
            "posts": posts_data,
            "posts_html": posts_html,
            "has_more": batch["has_more"],
            "next_cursor": batch["next_cursor"],
            # Preserve legacy keys for any existing callers.
            "has_next": batch["has_more"],
            "next_page": page + 1 if batch["has_more"] else None,
        }
    )


@user.route("/report_content", methods=["POST"])
@login_required
def report_content():
    """Report a post or comment"""
    data = request.get_json(silent=True) or {}
    allowed_reasons = {
        "Spam",
        "Harassment",
        "Hate speech",
        "Inappropriate content",
        "False information",
        "Other",
    }

    content_type = str(data.get("content_type") or "").strip().lower()
    reason = str(data.get("reason") or "").strip()
    additional_info = str(data.get("additional_info") or "").strip()

    try:
        content_id = int(data.get("content_id"))
    except (TypeError, ValueError):
        content_id = None

    if (
        content_type not in {"post", "comment"}
        or not content_id
        or reason not in allowed_reasons
    ):
        return jsonify({"success": False, "error": "Please select a valid reason"}), 400

    if reason == "Other" and not additional_info:
        return jsonify({"success": False, "error": "Please provide additional details"}), 400

    # Determine the reported user based on content type
    reported_user_id = None
    if content_type == "post":
        post = db.session.get(Post, content_id)
        if post:
            if not can_view_post(post, current_user):
                return jsonify({"success": False, "error": "Group access required"}), 403
            reported_user_id = post.author_id
    elif content_type == "comment":
        comment = db.session.get(Comment, content_id)
        if comment:
            if not can_view_post(comment.post, current_user):
                return jsonify({"success": False, "error": "Group access required"}), 403
            reported_user_id = comment.author_id

    if reported_user_id is None:
        return jsonify({"success": False, "error": "Content not found"}), 404

    existing_report = ReportedContent.query.filter_by(
        reporter_id=current_user.id,
        content_type=content_type,
        content_id=content_id,
        status="pending",
    ).first()
    if existing_report:
        return jsonify(
            {"success": True, "message": "Content reported successfully"}
        )

    is_anonymous = bool(data.get("is_anonymous"))
    full_reason = f"{reason}: {additional_info}".strip() if additional_info else reason
    if is_anonymous:
        full_reason = f"[Anonymous Report] {full_reason}"

    report = ReportedContent(
        reporter_id=current_user.id,
        reported_user_id=reported_user_id,
        content_type=content_type,
        content_id=content_id,
        reason=full_reason,
        status="pending",
    )

    db.session.add(report)
    db.session.commit()

    return jsonify({"success": True, "message": "Content reported successfully"})


@user.route("/groups/all")
@login_required
def get_all_groups():
    """API endpoint to get all groups with filtering"""
    page = request.args.get("page", 1, type=int)
    per_page = min(request.args.get("per_page", 20, type=int), 100)
    search = request.args.get("search", "")
    category = request.args.get("category", "")
    privacy = request.args.get("privacy", "")

    query = Group.query.filter(Group.is_active.is_(True))
    protected_group_id = configured_matchmaking_group_id()

    if protected_group_id is not None:
        query = query.filter(Group.id != protected_group_id)

    if search:
        query = query.filter(
            db.or_(
                Group.name.ilike(f"%{search}%"), Group.description.ilike(f"%{search}%")
            )
        )

    if category and category != "all":
        query = query.filter(Group.category == category)

    if privacy == "public":
        public_filter = Group.is_private.is_(False)
        if protected_group_id is not None:
            public_filter = and_(public_filter, Group.id != protected_group_id)
        query = query.filter(public_filter)
    elif privacy == "private":
        private_filters = [Group.is_private.is_(True)]
        if (
            current_user.is_admin or current_user.is_super_admin
        ) and protected_group_id is not None:
            private_filters.append(Group.id == protected_group_id)
        query = query.filter(or_(*private_filters))

    groups = query.order_by(Group.member_count.desc(), Group.id.asc()).paginate(
        page=page, per_page=per_page, error_out=False
    )

    groups_data = []
    group_ids = [group.id for group in groups.items]
    member_group_ids = {
        group_id
        for (group_id,) in (
            db.session.query(group_members.c.group_id)
            .filter(
                group_members.c.user_id == current_user.id,
                group_members.c.group_id.in_(group_ids),
            )
            .all()
        )
    }
    for group in groups.items:
        groups_data.append(
            {
                "id": group.id,
                "name": group.name,
                "description": group.description,
                "image": group.image,
                "category": group.category,
                "is_private": bool(
                    group.is_private
                    or (
                        protected_group_id is not None
                        and group.id == protected_group_id
                    )
                ),
                "member_count_label": group.public_member_count_label,
                "created_at": group.created_at.isoformat(),
                "is_member": group.id in member_group_ids,
                "can_join": (
                    group.id not in member_group_ids
                    and group_join_allowed(group, current_user)
                ),
            }
        )

    return jsonify(groups_data)


@user.route("/groups/<int:group_id>/members")
@login_required
def get_group_members(group_id):
    """Get group members"""
    group = Group.query.get_or_404(group_id)
    if not (current_user.is_admin or current_user.is_super_admin):
        return jsonify({"error": "Administrator access required"}), 403
    page = request.args.get("page", 1, type=int)

    members = group.members.paginate(page=page, per_page=50, error_out=False)

    members_data = []
    for member in members.items:
        members_data.append(
            {
                "id": member.id,
                "name": member.full_name,
                "avatar": member.profile_pic
                or url_for("static", filename="assets/img/default-avatar.png"),
                "is_online": is_user_online(member),
                "presence_status": get_user_presence_status(member),
                "last_seen": member.last_seen.isoformat() if member.last_seen else None,
            }
        )

    return jsonify(
        {
            "members": members_data,
            "has_next": members.has_next,
            "next_page": members.next_num if members.has_next else None,
        }
    )


# Add these routes to your Flask application
@user.route("/edit_post/<int:post_id>", methods=["POST"])
@login_required
def edit_group_post(post_id):
    try:
        post = Post.query.get_or_404(post_id)

        if not _can_owner_manage_post(post, current_user):
            return jsonify({"success": False, "error": "Unauthorized"}), 403

        new_content = request.form.get("post_content")
        if new_content:
            post.content = new_content
            db.session.commit()
            return jsonify({"success": True})
        else:
            return jsonify({"success": False, "error": "Content cannot be empty"})

    except Exception as e:
        db.session.rollback()
        return jsonify({"success": False, "error": str(e)}), 500



@user.route("/delete_comment/<int:comment_id>", methods=["POST"])
@login_required
def delete_group_comment(comment_id):
    try:
        comment = Comment.query.get_or_404(comment_id)

        if not can_view_post(comment.post, current_user):
            return jsonify({"success": False, "error": "Group access required"}), 403

        # Check if the current user is the author
        if comment.author_id != current_user.id:
            return jsonify({"success": False, "error": "Unauthorized"}), 403

        db.session.delete(comment)
        db.session.commit()
        return jsonify({"success": True})

    except Exception as e:
        db.session.rollback()
        return jsonify({"success": False, "error": str(e)}), 500


@user.route("/get_comments/<int:post_id>")
@login_required
def get_group_comments(post_id):
    try:
        post = Post.query.get_or_404(post_id)
        if not can_view_post(post, current_user):
            return jsonify({"error": "Group access required"}), 403
        comments = []

        for comment in post.comments_list:
            comments.append(
                {
                    "id": comment.id,
                    "content": comment.content,
                    "author_name": comment.author.full_name,
                    "author_id": comment.author_id,
                    "author_public_id": comment.author.public_id,
                    "profile_url": url_for("user.view_profile", user_identifier=comment.author.public_id),
                    "avatar": comment.author.profile_pic
                    or url_for("static", filename="assets/img/default-avatar.png"),
                    "created_at": comment.created_at.strftime("%I:%M %p"),
                }
            )

        return jsonify({"comments": comments})

    except Exception as e:
        return jsonify({"error": str(e)}), 500


@user.route("/like_post/<int:post_id>", methods=["POST"])
@login_required
def like_group_post(post_id):
    try:
        post = Post.query.get_or_404(post_id)
        if not can_view_post(post, current_user):
            return jsonify({"success": False, "error": "Group access required"}), 403
        liked = post.toggle_like(current_user.id)
        db.session.commit()

        return jsonify(
            {"success": True, "liked": liked, "like_count": len(post.likes_list)}
        )
    except Exception as e:
        db.session.rollback()
        return jsonify({"success": False, "error": str(e)}), 500


@user.route("/add_comment/<int:post_id>", methods=["POST"])
@login_required
def add_group_comment(post_id):
    try:
        post = Post.query.get_or_404(post_id)
        if not can_view_post(post, current_user):
            return jsonify({"success": False, "error": "Group access required"}), 403
        data = request.get_json()
        content = data.get("content", "").strip()

        if not content:
            return jsonify({"success": False, "error": "Chime cannot be empty"})

        comment = Comment(content=content, author_id=current_user.id, post_id=post_id)

        db.session.add(comment)
        db.session.commit()

        return jsonify(
            {
                "success": True,
                "comment": {
                    "id": comment.id,
                    "content": comment.content,
                    "author_name": current_user.full_name,
                    "author_avatar": current_user.profile_pic
                    or url_for("static", filename="assets/img/default-avatar.png"),
                    "created_at": "Just now",
                },
            }
        )
    except Exception as e:
        db.session.rollback()
        return jsonify({"success": False, "error": str(e)}), 500


from models import Reaction


@user.route("/react_post/<int:post_id>", methods=["POST"])
@login_required
def react_to_post(post_id):
    """Handle post reactions"""
    try:
        post = Post.query.get_or_404(post_id)
        if not can_view_post(post, current_user):
            return jsonify({"success": False, "error": "Group access required"}), 403
        data = request.get_json()
        reaction_type = data.get("reaction_type", "like")

        # Validate reaction type
        valid_reactions = ["like", "love", "care", "haha", "wow", "sad", "angry"]
        if reaction_type not in valid_reactions:
            return jsonify({"success": False, "error": "Invalid reaction type"}), 400

        # Check for existing reaction
        existing_reaction = Reaction.query.filter_by(
            user_id=current_user.id, post_id=post_id
        ).first()

        if existing_reaction:
            if existing_reaction.reaction_type == reaction_type:
                # Remove reaction if same type clicked again
                db.session.delete(existing_reaction)
                reacted = False
            else:
                # Update reaction type
                existing_reaction.reaction_type = reaction_type
                reacted = True
        else:
            # Add new reaction
            new_reaction = Reaction(
                user_id=current_user.id, post_id=post_id, reaction_type=reaction_type
            )
            db.session.add(new_reaction)
            reacted = True

        db.session.commit()
        if reacted:
            _notify_post_like(post, current_user)

        # Get updated reaction count
        reaction_count = Reaction.query.filter_by(post_id=post_id).count()
        user_reaction = Reaction.query.filter_by(
            user_id=current_user.id, post_id=post_id
        ).first()

        return jsonify(
            {
                "success": True,
                "reacted": reacted,
                "reaction_type": reaction_type,
                "total_reactions": reaction_count,
                "user_reaction": user_reaction.reaction_type if user_reaction else None,
            }
        )

    except Exception as e:
        db.session.rollback()
        print(f"Reaction error: {e}")
        return jsonify({"success": False, "error": "Failed to react to post"}), 500


@user.route("/share/post/<post_identifier>")
def view_post_share(post_identifier):
    """Return the intentionally public, metadata-only post share document."""
    post = resolve_post_by_identifier(post_identifier)
    post = (
        Post.query.options(
            joinedload(Post.author),
            joinedload(Post.shared_post).joinedload(Post.author),
        )
        .filter_by(id=post.id)
        .first_or_404()
    )
    raw_version = (request.args.get("v") or "").strip()
    version = (
        raw_version
        if re.fullmatch(r"[A-Za-z0-9_-]{1,16}", raw_version)
        else ""
    )
    share_path = (
        url_for("user.view_post_share", post_identifier=post.public_id, v=version)
        if version
        else url_for("user.view_post_share", post_identifier=post.public_id)
    )
    share_meta = (
        build_private_post_share_meta(post, share_url=share_path)
        if is_private_group_post(post)
        else build_post_share_meta(post, share_url=share_path)
    )
    destination_path = url_for(
        "user.view_shared_post", post_identifier=post.public_id
    )
    template = current_app.jinja_env.get_template("post_preview.html")
    response = current_app.make_response(
        template.render(
            share_meta=share_meta,
            destination_path=destination_path,
        )
    )
    response.headers["Content-Type"] = "text/html; charset=utf-8"
    # This representation does not inspect or vary by session state.
    session.modified = False
    session.accessed = False
    g.public_post_share = True
    return response


@user.route("/post/<post_identifier>")
def view_shared_post(post_identifier):
    try:
        post = resolve_post_by_identifier(post_identifier)
    except NotFound:
        if request.args.get("notification") == "1":
            return redirect(url_for("user.user_dashboard"))
        raise
    post = (
        Post.query.options(
            joinedload(Post.author),
            joinedload(Post.shared_post).joinedload(Post.author),
            joinedload(Post.comments).joinedload(Comment.author),
            joinedload(Post.likes),
        )
        .filter_by(id=post.id)
        .first_or_404()
    )
    if not can_view_post(post, current_user):
        if not current_user.is_authenticated and is_private_group_post(post):
            return render_template(
                "post_detail.html",
                post=post,
                share_meta=build_private_post_share_meta(post),
                private_preview=True,
            )
        abort(403)
    return render_template(
        "post_detail.html",
        post=post,
        share_meta=build_post_share_meta(post),
        private_preview=False,
    )


@user.route("/profile/<user_identifier>")
@login_required
def view_profile(user_identifier):
    target_user = resolve_user_by_identifier(user_identifier)

    # If the user identifier resolves to the current user, redirect to own profile
    if target_user.id == current_user.id:
        return redirect(url_for("user.profile"))

    # Canonicalize numeric ID or non-public_id accesses to /profile/<public_id>
    if str(user_identifier).isdigit() or user_identifier != target_user.public_id:
        args = request.args.to_dict()
        return redirect(
            url_for("user.view_profile", user_identifier=target_user.public_id, **args),
            code=301,
        )

    friend_status = current_user.get_friend_request_status(target_user.id)

    # Check if current user has blocked or is blocked by target user
    is_blocked = current_user.is_blocked_by(target_user) or current_user.is_blocking(
        target_user
    )

    if is_blocked:
        flash("You cannot view this profile.", "danger")
        return redirect(url_for("user.user_dashboard"))

    # Get one bounded page of the user's posts (visible to the viewer).
    page = max(request.args.get("page", 1, type=int) or 1, 1)
    posts_query = (
        _exclude_protected_shared_sources(Post.query.options(
            joinedload(Post.author),
            joinedload(Post.shared_post).joinedload(Post.author),
            joinedload(Post.comments).joinedload(Comment.author),
            joinedload(Post.likes),
        ))
        .filter_by(author_id=target_user.id)
        .filter(Post.group_id.is_(None))
        .order_by(Post.created_at.desc())
    )
    post_pagination = posts_query.paginate(page=page, per_page=20, error_out=False)
    posts = post_pagination.items
    posts = [post for post in posts if can_view_post(post, current_user)]
    reaction_counts_by_post_id, _, _ = get_dashboard_reaction_data(
        [post.id for post in posts], current_user.id
    )

    # Get friends count (excluding blocked users)
    friends_count = target_user.friends.count()

    # Calculate age if DOB is set and viewer is authorized
    is_privileged_viewer = (
        current_user.id == target_user.id
        or bool(getattr(current_user, "is_admin", False) or getattr(current_user, "is_super_admin", False))
    )
    show_age = bool(getattr(target_user, "show_age_on_profile", True))
    age = target_user.public_age

    # Pass everything to the template
    return render_template(
        "public_profile.html",
        profile_user=target_user,
        current_user=current_user,
        friend_status=friend_status,
        posts=posts,
        post_count=post_pagination.total,
        post_pagination=post_pagination,
        previous_posts_url=(
            url_for(
                "user.view_profile",
                user_identifier=target_user.public_id,
                page=post_pagination.prev_num,
            )
            if post_pagination.has_prev
            else None
        ),
        next_posts_url=(
            url_for(
                "user.view_profile",
                user_identifier=target_user.public_id,
                page=post_pagination.next_num,
            )
            if post_pagination.has_next
            else None
        ),
        reaction_counts_by_post_id=reaction_counts_by_post_id,
        friends_count=friends_count,
        age=age,
        is_own_profile=(target_user.id == current_user.id),
    )


@user.route("/api/account/delete", methods=["DELETE"])
@login_required
def delete_account():
    if current_user.is_super_admin:
        return jsonify({"success": False, "error": "Super admin accounts cannot be deleted."}), 403

    user_record = User.query.get(current_user.id)
    if not user_record:
        return jsonify({"success": False, "error": "User not found."}), 404

    try:
        db.session.delete(user_record)
        db.session.commit()
        logout_user()
        return jsonify({"success": True})
    except Exception:
        db.session.rollback()
        # Fallback: soft delete to avoid FK constraint issues
        try:
            user_record = User.query.get(current_user.id)
            if not user_record:
                return jsonify({"success": False, "error": "User not found."}), 404
            user_record.is_active = False
            user_record.email = f"deleted_{user_record.id}@deleted.local"
            user_record.first_name = "Deleted"
            user_record.last_name = "User"
            user_record.phone_number = ""
            db.session.commit()
            logout_user()
            return jsonify({"success": True, "soft_deleted": True})
        except Exception:
            db.session.rollback()
            return jsonify({"success": False, "error": "Unable to delete account at this time."}), 500


def get_upcoming_birthdays(user_id, days_ahead=7):
    """
    Get friends with upcoming birthdays
    """
    user = User.query.get(user_id)
    if not user:
        return []
    from scheduler import observed_birthday_date

    today = _birthday_local_date(user)
    friends = User.query.filter(
        User.is_active.is_(True), User.id != user.id, User.dob.isnot(None)
    ).all()

    upcoming_birthdays = []

    for friend in friends:
        if friend.dob and user.can_interact_with(friend):
            birthday_this_year = observed_birthday_date(friend.dob, today.year)
            if birthday_this_year < today:
                birthday_this_year = observed_birthday_date(friend.dob, today.year + 1)
            days_until = (birthday_this_year - today).days

            if 0 <= days_until <= days_ahead:
                upcoming_birthdays.append(
                    {
                        "friend": friend,
                        "days_until": days_until,
                        "birthday_date": birthday_this_year,
                        "age": (birthday_this_year.year - friend.dob.year) if friend.show_age_on_profile else None,
                    }
                )

    return upcoming_birthdays


@user.route('/api/user/timezone', methods=['POST'])
@login_required
def update_timezone():
    from extensions import db
    data = request.get_json()
    if not data or 'timezone' not in data:
        return jsonify({'error': 'Timezone is required'}), 400
    
    tz = data['timezone']
    if current_user.timezone != tz:
        current_user.timezone = tz
        db.session.commit()
    
    return jsonify({'message': 'Timezone synced', 'timezone': tz})

@user.route('/api/pwa/subscribe', methods=['POST'])
@login_required
def pwa_subscribe():
    from models import PushSubscription
    from extensions import db
    from time_utils import utcnow

    data = request.get_json()
    if not data or 'endpoint' not in data:
        return jsonify({'error': 'Invalid subscription data'}), 400

    endpoint = data['endpoint']
    keys = data.get('keys', {})
    p256dh = keys.get('p256dh')
    auth = keys.get('auth')
    
    is_standalone = data.get('isStandalone', False)
    raw_ua = request.headers.get('User-Agent', '')
    
    # Infer platform
    is_ios = any(x in raw_ua.lower() for x in ['iphone', 'ipad', 'ipod', 'mac os x']) and 'mobile' in raw_ua.lower()
    is_android = 'android' in raw_ua.lower()
    
    if is_ios and is_standalone:
        platform_tag = '[iOS PWA]'
    elif is_android and is_standalone:
        platform_tag = '[Android PWA]'
    elif is_ios:
        platform_tag = '[iOS Web]'
    elif is_android:
        platform_tag = '[Android Web]'
    else:
        platform_tag = '[Desktop Web]'

    ua = f"{platform_tag} {raw_ua}"

    # Check if subscription already exists for this endpoint
    existing = PushSubscription.query.filter_by(endpoint=endpoint).first()
    if existing:
        now = utcnow()
        refresh_due = (
            not existing.last_seen_at
            or now - existing.last_seen_at >= timedelta(days=7)
        )
        changed = any(
            (
                existing.user_id != current_user.id,
                existing.p256dh != p256dh,
                existing.auth != auth,
                existing.user_agent != ua,
            )
        )
        if changed or refresh_due:
            existing.user_id = current_user.id
            existing.p256dh = p256dh
            existing.auth = auth
            existing.user_agent = ua
            existing.last_seen_at = now
            db.session.commit()
            return jsonify({'message': 'Subscription updated'})
        return jsonify({'message': 'Subscription already current'})

    new_sub = PushSubscription(
        user_id=current_user.id,
        endpoint=endpoint,
        p256dh=p256dh,
        auth=auth,
        user_agent=ua,
    )
    db.session.add(new_sub)
    db.session.commit()

    return jsonify({'message': 'Subscription created'})


@user.route('/api/pwa/unsubscribe', methods=['POST'])
@login_required
def pwa_unsubscribe():
    from models import PushSubscription
    from extensions import db

    data = request.get_json()
    if not data or 'endpoint' not in data:
        return jsonify({'error': 'Endpoint is required'}), 400

    endpoint = data['endpoint']
    sub = PushSubscription.query.filter_by(
        endpoint=endpoint,
        user_id=current_user.id
    ).first()

    if sub:
        db.session.delete(sub)
        db.session.commit()
        return jsonify({'message': 'Unsubscribed successfully'})

    return jsonify({'message': 'Subscription not found'}), 404


@user.route('/api/user/privacy/age_visibility', methods=['POST'])
@login_required
def update_age_visibility():
    """Toggle or set age visibility on profile."""
    data = request.get_json(silent=True) or request.form or {}
    if "show_age_on_profile" in data:
        val = data.get("show_age_on_profile")
        if isinstance(val, bool):
            current_user.show_age_on_profile = val
        elif isinstance(val, str):
            current_user.show_age_on_profile = val.lower() in ("1", "true", "yes", "on")
        else:
            current_user.show_age_on_profile = bool(val)
    else:
        current_user.show_age_on_profile = not bool(current_user.show_age_on_profile)

    db.session.commit()
    return jsonify({
        "success": True,
        "show_age_on_profile": current_user.show_age_on_profile,
        "message": "Age visibility updated successfully.",
    })
