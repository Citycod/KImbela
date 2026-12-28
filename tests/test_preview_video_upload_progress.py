"""The dashboard upload reports server states for a real multipart video file."""

import shutil
import json
from unittest.mock import patch

from flask import g
import pytest

from models import Post
from tests.test_video_upload_backend import build_test_mp4_bytes
from utils.video_service import delete_stored_video_file


def _login(client, user):
    with client.session_transaction() as session:
        session["_user_id"] = str(user.id)
        session["_fresh"] = True
    g.pop("_login_user", None)


def _headers():
    return {
        "X-Requested-With": "XMLHttpRequest",
        "X-File-Upload": "true",
        "X-Upload-Progress": "stream",
    }


def test_real_video_file_reports_receipt_then_creates_own_post(client, user, db, tmp_path):
    video_path = tmp_path / "short.mp4"
    video_path.write_bytes(build_test_mp4_bytes(15))
    _login(client, user)

    def copy_video(source, destination, metadata, extension):
        shutil.copyfile(source, destination)

    with patch("utils.video_service._compress_or_optimize", side_effect=copy_video):
        with video_path.open("rb") as video_file:
            response = client.post(
                "/user_dashboard",
                data={"post_content": "My real file", "media": (video_file, "short.mp4")},
                headers=_headers(),
            )

    lines = response.get_data(as_text=True).splitlines()
    assert response.status_code == 200
    assert lines[:2] == ['{"state":"uploaded"}', '{"state":"processing"}']
    assert '"success":true' in lines[-1]
    post = Post.query.filter_by(content="My real file").one()
    assert post.author_id == user.id
    assert post.video.startswith("/uploads/video/")
    delete_stored_video_file(post.video)


def test_real_invalid_video_file_reports_failure_without_post(client, user, db, tmp_path):
    video_path = tmp_path / "broken.mp4"
    video_path.write_bytes(b"This is a file, but not a video.")
    _login(client, user)

    with video_path.open("rb") as video_file:
        response = client.post(
            "/user_dashboard",
            data={"post_content": "Broken upload", "media": (video_file, "broken.mp4")},
            headers=_headers(),
        )

    lines = response.get_data(as_text=True).splitlines()
    assert response.status_code == 200
    assert lines[:2] == ['{"state":"uploaded"}', '{"state":"processing"}']
    assert '"success":false' in lines[-1]
    assert Post.query.filter_by(content="Broken upload").count() == 0


@pytest.mark.parametrize("stream_response", [False, True])
def test_unexpected_ajax_video_error_is_logged_with_context_and_safe_response(
    client, user, caplog, tmp_path, stream_response
):
    video_path = tmp_path / "short.mp4"
    video_path.write_bytes(build_test_mp4_bytes(15))
    _login(client, user)

    with patch(
        "utils.feed_post_service.create_feed_post",
        side_effect=AttributeError("GreenFileIO internal server path"),
    ):
        with video_path.open("rb") as video_file:
            response = client.post(
                "/user_dashboard",
                data={"post_content": "Retry video", "media": (video_file, "short.mp4")},
                headers={
                    "X-Requested-With": "XMLHttpRequest",
                    "X-File-Upload": "true",
                    **({"X-Upload-Progress": "stream"} if stream_response else {}),
                },
            )
            response_body = response.get_data(as_text=True) if stream_response else None

    if stream_response:
        assert response.status_code == 200
        lines = response_body.splitlines()
        assert lines[:2] == ['{"state":"uploaded"}', '{"state":"processing"}']
        error_response = json.loads(lines[-1])
    else:
        assert response.status_code == 500
        error_response = response.get_json()
    assert error_response["error"] == "We couldn't process your video. Please retry the upload."
    assert b"GreenFileIO" not in response.data
    assert "AJAX post upload failed" in caplog.text
    assert f"user_id={user.id}" in caplog.text
    assert "path=/user_dashboard" in caplog.text
    assert "AttributeError: GreenFileIO internal server path" in caplog.text
