"""add training preprocessing config

Revision ID: 25b0ae96afa9
Revises: 041f9d7ba7b1
Create Date: 2026-12-18 21:35:54.814826

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '25b0ae96afa9'
down_revision: Union[str, Sequence[str], None] = '041f9d7ba7b1'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    from alembic import context

    existing_cols: set[str] = set()
    if not context.is_offline_mode():
        inspector = sa.inspect(op.get_bind())
        if "training_runs" in inspector.get_table_names():
            existing_cols = {c["name"] for c in inspector.get_columns("training_runs")}

    with op.batch_alter_table('training_runs', schema=None) as batch_op:
        if 'preprocessing_config' not in existing_cols:
            batch_op.add_column(sa.Column('preprocessing_config', sa.JSON(), nullable=True))
        if 'selected_features' not in existing_cols:
            batch_op.add_column(sa.Column('selected_features', sa.JSON(), nullable=True))


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table('training_runs', schema=None) as batch_op:
        batch_op.drop_column('selected_features')
        batch_op.drop_column('preprocessing_config')
