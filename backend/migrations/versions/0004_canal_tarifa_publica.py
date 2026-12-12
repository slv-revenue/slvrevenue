"""Site do Google Hotels que vale como tarifa pública do próprio hotel (padrão: Booking.com).

Revision ID: 0004
"""
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Em banco novo a 0001 (create_all) já cria a coluna; "if not exists" evita erro.
    op.execute("alter table hotel add column if not exists canal_tarifa_publica varchar(80) default 'Booking.com'")


def downgrade() -> None:
    op.execute("alter table hotel drop column if exists canal_tarifa_publica")
