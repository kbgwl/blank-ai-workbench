from datetime import datetime

from sqlalchemy import JSON, DateTime, ForeignKey, Integer, String, UniqueConstraint, func, text
from sqlalchemy.orm import Mapped, mapped_column

from blank_api.db import Base


class AgentRun(Base):
    __tablename__ = "agent_runs"
    # 一条任务保留多次执行的历史：唯一性落在 (task_id, attempt_no)，
    # 同一时刻仍只允许一条 queued/running（由 enqueue_run 在应用层拦）。
    __table_args__ = (
        UniqueConstraint("task_id", "attempt_no", name="uq_agent_runs_task_attempt"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    task_id: Mapped[str] = mapped_column(
        ForeignKey("tasks.id", ondelete="CASCADE"), nullable=False, index=True
    )
    # 第几次执行，从 1 开始；重试/恢复不再覆盖旧行，审计与账单得以保留。
    attempt_no: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default="1"
    )
    status: Mapped[str] = mapped_column(
        String(30), nullable=False, default="queued", server_default="queued", index=True
    )
    worker_id: Mapped[str] = mapped_column(
        String(120), nullable=False, default="", server_default=""
    )
    attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    request_payload: Mapped[dict] = mapped_column(
        JSON, nullable=False, default=dict, server_default=text("('{}')")
    )
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )
