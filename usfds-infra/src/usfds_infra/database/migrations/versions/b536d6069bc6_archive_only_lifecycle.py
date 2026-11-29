"""archive only lifecycle

Revision ID: b536d6069bc6
Revises: f56bffce222f
Create Date: 2026-11-29 14:09:55.208205

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'b536d6069bc6'
down_revision: Union[str, Sequence[str], None] = 'f56bffce222f'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema with archive lifecycle columns and migrate legacy *:delete RBAC grants."""
    from alembic import context

    offline = context.is_offline_mode()
    inspector = None if offline else sa.inspect(op.get_bind())
    table_names = set() if inspector is None else set(inspector.get_table_names())

    def _existing_cols(table: str) -> set[str]:
        if inspector is None or table not in table_names:
            return set()
        return {c["name"] for c in inspector.get_columns(table)}

    def _existing_indexes(table: str) -> set[str]:
        if inspector is None or table not in table_names:
            return set()
        return {idx["name"] for idx in inspector.get_indexes(table)}

    ds_cols = _existing_cols('datasets')
    ds_idxs = _existing_indexes('datasets')
    with op.batch_alter_table('datasets', schema=None) as batch_op:
        if 'status' not in ds_cols:
            batch_op.add_column(sa.Column('status', sa.String(length=50), server_default='ACTIVE', nullable=False))
        if 'archived_at' not in ds_cols:
            batch_op.add_column(sa.Column('archived_at', sa.DateTime(timezone=True), nullable=True))
        if 'ix_datasets_status' not in ds_idxs:
            batch_op.create_index(batch_op.f('ix_datasets_status'), ['status'], unique=False)

    fset_cols = _existing_cols('feature_sets')
    fset_idxs = _existing_indexes('feature_sets')
    with op.batch_alter_table('feature_sets', schema=None) as batch_op:
        if 'status' not in fset_cols:
            batch_op.add_column(sa.Column('status', sa.String(length=32), server_default='ACTIVE', nullable=False))
        if 'archived_at' not in fset_cols:
            batch_op.add_column(sa.Column('archived_at', sa.DateTime(timezone=True), nullable=True))
        if 'ix_feature_sets_status' not in fset_idxs:
            batch_op.create_index(batch_op.f('ix_feature_sets_status'), ['status'], unique=False)

    feat_cols = _existing_cols('features')
    with op.batch_alter_table('features', schema=None) as batch_op:
        if 'archived_at' not in feat_cols:
            batch_op.add_column(sa.Column('archived_at', sa.DateTime(timezone=True), nullable=True))
        if 'archived_from_status' not in feat_cols:
            batch_op.add_column(sa.Column('archived_from_status', sa.String(length=32), nullable=True))

    mv_cols = _existing_cols('model_versions')
    with op.batch_alter_table('model_versions', schema=None) as batch_op:
        if 'archived_at' not in mv_cols:
            batch_op.add_column(sa.Column('archived_at', sa.DateTime(timezone=True), nullable=True))
        if 'archived_from_status' not in mv_cols:
            batch_op.add_column(sa.Column('archived_from_status', sa.String(length=50), nullable=True))

    model_cols = _existing_cols('models')
    model_idxs = _existing_indexes('models')
    with op.batch_alter_table('models', schema=None) as batch_op:
        if 'status' not in model_cols:
            batch_op.add_column(sa.Column('status', sa.String(length=50), server_default='ACTIVE', nullable=False))
        if 'archived_at' not in model_cols:
            batch_op.add_column(sa.Column('archived_at', sa.DateTime(timezone=True), nullable=True))
        if 'ix_models_status' not in model_idxs:
            batch_op.create_index(batch_op.f('ix_models_status'), ['status'], unique=False)

    proj_cols = _existing_cols('projects')
    with op.batch_alter_table('projects', schema=None) as batch_op:
        if 'archived_at' not in proj_cols:
            batch_op.add_column(sa.Column('archived_at', sa.DateTime(timezone=True), nullable=True))

    rule_cols = _existing_cols('rules')
    with op.batch_alter_table('rules', schema=None) as batch_op:
        if 'archived_at' not in rule_cols:
            batch_op.add_column(sa.Column('archived_at', sa.DateTime(timezone=True), nullable=True))
        if 'archived_from_status' not in rule_cols:
            batch_op.add_column(sa.Column('archived_from_status', sa.String(length=50), nullable=True))

    # Migrate legacy *:delete RBAC permissions -> *:archive if already seeded
    if not offline and 'permissions' in table_names and 'role_permissions' in table_names:
        conn = op.get_bind()
        renames = [
            ('project:delete', 'project:archive', 'Archive or unarchive project'),
            ('dataset:delete', 'dataset:archive', 'Archive or unarchive datasets'),
            ('rule:delete', 'rule:archive', 'Archive or unarchive rules'),
            ('feature:delete', 'feature:archive', 'Archive or unarchive custom features and feature sets'),
        ]
        for old_code, new_code, new_desc in renames:
            old_id = conn.execute(
                sa.text("SELECT permission_id FROM permissions WHERE code = :code"),
                {"code": old_code},
            ).scalar_one_or_none()
            if old_id is None:
                continue
            new_id = conn.execute(
                sa.text("SELECT permission_id FROM permissions WHERE code = :code"),
                {"code": new_code},
            ).scalar_one_or_none()
            if new_id is None:
                conn.execute(
                    sa.text(
                        "UPDATE permissions SET code = :new_code, action = 'archive', description = :desc "
                        "WHERE permission_id = :pid"
                    ),
                    {"new_code": new_code, "desc": new_desc, "pid": old_id},
                )
            else:
                old_grants = conn.execute(
                    sa.text("SELECT role_id, grant_scope FROM role_permissions WHERE permission_id = :pid"),
                    {"pid": old_id},
                ).all()
                for role_id, grant_scope in old_grants:
                    exists = conn.execute(
                        sa.text(
                            "SELECT 1 FROM role_permissions WHERE role_id = :rid AND permission_id = :pid"
                        ),
                        {"rid": role_id, "pid": new_id},
                    ).scalar_one_or_none()
                    if exists is None:
                        conn.execute(
                            sa.text(
                                "INSERT INTO role_permissions (role_id, permission_id, grant_scope) "
                                "VALUES (:rid, :pid, :scope)"
                            ),
                            {"rid": role_id, "pid": new_id, "scope": grant_scope},
                        )
                conn.execute(
                    sa.text("DELETE FROM role_permissions WHERE permission_id = :pid"),
                    {"pid": old_id},
                )
                conn.execute(
                    sa.text("DELETE FROM permissions WHERE permission_id = :pid"),
                    {"pid": old_id},
                )


def downgrade() -> None:
    """Downgrade schema."""
    # ### commands auto generated by Alembic - please adjust! ###
    with op.batch_alter_table('rules', schema=None) as batch_op:
        batch_op.drop_column('archived_from_status')
        batch_op.drop_column('archived_at')

    with op.batch_alter_table('projects', schema=None) as batch_op:
        batch_op.drop_column('archived_at')

    with op.batch_alter_table('models', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_models_status'))
        batch_op.drop_column('archived_at')
        batch_op.drop_column('status')

    with op.batch_alter_table('model_versions', schema=None) as batch_op:
        batch_op.drop_column('archived_from_status')
        batch_op.drop_column('archived_at')

    with op.batch_alter_table('features', schema=None) as batch_op:
        batch_op.drop_column('archived_from_status')
        batch_op.drop_column('archived_at')

    with op.batch_alter_table('feature_sets', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_feature_sets_status'))
        batch_op.drop_column('archived_at')
        batch_op.drop_column('status')

    with op.batch_alter_table('datasets', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_datasets_status'))
        batch_op.drop_column('archived_at')
        batch_op.drop_column('status')

    # ### end Alembic commands ###
