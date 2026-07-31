"""fiscal periods, chart of accounts, entry corrections

Revision ID: 456fb154c371
Revises: eba38200ee22
Create Date: 2026-07-31 16:58:05.384734

Two departures from what autogenerate produced, both needed to make this run:

* `edit_note` is NOT NULL, and `journal_entries` already has rows. Adding it without a
  server default fails on every existing row, so one is supplied. The ORM defaults the
  column too; the server default exists purely so this migration can run against data.
* The new foreign key is added inside `batch_alter_table`. SQLite cannot ALTER TABLE to
  add a constraint at all — batch mode rebuilds the table there, and is an ordinary ALTER
  on PostgreSQL. The constraint is named rather than left to the dialect, because an
  unnamed constraint cannot be dropped again on the way down.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = '456fb154c371'
down_revision: str | None = 'eba38200ee22'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

FK_EDITED_BY = "fk_journal_entries_edited_by_id_users"


def upgrade() -> None:
    op.create_table(
        'accounts',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('client_ref', sa.String(length=120), nullable=False),
        sa.Column('code', sa.String(length=60), nullable=False),
        sa.Column('name', sa.String(length=300), nullable=False),
        sa.Column(
            'type',
            sa.Enum(
                'ASSET', 'LIABILITY', 'EQUITY', 'REVENUE', 'EXPENSE',
                name='accounttype', native_enum=False, length=20,
            ),
            nullable=False,
        ),
        sa.Column('gifi_code', sa.String(length=10), nullable=False),
        sa.Column('is_active', sa.Boolean(), nullable=False),
        sa.Column('notes', sa.Text(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('client_ref', 'code', name='uq_accounts_client_code'),
    )
    op.create_index(op.f('ix_accounts_client_ref'), 'accounts', ['client_ref'], unique=False)

    op.create_table(
        'fiscal_periods',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('client_ref', sa.String(length=120), nullable=False),
        sa.Column('label', sa.String(length=120), nullable=False),
        sa.Column('start_date', sa.Date(), nullable=False),
        sa.Column('end_date', sa.Date(), nullable=False),
        sa.Column(
            'status',
            sa.Enum('OPEN', 'LOCKED', name='periodstatus', native_enum=False, length=20),
            nullable=False,
        ),
        sa.Column('locked_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('locked_by_id', sa.Integer(), nullable=True),
        sa.Column('lock_note', sa.Text(), nullable=False),
        sa.Column('notes', sa.Text(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['locked_by_id'], ['users.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(
        op.f('ix_fiscal_periods_client_ref'), 'fiscal_periods', ['client_ref'], unique=False
    )
    op.create_index(
        'ix_fiscal_periods_client_start',
        'fiscal_periods',
        ['client_ref', 'start_date'],
        unique=False,
    )

    with op.batch_alter_table('journal_entries') as batch:
        batch.add_column(sa.Column('edited_at', sa.DateTime(timezone=True), nullable=True))
        batch.add_column(sa.Column('edited_by_id', sa.Integer(), nullable=True))
        batch.add_column(
            sa.Column('edit_note', sa.Text(), nullable=False, server_default=sa.text("''"))
        )
        batch.add_column(sa.Column('original_proposal', sa.JSON(), nullable=True))
        batch.create_foreign_key(
            FK_EDITED_BY, 'users', ['edited_by_id'], ['id'], ondelete='SET NULL'
        )


def downgrade() -> None:
    with op.batch_alter_table('journal_entries') as batch:
        batch.drop_constraint(FK_EDITED_BY, type_='foreignkey')
        batch.drop_column('original_proposal')
        batch.drop_column('edit_note')
        batch.drop_column('edited_by_id')
        batch.drop_column('edited_at')

    op.drop_index('ix_fiscal_periods_client_start', table_name='fiscal_periods')
    op.drop_index(op.f('ix_fiscal_periods_client_ref'), table_name='fiscal_periods')
    op.drop_table('fiscal_periods')
    op.drop_index(op.f('ix_accounts_client_ref'), table_name='accounts')
    op.drop_table('accounts')
