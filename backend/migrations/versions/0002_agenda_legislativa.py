"""Agenda do Congresso (tabela de mercado, sem tenant).

Revision ID: 0002
"""
from alembic import op

from app.models import AgendaLegislativa

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

APP_ROLE = "rm_app"


def upgrade() -> None:
    # Em banco novo a 0001 (create_all) já cria a tabela; checkfirst evita erro.
    AgendaLegislativa.__table__.create(op.get_bind(), checkfirst=True)
    op.execute(f"grant select, insert, update, delete on agenda_legislativa to {APP_ROLE}")
    op.execute(f"grant usage, select on sequence agenda_legislativa_id_seq to {APP_ROLE}")


def downgrade() -> None:
    op.execute("drop table if exists agenda_legislativa")
