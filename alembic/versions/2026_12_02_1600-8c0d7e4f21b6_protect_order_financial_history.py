"""Validate order amounts and quantities and prevent cascading financial data loss.

Revision ID: 8c0d7e4f21b6
Revises: 2b738343a36f
"""

from alembic import op


revision = "8c0d7e4f21b6"
down_revision = "2b738343a36f"
branch_labels = None
depends_on = None

CHECKS = (
    ("orders", "ck_orders_total_amount_nonnegative", "total_amount >= 0 AND total_amount <> NUMERIC 'NaN'"),
    ("payments", "ck_payments_amount_nonnegative", "amount >= 0 AND amount <> NUMERIC 'NaN'"),
    ("order_items", "ck_order_items_quantity_positive", "quantity > 0"),
    ("order_items", "ck_order_items_price_nonnegative", "price >= 0 AND price <> NUMERIC 'NaN'"),
    ("cart_items", "ck_cart_items_quantity_positive", "quantity > 0"),
)

FOREIGN_KEYS = (
    ("orders", "user_id", "users", "fk_orders_user_id_users"),
    ("order_items", "order_id", "orders", "fk_order_items_order_id_orders"),
    ("payments", "order_id", "orders", "fk_payments_order_id_orders"),
    ("order_payment_jobs", "order_id", "orders", "fk_order_payment_jobs_order_id_orders"),
)


def _replace_delete_action(action: str) -> None:
    for table, column, target, name in FOREIGN_KEYS:
        op.drop_constraint(op.f(name), table, type_="foreignkey")
        op.create_foreign_key(op.f(name), table, target, [column], ["id"], ondelete=action)


def upgrade() -> None:
    # This preflight also runs when the generated offline SQL is applied.
    # Report the invariant without exposing row contents or changing financial data.
    for table, name, condition in CHECKS:
        op.execute(f"""
            DO $$
            BEGIN
                IF EXISTS (SELECT 1 FROM {table} WHERE NOT ({condition})) THEN
                    RAISE EXCEPTION 'Cannot add {name}: existing rows in {table} violate the check'
                        USING ERRCODE = 'check_violation';
                END IF;
            END
            $$
        """)

    for table, name, condition in CHECKS:
        op.create_check_constraint(op.f(name), table, condition)

    _replace_delete_action("RESTRICT")


def downgrade() -> None:
    _replace_delete_action("CASCADE")
    for table, name, _ in reversed(CHECKS):
        op.drop_constraint(op.f(name), table, type_="check")
