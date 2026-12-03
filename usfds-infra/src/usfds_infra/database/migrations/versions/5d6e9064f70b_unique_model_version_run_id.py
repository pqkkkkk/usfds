"""unique model version run id

Revision ID: 5d6e9064f70b
Revises: 66548fcb8660
Create Date: 2026-12-01 22:50:29.975881

"""
from typing import Sequence, Union

from alembic import context, op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '5d6e9064f70b'
down_revision: Union[str, Sequence[str], None] = '66548fcb8660'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    if context.is_offline_mode():
        existing_idxs = set()
    else:
        inspector = sa.inspect(op.get_bind())
        existing_idxs = {idx.get('name') for idx in inspector.get_indexes('model_versions') if idx.get('name')}

    if 'uq_model_versions_run_id' not in existing_idxs:
        with op.batch_alter_table('model_versions', schema=None) as batch_op:
            batch_op.create_index(
                'uq_model_versions_run_id',
                ['run_id'],
                unique=True,
                sqlite_where=sa.text('run_id IS NOT NULL'),
                postgresql_where=sa.text('run_id IS NOT NULL'),
            )


def downgrade() -> None:
    """Downgrade schema."""
    if context.is_offline_mode():
        existing_idxs = {'uq_model_versions_run_id'}
    else:
        inspector = sa.inspect(op.get_bind())
        existing_idxs = {idx.get('name') for idx in inspector.get_indexes('model_versions') if idx.get('name')}

    if 'uq_model_versions_run_id' in existing_idxs:
        with op.batch_alter_table('model_versions', schema=None) as batch_op:
            batch_op.drop_index(
                'uq_model_versions_run_id',
                sqlite_where=sa.text('run_id IS NOT NULL'),
                postgresql_where=sa.text('run_id IS NOT NULL'),
            )
