"""schedule 1: keep the proposed amount, and format the figures in stored bases

Revision ID: c3b91d5e07a4
Revises: f7ea4803fb77
Create Date: 2026-08-04

Two changes to `schedule_one_items`, both about the worksheet telling the truth about
itself.

`proposed_amount` records what the system worked out, and survives somebody confirming a
different figure. Without it an override is invisible: the amount changes, the basis still
describes the old arithmetic, and a reviewer cannot tell whether the accountant disagreed
with the proposal or the note is simply stale.

The data step reformats figures already written into `basis`. These were stored before the
prose was thousands-separated, so a row could read "claiming 31400.00" beside a column
showing "31,400.00" — the same number written two ways, which reads as two numbers.
Only the presentation of the digits changes; no amount is touched.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = 'c3b91d5e07a4'
down_revision: str | None = 'f7ea4803fb77'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


#: A figure with cents and at least four digits ahead of the point — the ones that want
#: separators. Bounded by non-digits so it cannot bite into a code or a longer number, and
#: it deliberately skips anything already containing a comma.
_BARE = re.compile(r"(?<![\d,.])(\d{4,})\.(\d{2})(?![\d])")


def _separate(text: str) -> str:
    return _BARE.sub(lambda m: f"{int(m.group(1)):,}.{m.group(2)}", text)


def upgrade() -> None:
    with op.batch_alter_table('schedule_one_items') as batch:
        batch.add_column(sa.Column('proposed_amount', sa.Numeric(18, 2), nullable=True))

    items = sa.table(
        'schedule_one_items',
        sa.column('id', sa.Integer),
        sa.column('basis', sa.String),
    )
    connection = op.get_bind()
    for row in connection.execute(sa.select(items.c.id, items.c.basis)).fetchall():
        formatted = _separate(row.basis or "")
        if formatted != (row.basis or ""):
            connection.execute(
                items.update().where(items.c.id == row.id).values(basis=formatted)
            )


def downgrade() -> None:
    # The basis text is left as it is. Reversing a formatting change would mean parsing
    # prose to un-format it, which risks corrupting a note somebody has since edited, and
    # a comma in a working paper harms nothing on the way back down.
    with op.batch_alter_table('schedule_one_items') as batch:
        batch.drop_column('proposed_amount')
