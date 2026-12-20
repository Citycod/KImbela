"""Add published homepage testimonials.

Revision ID: 7a1b2c3d4e5f
Revises: c9e7a6b5d4f3
"""

from alembic import op
import sqlalchemy as sa
from datetime import datetime, timezone


revision = "7a1b2c3d4e5f"
down_revision = "c9e7a6b5d4f3"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "testimonials",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("author_name", sa.String(length=120), nullable=False),
        sa.Column("quote", sa.Text(), nullable=False),
        sa.Column("description", sa.String(length=120)),
        sa.Column("image_url", sa.String(length=500)),
        sa.Column("is_published", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("sort_order", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.create_index(
        "ix_testimonials_published_order",
        "testimonials",
        ["is_published", "sort_order", "id"],
    )
    testimonials = sa.table(
        "testimonials",
        sa.column("author_name", sa.String()),
        sa.column("quote", sa.Text()),
        sa.column("description", sa.String()),
        sa.column("image_url", sa.String()),
        sa.column("is_published", sa.Boolean()),
        sa.column("sort_order", sa.Integer()),
        sa.column("created_at", sa.DateTime()),
    )
    created_at = datetime.now(timezone.utc).replace(tzinfo=None)
    op.bulk_insert(testimonials, [
        {
            "author_name": "Jennifer Williams",
            "quote": "Kimbela makes connecting feel effortless. I've discovered interesting conversations, new perspectives, and people who make every interaction worthwhile.",
            "description": "Social experience",
            "image_url": "/static/assets/img/woman3.webp",
            "is_published": True,
            "sort_order": 1,
            "created_at": created_at,
        },
        {
            "author_name": "Sarah Johnson",
            "quote": "Kimbela helped me find genuine friendships after my divorce. The platform's focus on values and meaningful connections made all the difference. I've met incredible people who truly understand this stage of life.",
            "description": "Found Lifelong Friends",
            "image_url": "/static/assets/img/woman2.jpg",
            "is_published": True,
            "sort_order": 2,
            "created_at": created_at,
        },
        {
            "author_name": "Michael Thompson",
            "quote": "As a busy professional, I struggled to meet like-minded people. Kimbela's community events and interest groups helped me connect with amazing individuals who share my values and interests.",
            "description": "Professional Network",
            "image_url": "/static/assets/img/man1.jpg",
            "is_published": True,
            "sort_order": 3,
            "created_at": created_at,
        },
    ])


def downgrade():
    op.drop_index("ix_testimonials_published_order", table_name="testimonials")
    op.drop_table("testimonials")
