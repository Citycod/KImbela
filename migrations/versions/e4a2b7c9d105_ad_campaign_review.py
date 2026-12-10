"""Add paid ad review metadata.

Revision ID: e4a2b7c9d105
Revises: d8e9f0a1b2c3
"""

from alembic import op
import sqlalchemy as sa


revision = "e4a2b7c9d105"
down_revision = "d8e9f0a1b2c3"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("ad_campaigns") as batch:
        batch.add_column(sa.Column("paid_at", sa.DateTime(), nullable=True))
        batch.add_column(sa.Column("reviewed_at", sa.DateTime(), nullable=True))
        batch.add_column(sa.Column("reviewed_by", sa.Integer(), nullable=True))
        batch.add_column(sa.Column("rejection_reason", sa.Text(), nullable=True))
    op.execute(
        sa.text("UPDATE ad_campaigns SET paid_at = start_date "
                "WHERE payment_status = 'paid' AND start_date IS NOT NULL")
    )


def downgrade():
    with op.batch_alter_table("ad_campaigns") as batch:
        batch.drop_column("rejection_reason")
        batch.drop_column("reviewed_by")
        batch.drop_column("reviewed_at")
        batch.drop_column("paid_at")
