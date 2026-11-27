"""agent_runs: keep one row per attempt instead of overwriting the task's run

Revision ID: 0038_agent_run_attempts
Revises: 0037_project_pin_order
Create Date: 2026-11-27
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0038_agent_run_attempts"
down_revision: Union[str, None] = "0037_project_pin_order"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _sqlite() -> bool:
    return op.get_bind().dialect.name == "sqlite"


def upgrade() -> None:
    if _sqlite():
        # SQLite 不能 ALTER TABLE DROP CONSTRAINT；batch 会重建表并把旧行带过去。
        with op.batch_alter_table("agent_runs", recreate="always") as batch:
            batch.add_column(
                sa.Column("attempt_no", sa.Integer(), nullable=False, server_default="1")
            )
            batch.drop_constraint("uq_agent_runs_task_id", type_="unique")
            batch.create_unique_constraint(
                "uq_agent_runs_task_attempt", ["task_id", "attempt_no"]
            )
    else:
        op.add_column(
            "agent_runs",
            sa.Column("attempt_no", sa.Integer(), nullable=False, server_default="1"),
        )
        op.drop_constraint("uq_agent_runs_task_id", "agent_runs", type_="unique")
        op.create_unique_constraint(
            "uq_agent_runs_task_attempt", "agent_runs", ["task_id", "attempt_no"]
        )


def downgrade() -> None:
    if _sqlite():
        with op.batch_alter_table("agent_runs", recreate="always") as batch:
            batch.drop_constraint("uq_agent_runs_task_attempt", type_="unique")
            batch.drop_column("attempt_no")
            batch.create_unique_constraint("uq_agent_runs_task_id", ["task_id"])
    else:
        op.drop_constraint("uq_agent_runs_task_attempt", "agent_runs", type_="unique")
        op.drop_column("agent_runs", "attempt_no")
        op.create_unique_constraint("uq_agent_runs_task_id", "agent_runs", ["task_id"])
