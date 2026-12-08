"""Normalize the legacy Alumni marital status to Married.

Revision ID: d8e9f0a1b2c3
Revises: b3c4d5e6f7a8
"""
from alembic import op
import sqlalchemy as sa

revision = "d8e9f0a1b2c3"
down_revision = "b3c4d5e6f7a8"
branch_labels = None
depends_on = None


def upgrade():
    users = sa.table("users", sa.column("marital_status", sa.String()))
    op.execute(users.update().where(sa.func.lower(sa.func.trim(users.c.marital_status)) == "alumni").values(marital_status="Married"))


def downgrade():
    # Cannot distinguish remapped rows from people who selected Married.
    pass
