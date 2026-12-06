"""add label feedback loop

Revision ID: 7d903ab3c2fb
Revises: 5d6e9064f70b
Create Date: 2026-12-06 05:31:42.064531

"""
from typing import Sequence, Union

from alembic import context, op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '7d903ab3c2fb'
down_revision: Union[str, Sequence[str], None] = '5d6e9064f70b'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    offline = context.is_offline_mode()
    inspector = None if offline else sa.inspect(op.get_bind())

    if offline or not inspector.has_table('system_configs'):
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
            batch_op.create_index(batch_op.f('ix_system_configs_category'), ['category'], unique=False)
            batch_op.create_index(batch_op.f('ix_system_configs_config_key'), ['config_key'], unique=True)

    if offline or not inspector.has_table('label_feedback_jobs'):
        op.create_table(
            'label_feedback_jobs',
            sa.Column('job_id', sa.String(length=36), nullable=False),
            sa.Column('project_id', sa.String(length=36), nullable=False),
            sa.Column('dataset_id', sa.String(length=36), nullable=False),
            sa.Column('trigger_source', sa.String(length=32), nullable=False),
            sa.Column('status', sa.String(length=32), nullable=False),
            sa.Column('source_watermark', sa.String(length=128), nullable=False),
            sa.Column('planned_artifact_id', sa.String(length=36), nullable=True),
            sa.Column('result_artifact_id', sa.String(length=36), nullable=True),
            sa.Column('label_fingerprint', sa.String(length=128), nullable=True),
            sa.Column('policy_snapshot', sa.JSON(), nullable=True),
            sa.Column('summary', sa.JSON(), nullable=True),
            sa.Column('next_maturity_at', sa.DateTime(timezone=True), nullable=True),
            sa.Column('error_message', sa.Text(), nullable=True),
            sa.Column('created_by', sa.String(length=100), nullable=True),
            sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
            sa.Column('started_at', sa.DateTime(timezone=True), nullable=True),
            sa.Column('completed_at', sa.DateTime(timezone=True), nullable=True),
            sa.Column('duration_seconds', sa.Float(), nullable=True),
            sa.ForeignKeyConstraint(['dataset_id'], ['datasets.dataset_id'], name='fk_feedback_jobs_dataset_id', ondelete='CASCADE'),
            sa.ForeignKeyConstraint(['project_id'], ['projects.project_id'], name='fk_feedback_jobs_project_id', ondelete='CASCADE'),
            sa.ForeignKeyConstraint(['result_artifact_id'], ['dataset_artifacts.artifact_id'], name='fk_feedback_jobs_result_artifact_id', ondelete='SET NULL'),
            sa.PrimaryKeyConstraint('job_id'),
        )
        with op.batch_alter_table('label_feedback_jobs', schema=None) as batch_op:
            batch_op.create_index('ix_label_feedback_jobs_dataset_created', ['dataset_id', 'created_at'], unique=False)
            batch_op.create_index(batch_op.f('ix_label_feedback_jobs_dataset_id'), ['dataset_id'], unique=False)
            batch_op.create_index(batch_op.f('ix_label_feedback_jobs_project_id'), ['project_id'], unique=False)
            batch_op.create_index(batch_op.f('ix_label_feedback_jobs_status'), ['status'], unique=False)
            batch_op.create_index(
                'uq_active_feedback_job_per_dataset',
                ['dataset_id'],
                unique=True,
                sqlite_where=sa.text("status IN ('PENDING', 'RUNNING')"),
                postgresql_where=sa.text("status IN ('PENDING', 'RUNNING')"),
            )

    ds_cols = set() if offline else {c['name'] for c in inspector.get_columns('datasets')}
    ds_idxs = set() if offline else {i.get('name') for i in inspector.get_indexes('datasets') if i.get('name')}
    if (
        offline
        or not {'dataset_purpose', 'training_readiness', 'source_metadata'}.issubset(ds_cols)
        or not {'ix_datasets_dataset_purpose', 'ix_datasets_training_readiness'}.issubset(ds_idxs)
    ):
        with op.batch_alter_table('datasets', schema=None) as batch_op:
            if 'dataset_purpose' not in ds_cols:
                batch_op.add_column(sa.Column('dataset_purpose', sa.String(length=32), server_default='TRAINING', nullable=False))
            if 'training_readiness' not in ds_cols:
                batch_op.add_column(sa.Column('training_readiness', sa.String(length=32), server_default='READY', nullable=False))
            if 'source_metadata' not in ds_cols:
                batch_op.add_column(sa.Column('source_metadata', sa.JSON(), nullable=True))
            if 'ix_datasets_dataset_purpose' not in ds_idxs:
                batch_op.create_index(batch_op.f('ix_datasets_dataset_purpose'), ['dataset_purpose'], unique=False)
            if 'ix_datasets_training_readiness' not in ds_idxs:
                batch_op.create_index(batch_op.f('ix_datasets_training_readiness'), ['training_readiness'], unique=False)


def downgrade() -> None:
    """Downgrade schema."""
    offline = context.is_offline_mode()
    inspector = None if offline else sa.inspect(op.get_bind())

    ds_cols = {'dataset_purpose', 'training_readiness', 'source_metadata'} if offline else {c['name'] for c in inspector.get_columns('datasets')}
    ds_idxs = {'ix_datasets_dataset_purpose', 'ix_datasets_training_readiness'} if offline else {i.get('name') for i in inspector.get_indexes('datasets') if i.get('name')}
    if (
        offline
        or bool(ds_cols & {'dataset_purpose', 'training_readiness', 'source_metadata'})
        or bool(ds_idxs & {'ix_datasets_dataset_purpose', 'ix_datasets_training_readiness'})
    ):
        with op.batch_alter_table('datasets', schema=None) as batch_op:
            if 'ix_datasets_training_readiness' in ds_idxs:
                batch_op.drop_index(batch_op.f('ix_datasets_training_readiness'))
            if 'ix_datasets_dataset_purpose' in ds_idxs:
                batch_op.drop_index(batch_op.f('ix_datasets_dataset_purpose'))
            if 'source_metadata' in ds_cols:
                batch_op.drop_column('source_metadata')
            if 'training_readiness' in ds_cols:
                batch_op.drop_column('training_readiness')
            if 'dataset_purpose' in ds_cols:
                batch_op.drop_column('dataset_purpose')

    if offline or inspector.has_table('label_feedback_jobs'):
        with op.batch_alter_table('label_feedback_jobs', schema=None) as batch_op:
            batch_op.drop_index('uq_active_feedback_job_per_dataset', sqlite_where=sa.text("status IN ('PENDING', 'RUNNING')"), postgresql_where=sa.text("status IN ('PENDING', 'RUNNING')"))
            batch_op.drop_index(batch_op.f('ix_label_feedback_jobs_status'))
            batch_op.drop_index(batch_op.f('ix_label_feedback_jobs_project_id'))
            batch_op.drop_index(batch_op.f('ix_label_feedback_jobs_dataset_id'))
            batch_op.drop_index('ix_label_feedback_jobs_dataset_created')
        op.drop_table('label_feedback_jobs')

    if offline or inspector.has_table('system_configs'):
        with op.batch_alter_table('system_configs', schema=None) as batch_op:
            batch_op.drop_index(batch_op.f('ix_system_configs_config_key'))
            batch_op.drop_index(batch_op.f('ix_system_configs_category'))
        op.drop_table('system_configs')
