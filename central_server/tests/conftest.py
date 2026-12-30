from __future__ import annotations

import asyncio
import contextlib

import pytest
from httpx import ASGITransport, AsyncClient

from central_server.ads import ConversionUploader
from central_server.agents.service import AgentService
from central_server.app import create_app
from central_server.auth.service import AuthService
from central_server.cloud_voice import CloudVoiceService
from central_server.config import CentralServerConfig
from central_server.custom_agent_types.service import CustomAgentTypeService
from central_server.db.database import Database
from central_server.manifest.release_files import ReleaseFileStore
from central_server.manifest.store import ManifestStore
from central_server.pairing.service import PairingService
from central_server.preview import PreviewService
from central_server.push import PushDispatcher
from central_server.relay.routing import RoutingTable
from central_server.session_mode_order.service import SessionModeOrderService
from central_server.shortcuts.service import ShortcutService
from central_server.templates.service import TemplateService

TEST_JWT_SECRET = "test-secret-key-for-central-server-do-not-use-in-prod"
TEST_ADMIN_EMAIL = "admin@test.local"
TEST_ADMIN_PASSWORD = "testpass123"
TEST_VIEWER_EMAIL = "viewer@test.local"
TEST_VIEWER_PASSWORD = "viewerpass123"


@pytest.fixture(autouse=True)
def _one_testclient_portal(monkeypatch):
    """Run every ``TestClient`` of a test on one event loop that outlives its sockets.

    By default each ``client.websocket_connect`` gets its own short-lived loop. A
    disconnect handler's DB write then answers on a loop that is already closed,
    which kills the shared aiosqlite worker thread and hangs every later query.
    """
    from anyio.from_thread import start_blocking_portal
    from starlette.testclient import TestClient

    with start_blocking_portal() as portal:
        original = TestClient._portal_factory

        @contextlib.contextmanager
        def shared_portal(self):
            if self.portal is not None:
                with original(self) as own:
                    yield own
            else:
                yield portal

        monkeypatch.setattr(TestClient, "_portal_factory", shared_portal)
        yield


@pytest.fixture
def config(tmp_path) -> CentralServerConfig:
    return CentralServerConfig(
        jwt_secret_key=TEST_JWT_SECRET,
        admin_seed_email=TEST_ADMIN_EMAIL,
        admin_seed_password=TEST_ADMIN_PASSWORD,
        db_path=str(tmp_path / "test.db"),
        log_level="DEBUG",
        log_format="console",
        ws_ping_interval=20,
        agent_disconnect_timeout=30,
        # Bypass OTP flow for legacy tests — covered by the dedicated
        # test_email_verification.py suite with this flag flipped back on.
        email_verification_required=False,
        # Isolate manifest store per test so test_manifest_broadcast cannot
        # pollute test_version_handshake (pre-existing ordering bug).
        manifest_store_path=str(tmp_path / "manifest.json"),
        agent_release_dir=str(tmp_path / "agent_releases"),
    )


@pytest.fixture
async def db(config) -> Database:
    database = Database(config.db_path)
    await database.connect()
    yield database
    await database.close()


@pytest.fixture
async def app(config, db):
    """Create a FastAPI app with manually initialized state (bypasses lifespan).

    The ASGI lifespan is not reliably triggered by httpx.ASGITransport,
    so we initialize app.state directly — mirroring what create_app's
    lifespan context manager does at startup.
    """
    application = create_app(config=config)
    # Manually wire up state that the lifespan would normally set.
    application.state.db = db
    application.state.routing = RoutingTable()
    application.state.manifest_store = ManifestStore(config.manifest_store_path)
    application.state.release_file_store = ReleaseFileStore(config.agent_release_dir)
    # ``routing`` is wired so endpoint tests of ``/api/auth/me/delete`` exercise
    # the WS-disconnect block in ``request_account_deletion``; without it the
    # service silently skips that branch and the wiring would not be exercised
    # end-to-end.
    application.state.auth_service = AuthService(
        config, db, routing=application.state.routing
    )
    application.state.pairing_service = PairingService(db)
    application.state.agent_service = AgentService(db, application.state.routing)
    application.state.template_service = TemplateService(
        db, application.state.routing
    )
    application.state.shortcut_service = ShortcutService(
        db, application.state.routing
    )
    application.state.custom_agent_type_service = CustomAgentTypeService(
        db, application.state.routing
    )
    application.state.session_mode_order_service = SessionModeOrderService(
        db, application.state.routing
    )
    # Disabled dispatcher (no APNs config in tests); push tests swap in a
    # fake sender.
    application.state.push_dispatcher = PushDispatcher(db, sender=None)
    # Disabled uploader (no GOOGLE_ADS_* config in tests); ads tests build
    # their own with a fake transport.
    application.state.ads_uploader = ConversionUploader(db, client=None)
    # Off (no CLOUD_VOICE_* config in tests); cloud voice tests build their
    # own with a fake speech service.
    application.state.cloud_voice_service = CloudVoiceService.from_config(
        db, application.state.routing, config
    )
    # Off (no PREVIEW_* config in tests); preview tests build their own.
    application.state.preview_service = PreviewService.from_config(
        db, application.state.routing, config
    )
    # Seed admin user (mirrors lifespan)
    await application.state.auth_service.seed_admin_user()
    yield application


@pytest.fixture
async def client(app):
    transport = ASGITransport(app=app)
    # base_url uses https:// so httpx's cookie jar will return cookies
    # marked with the Secure attribute on follow-up requests. Dashboard
    # login sets the cookie with ``secure=True`` (the production code
    # path); under ``http://`` the jar accepts the cookie but refuses
    # to send it back, breaking end-to-end round-trip tests. The ASGI
    # transport itself is scheme-agnostic for routing.
    async with AsyncClient(transport=transport, base_url="https://test") as c:
        yield c


@pytest.fixture
async def dashboard_headers(app) -> dict[str, str]:
    """Return dashboard auth cookie for the admin user (web dashboard)."""
    auth_service = app.state.auth_service
    _user_id, _role, token, _scheduled = await auth_service.login_user(
        TEST_ADMIN_EMAIL, TEST_ADMIN_PASSWORD
    )
    return {"Cookie": f"dashboard_token={token}"}


@pytest.fixture
async def viewer_user(app) -> dict:
    """Create (once per app) and return the viewer test user row."""
    existing = await app.state.db.get_user_by_email(TEST_VIEWER_EMAIL)
    if existing is not None:
        return existing
    await app.state.auth_service.register_user(
        TEST_VIEWER_EMAIL, TEST_VIEWER_PASSWORD
    )
    user = await app.state.db.get_user_by_email(TEST_VIEWER_EMAIL)
    assert user is not None
    return user


@pytest.fixture
async def api_auth_headers(app, viewer_user) -> dict[str, str]:
    """Bearer header for a non-admin (viewer) user.

    Agent-ownership endpoints reject admin tokens with 403, so the default
    "authenticated API user" fixture is a viewer. Use
    ``admin_api_auth_headers`` to verify the admin-blocking behaviour.
    """
    auth_service = app.state.auth_service
    _user_id, _role, token, _scheduled = await auth_service.login_user(
        TEST_VIEWER_EMAIL, TEST_VIEWER_PASSWORD
    )
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
async def admin_api_auth_headers(app) -> dict[str, str]:
    """Bearer header for the seeded admin user (for admin-blocked tests)."""
    auth_service = app.state.auth_service
    _user_id, _role, token, _scheduled = await auth_service.login_user(
        TEST_ADMIN_EMAIL, TEST_ADMIN_PASSWORD
    )
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
async def registered_agent(db, viewer_user) -> tuple[str, str]:
    """Register a test agent owned by the viewer user. Returns (agent_id, raw_token).

    Admins never own agents (enforced by router + service + migration 0003);
    ``viewer_user`` is the default agent owner for tests.
    """
    return await db.register_agent("test-agent", viewer_user["id"])


class AsgiWebSocket:
    """One WebSocket connection driven straight through the ASGI app.

    Starlette's TestClient cancels the app task on exit, masking an endpoint
    that never notices the close. uvicorn only delivers ``websocket.disconnect``
    via ``receive()``; our own queues reproduce that.
    """

    def __init__(self, app, path: str, query: str) -> None:
        self._inbound: asyncio.Queue[dict] = asyncio.Queue()
        self._outbound: asyncio.Queue[dict] = asyncio.Queue()
        scope = {
            "type": "websocket",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "scheme": "ws",
            "server": ("testserver", 80),
            "client": ("127.0.0.1", 50000),
            "root_path": "",
            "path": path,
            "raw_path": path.encode(),
            "query_string": query.encode(),
            "headers": [(b"host", b"testserver")],
            "subprotocols": [],
        }
        self._inbound.put_nowait({"type": "websocket.connect"})
        self.task = asyncio.create_task(
            app(scope, self._inbound.get, self._outbound.put)
        )

    async def sent(self) -> dict:
        return await asyncio.wait_for(self._outbound.get(), timeout=2)

    def client_sends(self, text: str) -> None:
        self._inbound.put_nowait({"type": "websocket.receive", "text": text})

    def client_closes(self) -> None:
        self._inbound.put_nowait({"type": "websocket.disconnect", "code": 1000})

    async def endpoint_ended(self) -> None:
        # An endpoint that never reads would wait on its send queue forever.
        await asyncio.wait_for(self.task, timeout=2)
