"""device power: whether a D1001 is on USB power, charging, and its system rail in regulation
(LUXTOKENS-144)

WHY
---
The D1001 reads three power inputs (LUXTOKENS-143): USB detect (`on_ac`), the charger's charge
state (`is_charging`) and the system rail's power-good (`vsys_pg`), and sends them with each
telemetry report, as luxwx's D1001 does. Each report keeps them, and the display keeps its latest
known, which its admin page shows with its battery.

Additive: six nullable columns; every stored report and display reads as one that sent none.

ROLLBACK
--------
Downgrade drops the six columns and the readings stored in them; the reports themselves are kept,
and a display that still sends the fields has them ignored.

Revision ID: 015_device_power
Revises: 014_device_crash
"""

import sqlalchemy as sa

from alembic import op

revision = "015_device_power"
down_revision = "014_device_crash"
branch_labels = None
depends_on = None

TABLES = ("device", "device_telemetry")
COLUMNS = ("on_ac", "is_charging", "vsys_pg")


def upgrade() -> None:
    for table in TABLES:
        for column in COLUMNS:
            op.add_column(table, sa.Column(column, sa.Boolean(), nullable=True))


def downgrade() -> None:
    for table in TABLES:
        for column in reversed(COLUMNS):
            op.drop_column(table, column)
