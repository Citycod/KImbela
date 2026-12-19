"""The homepage shows only published, unique testimonials from storage."""

import pytest

from models import Testimonial as HomepageTestimonial


@pytest.fixture(autouse=True)
def clear_testimonials(db):
    db.session.query(HomepageTestimonial).delete()
    db.session.commit()
    yield
    db.session.query(HomepageTestimonial).delete()
    db.session.commit()


def _testimonial_section(html):
    return html.split('<section id="testimonials"', 1)[1].split('<!-- /Testimonials Section -->', 1)[0]


def test_homepage_empty_testimonials_render_without_carousel(client):
    response = client.get("/")
    section = _testimonial_section(response.get_data(as_text=True))

    assert response.status_code == 200
    assert "No testimonials have been published yet." in section
    assert "testimonial-slider" not in section
    assert "Jennifer Williams" not in section


def test_homepage_shows_every_published_unique_testimonial(client, db):
    db.session.add_all([
        HomepageTestimonial(author_name="Member One", quote="First approved quote", is_published=True, sort_order=2),
        HomepageTestimonial(author_name="Member Two", quote="Second approved quote", is_published=True, sort_order=1),
        HomepageTestimonial(author_name="Member Three", quote="Third approved quote", is_published=True, sort_order=3),
        HomepageTestimonial(author_name="Member One", quote="First approved quote", is_published=True, sort_order=4),
        HomepageTestimonial(author_name="Draft Member", quote="Not approved", is_published=False),
    ])
    db.session.commit()

    response = client.get("/")
    section = _testimonial_section(response.get_data(as_text=True))

    assert response.status_code == 200
    assert section.count('class="swiper-slide"') == 3
    assert section.index("Second approved quote") < section.index("First approved quote")
    assert section.index("First approved quote") < section.index("Third approved quote")
    assert "Not approved" not in section
    assert "Previous testimonial" in section
    assert "Next testimonial" in section
    assert '"slidesPerView": 1' in section
    assert '"768"' in section and '"1200"' in section


def test_one_published_testimonial_does_not_show_navigation(client, db):
    db.session.add(HomepageTestimonial(author_name="Only Member", quote="Approved quote", is_published=True))
    db.session.commit()

    section = _testimonial_section(client.get("/").get_data(as_text=True))
    assert section.count('class="swiper-slide"') == 1
    assert "swiper-navigation" not in section
