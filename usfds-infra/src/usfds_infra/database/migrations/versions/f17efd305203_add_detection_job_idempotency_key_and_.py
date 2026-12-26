"""add detection job idempotency key and policy fingerprint

Revision ID: f17efd305203
Revises: c7a9d4e2b801
Create Date: 2026-12-25 14:18:12.902871

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'f17efd305203'
down_revision: Union[str, Sequence[str], None] = 'c7a9d4e2b801'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _inspect_table(table_name: str) -> tuple[set[str], set[str], set[str]]:
	from alembic import context

	if context.is_offline_mode():
		return set(), set(), set()
	inspector = sa.inspect(op.get_bind())
	if table_name not in inspector.get_table_names():
		return set(), set(), set()
	cols = {c["name"] for c in inspector.get_columns(table_name)}
	indexes = {i["name"] for i in inspector.get_indexes(table_name) if i.get("name")}
	uqs = {u["name"] for u in inspector.get_unique_constraints(table_name) if u.get("name")}
	return cols, indexes, uqs


def upgrade() -> None:
	"""Upgrade schema for DetectionJob idempotency & duplicate guard (ISS-088)."""
	cols, indexes, uqs = _inspect_table("detection_jobs")
	idx_name = "ix_detection_jobs_policy_fingerprint"
	uq_name = "uq_detection_jobs_project_idempotency_key"
	need_cols = ("idempotency_key" not in cols) or ("policy_fingerprint" not in cols)
	need_idx = idx_name not in indexes
	need_uq = uq_name not in uqs
	if not (need_cols or need_idx or need_uq):
		return
	with op.batch_alter_table("detection_jobs", schema=None) as batch_op:
		if "idempotency_key" not in cols:
			batch_op.add_column(sa.Column("idempotency_key", sa.String(length=128), nullable=True))
		if "policy_fingerprint" not in cols:
			batch_op.add_column(sa.Column("policy_fingerprint", sa.String(length=64), nullable=True))
		if need_idx:
			batch_op.create_index(batch_op.f(idx_name), ["policy_fingerprint"], unique=False)
		if need_uq:
			batch_op.create_unique_constraint(uq_name, ["project_id", "idempotency_key"])


def downgrade() -> None:
	"""Downgrade schema."""
	cols, indexes, uqs = _inspect_table("detection_jobs")
	idx_name = "ix_detection_jobs_policy_fingerprint"
	uq_name = "uq_detection_jobs_project_idempotency_key"
	with op.batch_alter_table("detection_jobs", schema=None) as batch_op:
		if uq_name in uqs:
			batch_op.drop_constraint(uq_name, type_="unique")
		if idx_name in indexes:
			batch_op.drop_index(batch_op.f(idx_name))
		if "policy_fingerprint" in cols:
			batch_op.drop_column("policy_fingerprint")
		if "idempotency_key" in cols:
			batch_op.drop_column("idempotency_key")
