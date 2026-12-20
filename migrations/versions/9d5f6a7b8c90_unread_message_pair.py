"""Keep one unread message notification per sender and recipient.

Revision ID: 9d5f6a7b8c90
Revises: 8c4e5f6a7b80
"""

from alembic import op
import sqlalchemy as sa


revision = "9d5f6a7b8c90"
down_revision = "8c4e5f6a7b80"
branch_labels = None
depends_on = None


def upgrade():
    connection = op.get_bind()
    rows = connection.execute(sa.text(
        "SELECT id, user_id, actor_id FROM notifications "
        "WHERE type = 'message' AND is_read = FALSE "
        "ORDER BY user_id, actor_id, created_at DESC, id DESC"
    )).mappings().all()
    seen = set()
    for row in rows:
        pair = (row["user_id"], row["actor_id"])
        if pair in seen:
            connection.execute(sa.text("DELETE FROM notifications WHERE id = :id"),
                               {"id": row["id"]})
        else:
            seen.add(pair)
    op.create_index(
        "uq_notification_unread_message_pair", "notifications",
        ["user_id", "actor_id"], unique=True,
        sqlite_where=sa.text("type = 'message' AND is_read = 0"),
        postgresql_where=sa.text("type = 'message' AND is_read = false"),
    )


def downgrade():
    op.drop_index("uq_notification_unread_message_pair", table_name="notifications")
