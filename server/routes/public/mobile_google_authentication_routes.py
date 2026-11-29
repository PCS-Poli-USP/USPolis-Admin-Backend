from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response, status
from google.auth.exceptions import GoogleAuthError
from google.auth.transport import requests as google_requests
from google.oauth2 import id_token

from server.config import CONFIG

from server.deps.google_auth_dep import GoogleIdTokenDep, google_id_token_authenticate
from server.deps.session_dep import SessionDep
from server.models.database.mobile_user_db_model import MobileUser
from server.repositories.mobile_user_repository import MobileUserRepository
from server.models.http.responses.mobile_auth_user_response_models import (
    AuthenticationResponse,
)
from server.logger import logger
from server.repositories.user_repository import UserRepository
from server.routes.public.auth_routes import AuthResponse, start_user_session
from server.services.auth.auth_user_info import AuthUserInfo
from server.services.auth.authentication_client import AuthenticationClient
from server.utils.must_be_int import must_be_int

router = APIRouter(
    prefix="/mobile/authentication",
    tags=["Mobile", "Authenticate"],
    dependencies=[Depends(google_id_token_authenticate)],
)


@router.post("")
async def authenticate_user(
    idInfo: GoogleIdTokenDep, session: SessionDep
) -> AuthenticationResponse:
    """Authenticates user with Google: if it is in our DB return user info"""
    sub = idInfo["sub"]

    mobileUser = MobileUserRepository.get_user_by_sub_or_none(sub=sub, session=session)
    return AuthenticationResponse.from_model_user(modelUser=mobileUser)


@router.post("/new-user")
async def create_new_user(
    idInfo: GoogleIdTokenDep, session: SessionDep
) -> AuthenticationResponse:
    """Validates the token and creates a new user and store its information in the DB (received from the Google API)"""
    newUser = MobileUser(
        sub=idInfo["sub"],  # The unique ID of the user's Google Account
        given_name=idInfo["given_name"],
        family_name=idInfo["family_name"],
        email=idInfo["email"],
        picture_url=idInfo["picture"],
    )

    new_user = MobileUserRepository.create(new_user=newUser, session=session)
    return AuthenticationResponse.from_model_user(new_user)


# The Android app built from the admin frontend (Capacitor) logs in with the
# native Google Sign-In and gets the same `session` cookie as the web. Kept on
# its own router: the router above validates the idToken against the *old*
# mobile app's client id (G_AUTH_CLIENT_ID), while this token is issued for the
# web client id (GOOGLE_AUTH_CLIENT_ID).
login_router = APIRouter(
    prefix="/mobile/authentication",
    tags=["Mobile", "Authenticate"],
)


def _verify_app_id_token(token: str) -> AuthUserInfo:
    try:
        id_info = id_token.verify_oauth2_token(
            token, google_requests.Request(), CONFIG.google_auth_client_id
        )
    except (ValueError, GoogleAuthError) as exc:
        logger.warning("Invalid Google idToken on mobile login: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Token Google inválido"
        ) from exc

    if not id_info.get("email") or not id_info.get("email_verified"):
        raise _institutional_email_required()
    user_info = AuthUserInfo.from_dict(dict(id_info))
    # Same rule as the web login (AuthenticationClient.get_user_info).
    if (
        user_info.domain not in CONFIG.allowed_gmails_domains
        and user_info.email not in CONFIG.allowed_gmails
    ):
        raise _institutional_email_required()
    return user_info


def _institutional_email_required() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="É necessário usar um email institucional para acessar o sistema",
    )


@login_router.post("/login")
def login(
    request: Request,
    response: Response,
    session: SessionDep,
    idToken: Annotated[str | None, Header()] = None,
    serverAuthCode: Annotated[str | None, Header()] = None,
) -> AuthResponse:
    """Native Google Sign-In of the Android app: validates the idToken,
    exchanges the serverAuthCode and sets the `session` cookie."""
    if idToken is None or serverAuthCode is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="idToken e serverAuthCode são obrigatórios",
        )

    user_info = _verify_app_id_token(idToken)
    user = UserRepository.get_from_auth(user_info=user_info, session=session)

    access_token, refresh_token = (
        AuthenticationClient.exchange_server_auth_code_for_tokens(
            server_auth_code=serverAuthCode
        )
    )
    if access_token is None or refresh_token is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Não foi possível obter os tokens do Google",
        )

    # The app runs on https://localhost (Capacitor), cross-site to the API,
    # so the cookie must be SameSite=None or the WebView never sends it back.
    start_user_session(
        user_id=must_be_int(user.id),
        request=request,
        response=response,
        session=session,
        samesite="none",
    )
    session.commit()
    return AuthResponse(access_token=access_token, refresh_token=refresh_token)
