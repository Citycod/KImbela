"""Integration tests for automated 10-day video expiration and cleanup.

Verifies:
1. Videos uploaded 9 days ago are preserved (not expired, files remain on disk).
2. Videos uploaded exactly 10 days ago are deleted and marked expired.
3. Videos uploaded more than 10 days ago are deleted and marked expired.
4. Both main feed videos and group videos are cleaned up.
5. Missing files on disk are handled gracefully without crashing.
6. Duplicate cleanup executions are strictly idempotent.
7. Filesystem permission errors do not update the DB, preserving the post for retry.
8. Database commit failures trigger session rollback without crashing.
9. Posts, text content, comments, and reactions are completely preserved.
10. Ordinary images and unrelated files are never deleted.
11. Frontend templates display the expired-video placeholder.
12. The background scheduler registers the video cleanup job.
"""

from datetime import date, datetime, timedelta
import io
import os
import shutil
import struct
import uuid
from unittest.mock import patch
import pytest
from flask import g
from sqlalchemy.exc import SQLAlchemyError

from extensions import db
from models import Comment, Group, Like, Post, User
from time_utils import utcnow
from utils.video_service import (
    DEFAULT_EXPIRATION_DAYS,
    VIDEO_EXPIRED_SENTINEL,
    cleanup_expired_videos,
    get_video_upload_dirs,
)


def make_user(db, *, first_name="ExpiryUser"):
    token = uuid.uuid4().hex[:8]
    user = User(
        first_name=first_name,
        last_name=token,
        email=f"expiry-{token}@example.com",
        phone_number=f"+23480{token[:7]}",
        city="Lagos",
        country="Nigeria",
        dob=date(1995, 5, 10),
        gender="Female",
        marital_status="Single",
        is_active=True,
    )
    user.set_password("SecurePassword123!")
    db.session.add(user)
    db.session.commit()
    return user


def make_group(db, creator, *, private=False):
    group = Group(
        name=f"Group {uuid.uuid4().hex[:8]}",
        created_by=creator.id,
        is_private=private,
        is_active=True,
    )
    db.session.add(group)
    db.session.flush()
    group.members.append(creator)
    db.session.commit()
    return group


def login_client(client, user):
    with client.session_transaction() as sess:
        sess.clear()
        sess["_user_id"] = str(user.id)
        sess["_fresh"] = True
    g.pop("_login_user", None)


def create_physical_video_file(filename: str) -> str:
    """Create a dummy physical video file in the video upload directory."""
    video_dir, _ = get_video_upload_dirs()
    target_path = os.path.join(video_dir, filename)
    with open(target_path, "wb") as f:
        f.write(b"\x00\x00\x00\x20ftypisom" + b"\x00" * 64)
    return target_path


@pytest.fixture(autouse=True)
def cleanup_test_disk_files():
    yield
    video_dir, tmp_dir = get_video_upload_dirs()
    tracked_samples = {
        "32ec032582674fdaa3954163a95c21f8.mp4",
        "764f563064494ea3adac049c390696ac.mp4",
        "d4c50f65c71f4b05af891091760b8310.mp4",
    }
    if os.path.exists(video_dir):
        for fname in os.listdir(video_dir):
            if fname not in tracked_samples and fname != "tmp":
                try:
                    fpath = os.path.join(video_dir, fname)
                    if os.path.isfile(fpath):
                        os.remove(fpath)
                except OSError:
                    pass
    if os.path.exists(tmp_dir):
        shutil.rmtree(tmp_dir, ignore_errors=True)


def test_videos_uploaded_9_days_ago_are_not_deleted(db):
    """Videos younger than 10 days are not deleted or marked expired."""
    user = make_user(db)
    filename = f"{uuid.uuid4().hex}.mp4"
    disk_path = create_physical_video_file(filename)

    nine_days_ago = utcnow() - timedelta(days=9, hours=23)
    post = Post(
        content="Recent video post",
        video=f"/uploads/video/{filename}",
        video_uploaded_at=nine_days_ago,
        author_id=user.id,
        created_at=nine_days_ago,
    )
    db.session.add(post)
    db.session.commit()

    stats = cleanup_expired_videos()

    assert stats["expired"] == 0
    assert os.path.isfile(disk_path)
    refreshed = db.session.get(Post, post.id)
    assert refreshed.video == f"/uploads/video/{filename}"
    assert not refreshed.is_video_expired


def test_videos_uploaded_exactly_10_days_ago_are_deleted(db):
    """Videos uploaded exactly 10 days ago (or slightly earlier) are deleted and marked expired."""
    user = make_user(db)
    filename = f"{uuid.uuid4().hex}.mp4"
    disk_path = create_physical_video_file(filename)

    ten_days_ago = utcnow() - timedelta(days=10)
    post = Post(
        content="Ten days old video post",
        video=f"/uploads/video/{filename}",
        video_uploaded_at=ten_days_ago,
        author_id=user.id,
        created_at=ten_days_ago,
    )
    db.session.add(post)
    db.session.commit()

    stats = cleanup_expired_videos()

    assert stats["expired"] == 1
    assert not os.path.exists(disk_path)
    refreshed = db.session.get(Post, post.id)
    assert refreshed.video == VIDEO_EXPIRED_SENTINEL
    assert refreshed.is_video_expired


def test_videos_uploaded_more_than_10_days_ago_and_derivatives_are_deleted(db):
    """Videos uploaded >10 days ago and associated thumbnail derivatives are cleaned up."""
    user = make_user(db)
    video_uuid = uuid.uuid4().hex
    filename = f"{video_uuid}.mp4"
    disk_path = create_physical_video_file(filename)

    video_dir, _ = get_video_upload_dirs()
    thumb_path = os.path.join(video_dir, f"{video_uuid}.jpg")
    with open(thumb_path, "wb") as f:
        f.write(b"dummy thumbnail bytes")

    fifteen_days_ago = utcnow() - timedelta(days=15)
    post = Post(
        content="Old video post",
        video=f"/uploads/video/{filename}",
        video_uploaded_at=fifteen_days_ago,
        author_id=user.id,
        created_at=fifteen_days_ago,
    )
    db.session.add(post)
    db.session.commit()

    stats = cleanup_expired_videos()

    assert stats["expired"] == 1
    assert not os.path.exists(disk_path)
    assert not os.path.exists(thumb_path)
    refreshed = db.session.get(Post, post.id)
    assert refreshed.video == VIDEO_EXPIRED_SENTINEL


def test_main_feed_and_group_videos_both_expired(db):
    """Cleanup processes both main feed posts (group_id=None) and group posts (group_id is set)."""
    user = make_user(db)
    group = make_group(db, user)

    feed_file = f"{uuid.uuid4().hex}.mp4"
    group_file = f"{uuid.uuid4().hex}.mp4"
    feed_path = create_physical_video_file(feed_file)
    group_path = create_physical_video_file(group_file)

    eleven_days_ago = utcnow() - timedelta(days=11)
    feed_post = Post(
        content="Feed video",
        video=f"/uploads/video/{feed_file}",
        video_uploaded_at=eleven_days_ago,
        author_id=user.id,
        group_id=None,
        created_at=eleven_days_ago,
    )
    group_post = Post(
        content="Group video",
        video=f"/uploads/video/{group_file}",
        video_uploaded_at=eleven_days_ago,
        author_id=user.id,
        group_id=group.id,
        created_at=eleven_days_ago,
    )
    db.session.add_all([feed_post, group_post])
    db.session.commit()

    stats = cleanup_expired_videos()

    assert stats["expired"] == 2
    assert not os.path.exists(feed_path)
    assert not os.path.exists(group_path)

    assert db.session.get(Post, feed_post.id).video == VIDEO_EXPIRED_SENTINEL
    assert db.session.get(Post, group_post.id).video == VIDEO_EXPIRED_SENTINEL


def test_missing_physical_file_handled_gracefully(db):
    """Missing physical files do not crash the cleanup process and the post is still marked expired."""
    user = make_user(db)
    non_existent_file = f"missing_{uuid.uuid4().hex}.mp4"

    twelve_days_ago = utcnow() - timedelta(days=12)
    post = Post(
        content="Post whose file was already deleted manually",
        video=f"/uploads/video/{non_existent_file}",
        video_uploaded_at=twelve_days_ago,
        author_id=user.id,
        created_at=twelve_days_ago,
    )
    db.session.add(post)
    db.session.commit()

    stats = cleanup_expired_videos()

    assert stats["missing_files_handled"] == 1
    assert stats["expired"] == 1
    assert stats["failed"] == 0
    refreshed = db.session.get(Post, post.id)
    assert refreshed.video == VIDEO_EXPIRED_SENTINEL


def test_duplicate_cleanup_execution_is_idempotent(db):
    """Running cleanup multiple times in succession causes no redundant work or errors."""
    user = make_user(db)
    filename = f"{uuid.uuid4().hex}.mp4"
    disk_path = create_physical_video_file(filename)

    ten_days_ago = utcnow() - timedelta(days=10, minutes=5)
    post = Post(
        content="Idempotency test post",
        video=f"/uploads/video/{filename}",
        video_uploaded_at=ten_days_ago,
        author_id=user.id,
        created_at=ten_days_ago,
    )
    db.session.add(post)
    db.session.commit()

    # Pass 1
    first_stats = cleanup_expired_videos()
    assert first_stats["expired"] == 1
    assert not os.path.exists(disk_path)

    # Pass 2 - duplicate execution
    second_stats = cleanup_expired_videos()
    assert second_stats["expired"] == 0
    assert second_stats["checked"] == 0
    assert second_stats["failed"] == 0

    refreshed = db.session.get(Post, post.id)
    assert refreshed.video == VIDEO_EXPIRED_SENTINEL


def test_filesystem_permission_error_preserves_post_for_retry(db):
    """Filesystem errors prevent updating the DB so the file can be retried on next execution."""
    user = make_user(db)
    filename = f"{uuid.uuid4().hex}.mp4"
    disk_path = create_physical_video_file(filename)

    eleven_days_ago = utcnow() - timedelta(days=11)
    post = Post(
        content="Permission error test post",
        video=f"/uploads/video/{filename}",
        video_uploaded_at=eleven_days_ago,
        author_id=user.id,
        created_at=eleven_days_ago,
    )
    db.session.add(post)
    db.session.commit()

    with patch("os.remove", side_effect=PermissionError("Permission denied")):
        stats = cleanup_expired_videos()

    assert stats["failed"] >= 1
    assert stats["expired"] == 0

    # Confirm post.video was NOT updated so next run can retry deletion
    refreshed = db.session.get(Post, post.id)
    assert refreshed is not None
    assert refreshed.video == f"/uploads/video/{filename}"

    db.session.delete(refreshed)
    db.session.commit()


def test_database_failure_rolls_back_safely(db):
    """Database commit errors rollback cleanly without crashing the cleanup loop."""
    user = make_user(db)
    filename = f"{uuid.uuid4().hex}.mp4"
    disk_path = create_physical_video_file(filename)

    eleven_days_ago = utcnow() - timedelta(days=11)
    post = Post(
        content="DB error test post",
        video=f"/uploads/video/{filename}",
        video_uploaded_at=eleven_days_ago,
        author_id=user.id,
        created_at=eleven_days_ago,
    )
    db.session.add(post)
    db.session.commit()

    with patch("extensions.db.session.commit", side_effect=SQLAlchemyError("Connection dropped")):
        stats = cleanup_expired_videos()

    assert stats["failed"] >= 1
    assert stats["expired"] == 0
    # Physical file is restored so DB and disk remain consistent for retry
    assert os.path.isfile(disk_path)
    refreshed = db.session.get(Post, post.id)
    assert refreshed.video == f"/uploads/video/{filename}"
    if refreshed:
        db.session.delete(refreshed)
        db.session.commit()


def test_preservation_of_posts_content_and_interactions(db):
    """Expiring a video never deletes the post, comments, likes, or reactions."""
    author = make_user(db, first_name="Author")
    commenter = make_user(db, first_name="Commenter")

    filename = f"{uuid.uuid4().hex}.mp4"
    create_physical_video_file(filename)

    ten_days_ago = utcnow() - timedelta(days=10, hours=1)
    post = Post(
        content="This is an important memory with comments and likes",
        video=f"/uploads/video/{filename}",
        video_uploaded_at=ten_days_ago,
        author_id=author.id,
        created_at=ten_days_ago,
    )
    db.session.add(post)
    db.session.flush()

    comment = Comment(
        content="Great video!",
        author_id=commenter.id,
        post_id=post.id,
    )
    like = Like(
        user_id=commenter.id,
        post_id=post.id,
    )
    db.session.add_all([comment, like])
    db.session.commit()

    post_id = post.id
    cleanup_expired_videos()

    # Post row still exists
    refreshed_post = db.session.get(Post, post_id)
    assert refreshed_post is not None
    assert refreshed_post.content == "This is an important memory with comments and likes"
    assert refreshed_post.author_id == author.id
    assert refreshed_post.video == VIDEO_EXPIRED_SENTINEL

    # Interactions are intact
    assert Comment.query.filter_by(post_id=post_id).count() == 1
    assert Like.query.filter_by(post_id=post_id).count() == 1


def test_never_deletes_images_or_unrelated_files(db):
    """Ordinary images and unrelated files are never deleted by video cleanup."""
    user = make_user(db)
    fifteen_days_ago = utcnow() - timedelta(days=15)

    # Post with image
    image_post = Post(
        content="Image post from 15 days ago",
        image="https://res.cloudinary.com/demo/image/upload/sample.jpg",
        video=None,
        author_id=user.id,
        created_at=fifteen_days_ago,
    )
    db.session.add(image_post)
    db.session.commit()

    # Create unrelated file in uploads/video
    video_dir, _ = get_video_upload_dirs()
    unrelated_path = os.path.join(video_dir, "unrelated_document.pdf")
    with open(unrelated_path, "wb") as f:
        f.write(b"unrelated binary")

    cleanup_expired_videos()

    assert os.path.isfile(unrelated_path)
    refreshed = db.session.get(Post, image_post.id)
    assert refreshed.image == "https://res.cloudinary.com/demo/image/upload/sample.jpg"
    assert refreshed.video is None


def test_frontend_renders_expired_video_placeholder(client, db):
    """Feeds and group pages display the expired video placeholder when post.video == 'expired'."""
    user = make_user(db)
    group = make_group(db, user)

    # Expired feed post placed at head of feed
    feed_post = Post(
        content="Main feed post with expired video",
        video=VIDEO_EXPIRED_SENTINEL,
        author_id=user.id,
        created_at=utcnow() + timedelta(seconds=10),
    )
    # Expired group post placed at head of group feed
    group_post = Post(
        content="Group post with expired video",
        video=VIDEO_EXPIRED_SENTINEL,
        author_id=user.id,
        group_id=group.id,
        created_at=utcnow() + timedelta(seconds=10),
    )
    db.session.add_all([feed_post, group_post])
    db.session.commit()

    login_client(client, user)

    # Check dashboard feed
    dash_res = client.get("/user_dashboard")
    assert dash_res.status_code == 200
    dash_html = dash_res.get_data(as_text=True)
    assert "video-expired-placeholder" in dash_html
    assert "Video expired" in dash_html
    assert "Uploaded videos are automatically deleted after 10 days" in dash_html

    # Check group feed
    group_res = client.get(f"/groups/{group.id}")
    assert group_res.status_code == 200
    group_html = group_res.get_data(as_text=True)
    assert "video-expired-placeholder" in group_html
    assert "Video expired" in group_html


def test_scheduler_video_cleanup_enabled_by_default_and_configurable(app, monkeypatch):
    """Automatic video cleanup runs by default and supports an explicit opt-out."""
    import scheduler as scheduler_module

    monkeypatch.delenv("ENABLE_VIDEO_EXPIRATION_CLEANUP", raising=False)
    monkeypatch.setitem(app.config, "ENABLE_VIDEO_EXPIRATION_CLEANUP", None)
    monkeypatch.setattr(scheduler_module, "scheduler", None)

    disabled_scheduler = scheduler_module.init_scheduler(app)
    try:
        assert disabled_scheduler.get_job("video_expiration_cleanup") is not None
        assert scheduler_module.get_video_cleanup_settings(app)["expiration_days"] == 10
    finally:
        disabled_scheduler.shutdown(wait=True)
        scheduler_module.scheduler = None

    monkeypatch.setitem(app.config, "ENABLE_VIDEO_EXPIRATION_CLEANUP", "1")
    monkeypatch.setitem(app.config, "VIDEO_CLEANUP_CRON_HOUR", 4)
    monkeypatch.setitem(app.config, "VIDEO_CLEANUP_CRON_MINUTE", 15)
    enabled_scheduler = scheduler_module.init_scheduler(app)
    try:
        job = enabled_scheduler.get_job("video_expiration_cleanup")
        assert job is not None
        assert "video_expiration_cleanup" in {j.id for j in enabled_scheduler.get_jobs()}
    finally:
        enabled_scheduler.shutdown(wait=True)
        scheduler_module.scheduler = None


def test_recent_video_on_old_post_is_not_deleted(db):
    """An old post with a recently uploaded video must not be expired."""
    user = make_user(db)
    filename = f"{uuid.uuid4().hex}.mp4"
    disk_path = create_physical_video_file(filename)

    thirty_days_ago = utcnow() - timedelta(days=30)
    two_days_ago = utcnow() - timedelta(days=2)
    post = Post(
        content="Old post with newly attached video",
        video=f"/uploads/video/{filename}",
        video_uploaded_at=two_days_ago,
        author_id=user.id,
        created_at=thirty_days_ago,
    )
    db.session.add(post)
    db.session.commit()

    stats = cleanup_expired_videos()

    assert stats["expired"] == 0
    assert os.path.isfile(disk_path)
    refreshed = db.session.get(Post, post.id)
    assert refreshed.video == f"/uploads/video/{filename}"
    assert refreshed.video_uploaded_at is not None


def test_legacy_video_without_upload_timestamp_on_old_post_is_not_deleted(db):
    """Existing production posts with video_uploaded_at=None must never be expired by created_at."""
    user = make_user(db)
    filename = f"{uuid.uuid4().hex}.mp4"
    disk_path = create_physical_video_file(filename)

    sixty_days_ago = utcnow() - timedelta(days=60)
    post = Post(
        content="Legacy production video without upload timestamp",
        video=f"/uploads/video/{filename}",
        author_id=user.id,
        created_at=sixty_days_ago,
    )
    db.session.add(post)
    db.session.flush()
    # Simulate a pre-migration row where video_uploaded_at is NULL
    Post.query.filter_by(id=post.id).update({"video_uploaded_at": None})
    db.session.commit()
    db.session.expire_all()

    stats = cleanup_expired_videos()

    assert stats["expired"] == 0
    assert stats["checked"] == 0
    assert os.path.isfile(disk_path)
    refreshed = db.session.get(Post, post.id)
    assert refreshed.video == f"/uploads/video/{filename}"


def test_old_post_with_recently_replaced_video_is_preserved(db):
    """Replacing a video on an old post refreshes video_uploaded_at and deletes old file."""
    from werkzeug.datastructures import FileStorage
    from utils.video_service import replace_post_video

    user = make_user(db)
    old_filename = f"{uuid.uuid4().hex}.mp4"
    old_path = create_physical_video_file(old_filename)

    twenty_days_ago = utcnow() - timedelta(days=20)
    post = Post(
        content="Old post whose video gets replaced",
        video=f"/uploads/video/{old_filename}",
        video_uploaded_at=twenty_days_ago,
        author_id=user.id,
        created_at=twenty_days_ago,
    )
    db.session.add(post)
    db.session.commit()

    # Build valid minimal MP4 for replacement
    ftyp_data = b"isom\x00\x00\x02\x00isomiso2mp41"
    ftyp_box = struct.pack(">I4s", 8 + len(ftyp_data), b"ftyp") + ftyp_data
    mvhd_payload = struct.pack(
        ">B3sIIIIih10s36s24sI",
        0, b"\x00\x00\x00", 0, 0, 1000, 10000, 0x00010000, 0x0100,
        b"\x00" * 10, b"\x00" * 36, b"\x00" * 24, 1,
    )
    mvhd_box = struct.pack(">I4s", 8 + len(mvhd_payload), b"mvhd") + mvhd_payload
    moov_box = struct.pack(">I4s", 8 + len(mvhd_box), b"moov") + mvhd_box
    mdat_box = struct.pack(">I4s", 8 + 128, b"mdat") + (b"\x00" * 128)
    new_mp4 = FileStorage(
        stream=io.BytesIO(ftyp_box + moov_box + mdat_box),
        filename="replacement.mp4",
        content_type="video/mp4",
    )

    replace_post_video(post, new_mp4)

    refreshed = db.session.get(Post, post.id)
    assert refreshed.video != f"/uploads/video/{old_filename}"
    assert refreshed.video.startswith("/uploads/video/")
    assert refreshed.video_uploaded_at > utcnow() - timedelta(minutes=5)
    assert not os.path.exists(old_path)

    # Cleanup now must NOT expire the newly replaced video
    stats = cleanup_expired_videos()
    assert stats["expired"] == 0
    new_disk_path = os.path.join(get_video_upload_dirs()[0], os.path.basename(refreshed.video))
    assert os.path.isfile(new_disk_path)


def test_dry_run_cleanup_reports_without_deleting_or_mutating(db):
    """dry_run=True reports expired candidates without deleting files or changing DB."""
    user = make_user(db)
    filename = f"{uuid.uuid4().hex}.mp4"
    disk_path = create_physical_video_file(filename)

    twelve_days_ago = utcnow() - timedelta(days=12)
    post = Post(
        content="Dry run target",
        video=f"/uploads/video/{filename}",
        video_uploaded_at=twelve_days_ago,
        author_id=user.id,
        created_at=twelve_days_ago,
    )
    db.session.add(post)
    db.session.commit()

    stats = cleanup_expired_videos(dry_run=True)

    assert stats["dry_run"] is True
    assert stats["would_expire"] == 1
    assert stats["expired"] == 0
    assert len(stats["candidates"]) == 1
    assert stats["candidates"][0]["post_id"] == post.id
    assert stats["candidates"][0]["file_exists"] is True
    assert os.path.isfile(disk_path)
    assert db.session.get(Post, post.id).video == f"/uploads/video/{filename}"

    db.session.delete(db.session.get(Post, post.id))
    db.session.commit()


def test_cleanup_processes_multiple_batches(db):
    """Cleanup processes all expired records across controlled batches."""
    user = make_user(db)
    twelve_days_ago = utcnow() - timedelta(days=12)
    created_posts = []
    disk_paths = []
    for i in range(5):
        fname = f"{uuid.uuid4().hex}.mp4"
        disk_paths.append(create_physical_video_file(fname))
        p = Post(
            content=f"Batched expired video {i}",
            video=f"/uploads/video/{fname}",
            video_uploaded_at=twelve_days_ago,
            author_id=user.id,
            created_at=twelve_days_ago,
        )
        created_posts.append(p)
    db.session.add_all(created_posts)
    db.session.commit()

    stats = cleanup_expired_videos(batch_size=2)

    assert stats["expired"] == 5
    assert stats["batches_processed"] >= 3
    for path in disk_paths:
        assert not os.path.exists(path)
    for p in created_posts:
        assert db.session.get(Post, p.id).video == VIDEO_EXPIRED_SENTINEL


def test_legacy_video_backfill_dry_run_and_apply_from_file_mtime(db):
    """Legacy NULL video_uploaded_at backfill uses UTC file mtime and dry_run writes nothing."""
    from datetime import timezone
    from sqlalchemy import event
    from utils.video_service import backfill_legacy_video_timestamps

    user = make_user(db)
    filename = f"{uuid.uuid4().hex}.mp4"
    disk_path = create_physical_video_file(filename)
    # Set file mtime to 4 days ago while post.created_at is 90 days ago
    four_days_ago = utcnow() - timedelta(days=4)
    mtime_epoch = four_days_ago.replace(tzinfo=timezone.utc).timestamp()
    os.utime(disk_path, (mtime_epoch, mtime_epoch))
    mtime_before = os.path.getmtime(disk_path)

    ninety_days_ago = utcnow() - timedelta(days=90)
    post = Post(
        content="Legacy video to backfill",
        video=f"/uploads/video/{filename}",
        author_id=user.id,
        created_at=ninety_days_ago,
    )
    db.session.add(post)
    db.session.flush()
    Post.query.filter_by(id=post.id).update({"video_uploaded_at": None})
    db.session.commit()
    db.session.expire_all()

    write_statements = []

    def _track_writes(_conn, _cursor, statement, _parameters, _context, _executemany):
        upper = statement.lstrip().upper()
        if upper.startswith(("INSERT", "UPDATE", "DELETE")):
            write_statements.append(statement)

    event.listen(db.engine, "before_cursor_execute", _track_writes)
    try:
        dry = backfill_legacy_video_timestamps(dry_run=True)
    finally:
        event.remove(db.engine, "before_cursor_execute", _track_writes)

    assert dry["dry_run"] is True
    assert dry["updated_from_mtime"] >= 1
    assert write_statements == []
    assert os.path.getmtime(disk_path) == mtime_before
    assert db.session.get(Post, post.id).video_uploaded_at is None

    applied = backfill_legacy_video_timestamps(dry_run=False)
    assert applied["dry_run"] is False
    assert applied["updated_from_mtime"] >= 1
    refreshed = db.session.get(Post, post.id)
    assert refreshed.video_uploaded_at is not None
    # Timestamp matches UTC file mtime (~4 days ago), not created_at (90 days ago)
    assert abs((refreshed.video_uploaded_at - four_days_ago).total_seconds()) < 5


def test_cleanup_retries_cleanly_after_filesystem_or_db_failure(db):
    """After transient PermissionError or SQLAlchemyError, retrying expires post and deletes file."""
    user = make_user(db)
    eleven_days_ago = utcnow() - timedelta(days=11)

    # Case A: PermissionError leaves file & DB row intact; retry completes cleanup
    fs_filename = f"{uuid.uuid4().hex}.mp4"
    fs_path = create_physical_video_file(fs_filename)
    fs_post = Post(
        content="Retry after PermissionError",
        video=f"/uploads/video/{fs_filename}",
        video_uploaded_at=eleven_days_ago,
        author_id=user.id,
        created_at=eleven_days_ago,
    )
    db.session.add(fs_post)
    db.session.commit()

    with patch("os.remove", side_effect=PermissionError("Locked file")):
        first_fs_run = cleanup_expired_videos()
    assert first_fs_run["failed"] >= 1
    assert os.path.isfile(fs_path)
    assert db.session.get(Post, fs_post.id).video == f"/uploads/video/{fs_filename}"

    retry_fs_run = cleanup_expired_videos()
    assert retry_fs_run["expired"] >= 1
    assert not os.path.exists(fs_path)
    assert db.session.get(Post, fs_post.id).video == VIDEO_EXPIRED_SENTINEL

    # Case B: SQLAlchemyError restores backup & rolls back DB; retry completes cleanup
    db_filename = f"{uuid.uuid4().hex}.mp4"
    db_path = create_physical_video_file(db_filename)
    db_post = Post(
        content="Retry after SQLAlchemyError",
        video=f"/uploads/video/{db_filename}",
        video_uploaded_at=eleven_days_ago,
        author_id=user.id,
        created_at=eleven_days_ago,
    )
    db.session.add(db_post)
    db.session.commit()

    with patch("extensions.db.session.commit", side_effect=SQLAlchemyError("Transient DB drop")):
        first_db_run = cleanup_expired_videos()
    assert first_db_run["failed"] >= 1
    assert os.path.isfile(db_path)
    assert db.session.get(Post, db_post.id).video == f"/uploads/video/{db_filename}"

    retry_db_run = cleanup_expired_videos()
    assert retry_db_run["expired"] >= 1
    assert not os.path.exists(db_path)
    assert db.session.get(Post, db_post.id).video == VIDEO_EXPIRED_SENTINEL


def test_alembic_single_head_descends_from_production_revision():
    """Verify migration graph has a single head descending from 67bc3f94dca5."""
    from pathlib import Path
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    cfg = Config(str(Path(__file__).resolve().parents[1] / "migrations" / "alembic.ini"))
    cfg.set_main_option(
        "script_location",
        str(Path(__file__).resolve().parents[1] / "migrations"),
    )
    script = ScriptDirectory.from_config(cfg)
    heads = script.get_heads()
    assert len(heads) == 1
    frontier = list(heads)
    ancestors = set()
    while frontier:
        revision_id = frontier.pop()
        if revision_id in ancestors:
            continue
        ancestors.add(revision_id)
        parent = script.get_revision(revision_id).down_revision
        if isinstance(parent, tuple):
            frontier.extend(parent)
        elif parent:
            frontier.append(parent)
    assert "c9e7a6b5d4f3" in ancestors
    rev = script.get_revision("b3c4d5e6f7a8")
    assert rev.down_revision == "67bc3f94dca5"
