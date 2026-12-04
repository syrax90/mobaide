package com.mobaide.app.data.securechannel

import android.content.Context
import com.mobaide.app.data.auth.DeviceIdentityStore
import com.mobaide.app.data.auth.EncryptedPrefsFiles
import com.mobaide.app.data.auth.openEncryptedPrefs
import com.mobaide.app.data.network.dto.AgentSummaryResponse
import com.mobaide.app.data.network.dto.MobileTokenResponse
import com.mobaide.app.data.repository.AgentRepository
import io.mockk.Runs
import io.mockk.coEvery
import io.mockk.coVerify
import io.mockk.every
import io.mockk.just
import io.mockk.mockk
import io.mockk.mockkStatic
import io.mockk.unmockkStatic
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.runBlocking
import okio.ByteString.Companion.toByteString
import org.junit.After
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config

/**
 * [SecureChannelEnrolment] on a real key store: the question before a pinned
 * key is replaced is device-wide, and nothing is sent before the answer.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [33])
class SecureChannelEnrolmentTest {

    private lateinit var context: Context
    private val agentRepository = mockk<AgentRepository>()
    private val deviceIdentityStore = mockk<DeviceIdentityStore>()
    private val channels = mockk<SecureRequestChannels>()

    @Before
    fun setUp() {
        context = RuntimeEnvironment.getApplication()
        context.deleteSharedPreferences(EncryptedPrefsFiles.SECURE_CHANNEL)
        val prefs = context.getSharedPreferences(EncryptedPrefsFiles.SECURE_CHANNEL, Context.MODE_PRIVATE)
        mockkStatic(ENCRYPTED_PREFS_FILE_CLASS)
        every { openEncryptedPrefs(any(), EncryptedPrefsFiles.SECURE_CHANNEL, any(), false) } returns prefs
        every { deviceIdentityStore.getDeviceName() } returns "Pixel 9"
        coEvery { deviceIdentityStore.getOrCreateDeviceId() } returns "0f8fad5b-d9cb-469f-a165-70867728950e"
        coEvery { agentRepository.getMobileTokensForAgent(AGENT, any(), any()) } returns
            MobileTokenResponse("access", "refresh")
        coEvery { channels.enrol(any(), any()) } returns EnrolOutcome.Enrolled
    }

    @After
    fun tearDown() {
        unmockkStatic(ENCRYPTED_PREFS_FILE_CLASS)
        context.deleteSharedPreferences(EncryptedPrefsFiles.SECURE_CHANNEL)
    }

    private fun store() = SecureChannelKeyStore(context)

    private fun agentKey(): ByteArray = X25519KeyPair.generate().publicKey

    private fun enrolment(serverInUse: String = "https://relay.test"): SecureChannelEnrolment {
        val manager = SecureChannelManager(openKeyStore = ::store, currentUserId = { USER })
        manager.load()
        return SecureChannelEnrolment(
            agentRepository = agentRepository,
            deviceIdentityStore = deviceIdentityStore,
            manager = manager,
            dialer = SecureDialer(manager, deviceIdentityStore),
            channels = channels,
            relayUrl = serverInUse,
            nowSeconds = { NOW },
            io = Dispatchers.Unconfined,
        )
    }

    private fun SecureChannelEnrolment.enrol(agentKey: ByteArray, replace: Boolean) = runBlocking {
        enrol(AGENT, agentKey.toByteString().hex(), "b2".repeat(32), replace)
    }

    private fun nothingWasSent() {
        coVerify(exactly = 0) { agentRepository.getMobileTokensForAgent(any(), any(), any()) }
        coVerify(exactly = 0) { channels.enrol(any(), any()) }
    }

    private fun accountHas(vararg agentIds: String) {
        coEvery { agentRepository.refreshAgents() } just Runs
        every { agentRepository.observeAgents() } returns MutableStateFlow(
            agentIds.map { AgentSummaryResponse(agent_id = it, name = "MacBook", online = true, created_at = "") },
        )
    }

    private fun accountCannotBeLoaded(vararg cachedAgentIds: String) {
        accountHas(*cachedAgentIds)
        coEvery { agentRepository.refreshAgents() } throws java.io.IOException("no network")
    }

    @Test
    fun aListOfComputersThatCannotBeLoaded_isANetworkFault_notAWrongAccount() {
        accountCannotBeLoaded("agent-2")

        // Also for a code that names another relay URL: the list decides first.
        for (codeRelayUrl in listOf("https://relay.test", "https://other.test")) {
            assertEquals(
                codeRelayUrl,
                EnrolmentCodeCheck.Refused(SecureChannelEnrolment.SERVER_UNREACHABLE),
                enrolment().check(codeRelayUrl),
            )
        }
    }

    @Test
    fun aComputerInTheCachedList_isAccepted_alsoWhenTheListCannotBeLoaded() {
        accountCannotBeLoaded(AGENT)

        assertEquals(EnrolmentCodeCheck.Accepted("MacBook"), enrolment().check("https://relay.test"))
    }

    private fun SecureChannelEnrolment.check(codeRelayUrl: String, agentId: String = AGENT, expUnix: Long = NOW + 60) =
        runBlocking { checkEnrolmentCode(codeRelayUrl, agentId, expUnix) }

    @Test
    fun anEnrolmentCode_isAccepted_whenTheComputerIsInTheAccount_whateverRelayUrlItNames() {
        accountHas(AGENT)

        // The agent often knows the relay by another URL: a proxy, an emulator host alias.
        for (codeRelayUrl in listOf("https://relay.test", "http://127.0.0.1:8000", "http://10.0.2.2:8000/", "")) {
            assertEquals(codeRelayUrl, EnrolmentCodeCheck.Accepted("MacBook"), enrolment().check(codeRelayUrl))
        }
    }

    @Test
    fun aComputerThatIsNotInTheAccount_isRefused_andTheRelayUrlOnlySelectsTheText() {
        accountHas("agent-2")

        assertEquals(
            EnrolmentCodeCheck.Refused(SecureChannelEnrolment.OTHER_SERVER),
            enrolment().check("https://other.test"),
        )
        assertEquals("This code is for a different server.", SecureChannelEnrolment.OTHER_SERVER)
        // The same server, also in another letter case and with a slash at the end.
        for (codeRelayUrl in listOf("https://relay.test", "HTTPS://RELAY.TEST/")) {
            assertEquals(
                EnrolmentCodeCheck.Refused(SecureChannelEnrolment.NOT_IN_ACCOUNT),
                enrolment().check(codeRelayUrl),
            )
        }
        // A URL that cannot be compared never gives the "different server" text.
        assertEquals(EnrolmentCodeCheck.Refused(SecureChannelEnrolment.NOT_IN_ACCOUNT), enrolment().check(" "))
        assertEquals(
            EnrolmentCodeCheck.Refused(SecureChannelEnrolment.NOT_IN_ACCOUNT),
            enrolment(serverInUse = "").check("https://other.test"),
        )
    }

    @Test
    fun anExpiredEnrolmentCode_isRefused_alsoForAComputerOfTheAccount() {
        accountHas(AGENT)

        assertEquals(
            EnrolmentCodeCheck.Refused(SecureChannelEnrolment.CODE_EXPIRED),
            enrolment().check("https://relay.test", expUnix = NOW),
        )
    }

    @Test
    fun aDifferentKeyOfAnotherAccountOnThisDevice_asksFirst_andSendsNothing() {
        val saved = agentKey()
        store().pinAgentKey(OTHER_USER, AGENT, saved)
        val fresh = agentKey()

        val result = enrolment().enrol(fresh, replace = false)

        assertEquals(
            EnrolResult.ConfirmReplace(agentKeyFingerprint(saved), agentKeyFingerprint(fresh)),
            result,
        )
        nothingWasSent()
        assertEquals(null, store().pinnedAgentKey(USER, AGENT))
    }

    @Test
    fun aDifferentKeyOfThisAccount_asksFirst_andItsFingerprintComesBeforeAnotherAccounts() {
        val own = agentKey()
        store().getOrCreateDeviceKey(USER)
        store().pinAgentKey(OTHER_USER, AGENT, agentKey())
        store().pinAgentKey(USER, AGENT, own)
        val fresh = agentKey()

        val result = enrolment().enrol(fresh, replace = false)

        assertEquals(EnrolResult.ConfirmReplace(agentKeyFingerprint(own), agentKeyFingerprint(fresh)), result)
        nothingWasSent()
        assertArrayEquals(own, store().pinnedAgentKey(USER, AGENT))
    }

    @Test
    fun afterTheUsersAnswer_theKeyIsPinnedForThisAccount_andTheOtherAccountKeepsItsPin() {
        val saved = agentKey()
        store().pinAgentKey(OTHER_USER, AGENT, saved)
        val fresh = agentKey()

        val result = enrolment().enrol(fresh, replace = true)

        assertEquals(EnrolResult.Enrolled, result)
        coVerify(exactly = 1) { channels.enrol(any(), any()) }
        assertArrayEquals(fresh, store().pinnedAgentKey(USER, AGENT))
        assertArrayEquals(saved, store().pinnedAgentKey(OTHER_USER, AGENT))
    }

    @Test
    fun theSameKeyUnderAnotherAccount_needsNoQuestion() {
        val key = agentKey()
        store().pinAgentKey(OTHER_USER, AGENT, key)

        val result = enrolment().enrol(key, replace = false)

        assertEquals(EnrolResult.Enrolled, result)
        assertArrayEquals(key, store().pinnedAgentKey(USER, AGENT))
    }

    private companion object {
        const val ENCRYPTED_PREFS_FILE_CLASS = "com.mobaide.app.data.auth.EncryptedPrefsKt"
        const val USER = "user-1"
        const val OTHER_USER = "user-2"
        const val AGENT = "agent-1"
        const val NOW = 1_800_000_000L
    }
}
