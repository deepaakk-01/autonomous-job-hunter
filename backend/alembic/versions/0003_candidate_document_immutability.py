"""Enforce immutable candidate-document records in PostgreSQL.

Revision ID: 0003_doc_immutable
Revises: 0002_candidate_document
Create Date: 2026-12-01
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0003_doc_immutable"
down_revision: Union[str, Sequence[str], None] = "0002_candidate_document"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_TRIGGER_NAME = "trg_candidate_document_immutability"
_FUNCTION_NAME = "guard_candidate_document_immutability"


def _qualified_name(name: str) -> str:
    bind = op.get_bind()
    schema = bind.execute(sa.text("SELECT current_schema()")).scalar_one()
    if schema is None:
        raise RuntimeError("No current PostgreSQL schema is selected")
    preparer = bind.dialect.identifier_preparer
    return f"{preparer.quote(schema)}.{preparer.quote(name)}"


def upgrade() -> None:
    table = _qualified_name("candidate_document")
    function = _qualified_name(_FUNCTION_NAME)

    op.execute(
        f"""
        CREATE FUNCTION {function}()
        RETURNS trigger
        LANGUAGE plpgsql
        AS $function$
        BEGIN
            IF TG_OP = 'DELETE' THEN
                IF OLD.is_immutable THEN
                    RAISE EXCEPTION USING
                        ERRCODE = '23514',
                        MESSAGE = 'immutable candidate documents cannot be deleted';
                END IF;
                RETURN OLD;
            END IF;

            IF OLD.is_immutable THEN
                IF to_jsonb(NEW) IS NOT DISTINCT FROM to_jsonb(OLD) THEN
                    RETURN NEW;
                END IF;

                IF OLD.is_current_master
                   AND NOT NEW.is_current_master
                   AND (to_jsonb(NEW) - 'is_current_master')
                       IS NOT DISTINCT FROM
                       (to_jsonb(OLD) - 'is_current_master') THEN
                    RETURN NEW;
                END IF;

                IF OLD.is_current_master IS NOT DISTINCT FROM NEW.is_current_master
                   AND (to_jsonb(NEW) - 'is_current_master' - 'document_status')
                       IS NOT DISTINCT FROM
                       (to_jsonb(OLD) - 'is_current_master' - 'document_status') THEN
                    RETURN NEW;
                END IF;

                RAISE EXCEPTION USING
                    ERRCODE = '23514',
                    MESSAGE = 'immutable candidate documents cannot be modified';
            END IF;

            RETURN NEW;
        END;
        $function$
        """
    )
    op.execute(
        f"""
        CREATE TRIGGER {_TRIGGER_NAME}
        BEFORE UPDATE OR DELETE ON {table}
        FOR EACH ROW
        EXECUTE FUNCTION {function}()
        """
    )


def downgrade() -> None:
    table = _qualified_name("candidate_document")
    function = _qualified_name(_FUNCTION_NAME)
    op.execute(f"DROP TRIGGER {_TRIGGER_NAME} ON {table}")
    op.execute(f"DROP FUNCTION {function}()")
