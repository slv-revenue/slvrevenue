"""Preço de um site (ex.: Booking.com) para o compset da cidade e origem do preço no snapshot.

Revision ID: 0005
"""
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Em banco novo a 0001 (create_all) já cria as colunas; "if not exists" evita erro.
    op.execute("alter table city add column if not exists canal_compset varchar(80)")
    op.execute("alter table rate_snapshot add column if not exists origem_preco varchar(20)")


def downgrade() -> None:
    op.execute("alter table rate_snapshot drop column if exists origem_preco")
    op.execute("alter table city drop column if exists canal_compset")
