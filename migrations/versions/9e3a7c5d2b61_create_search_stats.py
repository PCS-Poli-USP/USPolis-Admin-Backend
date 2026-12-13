"""create search stats

Revision ID: 9e3a7c5d2b61
Revises: 5c2e8a7f9d14
Create Date: 2026-11-27 22:00:00.000000

What people choose among the search results, to learn from the history (see
docs/SEARCH.md, "Learning from the history"). All tables are aggregated per
day and hold no personal data:

- searchdocumentdaily: impressions, clicks and expected clicks per document;
- searchclickdaily: clicks per (query, type filter, document);
- searchpositiondaily: impressions and clicks per result position (1-10);
- searchdocumentpopularity: decayed popularity and trend per document,
  recomputed from the history (derived data).

The unique keys are what the recording upserts rely on.

"""

from collections.abc import Sequence

import sqlalchemy as sa
import sqlmodel
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "9e3a7c5d2b61"
down_revision: str | None = "5c2e8a7f9d14"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _doc_key() -> sa.Column:  # type: ignore[type-arg]
    return sa.Column(
        "doc_key", sqlmodel.sql.sqltypes.AutoString(length=100), nullable=False
    )


def upgrade() -> None:
    op.create_table(
        "searchdocumentdaily",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("day", sa.Date(), nullable=False),
        _doc_key(),
        sa.Column("impressions", sa.Integer(), nullable=False),
        sa.Column("clicks", sa.Integer(), nullable=False),
        sa.Column("expected_clicks", sa.Float(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "day", "doc_key", name="uq_searchdocumentdaily_day_doc_key"
        ),
    )
    op.create_table(
        "searchclickdaily",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column(
            "query", sqlmodel.sql.sqltypes.AutoString(length=100), nullable=False
        ),
        sa.Column(
            "types",
            postgresql.ARRAY(sa.String()),
            server_default="{}",
            nullable=False,
        ),
        _doc_key(),
        sa.Column("clicks", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "day",
            "query",
            "types",
            "doc_key",
            name="uq_searchclickdaily_day_query_types_doc_key",
        ),
    )
    op.create_table(
        "searchpositiondaily",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("impressions", sa.Integer(), nullable=False),
        sa.Column("clicks", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "day", "position", name="uq_searchpositiondaily_day_position"
        ),
    )
    op.create_table(
        "searchdocumentpopularity",
        sa.Column("id", sa.Integer(), nullable=False),
        _doc_key(),
        sa.Column("popularity", sa.Float(), nullable=False),
        sa.Column("trend", sa.Float(), nullable=False),
        sa.Column("clicks_recent", sa.Integer(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("doc_key"),
    )


def downgrade() -> None:
    op.drop_table("searchdocumentpopularity")
    op.drop_table("searchpositiondaily")
    op.drop_table("searchclickdaily")
    op.drop_table("searchdocumentdaily")
