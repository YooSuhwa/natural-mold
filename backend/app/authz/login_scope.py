from uuid import UUID

from sqlalchemy import ColumnElement

from app.models.login_session import LoginSession
from app.models.refresh_token import RefreshToken


def login_owned_by(user_id: UUID) -> ColumnElement[bool]:
    return LoginSession.user_id == user_id


def refresh_owned_by(user_id: UUID) -> ColumnElement[bool]:
    return RefreshToken.user_id == user_id
