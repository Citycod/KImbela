"""One birthday notification per recipient and local day, with opt-out.

Revision ID: 8c4e5f6a7b80
Revises: 6b2c3d4e5f70
"""

from alembic import op
import sqlalchemy as sa


revision = "8c4e5f6a7b80"
down_revision = "6b2c3d4e5f70"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("users") as batch:
        batch.add_column(sa.Column(
            "birthday_notifications_enabled", sa.Boolean(), nullable=False,
            server_default=sa.true(),
        ))

    connection = op.get_bind()
    rows = connection.execute(sa.text(
        "SELECT id, user_id, type, entity_type, is_read FROM notifications "
        "WHERE type IN ('birthday_reminder', 'birthday_greeting') "
        "AND entity_type LIKE 'birthday:%' ORDER BY user_id, entity_type, id"
    )).mappings().all()
    kept = {}
    for row in rows:
        key = (row["user_id"], row["entity_type"])
        first = kept.get(key)
        if first is None:
            kept[key] = row
            continue
        connection.execute(sa.text(
            "UPDATE birthday_notifications SET notification_id = :keep "
            "WHERE notification_id = :duplicate"
        ), {"keep": first["id"], "duplicate": row["id"]})
        connection.execute(sa.text("DELETE FROM notifications WHERE id = :id"),
                           {"id": row["id"]})

    op.drop_index("uq_notification_birthday_event", table_name="notifications")
    op.create_index(
        "uq_notification_birthday_event", "notifications",
        ["user_id", "entity_type"], unique=True,
        sqlite_where=sa.text("type IN ('birthday_reminder', 'birthday_greeting')"),
        postgresql_where=sa.text("type IN ('birthday_reminder', 'birthday_greeting')"),
    )


def downgrade():
    op.drop_index("uq_notification_birthday_event", table_name="notifications")
    op.create_index(
        "uq_notification_birthday_event", "notifications",
        ["user_id", "actor_id", "type", "entity_type"], unique=True,
        sqlite_where=sa.text("type IN ('birthday_reminder', 'birthday_greeting')"),
        postgresql_where=sa.text("type IN ('birthday_reminder', 'birthday_greeting')"),
    )
    with op.batch_alter_table("users") as batch:
        batch.drop_column("birthday_notifications_enabled")
