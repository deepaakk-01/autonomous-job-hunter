"""Use the restricted runtime application-package database functions."""

import json
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session


class StaleApplicationSelection(Exception):
    pass


def persist_package(session: Session, user: UUID, candidate: UUID, master: UUID,
                    posting: dict, package: dict) -> UUID | None:
    return session.scalar(text("""
        SELECT application_package_prepare(:user,:candidate,:master,CAST(:posting AS jsonb),CAST(:package AS jsonb))
    """), dict(user=user, candidate=candidate, master=master, posting=json.dumps(posting), package=json.dumps(package)))


def read_packages(session: Session, user: UUID, candidate: UUID, *,
                  application: UUID | None = None, files: bool = False, offset: int = 0) -> list[dict]:
    return session.scalar(text("SELECT application_package_read(:user,:candidate,:id,:files,:offset)"),
                          dict(user=user, candidate=candidate, id=application, files=files, offset=offset))


def read_versions(session: Session, user: UUID, candidate: UUID, *, collection: str = "current",
                  offset: int = 0, application: UUID | None = None, snapshot: UUID | None = None) -> list[dict]:
    return session.scalar(text("SELECT application_package_versions(:user,:candidate,:id,:snapshot,:collection,:offset)"),
                          dict(user=user, candidate=candidate, id=application, snapshot=snapshot,
                               collection=collection, offset=offset))


def approve_packages(session: Session, user: UUID, candidate: UUID, selection: list[dict]) -> int:
    try:
        return session.scalar(text("SELECT application_package_approve(:user,:candidate,CAST(:items AS jsonb))"),
                              dict(user=user, candidate=candidate, items=json.dumps(selection)))
    except DBAPIError as error:
        if getattr(error.orig, "sqlstate", None) == "P0002":
            raise StaleApplicationSelection from None
        raise


def record_application_availability(session: Session, user: UUID, candidate: UUID, application: UUID,
                                    listing: dict, check: dict) -> dict | None:
    return session.scalar(text("""
        SELECT record_application_availability(:user,:candidate,:application,CAST(:listing AS jsonb),CAST(:check AS jsonb))
    """), dict(user=user, candidate=candidate, application=application,
               listing=json.dumps(listing), check=json.dumps(check)))
