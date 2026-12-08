"""consolidate system_settings and active ingestion run index

Revision ID: 041f9d7ba7b1
Revises: 7d903ab3c2fb
Create Date: 2026-12-06 21:44:35.061756

"""
from typing import Sequence, Union

from alembic import context, op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = '041f9d7ba7b1'
down_revision: Union[str, Sequence[str], None] = '7d903ab3c2fb'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _dialect_name() -> str:
	return context.get_context().dialect.name


def upgrade() -> None:
	"""Consolidate system_configs into system_settings and enforce single active ingestion run per schedule."""
	offline = context.is_offline_mode()
	inspector = None if offline else sa.inspect(op.get_bind())
	dialect = _dialect_name()

	ss_cols = set() if offline or inspector is None else {c['name'] for c in inspector.get_columns('system_settings')}
	need_add_updated_by = offline or ('updated_by' not in ss_cols)
	need_add_created_at = offline or ('created_at' not in ss_cols)

	if offline or need_add_updated_by or need_add_created_at:
		with op.batch_alter_table('system_settings', schema=None) as batch_op:
			if need_add_updated_by:
				batch_op.add_column(sa.Column('updated_by', sa.String(length=100), nullable=True))
			if need_add_created_at:
				batch_op.add_column(sa.Column('created_at', sa.DateTime(timezone=True), nullable=True))
			batch_op.alter_column(
				'category',
				existing_type=sa.String(length=32),
				type_=sa.String(length=64),
				existing_nullable=False,
			)

		if need_add_created_at:
			op.execute("UPDATE system_settings SET created_at = updated_at WHERE created_at IS NULL")
			with op.batch_alter_table('system_settings', schema=None) as batch_op:
				batch_op.alter_column(
					'created_at',
					existing_type=sa.DateTime(timezone=True),
					nullable=False,
				)

	if offline or (inspector is not None and inspector.has_table('system_configs')):
		val_expr = "CAST(sc.config_value AS jsonb)" if dialect == "postgresql" else "sc.config_value"
		op.execute(
			f"""
			INSERT INTO system_settings (
				setting_key, category, value, description, updated_by, updated_by_user_id, created_at, updated_at
			)
			SELECT
				sc.config_key,
				sc.category,
				{val_expr},
				sc.description,
				sc.updated_by,
				NULL,
				COALESCE(sc.created_at, CURRENT_TIMESTAMP),
				COALESCE(sc.updated_at, CURRENT_TIMESTAMP)
			FROM system_configs AS sc
			WHERE NOT EXISTS (
				SELECT 1 FROM system_settings AS ss WHERE ss.setting_key = sc.config_key
			)
			"""
		)
		cfg_indexes = set() if offline or inspector is None else {i['name'] for i in inspector.get_indexes('system_configs')}
		with op.batch_alter_table('system_configs', schema=None) as batch_op:
			if offline or batch_op.f('ix_system_configs_category') in cfg_indexes:
				batch_op.drop_index(batch_op.f('ix_system_configs_category'))
			if offline or batch_op.f('ix_system_configs_config_key') in cfg_indexes:
				batch_op.drop_index(batch_op.f('ix_system_configs_config_key'))
		op.drop_table('system_configs')

	ir_indexes = set() if offline or inspector is None else {i['name'] for i in inspector.get_indexes('ingestion_runs')}
	if offline or 'uq_active_ingestion_run_per_schedule' not in ir_indexes:
		with op.batch_alter_table('ingestion_runs', schema=None) as batch_op:
			batch_op.create_index(
				'uq_active_ingestion_run_per_schedule',
				['schedule_id'],
				unique=True,
				sqlite_where=sa.text("schedule_id IS NOT NULL AND status IN ('PENDING', 'RUNNING')"),
				postgresql_where=sa.text("schedule_id IS NOT NULL AND status IN ('PENDING', 'RUNNING')"),
			)


def downgrade() -> None:
	"""Restore system_configs from system_settings and drop active schedule run partial index."""
	offline = context.is_offline_mode()
	inspector = None if offline else sa.inspect(op.get_bind())
	dialect = _dialect_name()

	ir_indexes = set() if offline or inspector is None else {i['name'] for i in inspector.get_indexes('ingestion_runs')}
	if offline or 'uq_active_ingestion_run_per_schedule' in ir_indexes:
		with op.batch_alter_table('ingestion_runs', schema=None) as batch_op:
			batch_op.drop_index(
				'uq_active_ingestion_run_per_schedule',
				sqlite_where=sa.text("schedule_id IS NOT NULL AND status IN ('PENDING', 'RUNNING')"),
				postgresql_where=sa.text("schedule_id IS NOT NULL AND status IN ('PENDING', 'RUNNING')"),
			)

	if offline or (inspector is not None and not inspector.has_table('system_configs')):
		op.create_table(
			'system_configs',
			sa.Column('config_id', sa.String(length=36), nullable=False),
			sa.Column('config_key', sa.String(length=100), nullable=False),
			sa.Column('category', sa.String(length=50), nullable=False),
			sa.Column('config_value', sa.JSON(), nullable=False),
			sa.Column('description', sa.Text(), nullable=True),
			sa.Column('updated_by', sa.String(length=100), nullable=True),
			sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
			sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
			sa.PrimaryKeyConstraint('config_id'),
		)
		with op.batch_alter_table('system_configs', schema=None) as batch_op:
			batch_op.create_index(batch_op.f('ix_system_configs_config_key'), ['config_key'], unique=True)
			batch_op.create_index(batch_op.f('ix_system_configs_category'), ['category'], unique=False)

		val_expr = "CAST(ss.value AS json)" if dialect == "postgresql" else "ss.value"
		id_expr = "md5(ss.setting_key)" if dialect == "postgresql" else "lower(hex(randomblob(16)))"
		op.execute(
			f"""
			INSERT INTO system_configs (
				config_id, config_key, category, config_value, description, updated_by, created_at, updated_at
			)
			SELECT
				{id_expr},
				ss.setting_key,
				ss.category,
				{val_expr},
				ss.description,
				ss.updated_by,
				COALESCE(ss.created_at, CURRENT_TIMESTAMP),
				COALESCE(ss.updated_at, CURRENT_TIMESTAMP)
			FROM system_settings AS ss
			WHERE ss.category = 'LABEL_FEEDBACK'
			"""
		)
		op.execute("DELETE FROM system_settings WHERE category = 'LABEL_FEEDBACK'")

	ss_cols = set() if offline or inspector is None else {c['name'] for c in inspector.get_columns('system_settings')}
	with op.batch_alter_table('system_settings', schema=None) as batch_op:
		batch_op.alter_column(
			'category',
			existing_type=sa.String(length=64),
			type_=sa.String(length=32),
			existing_nullable=False,
		)
		if offline or 'created_at' in ss_cols:
			batch_op.drop_column('created_at')
		if offline or 'updated_by' in ss_cols:
			batch_op.drop_column('updated_by')
