package com.mobaide.app.data.securechannel

import com.mobaide.app.BuildConfig
import com.mobaide.app.data.auth.DeviceIdentityStore
import com.mobaide.app.data.repository.AgentRepository
import com.mobaide.app.data.security.normalizeRelayUrl
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import okio.ByteString.Companion.decodeHex

sealed interface EnrolResult {
    data object Enrolled : EnrolResult

    /**
     * A different key is pinned for this computer, by this account or by
     * another account on this device. Nothing was sent. Show
     * both fingerprints to the user, then call again with `replace = true`.
     */
    data class ConfirmReplace(val savedFingerprint: String, val newFingerprint: String) : EnrolResult

    data class Failed(val message: String) : EnrolResult
}

sealed interface EnrolmentCodeCheck {
    data class Accepted(val agentName: String) : EnrolmentCodeCheck
    data class Refused(val message: String) : EnrolmentCodeCheck
}

/**
 * Enrols this device with a computer from the values of a `MOBA2` code: it
 * mints the agent token, opens one `requests` secure connection with the agent
 * key of the code and the pairing secret in the open request, and pins the key
 * only after the open result `ok`. It reads the device key and never makes
 * one: with none, or after a sign-out, the enrolment fails.
 *
 * The secret and the code go nowhere else: not to a log and not to storage.
 */
class SecureChannelEnrolment(
    private val agentRepository: AgentRepository,
    private val deviceIdentityStore: DeviceIdentityStore,
    private val manager: SecureChannelManager,
    private val dialer: SecureDialer,
    private val channels: SecureRequestChannels,
    private val relayUrl: String = BuildConfig.CENTRAL_SERVER_URL,
    private val nowSeconds: () -> Long = { System.currentTimeMillis() / 1000L },
    private val io: CoroutineDispatcher = Dispatchers.IO,
) {
    /**
     * The checks of an enrolment code (agent ID set, no relay claim): not
     * expired, and for a computer of this account.
     *
     * The relay URL of the code decides nothing. The agent often knows the
     * relay by another URL than this device does (a proxy, an emulator host
     * alias), and the account's agent list and the handshake give the
     * protection. The URL only selects the text for a computer that is not in
     * the list.
     */
    suspend fun checkEnrolmentCode(codeRelayUrl: String, agentId: String, expUnix: Long): EnrolmentCodeCheck {
        if (!isValidAgentId(agentId)) return EnrolmentCodeCheck.Refused(INVALID_COMPUTER)
        if (expUnix <= nowSeconds()) return EnrolmentCodeCheck.Refused(CODE_EXPIRED)
        val listIsFresh = try {
            agentRepository.refreshAgents()
            true
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            false
        }
        val agent = agentRepository.observeAgents().value.firstOrNull { it.agent_id == agentId }
        return when {
            // A hit in the cached list is enough: the handshake proves the computer.
            agent != null -> EnrolmentCodeCheck.Accepted(agent.name)
            // A miss in a list that could not be loaded says nothing about the
            // account: the cause is the network, not the wrong account.
            !listIsFresh -> EnrolmentCodeCheck.Refused(SERVER_UNREACHABLE)
            isKnownOtherServer(codeRelayUrl) -> EnrolmentCodeCheck.Refused(OTHER_SERVER)
            else -> EnrolmentCodeCheck.Refused(NOT_IN_ACCOUNT)
        }
    }

    // True only when both URLs are known and differ: a URL that cannot be
    // compared never gives the "different server" text.
    private fun isKnownOtherServer(codeRelayUrl: String): Boolean {
        val ofCode = normalizeRelayUrl(codeRelayUrl)
        val inUse = normalizeRelayUrl(relayUrl)
        return ofCode.isNotEmpty() && inUse.isNotEmpty() && ofCode != inUse
    }

    suspend fun enrol(
        agentId: String,
        agentKeyHex: String,
        pairingSecret: String,
        replace: Boolean,
    ): EnrolResult = withContext(io) {
        try {
            if (!isValidAgentId(agentId)) return@withContext EnrolResult.Failed(INVALID_COMPUTER)
            val agentKey = agentKeyHex.decodeHex().toByteArray()
            // A device keeps one key for an agent ID. A different key under
            // any account of this device needs the user's answer first, and
            // nothing is sent before it.
            val pins = manager.pinsOnDevice(agentId)
            val saved = pins.differentFrom(agentKey)
            if (saved != null && !replace) {
                return@withContext EnrolResult.ConfirmReplace(
                    savedFingerprint = agentKeyFingerprint(saved),
                    newFingerprint = agentKeyFingerprint(agentKey),
                )
            }
            val different = pins.own != null && !pins.own.contentEquals(agentKey)
            val params = dialer.enrolmentParams(agentId, agentKey, pairingSecret)
            val tokens = try {
                agentRepository.getMobileTokensForAgent(
                    agentId,
                    mobileDeviceId = params.deviceId,
                    mobileDeviceName = deviceIdentityStore.getDeviceName(),
                )
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                return@withContext EnrolResult.Failed(SERVER_UNREACHABLE)
            }
            val url = secureRelayUrl(relayUrl, agentId, Purpose.REQUESTS, tokens.access_token)
            when (val outcome = channels.enrol(url, params)) {
                EnrolOutcome.Enrolled -> {
                    // The same device key as in the handshake: a sign-out in between refuses the pin.
                    manager.pin(agentId, agentKey, replace = different, enrolledWith = params.deviceKey)
                    EnrolResult.Enrolled
                }
                is EnrolOutcome.Refused -> EnrolResult.Failed(
                    if (outcome.error == OpenRefusal.PAIRING_REFUSED) CODE_REFUSED else OPEN_REFUSED,
                )
                EnrolOutcome.HandshakeFailed -> EnrolResult.Failed(KEY_MISMATCH)
                is EnrolOutcome.Unreachable -> EnrolResult.Failed(
                    when (outcome.closeCode) {
                        SecureCloseCodes.UNAVAILABLE -> UPDATE_COMPUTER
                        SecureCloseCodes.AGENT_OFFLINE -> COMPUTER_OFFLINE
                        else -> CONNECT_FAILED
                    },
                )
            }
        } catch (e: CancellationException) {
            throw e
        } catch (e: SecureChannelBlockedException) {
            EnrolResult.Failed(
                when (e.reason) {
                    BlockReason.KeysUnreadable -> SecureRequestInterceptor.KEYS_UNREADABLE_DETAIL
                    BlockReason.InvalidAgentId -> INVALID_COMPUTER
                    BlockReason.NoAccount,
                    BlockReason.NoDeviceKey,
                    BlockReason.NotEnrolled,
                    BlockReason.OtherAccount,
                    -> NO_DEVICE_KEY
                },
            )
        } catch (e: SecureChannelKeyStoreException) {
            EnrolResult.Failed(SAVE_FAILED)
        } catch (e: IllegalArgumentException) {
            EnrolResult.Failed(CODE_REFUSED)
        }
    }

    companion object {
        const val CODE_EXPIRED =
            "This code expired. On the computer, run mobaide-agent devices add again " +
                "(on Windows, as administrator) and scan the new code."
        const val OTHER_SERVER = "This code is for a different server."
        const val NOT_IN_ACCOUNT =
            "This computer is not in your account. Sign in with the account that paired this computer."
        const val CODE_REFUSED =
            "The computer refused the code. On the computer, run mobaide-agent devices add again " +
                "(on Windows, as administrator) and scan the new code."
        const val OPEN_REFUSED = "The computer refused the connection. Try again."
        const val KEY_MISMATCH =
            "The computer did not prove the key of this code. On the computer, run " +
                "mobaide-agent devices add again (on Windows, as administrator) and scan the new code."
        const val UPDATE_COMPUTER = "Update Mobaide on your computer. Then scan a new code."
        const val COMPUTER_OFFLINE = "The computer is offline. Start Mobaide on the computer and scan a new code."
        const val CONNECT_FAILED = "Could not connect to the computer. Scan a new code and try again."
        const val SERVER_UNREACHABLE = "Could not reach the server. Check your connection and try again."
        const val SAVE_FAILED = "The key of this computer could not be saved on this device."
        const val INVALID_COMPUTER = "This code names a computer with an ID that is not valid."
        const val NO_DEVICE_KEY = "This device has no key for your account. Sign in again, then scan a new code."
    }
}
