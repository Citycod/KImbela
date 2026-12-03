"""add video_uploaded_at to posts

Revision ID: b3c4d5e6f7a8
Revises: 67bc3f94dca5
Create Date: 2026-12-03 00:55:00.000000

"""

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = "b3c4d5e6f7a8"
down_revision = "67bc3f94dca5"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "posts",
        sa.Column("video_uploaded_at", sa.DateTime(), nullable=True),
    )
    op.create_index(
        "idx_posts_video_uploaded_at",
        "posts",
        ["video_uploaded_at"],
        unique=False,
    )


def downgrade():
    op.drop_index("idx_posts_video_uploaded_at", table_name="posts")
    op.drop_column("posts", "video_uploaded_at")
