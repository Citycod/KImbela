"""Record deduplicated admin and house feed banner events.

Revision ID: a1e7d58c9012
Revises: 9d5f6a7b8c90
"""
from alembic import op
import sqlalchemy as sa

revision = "a1e7d58c9012"
down_revision = "9d5f6a7b8c90"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "feed_promotion_events",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("ad_kind", sa.String(12), nullable=False),
        sa.Column("ad_id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("event_type", sa.String(12), nullable=False),
        sa.Column("time_bucket", sa.DateTime(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("ad_kind", "ad_id", "user_id", "event_type", "time_bucket", name="uq_feed_promotion_event_bucket"),
    )


def downgrade():
    op.drop_table("feed_promotion_events")
