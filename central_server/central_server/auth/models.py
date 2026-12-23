from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, Field, model_validator

from .email_address import validate_single_mailbox

# Applies where a password is chosen, never at login: accounts created before
# the minimum existed must still be able to sign in.
PASSWORD_MIN_LENGTH = 8
PASSWORD_MAX_LENGTH = 128


@dataclass
class MobileTokenPayload:
    """Decoded JWT payload for mobile session tokens.

    ``sub`` is the per-install device UUID (client-generated, stable for
    the lifetime of the app install). ``user_id`` is the owning account.
    Refresh tokens are scoped to ``(sub, agent_id)`` so revoking one
    device leaves the user's other devices intact.
    """

    sub: str  # per-install device UUID
    agent_id: str
    user_id: str  # owner user_id
    token_type: str  # "mobile_access"
    exp: int | None  # None = token has no `exp` claim (never expires)
    iat: int


@dataclass
class UserTokenPayload:
    """Decoded JWT payload for user (dashboard) session tokens.

    ``device_id`` is set when the client named its per-install device at
    sign-in; revoking that device then rejects the token. Sessions minted
    without it are not bound to any device and survive a device revoke.

    ``auth_time`` is the epoch second a refreshable session was signed in;
    rotations keep it while ``iat`` moves. ``None`` on non-refreshable
    tokens, whose ``iat`` already is the sign-in time.
    """

    sub: str
    email: str
    role: str  # "admin" | "viewer"
    token_type: str  # "dashboard"
    # None = no `exp` claim (minted under TTL 0); decode_dashboard_token ages
    # it out by `iat` once the TTL is positive.
    exp: int | None
    iat: int
    device_id: str | None = None
    auth_time: int | None = None


class MobileRefreshRequest(BaseModel):
    refresh_token: str


MOBILE_DEVICE_ID_PATTERN = (
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
    r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)
"""Canonical 36-char UUID regex shared between wire schemas that carry a
mobile device id (see ``MobileTokenRequest``, ``PairingClaimRequest``)."""


class MobileTokenRequest(BaseModel):
    """Body for ``POST /api/agents/{agent_id}/token``.

    The mobile client identifies the *device* asking for tokens. The
    ``user_id`` is taken from the dashboard JWT in the Authorization
    header. ``mobile_device_name`` is an auto-generated label like
    ``"Google Pixel 8"`` that the user sees on the "My devices" screen.

    ``mobile_device_id`` is constrained to a canonical 36-char UUID
    string (defence in depth: narrows the attack surface for
    cross-tenant collisions and prevents convenient short literals like
    ``"admin"``).
    """

    mobile_device_id: str = Field(pattern=MOBILE_DEVICE_ID_PATTERN)
    mobile_device_name: str | None = Field(default=None, max_length=255)
    platform: str | None = Field(default=None, max_length=32)


class MobileTokenResponse(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"


class CreateAgentRequest(BaseModel):
    name: str


class CreateAgentResponse(BaseModel):
    """Returned once on creation — includes raw token."""

    agent_id: str
    name: str
    token: str


class AgentSummary(BaseModel):
    """Agent listing response — no token."""

    agent_id: str
    name: str
    online: bool
    created_at: str
    last_seen_at: str | None
    agent_version: str | None = None
    agent_protocol_version: int | None = None
    # Whether the build that last connected uninstalls itself on
    # ``DELETE /api/agents/{id}?uninstall=true``. Only agents of protocol
    # version 8 report it.
    supports_uninstall: bool = False
    # Whether the build that last connected takes secure channel device
    # orders; clients send and queue no order to an agent without it.
    supports_device_orders: bool = False
    # Whether the build that last connected reads approval tickets; an
    # approving phone then gives the new device a ticket and sends no order.
    supports_approval_tickets: bool = False
    # Whether the build that last connected takes the uninstall order of an
    # enrolled phone on the secure channel.
    supports_uninstall_order: bool = False
    # The secure channel mode that the agent last reported, also while it is
    # offline. Only a hint: it selects text and holds back a plaintext try of
    # a device without a pin; it never opens a route.
    strict_mode: bool = False


# Well past any real account; the list is the whole order in one request.
MAX_AGENT_ORDER_ENTRIES = 200

AgentId = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")]


class AgentOrderRequest(BaseModel):
    """The user's whole order of their agents, first to last. IDs the user
    does not own are skipped; owned agents it does not name list after the
    others, newest first."""

    agent_ids: list[AgentId] = Field(max_length=MAX_AGENT_ORDER_ENTRIES)

    @model_validator(mode="after")
    def _reject_duplicates(self) -> "AgentOrderRequest":
        if len(self.agent_ids) != len(set(self.agent_ids)):
            raise ValueError("agent_ids must not contain duplicates")
        return self


class ReregisterAgentResponse(BaseModel):
    """Returned on credential rotation — includes new raw token."""

    agent_id: str
    token: str


class RefreshableSessionRequest(BaseModel):
    """Mixin for the auth endpoints that mint a user session.

    A client that sets ``refreshable`` receives a short-lived access token
    (``exp`` from ``user_session_access_expire_minutes``) plus an opaque
    refresh token redeemable at ``POST /api/auth/refresh``. Defaulting to
    ``False`` keeps the field additive: clients that never send it keep
    receiving the ``dashboard_token_expire_minutes`` token, a hard session
    lifetime (90 days by default) with no way to extend it.

    Opting in is explicit rather than inferred from the ``Origin`` header:
    browsers send ``Origin`` on same-origin POSTs and native clients do not,
    so sniffing it would work today but would silently hand a short-lived,
    refresh-requiring token to any future WebView-based client.

    ``session_transport`` chooses where the refresh token is delivered.
    ``"cookie"`` puts it in an HttpOnly cookie the page cannot read and omits
    it from the body; ``"body"`` (and the legacy ``None``) return it in the
    JSON. Nullable rather than defaulted because openapi-typescript emits a
    property carrying a ``default`` as *non-optional* TypeScript, which would
    make the field required on every existing caller of these five endpoints.

    ``device_id`` is the client's per-install device UUID (the same value it
    sends as ``mobile_device_id`` when minting agent tokens). It binds the
    session to that device, so revoking the device signs the session out.
    """

    refreshable: bool = False
    session_transport: Literal["body", "cookie"] | None = None
    device_id: str | None = Field(default=None, pattern=MOBILE_DEVICE_ID_PATTERN)


AD_CLICK_ID_PATTERN = r"^[A-Za-z0-9_-]{1,200}$"
AdClickKind = Literal["gclid", "wbraid", "gbraid"]


class AdAttribution(BaseModel):
    """Google Ads click attribution the web client copies out of the
    ``mobaide_ads`` cookie when it creates an account.

    The cookie is minted and HMAC-signed by this server (``ads/consent.py``)
    when the visitor accepts the banner on ``mobaide.com``; the client copies
    its fields here verbatim. The signature proves the server minted the
    value, and ``network`` — a keyed fingerprint of the address the Accept
    came from — is what binds the *consent* to this visitor: the hashed-email
    fallback is permitted only when the sign-up arrives from that network,
    while a click id (no personal data) is kept either way. Anything that
    fails verification is ignored at sign-up, never rejected, so a planted
    or stale cookie cannot cost anyone the account. ``click_id`` /
    ``click_id_kind`` are null on a consent-only visit; native clients never
    send the object.
    """

    click_id: str | None = Field(default=None, pattern=AD_CLICK_ID_PATTERN)
    click_id_kind: AdClickKind | None = None
    clicked_at: int | None = Field(default=None, ge=0, le=4_102_444_800)
    network: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]{1,64}$")
    signature: str | None = Field(default=None, max_length=128)

    @model_validator(mode="after")
    def _click_fields_travel_together(self) -> "AdAttribution":
        if (self.click_id is None) != (self.click_id_kind is None):
            raise ValueError("click_id and click_id_kind must be set together")
        return self


class UserRegisterRequest(RefreshableSessionRequest):
    # The only endpoint that stores a caller-chosen address, and every later
    # email goes to the stored value — so this is where a list or header
    # injection has to stop.
    email: Annotated[str, AfterValidator(validate_single_mailbox)]
    password: str = Field(
        ..., min_length=PASSWORD_MIN_LENGTH, max_length=PASSWORD_MAX_LENGTH
    )
    ad_attribution: AdAttribution | None = None


class UserLoginRequest(RefreshableSessionRequest):
    email: str
    password: str


class GoogleAuthRequest(RefreshableSessionRequest):
    id_token: str
    ad_attribution: AdAttribution | None = None


class AppleAuthRequest(RefreshableSessionRequest):
    """Sign in with Apple identity-token exchange.

    ``nonce`` is required (unlike the Google mobile path): the iOS client
    always embeds its generated nonce verbatim in the identity token, so the
    server can bind the token to this request and reject replays.
    """

    id_token: str = Field(..., min_length=1)
    nonce: str = Field(..., min_length=1)
    ad_attribution: AdAttribution | None = None


class UserRefreshRequest(BaseModel):
    """Body for ``POST /api/auth/refresh`` and ``POST /api/auth/logout``.

    Unauthenticated by design — the refresh token *is* the credential, so
    presenting a dead access token alongside it must not matter.

    Optional because a browser session carries the token in an HttpOnly
    cookie instead and posts no body at all. A body token always wins, so a
    native client's request is routed exactly as before.
    """

    refresh_token: str | None = Field(None, min_length=1)


class AuthTokenResponse(BaseModel):
    """Response for register / login / verify-email / google.

    When ``status == "verification_required"`` (returned by /register when the
    server enforces verification), ``access_token`` is ``None`` and the client
    must call /verify-email with the code from the OTP email to obtain the JWT.
    For all other ``status`` values (currently just ``"ok"``) a valid
    ``access_token`` is always present.

    ``scheduled_deletion_at`` (ISO-8601, UTC) is non-null when the account is
    in the soft-delete grace window — clients surface a "cancel scheduled
    deletion" banner so the user can restore the account.

    ``refresh_token`` and ``expires_in`` are non-null only when the request
    asked for a refreshable session (see ``RefreshableSessionRequest``). This
    is also the response of ``POST /api/auth/refresh``, where ``status`` is
    always ``"ok"``.

    ``session_transport`` echoes where the refresh token went, so a client
    can distinguish "refreshable, credential is in your cookie jar" from "not
    refreshable, a 401 is terminal" — both carry a null ``refresh_token`` and
    demand opposite recovery behaviour.
    """

    access_token: str | None = None
    token_type: str = "bearer"
    user_id: str
    email: str
    role: str
    status: str = "ok"
    scheduled_deletion_at: str | None = None
    refresh_token: str | None = None
    expires_in: int | None = None
    session_transport: Literal["body", "cookie"] = "body"


class MeResponse(BaseModel):
    """Response for ``GET /api/auth/me`` — the calling account's profile.

    ``first_paired_at`` (ISO-8601, UTC) is the never-cleared stamp
    ``_complete_pairing`` writes when the account pairs its first agent. The
    mobile apps read it to log their Firebase ``agent_paired`` conversion once
    per account, including when the pairing happened while the app was closed.
    Field names mirror ``AuthTokenResponse``; the row's secrets and ad
    attribution columns are deliberately not exposed.
    """

    user_id: str
    email: str
    role: str
    created_at: str
    scheduled_deletion_at: str | None = None
    first_paired_at: str | None = None


class VerifyEmailRequest(RefreshableSessionRequest):
    email: str
    code: str
    # The password the user typed at registration (or at the login that
    # answered verification_required). When it differs from the stored one,
    # someone else re-registered the address in between, and the code
    # holder's password wins.
    password: str | None = None


class ResendVerificationRequest(BaseModel):
    email: str


class ResendVerificationResponse(BaseModel):
    status: str  # "sent" | "rate_limited"
    cooldown_seconds_remaining: int = 0


class ForgotPasswordRequest(BaseModel):
    email: str


class ForgotPasswordResponse(BaseModel):
    status: str = "ok"


class ResetPasswordRequest(BaseModel):
    email: str
    code: str = Field(..., min_length=6, max_length=6, pattern=r"^\d{6}$")
    new_password: str = Field(
        ..., min_length=PASSWORD_MIN_LENGTH, max_length=PASSWORD_MAX_LENGTH
    )


class ResetPasswordResponse(BaseModel):
    status: str = "ok"


class DeleteAccountRequest(BaseModel):
    """Re-auth proof for ``POST /api/auth/me/delete``.

    The client must supply ONE of:
      * ``method="password"`` with a non-empty ``password`` (password users)
      * ``method="google"`` with a fresh ``id_token`` + the ``nonce`` the
        client used when obtaining it (Google-OAuth users)
      * ``method="apple"`` with a fresh ``id_token`` + ``nonce`` (Sign in
        with Apple users)

    ``mode`` chooses between the soft-delete grace window (``scheduled``,
    default — 14 days, cancellable) and an irreversible cascade purge
    (``immediate``). Omitting ``mode`` preserves the legacy behavior for
    older clients.

    Existing session JWT alone is rejected — re-auth is a hard requirement
    for self-delete (Auth0 / Google Identity guidance).
    """

    method: Literal["password", "google", "apple"]
    # Nullable in the wire schema so older Android builds that omitted the
    # field — and any future JSON caller that explicitly sends ``null`` —
    # still parse cleanly. The validator below normalises ``None`` to
    # ``"scheduled"`` so service code can treat the field as always-present.
    mode: Literal["scheduled", "immediate"] | None = "scheduled"
    password: str | None = None
    id_token: str | None = None
    nonce: str | None = None

    @model_validator(mode="after")
    def _check_proof_shape(self) -> "DeleteAccountRequest":
        if self.mode is None:
            self.mode = "scheduled"
        if self.method == "password":
            if not self.password:
                raise ValueError("password is required when method=password")
        elif self.method in ("google", "apple"):
            if not self.id_token or not self.nonce:
                raise ValueError(
                    f"id_token and nonce are required when method={self.method}"
                )
        return self


class CancelAccountDeletionResponse(BaseModel):
    status: str = "cancelled"
    scheduled_deletion_at: str | None = None
