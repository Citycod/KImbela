"""Disposable, local-only ad demonstration. Never loads the project .env."""
import os
import sys
import io
import importlib
import shutil
import subprocess
from datetime import date, timedelta
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
DB_PATH = (ROOT / "instance" / "local_ads_demo.db").resolve()
MEDIA_DIR = ROOT / "instance" / "ads_demo_media"
sys.path.insert(0, str(ROOT))


def configure_local_only():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    os.environ["PYTHON_DOTENV_DISABLED"] = "1"
    os.environ["SQLALCHEMY_DATABASE_URI"] = "sqlite:///" + DB_PATH.as_posix()
    os.environ["SECRET_KEY"] = "local-ads-demo-only"
    os.environ["FLW_PUBLIC_KEY"] = "FLWPUBK_TEST_local_demo"
    os.environ["FLW_SECRET_KEY"] = "FLWSECK_TEST_local_demo"
    os.environ["CLOUDINARY_CLOUD_NAME"] = "demo"
    os.environ["REDIS_URL"] = ""
    os.environ["RESEND_API_KEY"] = ""


def ensure_demo_video():
    MEDIA_DIR.mkdir(parents=True, exist_ok=True)
    output = MEDIA_DIR / "demo-ad.webm"
    if output.exists():
        return
    from PIL import Image, ImageDraw, ImageFont
    font_path = Path("C:/Windows/Fonts/arialbd.ttf")
    font = ImageFont.truetype(str(font_path), 52) if font_path.exists() else ImageFont.load_default()
    ffmpeg = shutil.which("ffmpeg") or str(
        Path.home() / "AppData/Local/ms-playwright/ffmpeg-1013/ffmpeg-win64.exe"
    )
    frames = io.BytesIO()
    for index in range(24):
        frame = Image.new("RGB", (640, 280), "#F64A50")
        draw = ImageDraw.Draw(frame)
        draw.text((40 + index * 4, 105), "DEMO VIDEO AD", fill="white", font=font)
        frame.save(frames, format="JPEG")
    subprocess.run(
        [ffmpeg, "-y", "-loglevel", "error", "-f", "image2pipe", "-vcodec", "mjpeg",
         "-r", "12", "-i", "pipe:0", "-c:v", "libvpx-vp9", "-f", "webm", str(output)],
        input=frames.getvalue(), check=True,
    )


def seed():
    configure_local_only()
    from app_config import app
    from flask import send_from_directory
    from extensions import db
    from models import AdCampaign, Group, Post, SponsoredAd, User
    from time_utils import utcnow

    ensure_demo_video()
    app.add_url_rule(
        "/demo-media/<path:filename>", "local_demo_media",
        lambda filename: send_from_directory(MEDIA_DIR, filename),
    )
    from ads.security import safe_media_url as production_safe_media_url
    def local_demo_media_url(url):
        if isinstance(url, str) and (
            url.startswith("/static/assets/img/banner-") or url == "/demo-media/demo-ad.webm"
        ):
            return url
        return production_safe_media_url(url)
    importlib.import_module("users.user").safe_media_url = local_demo_media_url
    importlib.import_module("ads.delivery").safe_media_url = local_demo_media_url

    with app.app_context():
        db.create_all()
        viewer = User.query.filter_by(email="demo-viewer@kimbela.local").first()
        advertiser = User.query.filter_by(email="demo-advertiser@kimbela.local").first()
        if not viewer:
            viewer = User(
                first_name="Demo", last_name="Viewer", email="demo-viewer@kimbela.local",
                phone_number="+2348000099011", city="Lagos", state="Lagos", country="Nigeria",
                dob=date(1990, 1, 1), gender="Female", marital_status="Single", is_active=True,
            )
            viewer.set_password("DemoViewer123!")
            db.session.add(viewer)
        if not advertiser:
            advertiser = User(
                first_name="Demo", last_name="Advertiser", email="demo-advertiser@kimbela.local",
                phone_number="+2348000099012", city="Lagos", state="Lagos", country="Nigeria",
                dob=date(1989, 1, 1), gender="Male", marital_status="Single", is_active=True,
            )
            advertiser.set_password("DemoAdvertiser123!")
            db.session.add(advertiser)
        db.session.flush()
        group = Group.query.filter_by(name="DEMO Public Community").first()
        if not group:
            group = Group(name="DEMO Public Community", description="Local ad preview only",
                          created_by=advertiser.id, is_private=False, is_active=True)
            db.session.add(group)
            db.session.flush()
            group.members.append(advertiser)
            group.members.append(viewer)

        if not Post.query.filter(Post.content.like("DEMO home post %")).first():
            for number in range(1, 31):
                db.session.add(Post(content=f"DEMO home post {number}", author_id=advertiser.id))
        if not Post.query.filter_by(group_id=group.id).first():
            for number in range(1, 21):
                db.session.add(Post(content=f"DEMO group post {number}", author_id=advertiser.id,
                                    group_id=group.id))

        now = utcnow()
        images = (
            "/static/assets/img/banner-feed-scroll.jpeg",
            "/static/assets/img/banner-feed-connections.jpeg",
        )
        video = "/demo-media/demo-ad.webm"
        placements = (
            ("dashboard-top", "Top sliding", images[0], 5, None),
            ("dashboard-top", "Top sliding higher budget", images[1], 20, "Nigeria"),
            ("dashboard-sidebar", "Sidebar video", video, 10, None),
            ("dashboard-vertical", "Vertical image", images[1], 15, "Nigeria"),
            ("dashboard-spotlight", "Spotlight image", images[0], 12, None),
            ("sponsored", "Feed image low budget", images[0], 5, None),
            ("sponsored", "Feed video medium budget", video, 20, "Nigeria"),
            ("sponsored", "Feed image high budget", images[1], 50, None),
        )
        for placement, title, media, daily_budget, target_country in placements:
            full_title = "DEMO " + title
            existing = AdCampaign.query.filter_by(title=full_title).first()
            if existing:
                existing.image = media
                continue
            db.session.add(AdCampaign(
                user_id=advertiser.id, title=full_title, description="Local demo campaign",
                image=media, target_url="https://example.org/", call_to_action="Learn More",
                budget=daily_budget * 14, daily_budget=daily_budget, duration_days=14,
                currency="USD", placement=placement, target_country=target_country,
                status="active", payment_status="paid", paid_at=now,
                start_date=now - timedelta(days=1), end_date=now + timedelta(days=13),
            ))
        existing_admin = SponsoredAd.query.filter_by(title="DEMO admin sponsored").first()
        if existing_admin:
            existing_admin.image = images[1]
        else:
            db.session.add(SponsoredAd(
                title="DEMO admin sponsored", description="Local admin banner",
                image=images[1], target_audience="all", status="active",
                start_date=now - timedelta(days=1), end_date=now + timedelta(days=13),
                created_by=advertiser.id,
            ))
        db.session.commit()
        print("Local SQLite demo ready at http://127.0.0.1:5055")
        print("Viewer: demo-viewer@kimbela.local / DemoViewer123!")
        print(f"Public group: http://127.0.0.1:5055/groups/{group.id}")
    return app


if __name__ == "__main__":
    command = sys.argv[1] if len(sys.argv) > 1 else ""
    if command == "delete":
        instance_dir = (ROOT / "instance").resolve()
        if not DB_PATH.is_relative_to(instance_dir) or not MEDIA_DIR.resolve().is_relative_to(instance_dir):
            raise SystemExit("Refusing to delete outside local instance directory")
        if DB_PATH.exists():
            DB_PATH.unlink()
        if MEDIA_DIR.exists():
            shutil.rmtree(MEDIA_DIR)
        print("Local demo database removed")
    elif command == "start":
        application = seed()
        application.run(host="127.0.0.1", port=5055, debug=False, use_reloader=False)
    else:
        raise SystemExit("Use: python scripts/local_ads_demo.py start|delete")
