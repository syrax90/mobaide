"""Authentication service for the Central Server.

Four distinct auth paths:
1. Agent tokens — long-lived, SHA-256 hashed in DB, owned by users
2. Mobile session tokens — JWT with user_id claim, refresh rotation
3. User accounts — email/password (Argon2id) or Google OAuth, DB-backed
4. Dashboard sessions — cookie-based JWT with user_id + role claims
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
import secrets
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any, Mapping

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from fastapi import BackgroundTasks

from ..ads.consent import network_fingerprint, verify_attribution
from ..relay.routing import WS_CLOSE_ADMIN_REVOKED
from .models import (
    AdAttribution,
    DeleteAccountRequest,
    MobileTokenPayload,
    UserTokenPayload,
)

if TYPE_CHECKING:
    from ..config import CentralServerConfig
    from ..db.database import Database
    from ..relay.routing import RoutingTable
    from .email import EmailSenderLike
    from .rate_limit import ResendRateLimiter

logger = logging.getLogger(__name__)

# Thread-safe singleton. Argon2id with OWASP/RFC-9106 parameters for NEW
# hashes (m=64 MiB, t=3, p=1 — argon2-cffi defaults to p=4); existing hashes
# keep verifying because parameters are encoded per-hash, and logins migrate
# them opportunistically via check_needs_rehash.
_ph = PasswordHasher(time_cost=3, memory_cost=65536, parallelism=1)

# Strong references to fire-and-forget email tasks. asyncio's internal task
# set only holds weak refs, so without this the GC can collect a task
# mid-send (see Ruff RUF006 / CPython issue python/cpython#91887).
_background_email_tasks: set[asyncio.Task] = set()

# A clock that steps back a little (an NTP correction, a resumed VM) must not
# turn a token issued a moment ago into "not yet valid".
JWT_CLOCK_LEEWAY_SECONDS = 10


def _ad_attribution_columns(
    attribution: AdAttribution | None, secret: str, client_ip: str | None
) -> dict[str, Any]:
    """Map a sign-up request's attribution onto ``create_user`` (or
    ``take_over_unverified_signup``) kwargs.

    Only a value this server signed is used at all, and only one whose
    network fingerprint matches the sign-up's own address counts as consent
    (the permission to fall back to a hashed email): a value an attacker
    minted from their own client cannot carry a victim's consent. A click id
    holds no personal data and is kept whichever network it arrives from.
    Nothing here ever fails the sign-up itself.
    """
    if attribution is None:
        return {}
    if not verify_attribution(
        secret,
        click_id=attribution.click_id,
        click_id_kind=attribution.click_id_kind,
        clicked_at=attribution.clicked_at,
        network=attribution.network,
        signature=attribution.signature,
    ):
        logger.info("ads.attribution_rejected reason=bad_signature")
        return {}
    consent = attribution.network == network_fingerprint(secret, client_ip)
    if not consent:
        logger.info("ads.attribution_consent_unbound reason=network_mismatch")
        if attribution.click_id is None:
            return {}
    clicked_at = attribution.clicked_at
    return {
        "ad_click_id": attribution.click_id,
        "ad_click_kind": attribution.click_id_kind,
        "ad_click_at": (
            datetime.fromtimestamp(clicked_at, tz=timezone.utc).isoformat()
            if clicked_at is not None
            else None
        ),
        "ads_consent": consent,
        # Lets a later Decline on the landing page withdraw this account's
        # attribution without knowing whose account it is.
        "ad_attribution_sig": attribution.signature,
    }


class VerificationRequiredError(Exception):
    """Raised by ``login_user`` when the account is unverified."""

    def __init__(self, email: str) -> None:
        super().__init__(f"Email verification required for {email}")
        self.email = email


class InvalidVerificationCodeError(Exception):
    """Supplied code did not match the active token."""


class ExpiredVerificationCodeError(Exception):
    """Active token has passed its TTL."""


class VerificationAttemptsExhaustedError(Exception):
    """Too many failed attempts against the current code; resend required."""


class ResendRateLimitedError(Exception):
    """Resend blocked by cooldown or hourly cap."""

    def __init__(self, cooldown_seconds_remaining: int) -> None:
        super().__init__(
            f"Resend blocked for {cooldown_seconds_remaining}s"
        )
        self.cooldown_seconds_remaining = cooldown_seconds_remaining


class LoginRateLimitedError(Exception):
    """Too many wrong passwords for this email or from this IP address."""

    def __init__(self, retry_after_seconds: int) -> None:
        super().__init__(f"Password sign-in blocked for {retry_after_seconds}s")
        self.retry_after_seconds = retry_after_seconds


def retry_after_phrase(seconds: int) -> str:
    """``"1 minute"`` / ``"15 minutes"``: a wait rounded up to whole minutes."""
    minutes = max(1, -(-seconds // 60))
    return "1 minute" if minutes == 1 else f"{minutes} minutes"


class InvalidResetCodeError(Exception):
    """Supplied reset code did not match the active token."""


class ExpiredResetCodeError(Exception):
    """Active reset token has passed its TTL."""


class ResetAttemptsExhaustedError(Exception):
    """Too many failed attempts against the current reset code."""


class NewPasswordSameAsOldError(Exception):
    """New password matches the current password — reset rejected."""


class AccountDeletionAuthError(Exception):
    """Re-auth proof failed for an account-deletion request.

    Distinct from a generic ``ValueError`` so the router can return 403 (proof
    rejected) rather than 400 (malformed) or 401 (no session).
    """


class AccountDeletionForbiddenError(Exception):
    """Account deletion refused for policy reasons (e.g., seed admin)."""


def _nonces_match(id_nonce: object, expected_nonce: str) -> bool:
    """Constant-time compare of an ID token's ``nonce`` claim.

    Encoded first because ``compare_digest`` raises ``TypeError`` — it does not
    return False — when a ``str`` operand holds a non-ASCII character. Callers
    only handle ``ValueError``, so the raw comparison would turn
    attacker-chosen input into a 500.
    """
    if not isinstance(id_nonce, str):
        return False
    try:
        return secrets.compare_digest(
            id_nonce.encode("utf-8"), expected_nonce.encode("utf-8")
        )
    except UnicodeEncodeError:
        # A lone surrogate survives JSON decoding into a `str` but has no
        # UTF-8 encoding. It is simply not the nonce.
        return False


@dataclass
class RegisterResult:
    """Outcome of ``AuthService.register_user``.

    ``status == "ok"`` → ``access_token`` is a valid JWT.
    ``status == "verification_required"`` → ``access_token is None``.
    """

    user_id: str
    email: str
    role: str
    status: str
    access_token: str | None


class AuthService:
    def __init__(
        self,
        config: CentralServerConfig,
        db: Database,
        email_sender: "EmailSenderLike | None" = None,
        resend_limiter: "ResendRateLimiter | None" = None,
        reset_email_limiter: "ResendRateLimiter | None" = None,
        routing: "RoutingTable | None" = None,
        login_email_limiter: "ResendRateLimiter | None" = None,
        login_ip_limiter: "ResendRateLimiter | None" = None,
    ) -> None:
        self._config = config
        self._db = db
        self._email_sender = email_sender
        self._resend_limiter = resend_limiter
        self._reset_email_limiter = reset_email_limiter
        self._login_email_limiter = login_email_limiter
        self._login_ip_limiter = login_ip_limiter
        self._routing = routing
        # Dedicated bounded executor for argon2 only: each hash pins ~64 MiB,
        # so a login stampede on the shared default executor could transiently
        # consume gigabytes. Two workers cap the burst at ~128 MiB and make
        # excess logins queue instead of spawning threads. Workers spawn
        # lazily on first submit. Google ID-token verification deliberately
        # stays on the default executor so it never queues behind argon2.
        self._hash_executor = ThreadPoolExecutor(
            max_workers=2, thread_name_prefix="argon2"
        )
        # Lazily created on first Apple sign-in; caches Apple's JWKS keys
        # for the process lifetime so each login doesn't refetch them.
        self._apple_jwk_client: jwt.PyJWKClient | None = None

    def close(self) -> None:
        """Release the argon2 worker threads. Idempotent."""
        self._hash_executor.shutdown(wait=False, cancel_futures=True)

    async def _hash_password(self, password: str) -> str:
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(self._hash_executor, _ph.hash, password)

    async def _verify_password(self, hash: str, password: str) -> bool:
        loop = asyncio.get_running_loop()
        try:
            return await loop.run_in_executor(
                self._hash_executor, _ph.verify, hash, password
            )
        except VerifyMismatchError:
            return False

    async def _verify_password_throttled(
        self,
        email: str,
        client_ip: str | None,
        password_hash: str | None,
        password: str,
    ) -> bool:
        """Verify ``password``, counting a wrong one against the sign-in throttle.

        Raises ``LoginRateLimitedError`` before any verify while ``email`` or
        ``client_ip`` is out of guesses. Slots are reserved first and refunded
        unless the password is wrong, so a concurrent burst cannot all pass a
        check-then-charge race.
        """
        buckets: list[tuple[ResendRateLimiter, str]] = []
        if self._login_email_limiter is not None:
            buckets.append((self._login_email_limiter, f"email:{email}"))
        if self._login_ip_limiter is not None and client_ip is not None:
            buckets.append((self._login_ip_limiter, f"ip:{client_ip}"))

        reserved: list[tuple[ResendRateLimiter, str]] = []

        async def refund() -> None:
            for limiter, key in reserved:
                await limiter.refund(key)

        for limiter, key in buckets:
            wait = await limiter.try_acquire(key)
            if wait is not None:
                await refund()
                logger.warning(
                    "login.rate_limited bucket=%s ip=%s retry_after=%s",
                    key.split(":", 1)[0], client_ip, wait,
                )
                raise LoginRateLimitedError(wait)
            reserved.append((limiter, key))

        try:
            ok = password_hash is not None and await self._verify_password(
                password_hash, password
            )
        except Exception:
            await refund()
            raise
        if ok:
            await refund()
        return ok

    def _hash_code(self, user_id: str, code: str) -> str:
        """HMAC-SHA256 of ``code`` peppered with the server's JWT secret.

        The pepper defends against DB-only leaks: even an attacker with the
        full email_verification_tokens table cannot brute-force the 6-digit
        code without also compromising the secret.
        """
        return hmac.new(
            self._config.jwt_secret_key.encode(),
            f"{user_id}:{code}".encode(),
            hashlib.sha256,
        ).hexdigest()

    @staticmethod
    def _generate_code() -> str:
        """Generate a cryptographically random 6-digit code."""
        return f"{secrets.randbelow(1_000_000):06d}"

    async def _issue_verification_code(
        self,
        user_id: str,
        email: str,
        background_tasks: BackgroundTasks | None,
        consume_rate_limit_slot: bool = False,
    ) -> None:
        """Create a fresh verification token and schedule the email send.

        When ``consume_rate_limit_slot`` is True the initial email consumes
        a resend-rate-limit slot so that follow-up resends honour the
        per-email cooldown. This is used by a first-time registration;
        resend and signup-takeover callers acquire the slot themselves
        (and may be blocked by it).
        """
        if consume_rate_limit_slot and self._resend_limiter is not None:
            # Bump the counter even on fresh registration; if a previous
            # incomplete flow left state, the next explicit resend enforces
            # the cap.
            await self._resend_limiter.try_acquire(email)
        code = self._generate_code()
        code_hash = self._hash_code(user_id, code)
        ttl_seconds = self._config.email_verification_ttl_minutes * 60
        await self._db.create_verification_token(user_id, code_hash, ttl_seconds)
        if self._email_sender is None:
            logger.warning(
                "email_verification.no_sender_configured user_id=%s — "
                "code was generated but not emailed",
                user_id,
            )
            return
        sender = self._email_sender
        ttl_minutes = self._config.email_verification_ttl_minutes
        if background_tasks is not None:
            background_tasks.add_task(
                sender.send_verification_email, email, code, ttl_minutes
            )
        else:
            # No BackgroundTasks context — fire-and-forget with a strong ref
            # so the GC can't drop the task mid-send.
            task = asyncio.create_task(
                sender.send_verification_email(email, code, ttl_minutes)
            )
            _background_email_tasks.add(task)
            task.add_done_callback(_background_email_tasks.discard)

    async def register_user(
        self,
        email: str,
        password: str,
        background_tasks: BackgroundTasks | None = None,
        *,
        ad_attribution: AdAttribution | None = None,
        client_ip: str | None = None,
    ) -> RegisterResult:
        """Register a new user with email+password.

        When ``email_verification_required`` is True, the returned
        ``RegisterResult`` has ``status="verification_required"`` and
        ``access_token=None``; the client must call ``verify_email`` to
        obtain a JWT. When False (CI bypass), the user is marked verified
        immediately and a JWT is returned.

        An abandoned signup (unverified, password-only, code window over)
        is taken over: the password is replaced and a fresh code is sent,
        with the same response as a first registration.

        Raises ValueError if the email is already registered.
        Raises ResendRateLimitedError if a takeover would exceed the resend
        limits.
        """
        existing = await self._db.get_user_by_email(email)
        if existing is not None:
            if not await self._is_abandoned_signup(existing):
                raise ValueError("Email already registered")
            return await self._reregister_abandoned_signup(
                existing,
                password,
                background_tasks,
                ad_attribution=ad_attribution,
                client_ip=client_ip,
            )

        password_hash = await self._hash_password(password)

        if self._config.email_verification_required:
            user_id = await self._db.create_user(
                email=email,
                password_hash=password_hash,
                role="viewer",
                email_verified=False,
                **_ad_attribution_columns(
                    ad_attribution, self._config.jwt_secret_key, client_ip
                ),
            )
            await self._issue_verification_code(
                user_id,
                email,
                background_tasks,
                consume_rate_limit_slot=True,
            )
            return RegisterResult(
                user_id=user_id,
                email=email,
                role="viewer",
                status="verification_required",
                access_token=None,
            )

        # Bypass path: mark verified and issue a JWT immediately.
        user_id = await self._db.create_user(
            email=email,
            password_hash=password_hash,
            role="viewer",
            email_verified=True,
            **_ad_attribution_columns(
                    ad_attribution, self._config.jwt_secret_key, client_ip
                ),
        )
        token = self._create_user_token(user_id, email, "viewer")
        return RegisterResult(
            user_id=user_id,
            email=email,
            role="viewer",
            status="ok",
            access_token=token,
        )

    async def _is_abandoned_signup(self, user: Mapping[str, Any]) -> bool:
        """Whether ``user`` is an email+password signup nobody finished.

        A live code blocks the takeover: a client that does not send the
        password with the code (see ``verify_email``) would otherwise let
        anyone swap the password just before the address owner types the
        code they were sent, and the owner would verify the stranger's one.
        """
        return (
            self._config.email_verification_required
            and not user.get("email_verified")
            and user.get("google_sub") is None
            and user.get("apple_sub") is None
            and not await self._db.has_live_verification_token(user["id"])
        )

    async def _reregister_abandoned_signup(
        self,
        user: Mapping[str, Any],
        password: str,
        background_tasks: BackgroundTasks | None,
        *,
        ad_attribution: AdAttribution | None,
        client_ip: str | None,
    ) -> RegisterResult:
        if self._resend_limiter is not None:
            wait = await self._resend_limiter.try_acquire(user["email"])
            if wait is not None:
                raise ResendRateLimitedError(wait)
        password_hash = await self._hash_password(password)
        # The first registrant's attribution (and consent) is replaced too:
        # it may have been a squatter's, never the address owner's.
        taken_over = await self._db.take_over_unverified_signup(
            user["id"],
            password_hash,
            **_ad_attribution_columns(
                ad_attribution, self._config.jwt_secret_key, client_ip
            ),
        )
        if not taken_over:
            raise ValueError("Email already registered")
        await self._issue_verification_code(
            user["id"], user["email"], background_tasks
        )
        logger.info("register.reregistered_unverified user_id=%s", user["id"])
        return RegisterResult(
            user_id=user["id"],
            email=user["email"],
            role=user["role"],
            status="verification_required",
            access_token=None,
        )

    async def _drop_unproven_password(
        self, user: Mapping[str, Any], *, linked_by_email: bool = True
    ) -> None:
        """Clear what an unverified account's registrant left behind.

        Nobody proved owning the address when the password and the sign-up
        attribution were set, so they may be a squatter's; keeping them past
        the provider's verification would hand them the account. Runs after
        the provider link (which blocks further takeovers) and before the row
        is marked verified. A row the provider identity itself created
        (``linked_by_email=False``) keeps its attribution: that registrant
        was the identity holder.
        """
        if user.get("email_verified"):
            return
        await self._db.clear_unverified_password(user["id"])
        await self._db.invalidate_verification_tokens_for_user(user["id"])
        if linked_by_email:
            await self._db.clear_user_ad_attribution(user["id"])
        if user.get("password_hash") is not None:
            logger.info("oauth_link.dropped_unverified_password user_id=%s", user["id"])

    async def login_user(
        self, email: str, password: str, client_ip: str | None = None
    ) -> tuple[str, str, str, str | None]:
        """Authenticate a user by email+password.

        Returns (user_id, role, jwt_token, scheduled_deletion_at).
        ``scheduled_deletion_at`` is the ISO timestamp when the account is
        scheduled for soft-delete purge, or ``None`` if not scheduled.
        Raises ValueError if credentials are invalid.
        Raises VerificationRequiredError if the user is unverified.
        Raises LoginRateLimitedError while ``email`` or ``client_ip`` has
        used up its wrong-password allowance.
        """
        user = await self._db.get_user_by_email(email)
        if not await self._verify_password_throttled(
            email,
            client_ip,
            user["password_hash"] if user is not None else None,
            password,
        ):
            raise ValueError("Invalid email or password")
        assert user is not None

        # Opportunistically migrate hashes created with older argon2
        # parameters to the current ones (cheap string parse; the plaintext
        # is only available here). A failed rehash must never fail the login.
        if _ph.check_needs_rehash(user["password_hash"]):
            try:
                await self._db.update_user_password(
                    user["id"], await self._hash_password(password)
                )
            except Exception:
                logger.exception("login.rehash_failed user_id=%s", user["id"])

        if self._config.email_verification_required and not user.get("email_verified"):
            raise VerificationRequiredError(user["email"])

        token = self._create_user_token(user["id"], user["email"], user["role"])
        return (
            user["id"],
            user["role"],
            token,
            user.get("scheduled_deletion_at"),
        )

    async def verify_email(
        self, email: str, code: str, password: str | None = None
    ) -> tuple[str, str, str, str | None]:
        """Consume a verification code and mark the user verified.

        ``password`` is the one the client's user typed to get here. If
        someone re-registered the address since, the stored hash is theirs;
        the code proves address ownership like a password reset does, so the
        typed password is installed with the verification.

        Returns (user_id, role, jwt_token, scheduled_deletion_at) on success.
        ``scheduled_deletion_at`` is rarely non-null on this path (the user
        is registering / just verified email) but threaded for shape parity
        with :func:`login_user`. Raises one of ``InvalidVerificationCodeError``
        / ``ExpiredVerificationCodeError`` / ``VerificationAttemptsExhaustedError``
        on failure.
        """
        user = await self._db.get_user_by_email(email)
        if user is None:
            # Do not disclose whether the email exists — treat as invalid.
            raise InvalidVerificationCodeError()

        # NB: we do NOT short-circuit for already-verified users. Handing out
        # a JWT to any caller who names a verified email would be an auth
        # bypass. A legitimate retry hits the normal consume path; since the
        # token is already consumed (or no active token exists), the CAS
        # naturally fails and we raise InvalidVerificationCodeError.

        code_hash = self._hash_code(user["id"], code)
        outcome = await self._db.consume_verification_token(
            user["id"],
            code_hash,
            self._config.email_verification_max_attempts,
        )
        if outcome == "ok":
            # Always (re)written rather than compared: a takeover may have
            # landed after ``user`` was read. A provider-linked row keeps
            # whatever it has; that identity never chose a password here.
            password_hash = None
            if (
                password is not None
                and user.get("google_sub") is None
                and user.get("apple_sub") is None
            ):
                password_hash = await self._hash_password(password)
            await self._db.mark_user_verified(user["id"], password_hash)
            if self._resend_limiter is not None:
                await self._resend_limiter.reset(email)
            token = self._create_user_token(user["id"], user["email"], user["role"])
            logger.info("email_verification.verified user_id=%s", user["id"])
            return (
                user["id"],
                user["role"],
                token,
                user.get("scheduled_deletion_at"),
            )
        if outcome == "expired":
            raise ExpiredVerificationCodeError()
        if outcome == "exhausted":
            raise VerificationAttemptsExhaustedError()
        raise InvalidVerificationCodeError()

    async def resend_verification(
        self,
        email: str,
        background_tasks: BackgroundTasks | None = None,
    ) -> None:
        """Issue a new verification code (rate-limited).

        Silently no-ops if the account is already verified or does not
        exist — this prevents account-enumeration via the resend endpoint.
        Raises ``ResendRateLimitedError`` when the per-email cooldown or
        hourly cap is hit.
        """
        if self._resend_limiter is not None:
            wait = await self._resend_limiter.try_acquire(email)
            if wait is not None:
                raise ResendRateLimitedError(wait)

        user = await self._db.get_user_by_email(email)
        if user is None or user.get("email_verified"):
            # Silent no-op: the caller already "paid" the rate-limit slot
            # above, which is fine because we still logged it.
            return

        await self._issue_verification_code(user["id"], user["email"], background_tasks)

    async def request_password_reset(
        self,
        email: str,
        background_tasks: BackgroundTasks | None = None,
        *,
        client_ip: str | None = None,
    ) -> None:
        """Issue a password-reset OTP. Enumeration-resistant: always silent success.

        Unknown email / unverified user → no DB write, no email. We deliberately
        do NOT run a dummy Argon2id hash here: this endpoint's happy path is
        HMAC + a single SQL INSERT (microsecond-millisecond range), so an
        Argon2id (~50-100ms) on the unknown branch would INVERT timing parity
        and turn the silent-success contract into a measurable enumeration
        oracle. The residual differential (HMAC + insert vs lookup-only) is
        well inside network jitter. The same dummy-hash anti-pattern is
        intentionally preserved in ``reset_password``, where the happy path
        actually does run Argon2id (verify_old + hash_new).
        """
        user = await self._db.get_user_by_email(email)
        if user is None or not user.get("email_verified"):
            return

        if self._reset_email_limiter is not None:
            wait = await self._reset_email_limiter.try_acquire(email)
            if wait is not None:
                return

        code = self._generate_code()
        code_hash = self._hash_code(user["id"], code)
        ttl_seconds = self._config.password_reset_ttl_minutes * 60
        await self._db.create_password_reset_token(user["id"], code_hash, ttl_seconds)

        if self._email_sender is None:
            logger.warning(
                "password_reset.no_sender_configured user_id=%s — "
                "code was generated but not emailed",
                user["id"],
            )
            return

        sender = self._email_sender
        ttl_minutes = self._config.password_reset_ttl_minutes
        if background_tasks is not None:
            background_tasks.add_task(
                sender.send_password_reset_email,
                user["email"], code, ttl_minutes, client_ip,
            )
        else:
            task = asyncio.create_task(
                sender.send_password_reset_email(
                    user["email"], code, ttl_minutes, client_ip,
                )
            )
            _background_email_tasks.add(task)
            task.add_done_callback(_background_email_tasks.discard)

    async def reset_password(
        self,
        email: str,
        code: str,
        new_password: str,
        background_tasks: BackgroundTasks | None = None,
    ) -> None:
        """Consume the reset OTP, replace the password, and revoke mobile sessions.

        Raises one of ``InvalidResetCodeError`` / ``ExpiredResetCodeError`` /
        ``ResetAttemptsExhaustedError`` on a code failure, or
        ``NewPasswordSameAsOldError`` if the new password matches the current
        one (the code then stays valid). On success, persists the new Argon2id
        hash, logically revokes every active mobile refresh token for agents
        this user owns, clears the per-email rate-limit slot, and schedules a
        "password changed" notification email (best-effort, never raises).
        """
        user = await self._db.get_user_by_email(email)
        if user is None:
            # Timing parity: still pay one Argon2id hash before failing.
            await self._hash_password("timing-parity-dummy")
            raise InvalidResetCodeError()

        # Compared before the code is spent, so the user can submit the same
        # code again with another password. Reported only after the code
        # check: a caller without the code must not learn the answer.
        same_as_old = user["password_hash"] is not None and (
            await self._verify_password(user["password_hash"], new_password)
        )

        code_hash = self._hash_code(user["id"], code)
        outcome = await self._db.consume_password_reset_token(
            user["id"],
            code_hash,
            self._config.password_reset_max_attempts,
            spend=not same_as_old,
        )
        if outcome == "expired":
            raise ExpiredResetCodeError()
        if outcome == "exhausted":
            raise ResetAttemptsExhaustedError()
        if outcome != "ok":
            raise InvalidResetCodeError()

        if same_as_old:
            raise NewPasswordSameAsOldError()

        new_hash = await self._hash_password(new_password)
        # Revoke first, then update the password. If a concurrent refresh
        # request slots in between the two commits, the worst case is that
        # the user still has the OLD password live for a few ms after their
        # sessions die — harmless, because the old password is what they're
        # rotating away from. The reverse order would leave a tiny window
        # where the new password is durable but stolen refresh tokens still
        # work.
        revoked = await self._db.revoke_all_refresh_tokens_for_user(user["id"])
        revoked += await self._db.revoke_all_user_refresh_tokens(user["id"])
        await self._db.update_user_password(user["id"], new_hash)

        if self._reset_email_limiter is not None:
            await self._reset_email_limiter.reset(email)
        # The reset code proved ownership: let the owner sign in now rather
        # than wait out a lockout someone else's guesses caused.
        if self._login_email_limiter is not None:
            await self._login_email_limiter.reset(f"email:{email}")

        if user["role"] == "admin":
            logger.info(
                "password_reset.admin_completed user_id=%s revoked_sessions=%d",
                user["id"], revoked,
            )
        else:
            logger.info(
                "password_reset.completed user_id=%s revoked_sessions=%d",
                user["id"], revoked,
            )

        if self._email_sender is None:
            return

        sender = self._email_sender
        if background_tasks is not None:
            background_tasks.add_task(
                sender.send_password_changed_notification,
                user["email"], revoked,
            )
        else:
            task = asyncio.create_task(
                sender.send_password_changed_notification(user["email"], revoked)
            )
            _background_email_tasks.add(task)
            task.add_done_callback(_background_email_tasks.discard)

    async def _verify_google_id_token(self, token_str: str) -> Mapping[str, Any]:
        """Verify a Google ID token's signature + audience and return idinfo.

        Raises ``ValueError`` if the configured client ID is missing or the
        token does not validate. Callers layer additional claim checks
        (``nonce``, ``iat``, ``sub``) on top via ``_verify_google_token_claims``.
        """
        if not self._config.google_client_id:
            raise ValueError("Google authentication is not configured")

        # Defer import to avoid hard dependency when Google auth is unused
        from google.auth.transport import requests as google_requests
        from google.oauth2 import id_token as google_id_token

        loop = asyncio.get_running_loop()
        try:
            return await loop.run_in_executor(
                None,
                lambda: google_id_token.verify_oauth2_token(
                    token_str,
                    google_requests.Request(),
                    self._config.google_client_id,
                    clock_skew_in_seconds=JWT_CLOCK_LEEWAY_SECONDS,
                ),
            )
        except Exception as exc:
            raise ValueError(f"Invalid Google ID token: {exc}")

    def _verify_google_token_claims(
        self,
        idinfo: Mapping[str, Any],
        *,
        expected_nonce: str | None = None,
        expected_sub: str | None = None,
    ) -> None:
        """Apply re-auth/freshness checks to an already-validated idinfo dict.

        Raises ``ValueError`` with a stable message on any failure. Callers
        translate to their own exception type as needed (the API sign-in path
        lets ``ValueError`` bubble; the delete re-auth path wraps it in
        ``AccountDeletionAuthError``).
        """
        if expected_sub is not None and idinfo.get("sub") != expected_sub:
            raise ValueError("Google identity does not match this account")
        if expected_nonce is not None:
            id_nonce = idinfo.get("nonce")
            if not id_nonce or not _nonces_match(id_nonce, expected_nonce):
                raise ValueError("Nonce mismatch")
            iat = idinfo.get("iat")
            if not isinstance(iat, int):
                raise ValueError("ID token missing iat claim")
            if int(time.time()) - iat > self._GOOGLE_REAUTH_FRESHNESS_SECONDS:
                raise ValueError("Google ID token is too old — re-authenticate")

    async def google_authenticate(
        self,
        token_str: str,
        *,
        expected_nonce: str | None = None,
        ad_attribution: AdAttribution | None = None,
        client_ip: str | None = None,
    ) -> tuple[str, str, str, bool]:
        """Verify a Google ID token and return/create user.

        Returns (user_id, role, jwt_token, is_new_user).
        Raises ValueError if token is invalid or Google client ID not configured.

        When ``expected_nonce`` is non-None, the nonce inside the ID token must
        match and the token must be fresh (``iat`` within
        ``_GOOGLE_REAUTH_FRESHNESS_SECONDS``). Portal flows pass a
        server-generated nonce; mobile Credential Manager sign-in leaves it
        ``None`` (the mobile nonce is verified at re-auth time, not at initial
        login).
        """
        idinfo = await self._verify_google_id_token(token_str)
        self._verify_google_token_claims(idinfo, expected_nonce=expected_nonce)

        google_sub: str = idinfo["sub"]
        email: str = idinfo["email"]
        email_verified: bool = idinfo.get("email_verified", False)

        user = await self._db.get_user_by_google_sub(google_sub)
        if user is not None:
            if email_verified and not user.get("email_verified"):
                # Google vouches for the address → clear any pending OTP flow.
                await self._drop_unproven_password(user, linked_by_email=False)
                await self._db.mark_user_verified(user["id"])
            token = self._create_user_token(user["id"], user["email"], user["role"])
            return user["id"], user["role"], token, False

        # Link an existing email/password account when Google confirms the address.
        if email_verified:
            user = await self._db.get_user_by_email(email)
            if user is not None:
                await self._db.link_google_to_user(user["id"], google_sub)
                await self._drop_unproven_password(user)
                if not user.get("email_verified"):
                    await self._db.mark_user_verified(user["id"])
                token = self._create_user_token(
                    user["id"], user["email"], user["role"]
                )
                return user["id"], user["role"], token, False

        # Guard: email taken by a different account (unverified Google email edge case).
        existing = await self._db.get_user_by_email(email)
        if existing is not None:
            raise ValueError("Email already registered with a different account")

        # New user — trust Google's email_verified claim.
        user_id = await self._db.create_user(
            email=email,
            google_sub=google_sub,
            role="viewer",
            email_verified=email_verified,
            **_ad_attribution_columns(
                    ad_attribution, self._config.jwt_secret_key, client_ip
                ),
        )
        token = self._create_user_token(user_id, email, "viewer")
        return user_id, "viewer", token, True

    _APPLE_ISSUER = "https://appleid.apple.com"
    _APPLE_JWKS_URL = "https://appleid.apple.com/auth/keys"

    def _apple_audiences(self) -> list[str]:
        """Every `aud` an Apple identity token may legitimately carry here.

        The native app and the browser authenticate against the same endpoint
        but are different Apple identifiers: iOS tokens carry the bundle id,
        Sign in with Apple JS tokens carry the Services ID. Both grouped under
        one primary App ID, so the `sub` is the same either way.
        """
        return [
            client_id
            for client_id in (
                self._config.apple_client_id,
                self._config.apple_web_client_id,
            )
            if client_id
        ]

    def _decode_apple_id_token(self, token_str: str) -> dict:
        """Blocking JWKS fetch + signature/aud/iss/exp verification.

        Kept synchronous and free of policy checks so tests can stub it with
        a plain claims dict (the Apple analogue of monkeypatching
        ``google_id_token.verify_oauth2_token``).
        """
        if self._apple_jwk_client is None:
            self._apple_jwk_client = jwt.PyJWKClient(
                self._APPLE_JWKS_URL,
                cache_keys=True,
                # PyJWT defaults to 30 s. A token with an unknown `kid` forces
                # an uncached refetch, and this runs on the shared default
                # executor, so a stalled Apple CDN would hold a worker the
                # Google path also draws from for the whole window.
                timeout=5,
            )
        signing_key = self._apple_jwk_client.get_signing_key_from_jwt(token_str)
        return jwt.decode(
            token_str,
            signing_key.key,
            algorithms=["RS256"],
            # A list makes PyJWT accept a token matching any one entry, which
            # is what lets the native and web identifiers share this endpoint.
            audience=self._apple_audiences(),
            issuer=self._APPLE_ISSUER,
            leeway=JWT_CLOCK_LEEWAY_SECONDS,
        )

    async def _verify_apple_id_token(self, token_str: str) -> Mapping[str, Any]:
        """Verify an Apple identity token's signature + audience.

        Raises ``ValueError`` if Apple auth is unconfigured or the token does
        not validate. Callers layer nonce/freshness/sub checks on top via
        ``_verify_apple_token_claims``.
        """
        if not self._apple_audiences():
            raise ValueError("Apple authentication is not configured")

        # Default executor on purpose (never queues behind argon2); the JWKS
        # fetch inside PyJWKClient is blocking urllib.
        loop = asyncio.get_running_loop()
        try:
            return await loop.run_in_executor(
                None, self._decode_apple_id_token, token_str
            )
        except Exception as exc:
            raise ValueError(f"Invalid Apple ID token: {exc}")

    def _verify_apple_token_claims(
        self,
        idinfo: Mapping[str, Any],
        *,
        expected_nonce: str | None = None,
        expected_sub: str | None = None,
    ) -> None:
        """Apple analogue of ``_verify_google_token_claims``.

        The client embeds its generated nonce verbatim in the identity token
        (same convention as the Google flow), so the comparison is direct —
        no extra hashing. That holds on the browser too: Sign in with Apple JS
        appends the nonce to the authorize URL untouched, and Apple echoes the
        claim back unchanged. Freshness reuses the Google re-auth window.
        """
        if expected_sub is not None and idinfo.get("sub") != expected_sub:
            raise ValueError("Apple identity does not match this account")
        if expected_nonce is not None:
            id_nonce = idinfo.get("nonce")
            if not id_nonce or not _nonces_match(id_nonce, expected_nonce):
                raise ValueError("Nonce mismatch")
            iat = idinfo.get("iat")
            if not isinstance(iat, int):
                raise ValueError("ID token missing iat claim")
            if int(time.time()) - iat > self._GOOGLE_REAUTH_FRESHNESS_SECONDS:
                raise ValueError("Apple ID token is too old — re-authenticate")

    async def apple_authenticate(
        self,
        token_str: str,
        *,
        nonce: str,
        ad_attribution: AdAttribution | None = None,
        client_ip: str | None = None,
    ) -> tuple[str, str, str, bool]:
        """Verify an Apple identity token and return/create the user.

        Returns (user_id, role, jwt_token, is_new_user).
        Raises ValueError if the token is invalid or Apple auth unconfigured.

        Unlike the mobile Google path, ``nonce`` is required: /api/auth/apple
        is new and its only client always sends the nonce it embedded, so the
        binding (plus the ``iat`` freshness rider) is enforced at login too.
        """
        idinfo = await self._verify_apple_id_token(token_str)
        self._verify_apple_token_claims(idinfo, expected_nonce=nonce)

        apple_sub: str = idinfo["sub"]
        # Apple includes `email` only when the user shared it (real or
        # private-relay address — both stored verbatim); `email_verified`
        # arrives as bool or the string "true" depending on the flow.
        email: str | None = idinfo.get("email")
        raw_verified = idinfo.get("email_verified", False)
        email_verified = raw_verified is True or str(raw_verified).lower() == "true"

        user = await self._db.get_user_by_apple_sub(apple_sub)
        if user is not None:
            if email_verified and not user.get("email_verified"):
                await self._drop_unproven_password(user, linked_by_email=False)
                await self._db.mark_user_verified(user["id"])
            token = self._create_user_token(user["id"], user["email"], user["role"])
            return user["id"], user["role"], token, False

        if email is None:
            raise ValueError("Apple did not provide an email for this account")

        # Link an existing email/password account when Apple confirms the address.
        if email_verified:
            user = await self._db.get_user_by_email(email)
            if user is not None:
                # `link_apple_to_user` is an unconditional UPDATE, so without
                # this an account already bound to a different Apple identity
                # would be silently rebound — and since delete re-auth pins
                # `sub` to the stored `apple_sub`, the displaced identity would
                # lose the ability to delete its own account. Reachable only if
                # Apple ever issues two `sub`s for one address, which is what a
                # Services ID registered outside the primary App ID's group
                # does; fail loudly instead of corrupting the binding.
                existing_sub = user.get("apple_sub")
                if existing_sub is not None and existing_sub != apple_sub:
                    raise ValueError(
                        "Email already registered with a different Apple identity"
                    )
                await self._db.link_apple_to_user(user["id"], apple_sub)
                await self._drop_unproven_password(user)
                if not user.get("email_verified"):
                    await self._db.mark_user_verified(user["id"])
                token = self._create_user_token(
                    user["id"], user["email"], user["role"]
                )
                return user["id"], user["role"], token, False

        # Guard: email taken by a different account (unverified Apple email edge case).
        existing = await self._db.get_user_by_email(email)
        if existing is not None:
            raise ValueError("Email already registered with a different account")

        user_id = await self._db.create_user(
            email=email,
            apple_sub=apple_sub,
            role="viewer",
            email_verified=email_verified,
            **_ad_attribution_columns(
                    ad_attribution, self._config.jwt_secret_key, client_ip
                ),
        )
        token = self._create_user_token(user_id, email, "viewer")
        return user_id, "viewer", token, True

    async def seed_admin_user(self) -> None:
        """Seed the admin user from config env vars if no admin exists.

        Called during app startup. Idempotent. If a user with the seed email
        already exists, we leave it untouched — we do not promote an existing
        viewer to admin because viewers may own agents (admins must not).
        """
        if not self._config.admin_seed_email or not self._config.admin_seed_password:
            return

        existing = await self._db.get_user_by_email(self._config.admin_seed_email)
        if existing is not None:
            if existing["role"] != "admin":
                logger.warning(
                    "admin_user.seed_skipped email=%s reason=existing_non_admin_user "
                    "(refusing to promote an existing account to admin)",
                    self._config.admin_seed_email,
                )
            return

        password_hash = await self._hash_password(self._config.admin_seed_password)
        await self._db.create_user(
            email=self._config.admin_seed_email,
            password_hash=password_hash,
            role="admin",
            email_verified=True,
        )
        logger.info(
            "admin_user.seeded email=%s", self._config.admin_seed_email
        )

    async def verify_agent_token(self, agent_id: str, raw_token: str) -> bool:
        return await self._db.verify_agent_token(agent_id, raw_token)

    async def create_mobile_tokens(
        self, mobile_device_id: str, agent_id: str, user_id: str
    ) -> tuple[str, str]:
        """Create access + refresh token pair for a mobile device."""
        access = self._create_jwt(
            sub=mobile_device_id,
            agent_id=agent_id,
            user_id=user_id,
            token_type="mobile_access",
            expire_minutes=self._config.mobile_token_expire_minutes,
        )
        refresh = secrets.token_urlsafe(32)
        await self._db.store_refresh_token(
            raw_token=refresh,
            mobile_device_id=mobile_device_id,
            agent_id=agent_id,
            expire_minutes=self._config.mobile_refresh_expire_minutes,
        )
        return access, refresh

    async def refresh_mobile_tokens(
        self, refresh_token: str
    ) -> tuple[str, str] | None:
        """Exchange a refresh token for a new access+refresh pair.

        Returns None if the refresh token is invalid/expired/revoked, or if
        the device was revoked while this rotation was in flight.
        Looks up the agent owner to include user_id in the new token.
        """
        started = int(time.time())
        result = await self._db.validate_and_consume_refresh(refresh_token)
        if result is None:
            return None
        mobile_device_id, agent_id = result
        agent = await self._db.get_agent(agent_id)
        user_id = agent["owner_user_id"] if agent else ""
        tokens = await self.create_mobile_tokens(mobile_device_id, agent_id, user_id)
        if await self.device_revoked_since(mobile_device_id, started):
            await self._db.revoke_all_refresh_tokens_for_device(mobile_device_id)
            return None
        try:
            await self._db.touch_mobile_device_last_seen(mobile_device_id)
        except Exception:
            # The old token is already spent: a failure here must not keep
            # the new pair from the client.
            logger.warning(
                "mobile_device.last_seen_failed device_id=%s",
                mobile_device_id,
                exc_info=True,
            )
        return tokens

    async def device_revoked_since(self, device_id: str, since: int) -> bool:
        """Whether ``device_id`` was revoked at or after epoch second ``since``.

        A revoke between a rotation's consume and store misses the new row in
        its bulk revoke. A watermark written before the consume is refused
        there; a later one is caught by re-reading it after the store.
        """
        valid_after = await self._db.device_tokens_valid_after(device_id)
        return valid_after is not None and valid_after >= since

    def decode_mobile_token(self, token: str) -> MobileTokenPayload:
        """Decode and validate a mobile access JWT. Raises jwt.InvalidTokenError."""
        payload = jwt.decode(
            token,
            self._config.jwt_secret_key,
            algorithms=[self._config.jwt_algorithm],
            leeway=JWT_CLOCK_LEEWAY_SECONDS,
        )
        if payload.get("type") != "mobile_access":
            raise jwt.InvalidTokenError("Expected mobile_access token")
        if "agent_id" not in payload:
            raise jwt.InvalidTokenError("Missing agent_id claim")
        return MobileTokenPayload(
            sub=payload["sub"],
            agent_id=payload["agent_id"],
            user_id=payload.get("user_id", ""),
            token_type=payload["type"],
            exp=payload.get("exp"),
            iat=payload["iat"],
        )

    def decode_dashboard_token(
        self, token: str, *, ttl_minutes: int | None = None
    ) -> UserTokenPayload:
        """Decode a dashboard JWT. Returns UserTokenPayload. Raises jwt.InvalidTokenError.

        A token without ``exp`` was minted while the TTL was 0. Once the TTL
        is positive it expires that TTL after its ``iat``, the same lifetime
        a token minted now gets; otherwise every session signed in under the
        old default would never end.
        """
        payload = jwt.decode(
            token,
            self._config.jwt_secret_key,
            algorithms=[self._config.jwt_algorithm],
            leeway=JWT_CLOCK_LEEWAY_SECONDS,
        )
        if payload.get("type") != "dashboard":
            raise jwt.InvalidTokenError("Expected dashboard token")
        if ttl_minutes is None:
            ttl_minutes = self._config.dashboard_token_expire_minutes
        if (
            "exp" not in payload
            and ttl_minutes > 0
            and payload["iat"] + ttl_minutes * 60 <= int(time.time())
        ):
            raise jwt.ExpiredSignatureError("Signature has expired")
        return UserTokenPayload(
            sub=payload["sub"],
            email=payload.get("email", payload["sub"]),
            role=payload.get("role", "admin"),
            token_type=payload["type"],
            exp=payload.get("exp"),
            iat=payload["iat"],
            device_id=payload.get("device_id"),
            auth_time=payload.get("auth_time"),
        )

    def _create_user_token(
        self,
        user_id: str,
        email: str,
        role: str,
        device_id: str | None = None,
        expire_minutes: int | None = None,
    ) -> str:
        """Create a dashboard JWT with user identity claims."""
        if expire_minutes is None:
            expire_minutes = self._config.dashboard_token_expire_minutes
        return self._create_jwt(
            sub=user_id,
            token_type="dashboard",
            expire_minutes=expire_minutes,
            user_id=user_id,
            email=email,
            role=role,
            device_id=device_id,
        )

    def issue_admin_dashboard_session(
        self, user_id: str, email: str, role: str
    ) -> str:
        """Re-mint a session token for the admin dashboard's cookie.

        The admin dashboard gets its own, much shorter lifetime
        (``admin_dashboard_token_expire_minutes``) than the token the mobile
        clients hold.
        """
        return self._create_user_token(
            user_id,
            email,
            role,
            expire_minutes=self._config.admin_dashboard_token_expire_minutes,
        )

    def issue_device_session(
        self, user_id: str, email: str, role: str, device_id: str
    ) -> str:
        """Re-mint a non-refreshable session token bound to ``device_id``.

        The same upgrade-after-authentication shape as
        :meth:`issue_refreshable_session`: the auth paths keep their
        signatures and the router swaps the token they returned.
        """
        return self._create_user_token(user_id, email, role, device_id)

    async def issue_refreshable_session(
        self,
        user_id: str,
        email: str,
        role: str,
        device_id: str | None = None,
        auth_time: int | None = None,
    ) -> tuple[str, str, int]:
        """Mint a short-lived access token plus a rotating refresh token.

        Returns ``(access_token, refresh_token, expires_in_seconds)``.

        This is an *upgrade* applied after an auth path has already
        authenticated the user, rather than a parameter threaded through
        ``register_user`` / ``login_user`` / ``verify_email`` /
        ``google_authenticate`` / ``apple_authenticate``. Those five return
        a plain dashboard token whose TTL is governed by
        ``dashboard_token_expire_minutes``, and the admin dashboard has no use
        for a refresh token. Keeping the upgrade separate leaves every one of
        those signatures untouched; the cost is one discarded HMAC signature on
        the refreshable path.

        The token carries the same claims as the non-refreshable one, so
        ``decode_dashboard_token`` and every dependency that consumes it are
        unchanged. Only the ``exp`` claim differs, and PyJWT already
        enforces it whenever present.

        ``auth_time`` is when the session was signed in: now for a sign-in,
        the consumed row's value for a rotation. It rides in the token and
        on the refresh row, so a rotation never passes for a fresh sign-in
        where one is required (``require_mintable_device``).
        """
        if auth_time is None:
            auth_time = int(time.time())
        expire_minutes = self._config.user_session_access_expire_minutes
        access = self._create_jwt(
            sub=user_id,
            token_type="dashboard",
            expire_minutes=expire_minutes,
            user_id=user_id,
            email=email,
            role=role,
            device_id=device_id,
            auth_time=auth_time,
        )
        refresh = secrets.token_urlsafe(32)
        await self._db.store_user_refresh_token(
            raw_token=refresh,
            user_id=user_id,
            expire_minutes=self._config.user_session_refresh_expire_minutes,
            device_id=device_id,
            auth_time=auth_time,
        )
        return access, refresh, expire_minutes * 60

    async def refresh_user_session(
        self, refresh_token: str
    ) -> tuple[dict, str, str, int] | None:
        """Rotate a user-session refresh token.

        Returns ``(user, access_token, refresh_token, expires_in)``, or None
        when the token is unknown, expired, or already consumed. The user row
        is re-read on every rotation so a deleted account cannot keep
        refreshing, and so ``role`` / ``scheduled_deletion_at`` stay current
        for the client without needing a separate profile endpoint. The
        device binding travels with the refresh row, so the rotated session
        stays bound to the same device; a revoke of that device that lands
        mid-rotation retires the replacement and returns None.
        """
        started = int(time.time())
        consumed = await self._db.validate_and_consume_user_refresh(refresh_token)
        if consumed is None:
            return None
        user_id, device_id, auth_time = consumed
        user = await self._db.get_user_by_id(user_id)
        if user is None:
            return None
        access, refresh, expires_in = await self.issue_refreshable_session(
            user["id"], user["email"], user["role"], device_id, auth_time
        )
        if device_id is not None and await self.device_revoked_since(
            device_id, started
        ):
            await self._db.revoke_user_refresh_token(refresh)
            return None
        return user, access, refresh, expires_in

    async def revoke_user_session(self, refresh_token: str) -> bool:
        """Retire one browser session. Idempotent — an unknown token is fine."""
        return await self._db.revoke_user_refresh_token(refresh_token)

    async def revoke_all_user_sessions(self, user_id: str) -> int:
        """Retire every browser session for an account.

        Browser-only today: the mobile clients never opt into ``refreshable``,
        so their long-lived tokens live in a different table and are untouched.
        The moment a native client does opt in, this starts signing phones out
        and the UI copy that says otherwise has to change with it.
        """
        return await self._db.revoke_all_user_refresh_tokens(user_id)

    # Re-auth freshness window for self-delete via Google ID token. Auth0
    # guidance recommends 5 minutes for high-risk actions.
    _GOOGLE_REAUTH_FRESHNESS_SECONDS = 5 * 60

    async def _verify_fresh_credentials(
        self, user: dict, proof: DeleteAccountRequest
    ) -> None:
        """Re-verify a user's identity before destructive action.

        Raises ``AccountDeletionAuthError`` on rejection. The session JWT
        alone is never sufficient — the caller must present either:

          * ``method="password"``: current password, verified via Argon2id.
          * ``method="google"``: a fresh ID token whose signature, audience,
            ``iat`` (≤5 min old), ``nonce`` (matches the client-supplied
            nonce), and ``sub`` (matches the stored ``google_sub``) all
            validate.
          * ``method="apple"``: same checks against the stored ``apple_sub``.
        """
        if proof.method == "password":
            if user["password_hash"] is None:
                raise AccountDeletionAuthError(
                    "This account does not use a password — re-authenticate "
                    "with Google instead."
                )
            assert proof.password is not None
            # Email bucket only: the caller already holds a session, and a
            # stolen one must not turn this into an unthrottled oracle.
            try:
                ok = await self._verify_password_throttled(
                    user["email"], None, user["password_hash"], proof.password
                )
            except LoginRateLimitedError as exc:
                raise AccountDeletionAuthError(
                    "Too many incorrect passwords. Try again in "
                    f"{retry_after_phrase(exc.retry_after_seconds)}."
                ) from exc
            if not ok:
                raise AccountDeletionAuthError("Incorrect password")
            return

        if proof.method == "google":
            assert proof.id_token is not None
            assert proof.nonce is not None
            stored_sub = user.get("google_sub")
            if stored_sub is None:
                raise AccountDeletionAuthError(
                    "This account is not linked to a Google identity"
                )
            try:
                idinfo = await self._verify_google_id_token(proof.id_token)
                self._verify_google_token_claims(
                    idinfo,
                    expected_nonce=proof.nonce,
                    expected_sub=stored_sub,
                )
            except ValueError as exc:
                raise AccountDeletionAuthError(str(exc)) from exc
            return

        if proof.method == "apple":
            assert proof.id_token is not None
            assert proof.nonce is not None
            stored_sub = user.get("apple_sub")
            if stored_sub is None:
                raise AccountDeletionAuthError(
                    "This account is not linked to an Apple identity"
                )
            try:
                idinfo = await self._verify_apple_id_token(proof.id_token)
                self._verify_apple_token_claims(
                    idinfo,
                    expected_nonce=proof.nonce,
                    expected_sub=stored_sub,
                )
            except ValueError as exc:
                raise AccountDeletionAuthError(str(exc)) from exc
            return

        raise AccountDeletionAuthError(f"Unknown re-auth method: {proof.method}")

    async def request_account_deletion(
        self,
        user_payload: UserTokenPayload,
        *,
        source: str,
        proof: DeleteAccountRequest,
        background_tasks: BackgroundTasks | None = None,
    ) -> str | None:
        """Process a user-initiated account deletion.

        ``proof.mode`` controls behavior:

        * ``"scheduled"`` (default): soft-delete with a 14-day grace window.
          Returns the ISO ``scheduled_deletion_at`` timestamp.
        * ``"immediate"``: cascade-purge the user immediately. No grace, no
          cancel token. Returns ``None``.

        Scheduled-path order (mirrors admin ``DELETE /dashboard/users/{user_id}``
        for the teardown sequence, but adds the soft-delete state + audit row
        before the WS close — so a racing reconnect sees the schedule and
        surfaces the cancel UI):

          1. Reject the seed-admin.
          2. Verify fresh credential proof.
          3. Set ``users.scheduled_deletion_at`` + ``deletion_requested_at``.
          4. Write a ``deletion_audit`` row in ``pending`` state.
          5. Revoke every active mobile refresh token for the user and clear
             every device push token: an owned agent can still reconnect during
             the grace window, and the device it would push to may be offline
             or signed out. Re-registration is deliberately not gated.
          6. Close the user's WS connections + each owned-agent's WS with
             ``4010``. The routing table snapshot is taken before any DB
             row that invalidates the lookup keys.
          7. Issue a single-use cancel-deletion token + send the confirmation
             email (best-effort; failure does not undo the schedule).

        Immediate-path order (no grace, no cancel token):

          1-2. Same seed-admin + credential checks.
          3. Write a ``deletion_audit`` row in ``pending`` state with
             ``mode='immediate'`` and ``scheduled_for=now`` (forensic trail
             before any destructive step).
          4. Revoke refresh tokens + close WS-4010 (mirrors scheduled order
             so live sessions cannot race the purge).
          5. Cascade ``delete_user`` — it DELETEs the ``mobile_devices``
             rows, so the scheduled path's push-token clear has no
             counterpart here.
          6. Stamp audit ``completed``; email the final-purge confirmation.
        """
        user_id = user_payload.sub
        user = await self._db.get_user_by_id(user_id)
        if user is None:
            raise AccountDeletionAuthError("User not found")

        seed_email = self._config.admin_seed_email
        if seed_email is not None and user["email"] == seed_email:
            raise AccountDeletionForbiddenError(
                "The seed admin account cannot be self-deleted"
            )

        await self._verify_fresh_credentials(user, proof)

        if proof.mode == "immediate":
            await self._execute_immediate_deletion(user, source=source)
            return None

        now = datetime.now(timezone.utc)
        scheduled_for = now + timedelta(
            days=self._config.account_deletion_grace_days
        )
        now_iso = now.isoformat()
        scheduled_iso = scheduled_for.isoformat()

        await self._db.set_scheduled_deletion(
            user_id,
            scheduled_for=scheduled_iso,
            requested_at=now_iso,
        )
        await self._db.record_deletion_audit(
            user_id=user_id,
            email_at_request=user["email"],
            requested_at=now_iso,
            scheduled_for=scheduled_iso,
            source=source,
            mode="scheduled",
        )
        revoked = await self._db.revoke_all_refresh_tokens_for_user(user_id)
        revoked += await self._db.revoke_all_user_refresh_tokens(user_id)
        cleared_push = await self._db.clear_push_tokens_for_user(user_id)

        if self._routing is not None:
            agent_ids = await self._db.list_agents_for_user(user_id)
            for agent in agent_ids:
                await self._routing.disconnect_agent(
                    agent["agent_id"], WS_CLOSE_ADMIN_REVOKED, "user_deleted"
                )
            await self._routing.disconnect_user(
                user_id, WS_CLOSE_ADMIN_REVOKED, "user_deleted"
            )

        cancel_ttl_seconds = self._config.account_deletion_cancel_token_ttl_hours * 3600
        cancel_token = await self._db.create_deletion_cancel_token(
            user_id, cancel_ttl_seconds
        )

        if self._email_sender is not None:
            sender = self._email_sender
            email = user["email"]
            grace_days = self._config.account_deletion_grace_days
            cancel_url = self._build_cancel_url(cancel_token)
            if background_tasks is not None:
                background_tasks.add_task(
                    sender.send_account_deletion_requested,
                    email, scheduled_iso, grace_days, cancel_url,
                )
            else:
                task = asyncio.create_task(
                    sender.send_account_deletion_requested(
                        email, scheduled_iso, grace_days, cancel_url,
                    )
                )
                _background_email_tasks.add(task)
                task.add_done_callback(_background_email_tasks.discard)

        logger.info(
            "account_deletion.requested user_id=%s source=%s "
            "scheduled_for=%s revoked_sessions=%d cleared_push_tokens=%d",
            user_id, source, scheduled_iso, revoked, cleared_push,
        )
        return scheduled_iso

    async def _execute_immediate_deletion(
        self,
        user: dict,
        *,
        source: str,
    ) -> None:
        """Cascade-purge a user without the soft-delete grace window.

        Pre-flight checks (seed-admin, fresh credentials) must already have
        passed. Writes the audit row BEFORE any destructive step so a crash
        mid-purge leaves a forensic trail.
        """
        user_id = user["id"]
        email = user["email"]

        now_iso = datetime.now(timezone.utc).isoformat()
        audit_id = await self._db.record_deletion_audit(
            user_id=user_id,
            email_at_request=email,
            requested_at=now_iso,
            scheduled_for=now_iso,
            source=source,
            mode="immediate",
        )
        revoked = await self._db.revoke_all_refresh_tokens_for_user(user_id)
        revoked += await self._db.revoke_all_user_refresh_tokens(user_id)

        if self._routing is not None:
            agent_ids = await self._db.list_agents_for_user(user_id)
            for agent in agent_ids:
                await self._routing.disconnect_agent(
                    agent["agent_id"], WS_CLOSE_ADMIN_REVOKED, "user_deleted"
                )
            await self._routing.disconnect_user(
                user_id, WS_CLOSE_ADMIN_REVOKED, "user_deleted"
            )

        await self._db.delete_user(user_id)
        await self._db.update_deletion_audit_status(
            audit_id, "completed", completed_at=now_iso
        )

        if self._email_sender is not None:
            task = asyncio.create_task(
                self._email_sender.send_account_deletion_completed(email)
            )
            _background_email_tasks.add(task)
            task.add_done_callback(_background_email_tasks.discard)

        logger.info(
            "account_deletion.immediate user_id=%s source=%s "
            "revoked_sessions=%d",
            user_id, source, revoked,
        )

    def _build_cancel_url(self, raw_token: str) -> str:
        """Construct the public URL emailed for one-click deletion cancel."""
        base = (
            self._config.portal_base_url
            or self._config.public_base_url
            or ""
        ).rstrip("/")
        return f"{base}/portal/cancel-deletion?token={raw_token}"

    async def cancel_account_deletion(
        self,
        user_id: str,
        *,
        cancellation_reason: str = "user_initiated",
    ) -> str | None:
        """Restore an account from the soft-delete grace window. Idempotent.

        Returns the previous ``scheduled_deletion_at`` (or None if the user
        was not scheduled — caller can surface "no-op" UX accordingly).
        """
        user = await self._db.get_user_by_id(user_id)
        if user is None:
            return None
        previous = user.get("scheduled_deletion_at")
        if previous is None:
            return None
        await self._db.clear_scheduled_deletion(user_id)
        audit = await self._db.find_pending_audit_for_user(user_id)
        if audit is not None:
            await self._db.update_deletion_audit_status(
                audit["id"],
                "cancelled",
                cancellation_reason=cancellation_reason,
            )
        logger.info(
            "account_deletion.cancelled user_id=%s reason=%s previous=%s",
            user_id, cancellation_reason, previous,
        )
        return previous

    async def cancel_account_deletion_by_token(
        self, raw_token: str
    ) -> str | None:
        """Consume an emailed cancel-deletion token. Returns ``user_id`` on
        success, ``None`` on invalid / expired / already-consumed token."""
        user_id = await self._db.consume_deletion_cancel_token(raw_token)
        if user_id is None:
            return None
        await self.cancel_account_deletion(
            user_id, cancellation_reason="email_link"
        )
        return user_id

    async def run_deletion_sweep(self) -> int:
        """Process every user past their grace window. Returns purge count.

        Safety: each candidate is re-fetched + re-checked inside the loop so
        a cancel that lands between scan and delete does not race-purge an
        account that was just restored. Per-user errors are logged + the
        audit row is stamped ``failed``; the loop never raises.
        """
        now_iso = datetime.now(timezone.utc).isoformat()
        candidates = await self._db.list_users_due_for_purge(now_iso)
        purged = 0
        for candidate in candidates:
            user_id = candidate["id"]
            try:
                fresh = await self._db.get_user_by_id(user_id)
                if fresh is None:
                    continue
                if fresh.get("scheduled_deletion_at") is None:
                    continue
                if fresh["scheduled_deletion_at"] > datetime.now(timezone.utc).isoformat():
                    continue
                await self._purge_scheduled_user(fresh)
                purged += 1
            except Exception as exc:
                logger.exception(
                    "deletion_sweeper.user_failed user_id=%s error=%s",
                    user_id, exc,
                )
                audit = await self._db.find_pending_audit_for_user(user_id)
                if audit is not None:
                    await self._db.update_deletion_audit_status(
                        audit["id"],
                        "failed",
                        cancellation_reason=f"sweeper_error: {exc!r}"[:200],
                    )
        if purged:
            logger.info("deletion_sweeper.completed purged=%d", purged)
        return purged

    async def _purge_scheduled_user(self, user: dict) -> None:
        """Cascade-delete a user whose grace window has elapsed.

        Closes any live WS sockets first (mirrors the admin path), runs
        ``delete_user``, stamps the audit row ``completed``, and fires the
        final-purge confirmation email (best-effort).
        """
        user_id = user["id"]
        email = user["email"]
        audit = await self._db.find_pending_audit_for_user(user_id)
        if self._routing is not None:
            agent_ids = await self._db.list_agents_for_user(user_id)
            for agent in agent_ids:
                await self._routing.disconnect_agent(
                    agent["agent_id"], WS_CLOSE_ADMIN_REVOKED, "user_purged"
                )
            await self._routing.disconnect_user(
                user_id, WS_CLOSE_ADMIN_REVOKED, "user_purged"
            )
        await self._db.delete_user(user_id)
        completed_at = datetime.now(timezone.utc).isoformat()
        if audit is not None:
            await self._db.update_deletion_audit_status(
                audit["id"], "completed", completed_at=completed_at
            )
        if self._email_sender is not None:
            task = asyncio.create_task(
                self._email_sender.send_account_deletion_completed(email)
            )
            _background_email_tasks.add(task)
            task.add_done_callback(_background_email_tasks.discard)
        logger.info(
            "account_deletion.completed user_id=%s email=%s",
            user_id, email,
        )

    def _create_jwt(
        self,
        *,
        sub: str,
        token_type: str,
        expire_minutes: int,
        agent_id: str | None = None,
        user_id: str | None = None,
        email: str | None = None,
        role: str | None = None,
        device_id: str | None = None,
        auth_time: int | None = None,
    ) -> str:
        now = int(time.time())
        payload: dict = {
            "sub": sub,
            "type": token_type,
            "iat": now,
        }
        # expire_minutes == 0 means "never expires" — omit the `exp` claim
        # entirely. PyJWT only validates `exp` when the claim is present,
        # so a missing `exp` decodes as a non-expiring token, except in
        # `decode_dashboard_token`, which ages it out after `iat` + TTL.
        if expire_minutes > 0:
            payload["exp"] = now + expire_minutes * 60
        if agent_id is not None:
            payload["agent_id"] = agent_id
        if user_id is not None:
            payload["user_id"] = user_id
        if email is not None:
            payload["email"] = email
        if role is not None:
            payload["role"] = role
        if device_id is not None:
            payload["device_id"] = device_id
        if auth_time is not None:
            payload["auth_time"] = auth_time
        return jwt.encode(
            payload,
            self._config.jwt_secret_key,
            algorithm=self._config.jwt_algorithm,
        )
