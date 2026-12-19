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
            "quote": "The groups make it easy to find conversations that fit my interests. I can join in, share ideas, and keep in touch with people I enjoy talking to.",
            "description": "Community member",
            "image_url": "/static/assets/img/woman2.jpg",
            "is_published": True,
            "sort_order": 2,
            "created_at": created_at,
        },
        {
            "author_name": "Michael Thompson",
            "quote": "I came for the community and stayed for the people. Kimbela gives me a simple way to discover new connections and share what matters to me.",
            "description": "Community member",
            "image_url": "/static/assets/img/man1.jpg",
            "is_published": True,
            "sort_order": 3,
            "created_at": created_at,
        },
    ])


def downgrade():
    op.drop_index("ix_testimonials_published_order", table_name="testimonials")
    op.drop_table("testimonials")
