"""check constraints on enumerations and counters

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-01 17:20:00

Autogenerate doesn't detect CHECK constraints, so this one is written by hand. SQLite
can't add constraints in place: batch mode recreates each table.
"""
from typing import Sequence, Union

from alembic import op

revision: str = "0003"
down_revision: Union[str, Sequence[str], None] = "0002"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

CHECKS = {
    "scrobbles": [("seq_nonnegative", "seq >= 0")],
    "chart_snapshots": [("kind_valid", "kind IN ('artists', 'albums', 'tracks')")],
    "chart_entries": [("rank_positive", "rank >= 1"),
                      ("scrobbles_nonnegative", "scrobbles IS NULL OR scrobbles >= 0")],
    "listening_reports": [("period_valid", "period IN ('week', 'month', 'year')")],
    "collection_runs": [
        ("status_valid", "status IN ('pending', 'running', 'paused', 'stopped', 'completed', 'failed')"),
        ("mode_valid", "mode IN ('full', 'incremental')"),
        ("pages_nonnegative", "pages_fetched >= 0"),
    ],
    "collection_events": [("level_valid", "level IN ('debug', 'info', 'warning', 'error')")],
}


def upgrade() -> None:
    for table, checks in CHECKS.items():
        with op.batch_alter_table(table) as batch:
            for name, condition in checks:
                batch.create_check_constraint(name, condition)


def downgrade() -> None:
    for table, checks in CHECKS.items():
        with op.batch_alter_table(table) as batch:
            for name, _ in checks:
                batch.drop_constraint(op.f(f"ck_{table}_{name}"), type_="check")   # op.f: already final
