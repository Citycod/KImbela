"""Remove the old default 65-year maximum from ad targeting.

Revision ID: c9e7a6b5d4f3
Revises: f6b4d2a8c103
"""
from alembic import op
import sqlalchemy as sa


revision = "c9e7a6b5d4f3"
down_revision = "f6b4d2a8c103"
branch_labels = None
depends_on = None


def upgrade():
    op.execute(
        sa.text(
            "UPDATE ad_campaigns SET target_age_max = NULL "
            "WHERE target_age_max = 65"
        )
    )


def downgrade():
    # NULL remains a valid unrestricted target in both schema versions.
    pass
