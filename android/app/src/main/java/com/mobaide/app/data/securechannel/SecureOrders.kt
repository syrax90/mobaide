package com.mobaide.app.data.securechannel

import com.mobaide.app.BuildConfig
import com.mobaide.app.data.auth.DeviceIdentityStore
import com.mobaide.app.data.repository.AgentRepository
import java.security.SecureRandom
import java.util.Locale
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.atomic.AtomicBoolean
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.Deferred
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.async
import kotlinx.coroutines.awaitAll
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.combine
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.flow.flowOn
import kotlinx.coroutines.flow.transformLatest
import kotlinx.coroutines.job
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put
import okio.ByteString.Companion.toByteString

/** The order paths of "Secure channel device management". They exist only on the request channel. */
object SecureOrderPaths {
    const val DEVICES = "/api/secure/devices"
    const val REMOVE = "/api/secure/devices/remove"
    const val SETTINGS = "/api/secure/settings"
}

sealed interface OrderResult {
    /**
     * The agent answered inside the secure channel with 2xx, 400, 403, 404 or
     * 409, and the order left the queue.
     */
    class Answered(val response: SecureResponse) : OrderResult

    /** The agent is offline or did not answer: the order waits in the queue. */
    data object Queued : OrderResult

    /** Not sent and not kept. */
    class NotSent(val detail: String) : OrderResult

    /**
     * The agent list says that this computer cannot read orders
     * (`supports_device_orders: false`): nothing was sent and nothing was
     * queued. The user must update Mobaide on that computer.
     */
    data object UpdateComputer : OrderResult
}

enum class RemovalStatus {
    /** The computer removed the device (or had no such device). */
    SENT,

    /** The order waits in the queue until the computer is online. */
    QUEUED,

    /** The order was not saved: [ComputerRemoval.detail] tells why. */
    NOT_SAVED,

    /** The computer answered with an error. */
    REFUSED,

    /** This device has no pinned key for the computer under this account: no order went to it. */
    NO_KEY,
}

/**
 * One entry of the order queue of the signed-in account, ready to show.
 * [deviceName] is null for an entry from before the name was kept, and
 * [agentName] for a computer that the agent list does not name.
 */
data class WaitingOrder(
    val requestId: String,
    val kind: Kind,
    val deviceName: String?,
    val agentName: String?,
    val createdAtMs: Long,
) {
    enum class Kind { ADD, REMOVE }
}

/** What one computer did with the remove order of an account device removal. */
data class ComputerRemoval(
    val agentId: String,
    val agentName: String,
    val status: RemovalStatus,
    val detail: String? = null,
)

/**
 * Sends orders to the agents of the signed-in account on their request
 * channels, also to an agent that is not the connected one, and keeps the
 * orders that do not reach their agent ("Secure channel order queue").
 *
 * A call goes only to an agent with a pinned key of this account: an agent
 * with no pin gets nothing, never a plaintext call.
 *
 * The queue is stored for each account. The orders of one agent go out in
 * order, one at a time, each with its stored request ID: when a request
 * channel to the agent opens, when the agent list shows the agent online, and
 * again 30 seconds after a pass that left orders of an agent that is online.
 *
 * An approval ticket that this device holds for an agent goes the same way:
 * a pass opens the request channel of the agent, whose open request brings
 * the ticket, also when no order waits.
 */
class SecureOrders(
    private val channels: SecureRequestChannels,
    private val dialer: SecureDialer,
    private val manager: SecureChannelManager,
    private val agentRepository: AgentRepository,
    private val deviceIdentityStore: DeviceIdentityStore,
    private val store: SecureChannelAccountStore,
    private val currentUserId: () -> String?,
    private val scope: CoroutineScope,
    private val relayUrl: String = BuildConfig.CENTRAL_SERVER_URL,
    private val nowMs: () -> Long = System::currentTimeMillis,
    private val randomBytes: (Int) -> ByteArray = { ByteArray(it).also(SecureRandom()::nextBytes) },
    private val io: CoroutineDispatcher = Dispatchers.IO,
) {
    private val started = AtomicBoolean()
    private val queueLock = Any()
    private val drainLocks = ConcurrentHashMap<String, Mutex>()
    private val lastDrainMs = ConcurrentHashMap<String, Long>()

    // At most one waiting retry for each agent. The agent list is a StateFlow:
    // an agent that stays online emits nothing, so a kept order needs a timer.
    private val retryJobs = ConcurrentHashMap<String, Job>()
    private var retryUserId: String? = null

    // The caller of [sendOrQueue] waits here for the answer to its own order,
    // also when another drain of the same agent sends it.
    private val answers = ConcurrentHashMap<String, CompletableDeferred<SecureResponse>>()

    // Agent tokens minted for orders, by user ID and agent ID, with the time they were made.
    private val tokens = ConcurrentHashMap<String, Pair<String, Long>>()

    fun start() {
        if (!started.compareAndSet(false, true)) return
        channels.addOpenListener { agentId ->
            // A drain that runs opened this connection itself: it sends the rest.
            if (drainLocks[agentId]?.isLocked == true) return@addOpenListener
            scope.launch { if (hasOrders(agentId)) drain(agentId) }
        }
        // A pin with a new ticket, or a pairing while a ticket waits, changes no agent list: start a pass here.
        // The request channel hears the same change first and closes, so the pass opens it again with the ticket.
        manager.addPolicyListener { agentId ->
            if (agentId != null && holdsTicket(agentId) && isOnline(agentId)) scope.launch { drain(agentId) }
        }
        scope.launch {
            agentRepository.observeAgents().collect { agents ->
                val userId = validUserId()
                if (userId != retryUserId) {
                    retryUserId = userId
                    cancelRetries()
                }
                if (userId == null) return@collect
                val online = agents.filter { it.online }.mapTo(HashSet()) { it.agent_id }
                for (agentId in retryJobs.keys) {
                    if (agentId !in online) retryJobs.remove(agentId)?.cancel()
                }
                val waiting = withContext(io) { liveOrders(userId) }.mapTo(HashSet()) { it.agent_id } +
                    manager.snapshot.value.approvalTickets.keys
                for (agent in agents) {
                    if (!agent.online || agent.agent_id !in waiting) continue
                    // A running pass schedules its own retry when it ends.
                    if (drainLocks[agent.agent_id]?.isLocked == true) continue
                    // A pass ran a short time ago: the next one comes when the gap is over.
                    val sinceLastDrain = nowMs() - (lastDrainMs[agent.agent_id] ?: 0L)
                    if (sinceLastDrain < RETRY_AFTER_MS) {
                        scheduleRetry(agent.agent_id, (RETRY_AFTER_MS - sinceLastDrain).coerceAtMost(RETRY_AFTER_MS))
                        continue
                    }
                    scope.launch { drain(agent.agent_id) }
                }
            }
        }
    }

    /**
     * One call on the request channel of [agentId], not queued. The answer is
     * always a response; 503 when the agent has no pinned key of this account
     * or the keys cannot be read (nothing was sent then).
     */
    suspend fun call(
        agentId: String,
        method: String,
        path: String,
        body: JsonElement? = null,
        requestId: String? = null,
    ): SecureResponse = withContext(io) {
        val params = try {
            dialer.paramsFor(agentId, Purpose.REQUESTS)
        } catch (e: SecureChannelBlockedException) {
            return@withContext SecureResponse.detail(503, SecureRequestInterceptor.blockDetail(e.reason))
        } ?: return@withContext SecureResponse.detail(503, NOT_PINNED_DETAIL)
        val request = SecureRequest(method, path, body = body)
        var answer = execute(agentId, params, request, requestId, freshToken = false)
        // The relay refused the token at the upgrade: the agent saw nothing, so the same ID can go again.
        if (answer.status == 401 && !answer.fromAgent) {
            answer = execute(agentId, params, request, requestId, freshToken = true)
        }
        answer
    }

    private suspend fun execute(
        agentId: String,
        params: SecureConnectionParams,
        request: SecureRequest,
        requestId: String?,
        freshToken: Boolean,
    ): SecureResponse {
        val token = token(agentId, freshToken) ?: return SecureResponse.detail(503, OFFLINE_DETAIL)
        val url = secureRelayUrl(relayUrl, agentId, Purpose.REQUESTS, token)
        return channels.execute(agentId, url, params, request, requestId)
    }

    /**
     * The order queue of the signed-in account, in queue order, with the
     * names of the computers from the agent list. It follows the queue: an
     * entry leaves when it is sent, dropped or too old. An entry with an
     * order path that is not an add or a remove is left out.
     */
    @OptIn(ExperimentalCoroutinesApi::class)
    fun waitingOrders(): Flow<List<WaitingOrder>> =
        combine(store.changes, agentRepository.observeAgents()) { _, agents -> agents }
            .transformLatest { agents ->
                val names = agents.associate { it.agent_id to it.name }
                // The queue is read again when its oldest entry grows too old,
                // so that its row goes also when nothing else changes.
                while (true) {
                    val live = validUserId()?.let(::liveOrders).orEmpty()
                    emit(live.mapNotNull { it.toWaitingOrder(names) })
                    val oldest = live.minOfOrNull { it.created_at } ?: break
                    delay((oldest + MAX_ORDER_AGE_MS - nowMs()).coerceAtLeast(0L) + 1L)
                }
            }.flowOn(io).distinctUntilChanged()

    private fun QueuedOrder.toWaitingOrder(names: Map<String, String>): WaitingOrder? {
        val kind = when (path) {
            SecureOrderPaths.DEVICES -> WaitingOrder.Kind.ADD
            SecureOrderPaths.REMOVE -> WaitingOrder.Kind.REMOVE
            else -> return null
        }
        return WaitingOrder(request_id, kind, device_name, names[agent_id], created_at)
    }

    /**
     * Puts an add or remove order in the queue of the signed-in account and
     * sends the queue of [agentId] when the agent is online. [OrderResult.Queued]
     * when the order is still in the queue after that. [checkCapability] is
     * false only for a remove from the device list that the agent served
     * itself: that agent takes orders. [deviceName] names the device of the
     * order in the list of waiting orders; it is never sent.
     */
    suspend fun sendOrQueue(
        agentId: String,
        path: String,
        body: JsonElement,
        requestId: String = newRequestId(),
        checkCapability: Boolean = true,
        deviceName: String? = null,
    ): OrderResult {
        val userId = validUserId() ?: return OrderResult.NotSent(SecureRequestInterceptor.NO_ACCOUNT_DETAIL)
        // Such an agent cannot read the order, now or later. An agent with no entry in the list counts as before.
        if (checkCapability && cannotReadOrdersAfterRefresh(agentId)) return OrderResult.UpdateComputer
        val entry = QueuedOrder(agentId, path, body, requestId, nowMs(), deviceName?.takeIf { it.isNotBlank() })
        val answer = CompletableDeferred<SecureResponse>()
        answers[entry.request_id] = answer
        try {
            val queued = withContext(io) { enqueue(userId, entry) }
            // A full queue keeps no new entry and drops no old one: the order is not saved and not sent.
            if (queued == Enqueued.FULL) return OrderResult.NotSent(QUEUE_FULL_DETAIL)
            if (queued == Enqueued.FAILED) {
                // The queue cannot be written: one try now, and the order is not kept.
                if (!isOnline(agentId)) return OrderResult.NotSent(NOT_KEPT_DETAIL)
                val response = call(agentId, methodFor(path), path, body, entry.request_id)
                return if (keepsOrder(response)) OrderResult.NotSent(NOT_KEPT_DETAIL) else OrderResult.Answered(response)
            }
            if (isOnline(agentId)) drain(agentId)
            return if (answer.isCompleted) OrderResult.Answered(answer.await()) else OrderResult.Queued
        } finally {
            answers.remove(entry.request_id)
        }
    }

    /**
     * The account removed the relay device [deviceId], named [deviceName]:
     * each agent with a pinned key of this account gets a remove order, now or
     * from the queue. [orderedAt] is Unix seconds. It runs on the app scope,
     * so it also ends when the screen closes.
     */
    fun removeFromAgents(
        deviceId: String,
        orderedAt: Long,
        deviceName: String? = null,
    ): Deferred<List<ComputerRemoval>> = scope.async {
        if (!isRelayDeviceId(deviceId)) return@async emptyList()
        val body = buildJsonObject {
            put("device_id", deviceId.lowercase(Locale.ROOT))
            put("ordered_at", orderedAt)
        }
        val agentIds = withContext(io) {
            try {
                manager.pinnedAgentIds()
            } catch (e: Exception) {
                emptySet()
            }
        }
        val agents = agentRepository.observeAgents().value
        val names = agents.associate { it.agent_id to it.name }
        // A computer that can use the secure channel but has no pin here keeps the device: the report says so.
        val noKey = agents
            .filter { it.agent_id !in agentIds && (it.agent_protocol_version ?: 0) >= SECURE_CHANNEL_MIN_AGENT_PROTOCOL }
            .distinctBy { it.agent_id }
            .map { ComputerRemoval(it.agent_id, it.name, RemovalStatus.NO_KEY) }
        agentIds.map { agentId ->
            async {
                val result = sendOrQueue(agentId, SecureOrderPaths.REMOVE, body, deviceName = deviceName)
                removalOf(agentId, names[agentId] ?: agentId, result)
            }
        }.awaitAll() + noKey
    }

    private fun removalOf(agentId: String, agentName: String, result: OrderResult): ComputerRemoval = when (result) {
        OrderResult.Queued -> ComputerRemoval(agentId, agentName, RemovalStatus.QUEUED)
        OrderResult.UpdateComputer ->
            ComputerRemoval(agentId, agentName, RemovalStatus.REFUSED, UPDATE_COMPUTER_DETAIL)
        is OrderResult.NotSent -> ComputerRemoval(agentId, agentName, RemovalStatus.NOT_SAVED, result.detail)
        is OrderResult.Answered -> when (result.response.status) {
            in 200..299 -> ComputerRemoval(agentId, agentName, RemovalStatus.SENT)
            404 -> ComputerRemoval(agentId, agentName, RemovalStatus.REFUSED, UPDATE_COMPUTER_DETAIL)
            else -> ComputerRemoval(agentId, agentName, RemovalStatus.REFUSED)
        }
    }

    /** Takes a queued order out of the queue: it must not reach its agent any more. */
    suspend fun withdraw(requestId: String) {
        val userId = validUserId() ?: return
        withContext(io) { removeOrder(userId, requestId) }
    }

    /**
     * Sends the queue of [agentId] in order, and stops at the first order that
     * does not get an answer. Then it brings the approval ticket for the
     * agent, when this device holds one that no order of this pass brought.
     */
    suspend fun drain(agentId: String) {
        val lock = drainLocks.getOrPut(agentId) { Mutex() }
        val ticketWaits = lock.withLock {
            // The gap to the next pass counts from the end of this one, as on web and iOS.
            try {
                sendQueued(agentId)
                bringTicket(agentId)
            } finally {
                lastDrainMs[agentId] = nowMs()
            }
        }
        if (isOnline(agentId) && (ticketWaits || hasOrders(agentId))) scheduleRetry(agentId)
    }

    /**
     * Opens the request channel of [agentId] only for the approval ticket that
     * this device holds for it: the open request brings the ticket. True when
     * the ticket still waits after that.
     */
    private suspend fun bringTicket(agentId: String): Boolean = withContext(io) {
        if (!holdsTicket(agentId)) return@withContext false
        val params = try {
            dialer.paramsFor(agentId, Purpose.REQUESTS)
        } catch (e: SecureChannelBlockedException) {
            null
        }
        if (params?.approvalTicket == null) return@withContext false
        var answer = open(agentId, params, freshToken = false)
        if (answer?.status == 401) answer = open(agentId, params, freshToken = true)
        // An open result ok and the refusal of the ticket both end it. Every other answer keeps it.
        holdsTicket(agentId)
    }

    private suspend fun open(agentId: String, params: SecureConnectionParams, freshToken: Boolean): SecureResponse? {
        val token = token(agentId, freshToken) ?: return SecureResponse.detail(503, OFFLINE_DETAIL)
        return channels.open(agentId, secureRelayUrl(relayUrl, agentId, Purpose.REQUESTS, token), params)
    }

    private suspend fun sendQueued(agentId: String) {
        while (true) {
            val userId = validUserId() ?: return
            val entry = withContext(io) { liveOrders(userId) }.firstOrNull { it.agent_id == agentId } ?: return
            val response = call(agentId, methodFor(entry.path), entry.path, entry.body, entry.request_id)
            if (keepsOrder(response)) return
            withContext(io) { removeOrder(userId, entry.request_id) }
            answers.remove(entry.request_id)?.complete(response)
        }
    }

    /** One more pass for [agentId] after [delayMs], unless one already waits. */
    private fun scheduleRetry(agentId: String, delayMs: Long = RETRY_AFTER_MS) {
        if (retryJobs.containsKey(agentId)) return
        val userId = validUserId() ?: return
        val job = scope.launch(start = CoroutineStart.LAZY) {
            delay(delayMs)
            retryJobs.remove(agentId, coroutineContext.job)
            if (drainLocks[agentId]?.isLocked == true) return@launch
            if (validUserId() == userId && isOnline(agentId) && (hasOrders(agentId) || holdsTicket(agentId))) {
                drain(agentId)
            }
        }
        if (retryJobs.putIfAbsent(agentId, job) == null) job.start() else job.cancel()
    }

    private fun cancelRetries() {
        for (agentId in retryJobs.keys) retryJobs.remove(agentId)?.cancel()
    }

    private fun holdsTicket(agentId: String): Boolean = agentId in manager.snapshot.value.approvalTickets

    private suspend fun hasOrders(agentId: String): Boolean {
        val userId = validUserId() ?: return false
        return withContext(io) { liveOrders(userId) }.any { it.agent_id == agentId }
    }

    private enum class Enqueued { ADDED, FULL, FAILED }

    private fun enqueue(userId: String, entry: QueuedOrder): Enqueued = synchronized(queueLock) {
        val live = liveOrders(userId)
        if (live.size >= MAX_QUEUED_ORDERS) return Enqueued.FULL
        if (save(userId, live + entry)) Enqueued.ADDED else Enqueued.FAILED
    }

    private fun removeOrder(userId: String, requestId: String) = synchronized(queueLock) {
        val live = liveOrders(userId)
        val left = live.filterNot { it.request_id == requestId }
        if (left.size != live.size) save(userId, left)
    }

    private fun save(userId: String, orders: List<QueuedOrder>): Boolean = try {
        store.saveOrders(userId, orders)
        true
    } catch (e: Exception) {
        false
    }

    /** The queue of the account, without the entries that are too old. */
    private fun liveOrders(userId: String): List<QueuedOrder> = synchronized(queueLock) {
        val stored = try {
            store.orders(userId)
        } catch (e: Exception) {
            return emptyList()
        }
        val oldest = nowMs() - MAX_ORDER_AGE_MS
        val live = stored.filter { it.created_at >= oldest && isValidAgentId(it.agent_id) }
        if (live.size != stored.size) save(userId, live)
        live
    }

    private suspend fun token(agentId: String, fresh: Boolean): String? {
        val userId = validUserId() ?: return null
        val key = userId + "\n" + agentId
        if (!fresh) tokens[key]?.takeIf { nowMs() - it.second < TOKEN_REUSE_MS }?.let { return it.first }
        val minted = try {
            agentRepository.getMobileTokensForAgent(
                agentId,
                mobileDeviceId = deviceIdentityStore.getOrCreateDeviceId(),
                mobileDeviceName = deviceIdentityStore.getDeviceName(),
            ).access_token
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            return null
        }
        tokens[key] = minted to nowMs()
        return minted
    }

    private fun cannotReadOrders(agentId: String): Boolean =
        agentRepository.observeAgents().value.firstOrNull { it.agent_id == agentId }?.supports_device_orders == false

    /**
     * The online event does not carry the capability, so the list can be
     * stale just after the user updated the computer: read it again once.
     */
    private suspend fun cannotReadOrdersAfterRefresh(agentId: String): Boolean {
        if (!cannotReadOrders(agentId)) return false
        try {
            agentRepository.refreshAgents()
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            // The cached entry stands.
        }
        return cannotReadOrders(agentId)
    }

    private fun isOnline(agentId: String): Boolean =
        agentRepository.observeAgents().value.firstOrNull { it.agent_id == agentId }?.online == true

    private fun validUserId(): String? = currentUserId()?.takeIf(::isValidUserId)

    /** A request ID for [sendOrQueue], for a caller that may [withdraw] the order. */
    fun newRequestId(): String = randomBytes(REQUEST_ID_BYTES).toByteString().hex()

    companion object {
        const val NOT_PINNED_DETAIL = "This device has no key for this computer."
        const val QUEUE_FULL_DETAIL =
            "This change was not saved: too many changes wait for computers that are offline. Try again later."
        const val NOT_KEPT_DETAIL = "The change could not be saved on this device. Try again when the computer is online."
        const val UPDATE_COMPUTER_DETAIL = "Update Mobaide on this computer."
        private const val OFFLINE_DETAIL = "Agent is offline"

        const val MAX_QUEUED_ORDERS = 200
        const val MAX_ORDER_AGE_MS = 30L * 24 * 60 * 60 * 1000
        private const val REQUEST_ID_BYTES = 16

        // A minted agent token lives 60 minutes on the relay.
        private const val TOKEN_REUSE_MS = 10L * 60 * 1000

        // The agent list can show an agent online for a long time: one try in this time.
        private const val RETRY_AFTER_MS = 30_000L

        /** The settings order is a PUT; the add and remove orders are POSTs. */
        fun methodFor(path: String): String = if (path == SecureOrderPaths.SETTINGS) "PUT" else "POST"

        /**
         * An order leaves the queue only after an answer of the agent inside
         * the secure channel with 2xx, 400, 403, 404 or 409. Every other
         * answer (401, 405, 408, 422, 429, 5xx) keeps it, and so does no
         * answer: a close, an open result, a time limit, or any answer that
         * this app made itself. It goes away after 30 days.
         */
        fun keepsOrder(response: SecureResponse): Boolean =
            !response.fromAgent || (response.status !in 200..299 && response.status !in DROP_STATUSES)

        private val DROP_STATUSES = setOf(400, 403, 404, 409)

        /** The `detail` of an answer body, or null. */
        fun detailOf(response: SecureResponse): String? =
            ((response.body as? JsonObject)?.get("detail") as? JsonPrimitive)?.takeIf { it.isString }?.content
    }
}
