"""Add ad event deduplication and delivery pacing columns.

Revision ID: f6b4d2a8c103
Revises: e4a2b7c9d105
"""
from alembic import op
import sqlalchemy as sa

revision = "f6b4d2a8c103"
down_revision = "e4a2b7c9d105"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("ad_campaigns") as batch:
        batch.add_column(sa.Column("impressions_purchased", sa.Integer(), nullable=True))
    op.create_table(
        "ad_events",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("campaign_id", sa.Integer(), sa.ForeignKey("ad_campaigns.id"), nullable=False),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("event_type", sa.String(length=12), nullable=False),
        sa.Column("placement", sa.String(length=50), nullable=False),
        sa.Column("time_bucket", sa.DateTime(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("campaign_id", "user_id", "event_type", "placement", "time_bucket", name="uq_ad_event_bucket"),
    )
    op.create_index("ix_ad_events_campaign_type_bucket", "ad_events", ["campaign_id", "event_type", "time_bucket"])


def downgrade():
    op.drop_index("ix_ad_events_campaign_type_bucket", table_name="ad_events")
    op.drop_table("ad_events")
    with op.batch_alter_table("ad_campaigns") as batch:
        batch.drop_column("impressions_purchased")
