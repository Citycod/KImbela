"""Tests for upload and video access control, missing-post protection, and Range streaming."""

from datetime import date
import os
import struct
import uuid

from flask import g

from extensions import db
from models import Group, Post, User
from utils.video_service import get_video_upload_dirs


def _make_user(db, *, admin=False):
    token = uuid.uuid4().hex[:8]
    u = User(
        first_name="Access",
        last_name=token,
        email=f"access-{token}@example.com",
        phone_number=f"+23480{token[:7]}",
        city="Lagos",
        country="Nigeria",
        dob=date(1993, 6, 15),
        gender="Male",
        is_active=True,
        is_admin=admin,
    )
    u.set_password("StrongPass123!")
    db.session.add(u)
    db.session.commit()
    return u


def _login(client, account):
    with client.session_transaction() as sess:
        sess.clear()
        sess["_user_id"] = str(account.id)
        sess["_fresh"] = True
    g.pop("_login_user", None)


def _sample_mp4_bytes():
    ftyp = struct.pack(">I4s", 16, b"ftyp") + b"isom\x00\x00\x02\x00"
    mdat = struct.pack(">I4s", 40, b"mdat") + b"\xab" * 32
    return ftyp + mdat


def test_missing_post_record_does_not_expose_video_files(client, db):
    user = _make_user(db)
    video_dir, tmp_dir = get_video_upload_dirs()
    orphan_name = f"orphan_{uuid.uuid4().hex}.mp4"
    orphan_path = os.path.join(video_dir, orphan_name)
    tmp_name = f"staged_{uuid.uuid4().hex}.mp4"
    tmp_path = os.path.join(tmp_dir, tmp_name)

    with open(orphan_path, "wb") as f:
        f.write(_sample_mp4_bytes())
    with open(tmp_path, "wb") as f:
        f.write(_sample_mp4_bytes())

    try:
        # Anonymous requests blocked
        assert client.get(f"/uploads/video/{orphan_name}").status_code == 302
        assert client.get(f"/public/uploads/video/{orphan_name}").status_code == 403
        assert client.get(f"/public/uploads/video/tmp/{tmp_name}").status_code == 403

        # Authenticated user also blocked from unattached/tmp files
        _login(client, user)
        assert client.get(f"/uploads/video/{orphan_name}").status_code == 403
        assert client.get(f"/uploads/video/tmp/{tmp_name}").status_code == 403
    finally:
        for p in (orphan_path, tmp_path):
            if os.path.exists(p):
                os.remove(p)


def test_feed_video_visibility_blocks_and_range_streaming(client, db):
    author = _make_user(db)
    viewer = _make_user(db)
    blocked_viewer = _make_user(db)
    author.blocked_users.append(blocked_viewer)
    db.session.commit()

    video_dir, _ = get_video_upload_dirs()
    fname = f"feed_{uuid.uuid4().hex}.mp4"
    fpath = os.path.join(video_dir, fname)
    payload = _sample_mp4_bytes()
    with open(fpath, "wb") as f:
        f.write(payload)

    try:
        post = Post(
            content="Public feed video",
            video=f"/uploads/video/{fname}",
            author_id=author.id,
        )
        db.session.add(post)
        db.session.commit()

        # Public preview allowed for public feed post + supports Range requests
        with client.get(
            f"/public/uploads/video/{fname}",
            headers={"Range": "bytes=0-15"},
        ) as pub_resp:
            assert pub_resp.status_code == 206
            assert "bytes 0-15/" in pub_resp.headers.get("Content-Range", "")
            assert len(pub_resp.data) == 16

        # Normal authenticated user can stream with Range
        _login(client, viewer)
        with client.get(
            f"/uploads/video/{fname}",
            headers={"Range": "bytes=4-19"},
        ) as auth_resp:
            assert auth_resp.status_code == 206
            assert auth_resp.data == payload[4:20]

        # Blocked user cannot access author's feed video
        _login(client, blocked_viewer)
        with client.get(f"/uploads/video/{fname}") as blocked_resp:
            assert blocked_resp.status_code == 403
    finally:
        if os.path.exists(fpath):
            os.remove(fpath)


def test_private_group_video_and_image_upload_serving(app, client, db):
    owner = _make_user(db)
    outsider = _make_user(db)
    group = Group(name="Private Group", is_private=True, created_by=owner.id)
    group.members.append(owner)
    db.session.add(group)
    db.session.commit()

    video_dir, _ = get_video_upload_dirs()
    vname = f"priv_{uuid.uuid4().hex}.mp4"
    vpath = os.path.join(video_dir, vname)
    with open(vpath, "wb") as f:
        f.write(_sample_mp4_bytes())

    image_dir = os.path.join(app.config["UPLOAD_FOLDER"], "image")
    os.makedirs(image_dir, exist_ok=True)
    iname = f"img_{uuid.uuid4().hex}.png"
    ipath = os.path.join(image_dir, iname)
    with open(ipath, "wb") as f:
        f.write(b"\x89PNG\r\n\x1a\n" + b"\x00" * 16)

    try:
        post = Post(
            content="Private clip",
            video=f"/uploads/video/{vname}",
            author_id=owner.id,
            group_id=group.id,
        )
        db.session.add(post)
        db.session.commit()

        # Private group video denied to outsider and public preview
        _login(client, outsider)
        with client.get(f"/uploads/video/{vname}") as r1:
            assert r1.status_code == 403
        with client.get(f"/public/uploads/video/{vname}") as r2:
            assert r2.status_code == 403

        # Allowed for group member
        _login(client, owner)
        with client.get(f"/uploads/video/{vname}") as r3:
            assert r3.status_code == 200

        # Image upload serving remains unchanged
        with client.get(f"/uploads/image/{iname}") as r4:
            assert r4.status_code == 200
        with client.get(f"/public/uploads/image/{iname}") as r5:
            assert r5.status_code == 200
    finally:
        for p in (vpath, ipath):
            if os.path.exists(p):
                os.remove(p)


def test_message_video_authorization_allows_participants_and_denies_others(client, db):
    from models import Message

    sender = _make_user(db)
    receiver = _make_user(db)
    outsider = _make_user(db)

    video_dir, _ = get_video_upload_dirs()
    fname = f"dm_{uuid.uuid4().hex}.mp4"
    fpath = os.path.join(video_dir, fname)
    with open(fpath, "wb") as f:
        f.write(_sample_mp4_bytes())

    try:
        # Insert the target DM video FIRST, followed by 12 newer unrelated video
        # messages so an older message cannot be hidden behind a recency limit.
        target_msg = Message(
            sender_id=sender.id,
            receiver_id=receiver.id,
            content="Direct video",
            message_type="video",
            message_data={"url": f"/uploads/video/{fname}"},
        )
        db.session.add(target_msg)
        db.session.flush()

        for i in range(12):
            db.session.add(
                Message(
                    sender_id=sender.id,
                    receiver_id=receiver.id,
                    content=f"Other video {i}",
                    message_type="video",
                    message_data={"url": f"/uploads/video/other_{i}.mp4"},
                )
            )
        # Substring / wrong-key JSON trap for outsider must NOT authorize outsider
        db.session.add(
            Message(
                sender_id=outsider.id,
                receiver_id=receiver.id,
                content="Trap video reference",
                message_type="video",
                message_data={
                    "url": "/uploads/video/other.mp4",
                    "note": f"/uploads/video/{fname}",
                },
            )
        )
        db.session.commit()

        # Public preview never exposes private DM videos
        assert client.get(f"/public/uploads/video/{fname}").status_code == 403

        # Outsider denied even with matching URL in a non-"url" field
        _login(client, outsider)
        assert client.get(f"/uploads/video/{fname}").status_code == 403

        # Sender and receiver allowed even when target message is older than newer ones
        for participant in (sender, receiver):
            _login(client, participant)
            with client.get(
                f"/uploads/video/{fname}",
                headers={"Range": "bytes=0-7"},
            ) as resp:
                assert resp.status_code == 206
                assert len(resp.data) == 8

        # Soft-deleted message no longer grants access
        target_msg.is_deleted = True
        db.session.commit()
        for participant in (sender, receiver):
            _login(client, participant)
            assert client.get(f"/uploads/video/{fname}").status_code == 403
    finally:
        if os.path.exists(fpath):
            os.remove(fpath)
