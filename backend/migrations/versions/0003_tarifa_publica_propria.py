"""Tarifa pública do próprio hotel e fonte da tarifa do channel manager/CSV.

- `hotel.propriedade_mercado_id`: como o hotel aparece no Google Hotels (coletado com o compset).
- `hotel_rate.fonte`: de onde veio cada tarifa (sandbox, csv ou channel manager).

Revision ID: 0003
"""
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Em banco novo a 0001 (create_all) já cria as colunas; "if not exists" evita erro.
    op.execute("alter table hotel add column if not exists propriedade_mercado_id uuid "
               "references competitor_property(id)")
    op.execute("alter table hotel_rate add column if not exists fonte varchar(30) not null default 'desconhecida'")
    # tarifas já gravadas: a fonte é a fonte de demanda atual do hotel
    op.execute("update hotel_rate hr set fonte = h.demand_source from hotel h "
               "where h.id = hr.hotel_id and hr.fonte = 'desconhecida'")


def downgrade() -> None:
    op.execute("alter table hotel_rate drop column if exists fonte")
    op.execute("alter table hotel drop column if exists propriedade_mercado_id")
