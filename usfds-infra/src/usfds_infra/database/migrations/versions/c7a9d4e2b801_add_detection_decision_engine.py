"""add detection decision engine columns

Revision ID: c7a9d4e2b801
Revises: 25b0ae96afa9
Create Date: 2026-12-23 11:32:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "c7a9d4e2b801"
down_revision: Union[str, Sequence[str], None] = "25b0ae96afa9"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _table_columns(table_name: str) -> set[str]:
	from alembic import context

	if context.is_offline_mode():
		return set()
	inspector = sa.inspect(op.get_bind())
	if table_name not in inspector.get_table_names():
		return set()
	return {c["name"] for c in inspector.get_columns(table_name)}


def upgrade() -> None:
	"""Upgrade schema for Detection Decision Engine (ISS-079)."""
	projects_cols = _table_columns("projects")
	with op.batch_alter_table("projects", schema=None) as batch_op:
		if "default_decision_policy" not in projects_cols:
			batch_op.add_column(sa.Column("default_decision_policy", sa.JSON(), nullable=True))

	jobs_cols = _table_columns("detection_jobs")
	with op.batch_alter_table("detection_jobs", schema=None) as batch_op:
		if "decision_policy" not in jobs_cols:
			batch_op.add_column(sa.Column("decision_policy", sa.JSON(), nullable=True))

	rule_ver_cols = _table_columns("rule_versions")
	with op.batch_alter_table("rule_versions", schema=None) as batch_op:
		if "risk_weight" not in rule_ver_cols:
			batch_op.add_column(
				sa.Column(
					"risk_weight",
					sa.Float(),
					nullable=False,
					server_default=sa.text("25.0"),
				)
			)

	case_cols = _table_columns("fraud_cases")
	if "decision_evidence" not in case_cols:
		op.add_column("fraud_cases", sa.Column("decision_evidence", sa.JSON(), nullable=True))


def downgrade() -> None:
	"""Downgrade schema for Detection Decision Engine (ISS-079)."""
	with op.batch_alter_table("fraud_cases", schema=None) as batch_op:
		batch_op.drop_column("decision_evidence")

	with op.batch_alter_table("rule_versions", schema=None) as batch_op:
		batch_op.drop_column("risk_weight")

	with op.batch_alter_table("detection_jobs", schema=None) as batch_op:
		batch_op.drop_column("decision_policy")

	with op.batch_alter_table("projects", schema=None) as batch_op:
		batch_op.drop_column("default_decision_policy")
