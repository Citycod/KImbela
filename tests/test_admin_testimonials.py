from pathlib import Path

from models import Testimonial


def _login(client, user):
    with client.session_transaction() as session:
        session["_user_id"] = str(user.id)
        session["_fresh"] = True


def test_original_testimonial_copy_is_preserved_in_seed():
    migration = (Path(__file__).resolve().parents[1] /
                 "migrations/versions/7a1b2c3d4e5f_add_homepage_testimonials.py").read_text(encoding="utf-8")
    assert "Kimbela helped me find genuine friendships after my divorce." in migration
    assert "Found Lifelong Friends" in migration
    assert "As a busy professional, I struggled to meet like-minded people." in migration
    assert "Professional Network" in migration
    assert "The groups make it easy to find conversations" not in migration


def test_super_admin_can_create_edit_publish_and_delete_testimonial(client, user, db):
    user.is_super_admin = True
    db.session.commit()
    _login(client, user)
    created = client.post("/admin/testimonials", data={
        "author_name": "First Member", "quote": "Original words",
        "description": "Member", "image_url": "/static/assets/img/woman2.jpg",
        "sort_order": "2",
    })
    assert created.status_code == 302
    record = Testimonial.query.filter_by(author_name="First Member").one()
    assert record.is_published is False
    assert "Original words" not in client.get("/").get_data(as_text=True)

    updated = client.post(f"/admin/testimonials/{record.id}/edit", data={
        "author_name": "First Member", "quote": "Updated words",
        "description": "Original member", "image_url": "/static/assets/img/woman2.jpg",
        "sort_order": "1", "is_published": "on",
    })
    assert updated.status_code == 302
    assert db.session.get(Testimonial, record.id).is_published is True
    assert "Updated words" in client.get("/").get_data(as_text=True)
    assert "Updated words" in client.get("/admin/testimonials").get_data(as_text=True)

    unpublished = client.post(f"/admin/testimonials/{record.id}/edit", data={
        "author_name": "First Member", "quote": "Updated words",
        "description": "Original member", "image_url": "/static/assets/img/woman2.jpg",
        "sort_order": "1",
    })
    assert unpublished.status_code == 302
    assert db.session.get(Testimonial, record.id).is_published is False
    assert "Updated words" not in client.get("/").get_data(as_text=True)

    deleted = client.post(f"/admin/testimonials/{record.id}/delete")
    assert deleted.status_code == 302
    assert db.session.get(Testimonial, record.id) is None
    assert "Updated words" not in client.get("/").get_data(as_text=True)


def test_regular_member_cannot_manage_testimonials(client, user):
    _login(client, user)
    assert client.get("/admin/testimonials").status_code == 403
    assert client.post("/admin/testimonials", data={
        "author_name": "Blocked", "quote": "Blocked quote",
    }).status_code == 403
