"""Link annual birthday reminders to their general notification and push state.

Revision ID: 6b2c3d4e5f70
Revises: 7a1b2c3d4e5f
"""

from alembic import op
import sqlalchemy as sa


revision = "6b2c3d4e5f70"
down_revision = "7a1b2c3d4e5f"
branch_labels = None
depends_on = None


def _dedupe_existing_birthday_rows(connection):
    rows = connection.execute(sa.text(
        "SELECT id, user_id, birthday_user_id, birthday_date, is_seen, "
        "is_wished, wish_message, wished_at FROM birthday_notifications ORDER BY id"
    )).mappings().all()
    kept = {}
    for row in rows:
        key = (row["user_id"], row["birthday_user_id"], row["birthday_date"])
        first = kept.get(key)
        if first is None:
            kept[key] = dict(row)
            continue
        first["is_seen"] = bool(first["is_seen"] or row["is_seen"])
        first["is_wished"] = bool(first["is_wished"] or row["is_wished"])
        first["wish_message"] = first["wish_message"] or row["wish_message"]
        first["wished_at"] = first["wished_at"] or row["wished_at"]
        connection.execute(
            sa.text("DELETE FROM birthday_notifications WHERE id = :id"),
            {"id": row["id"]},
        )
    for first in kept.values():
        connection.execute(sa.text(
            "UPDATE birthday_notifications SET is_seen = :is_seen, "
            "is_wished = :is_wished, wish_message = :wish_message, "
            "wished_at = :wished_at WHERE id = :id"
        ), first)


def _dedupe_existing_general_notifications(connection):
    rows = connection.execute(sa.text(
        "SELECT id, user_id, actor_id, type, entity_type, is_read "
        "FROM notifications WHERE type IN ('birthday_reminder', 'birthday_greeting') "
        "AND entity_type IS NOT NULL ORDER BY id"
    )).mappings().all()
    kept = {}
    for row in rows:
        key = (row["user_id"], row["actor_id"], row["type"], row["entity_type"])
        first = kept.get(key)
        if first is None:
            kept[key] = dict(row)
            continue
        first["is_read"] = bool(first["is_read"] or row["is_read"])
        connection.execute(
            sa.text("DELETE FROM notifications WHERE id = :id"),
            {"id": row["id"]},
        )
    for first in kept.values():
        connection.execute(
            sa.text("UPDATE notifications SET is_read = :is_read WHERE id = :id"),
            first,
        )


def upgrade():
    connection = op.get_bind()
    _dedupe_existing_birthday_rows(connection)
    _dedupe_existing_general_notifications(connection)

    with op.batch_alter_table("birthday_notifications") as batch_op:
        batch_op.add_column(sa.Column("notification_id", sa.Integer()))
        batch_op.add_column(sa.Column("push_sent_at", sa.DateTime()))
        batch_op.create_foreign_key(
            "fk_birthday_notification_general",
            "notifications", ["notification_id"], ["id"],
        )
        batch_op.create_unique_constraint(
            "uq_birthday_notification_recipient_year",
            ["user_id", "birthday_user_id", "birthday_date"],
        )

    op.create_index(
        "uq_notification_birthday_event",
        "notifications",
        ["user_id", "actor_id", "type", "entity_type"],
        unique=True,
        sqlite_where=sa.text("type IN ('birthday_reminder', 'birthday_greeting')"),
        postgresql_where=sa.text("type IN ('birthday_reminder', 'birthday_greeting')"),
    )


def downgrade():
    op.drop_index("uq_notification_birthday_event", table_name="notifications")
    with op.batch_alter_table("birthday_notifications") as batch_op:
        batch_op.drop_constraint(
            "uq_birthday_notification_recipient_year", type_="unique"
        )
        batch_op.drop_constraint("fk_birthday_notification_general", type_="foreignkey")
        batch_op.drop_column("push_sent_at")
        batch_op.drop_column("notification_id")
