"""Run the inbox classification predicates on metadata only."""

import json

from sqlalchemy import create_engine, select

from omniocr.review.batch import FOCUS_FIELDS, _field_reason, _field_target
from omniocr.storage.models import ReviewItem


def test_business_fields_cross_review_categories_and_exclude_line_items():
    engine = create_engine("sqlite://")
    with engine.begin() as db:
        table = ReviewItem.__tablename__
        db.exec_driver_sql(f"create table {table} (target text, reason_codes text)")
        db.exec_driver_sql(
            f"insert into {table} values (?,?)",
            [
                (name, json.dumps(codes))
                for name, codes in [
                    ("field:amount", ["FIELD_NOT_FOUND"]),
                    ("field:records[12].amount", ["CRITICAL_FIELD_REQUIRES_REVIEW", "FIELD_CONFLICT"]),
                    ("field:records[2].total", ["CNY_WORDS_MISMATCH"]),
                    ("field:records[1].line_items[2].amount", []),
                    ("field:records[x].amount", []),
                    ("field:sign_date", ["FIELD_CONFLICT"]),
                    ("field:party_a", []),
                    ("field:records[1].party_b", []),
                    ("page:1", ["FIELD_CONFLICT"]),
                ]
            ],
        )

        def matching(predicate):
            return set(db.scalars(select(ReviewItem.target).where(predicate)))

        assert matching(_field_target(FOCUS_FIELDS["amount"])) == {
            "field:amount",
            "field:records[12].amount",
            "field:records[2].total",
        }
        assert matching(_field_target(FOCUS_FIELDS["parties"])) == {
            "field:party_a",
            "field:records[1].party_b",
        }
        assert matching(_field_reason("sqlite", {"FIELD_CONFLICT"})) == {
            "field:records[12].amount",
            "field:sign_date",
        }
    engine.dispose()
