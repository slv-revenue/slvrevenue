"""Esquema inicial + papel da aplicação + Row-Level Security.

Revision ID: 0001
"""
from alembic import op

from app.models import TENANT_NULLABLE_TABLES, TENANT_TABLES, Base

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None

APP_ROLE = "rm_app"

CUR_TENANT = "nullif(current_setting('app.tenant_id', true), '')::uuid"
IS_SUP = "coalesce(current_setting('app.is_supervisor', true), 'off') = 'on'"


def upgrade() -> None:
    bind = op.get_bind()
    Base.metadata.create_all(bind)

    op.execute(f"""
    do $$ begin
      if not exists (select 1 from pg_roles where rolname = '{APP_ROLE}') then
        create role {APP_ROLE} login password '{APP_ROLE}' nosuperuser nobypassrls;
      end if;
    end $$;
    """)
    op.execute(f"grant usage on schema public to {APP_ROLE}")
    op.execute(f"grant select, insert, update, delete on all tables in schema public to {APP_ROLE}")
    op.execute(f"grant usage, select on all sequences in schema public to {APP_ROLE}")

    for t in TENANT_TABLES:
        op.execute(f"alter table {t} enable row level security")
        op.execute(f"alter table {t} force row level security")
        op.execute(f"""
        create policy tenant_isolation on {t}
          using ({IS_SUP} or tenant_id = {CUR_TENANT})
          with check ({IS_SUP} or tenant_id = {CUR_TENANT})
        """)

    for t in TENANT_NULLABLE_TABLES:
        op.execute(f"alter table {t} enable row level security")
        op.execute(f"alter table {t} force row level security")
        # leitura: o próprio tenant, ou registros de mercado (tenant nulo) em knowledge_answer
        leitura_extra = " or tenant_id is null" if t == "knowledge_answer" else ""
        op.execute(f"""
        create policy tenant_read on {t} for select
          using ({IS_SUP} or tenant_id = {CUR_TENANT}{leitura_extra})
        """)
        op.execute(f"""
        create policy tenant_write on {t} for insert
          with check ({IS_SUP} or tenant_id = {CUR_TENANT})
        """)
        op.execute(f"""
        create policy tenant_update on {t} for update
          using ({IS_SUP} or tenant_id = {CUR_TENANT})
          with check ({IS_SUP} or tenant_id = {CUR_TENANT})
        """)
    # audit_log e knowledge_answer são só-acréscimo para a aplicação
    op.execute(f"revoke update, delete on audit_log, knowledge_answer, raw_fetch from {APP_ROLE}")


def downgrade() -> None:
    Base.metadata.drop_all(op.get_bind())
