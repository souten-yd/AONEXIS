"""conversation code_team flag (Nexarch toggle kept on the conversation)

Revision ID: d7a3b9e1c4f8
Revises: c9e5a3b7d426
Create Date: 2026-12-20 12:00:00
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "d7a3b9e1c4f8"
down_revision: Union[str, Sequence[str], None] = "c9e5a3b7d426"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # ＋の Nexarch の入切を会話に持つ（端末の localStorage をやめ、別の端末でも同じ）
    with op.batch_alter_table("conversations") as batch:
        batch.add_column(sa.Column("code_team", sa.Boolean(), nullable=False, server_default="0"))


def downgrade() -> None:
    with op.batch_alter_table("conversations") as batch:
        batch.drop_column("code_team")
