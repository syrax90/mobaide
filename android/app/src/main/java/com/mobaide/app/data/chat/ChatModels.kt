package com.mobaide.app.data.chat

import androidx.compose.runtime.Immutable
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.doubleOrNull
import kotlinx.serialization.json.longOrNull

object ChatStatus {
    const val STARTING = "starting"
    const val LOADING = "loading"
    const val READY = "ready"
    const val RUNNING = "running"
    const val ERROR = "error"
    const val STOPPED = "stopped"

    private val KNOWN = setOf(STARTING, LOADING, READY, RUNNING, ERROR, STOPPED)

    fun normalize(raw: String?): String = if (raw in KNOWN) raw!! else READY
}

/** Work a finished turn left running; null when nothing runs (or for an unknown value). */
object ChatBackgroundWork {
    // A workflow or a sub-agent.
    const val WORKING = "working"
    // Only a background shell, a monitor or a scheduled wakeup.
    const val WAITING = "waiting"

    fun normalize(raw: String?): String? = raw?.takeIf { it == WORKING || it == WAITING }
}

@Immutable
data class ChatAgentInfo(val name: String?, val title: String?, val version: String?)

@Immutable
data class ChatConfigValue(
    val value: String,
    val name: String,
    val description: String?,
    val group: String?,
)

@Immutable
data class ChatConfigOption(
    val id: String,
    val name: String,
    val description: String?,
    val category: String?,
    val isBoolean: Boolean,
    val selectValue: String?,
    val boolValue: Boolean,
    val options: List<ChatConfigValue>,
) {
    fun currentName(): String? = options.firstOrNull { it.value == selectValue }?.name ?: selectValue

    companion object {
        const val CATEGORY_MODE = "mode"
        const val CATEGORY_MODEL = "model"
        const val CATEGORY_THOUGHT = "thought_level"
    }
}

@Immutable
data class ChatSlashCommand(val name: String, val description: String, val hint: String?)

@Immutable
data class ChatCost(val amount: Double, val currency: String)

@Immutable
data class ChatUsage(val used: Long, val size: Long, val cost: ChatCost?)

/** How close a [ChatPlanMeter] is to its limit; an unknown value reads as [Ok]. */
enum class ChatPlanLevel { Ok, Warning, Danger }

/** One usage limit of the account's plan, such as the 5-hour limit. [percent] is 0-100, used. */
@Immutable
data class ChatPlanMeter(
    val label: String,
    val percent: Int,
    val windowMinutes: Int,
    val level: ChatPlanLevel,
    val resetsAt: String?,
)

@Immutable
data class ChatPlanEntry(val content: String, val status: String, val priority: String)

@Immutable
data class ChatQueuedMessage(val id: String, val text: String, val images: Int)

/** An automatic continue that waits in the queue (as [queueId]) for a usage limit to reset. */
@Immutable
data class ChatLimitWait(val queueId: String, val resetsAt: String?, val continuesAt: String, val limitType: String?)

/**
 * The running turn waits to retry a failed model call. [reason] is an open string:
 * [RATE_LIMIT], [OVERLOADED], or anything else (read as a generic model error).
 */
@Immutable
data class ChatRetry(val attempt: Int, val retryAt: String?, val reason: String, val message: String?) {
    companion object {
        const val RATE_LIMIT = "rate_limit"
        const val OVERLOADED = "overloaded"
    }
}

@Immutable
data class ChatPermissionOption(val id: String, val name: String, val kind: String) {
    val isAllow: Boolean get() = kind.startsWith("allow")
    val isReject: Boolean get() = kind.startsWith("reject")
}

@Immutable
data class ChatFormOption(val value: String, val label: String, val description: String?)

enum class ChatFieldType { Select, MultiSelect, Text, Boolean, Number, Integer, Unknown }

@Immutable
data class ChatFormField(
    val key: String,
    val title: String,
    val description: String?,
    val required: Boolean,
    val type: ChatFieldType,
    val options: List<ChatFormOption>,
    val default: JsonElement?,
)

@Immutable
sealed interface ChatRequest {
    val id: String
    val toolCallId: String?
    val title: String

    data class Permission(
        override val id: String,
        override val toolCallId: String?,
        override val title: String,
        val toolKind: String,
        val subtitle: String?,
        val content: List<ChatContentPart>,
        val options: List<ChatPermissionOption>,
    ) : ChatRequest

    data class Form(
        override val id: String,
        override val toolCallId: String?,
        override val title: String,
        val fields: List<ChatFormField>,
    ) : ChatRequest

    /**
     * Sign-in to the coding agent on the PC. [stage] `choose` offers [methods];
     * `waiting` runs one: open [url], enter [userCode] there, or paste the code
     * the page shows into [input].
     */
    data class SignIn(
        override val id: String,
        override val toolCallId: String?,
        override val title: String,
        val text: String,
        val stage: String,
        val methods: List<ChatSignInMethod>,
        val url: String?,
        val userCode: String?,
        val input: ChatSignInInput?,
        val busy: Boolean,
        val error: String?,
    ) : ChatRequest {
        val waiting: Boolean get() = stage == STAGE_WAITING

        companion object {
            const val STAGE_WAITING = "waiting"
        }
    }

    data class Other(
        override val id: String,
        override val toolCallId: String?,
        override val title: String,
    ) : ChatRequest
}

data class ChatSignInMethod(val id: String, val name: String, val description: String)

data class ChatSignInInput(val label: String, val secret: Boolean)

@Immutable
sealed interface ChatContentPart {
    data class Text(val text: String, val truncated: Boolean) : ChatContentPart
    data class Diff(
        val path: String,
        val newFile: Boolean,
        val diff: String,
        val added: Int,
        val removed: Int,
        val truncated: Boolean,
    ) : ChatContentPart
    data class Image(val mime: String, val data: String?) : ChatContentPart
    data class Link(val uri: String, val name: String) : ChatContentPart
    data class Resource(val uri: String, val name: String, val text: String?) : ChatContentPart
    data class Terminal(val terminalId: String) : ChatContentPart
}

@Immutable
data class ChatAttachment(val isImage: Boolean, val label: String)

@Immutable
data class ChatLocation(val path: String, val line: Long?) {
    val label: String get() = if (line != null) "$path:$line" else path
}

object ToolKind {
    private val KNOWN = setOf(
        "read", "edit", "delete", "move", "search", "execute", "think", "fetch", "switch_mode", "other",
    )

    fun normalize(raw: String?): String = if (raw in KNOWN) raw!! else "other"
}

object SubagentState {
    const val RUNNING = "running"
    const val REQUIRES_ACTION = "requires_action"
    const val IDLE = "idle"
    const val UNKNOWN = "unknown"

    private val KNOWN = setOf(RUNNING, REQUIRES_ACTION, IDLE, UNKNOWN)

    fun normalize(raw: String?): String = if (raw in KNOWN) raw!! else UNKNOWN
}

object ToolStatus {
    const val PENDING = "pending"
    const val IN_PROGRESS = "in_progress"
    const val COMPLETED = "completed"
    const val FAILED = "failed"
    const val CANCELLED = "cancelled"
}

@Immutable
sealed interface ChatItem {
    val id: String

    data class User(
        override val id: String,
        val text: String,
        val attachments: List<ChatAttachment>,
    ) : ChatItem

    /** [forkPoint]: the final answer of a finished turn, which `fork` can keep the chat up to. */
    data class Agent(override val id: String, val text: String, val forkPoint: Boolean = false) : ChatItem

    data class Thought(override val id: String, val text: String) : ChatItem

    data class Tool(
        override val id: String,
        val title: String,
        val kind: String,
        val status: String,
        val subtitle: String?,
        val locations: List<ChatLocation>,
        val content: List<ChatContentPart>,
        val input: String?,
        /** The subagent that owns this call; its card shows it instead of the main flow. */
        val subagentId: String? = null,
        /**
         * The checked card of a completed `show_card` call; null on every other item
         * and for a card this client must not draw (the row then shows the card's
         * text version from [content]).
         */
        val card: ChatCard? = null,
        /**
         * The item has a `card` that this client does not draw (a newer catalog,
         * or over a limit): it shows as a tool row, but it is still part of the
         * answer and no step.
         */
        val unreadCard: Boolean = false,
    ) : ChatItem {
        val diffAdded: Int get() = content.sumOf { (it as? ChatContentPart.Diff)?.added ?: 0 }
        val diffRemoved: Int get() = content.sumOf { (it as? ChatContentPart.Diff)?.removed ?: 0 }
        val hasDiff: Boolean get() = content.any { it is ChatContentPart.Diff }
    }

    /** A subagent the agent started, shown as a card with its own tool calls and nested subagents. */
    data class Subagent(
        override val id: String,
        val subagentId: String,
        val parentSubagentId: String?,
        val title: String,
        val description: String?,
        val task: String?,
        val state: String,
        val stopReason: String?,
        val result: String?,
        val canCancel: Boolean,
        val plan: List<ChatPlanEntry>,
    ) : ChatItem

    data class Notice(
        override val id: String,
        val severity: String,
        val title: String,
        val text: String,
    ) : ChatItem

    data class Compaction(override val id: String, val status: String, val text: String) : ChatItem

    data class TurnEnd(override val id: String, val stopReason: String, val text: String) : ChatItem

    data class Error(override val id: String, val text: String) : ChatItem
}

/** The item with [extra] appended to its text, or null when the type carries no text. */
fun ChatItem.appendText(extra: String): ChatItem? = when (this) {
    is ChatItem.User -> copy(text = text + extra)
    is ChatItem.Agent -> copy(text = text + extra)
    is ChatItem.Thought -> copy(text = text + extra)
    is ChatItem.Notice -> copy(text = text + extra)
    is ChatItem.Compaction -> copy(text = text + extra)
    is ChatItem.TurnEnd -> copy(text = text + extra)
    is ChatItem.Error -> copy(text = text + extra)
    is ChatItem.Tool -> null
    is ChatItem.Subagent -> null
}

@Immutable
data class ChatState(
    val status: String = ChatStatus.STARTING,
    val error: String? = null,
    val agent: ChatAgentInfo? = null,
    val title: String? = null,
    val cwd: String? = null,
    val acpSessionId: String? = null,
    val config: List<ChatConfigOption> = emptyList(),
    val commands: List<ChatSlashCommand> = emptyList(),
    val usage: ChatUsage? = null,
    val plan: List<ChatPlanEntry> = emptyList(),
    val requests: List<ChatRequest> = emptyList(),
    val queue: List<ChatQueuedMessage> = emptyList(),
    // The queue waits for the user's next message (a restart cut the last turn).
    val queueHeld: Boolean = false,
    val promptImages: Boolean = false,
    // The agent lists the session's files for `@` suggestions and takes `mentions`.
    val promptMentions: Boolean = false,
    val turnStartedAt: String? = null,
    val cancelling: Boolean = false,
    // The agent takes a message during a running turn ("Send now" on queued messages).
    val steering: Boolean = false,
    // A [ChatBackgroundWork] value while the turn has ended but its work still runs.
    val background: String? = null,
    val limitWait: ChatLimitWait? = null,
    val retry: ChatRetry? = null,
    // Shortest window first; empty when the agent reports no plan limits.
    val planUsage: List<ChatPlanMeter> = emptyList(),
    // The agent takes `new_conversation`; an older one leaves the key out.
    val newConversation: Boolean = false,
    // The prompts the agent predicts the user sends next, most likely first.
    val promptSuggestions: List<String> = emptyList(),
    // The agent takes `fork` of the whole chat, and at an answer marked `fork_point`;
    // an older one leaves the key out.
    val forkChat: Boolean = false,
    val forkAtAnswer: Boolean = false,
)

/** Lenient decoding of the agent's JSON: a malformed field never drops its whole frame. */
internal object ChatJson {

    fun state(obj: JsonObject): ChatState = ChatState(
        status = ChatStatus.normalize(obj.str("status")),
        error = obj.str("error"),
        agent = obj.obj("agent")?.let {
            ChatAgentInfo(name = it.str("name"), title = it.str("title"), version = it.str("version"))
        },
        title = obj.str("title"),
        cwd = obj.str("cwd"),
        acpSessionId = obj.str("acp_session_id"),
        config = obj.objects("config").mapNotNull(::configOption),
        commands = obj.objects("commands").mapNotNull { cmd ->
            val name = cmd.str("name")?.takeIf { it.isNotBlank() } ?: return@mapNotNull null
            ChatSlashCommand(name = name, description = cmd.str("description").orEmpty(), hint = cmd.str("hint"))
        },
        usage = obj.obj("usage")?.let { usage ->
            val used = usage.long("used") ?: return@let null
            val size = usage.long("size") ?: return@let null
            ChatUsage(
                used = used,
                size = size,
                cost = usage.obj("cost")?.let { cost ->
                    val amount = cost.double("amount") ?: return@let null
                    ChatCost(amount, cost.str("currency") ?: "USD")
                },
            )
        },
        plan = obj.objects("plan").mapNotNull(::planEntry),
        requests = obj.objects("requests").mapNotNull(::request),
        queue = obj.objects("queue").mapNotNull { q ->
            val id = q.str("id") ?: return@mapNotNull null
            ChatQueuedMessage(id = id, text = q.str("text").orEmpty(), images = q.long("images")?.toInt() ?: 0)
        },
        queueHeld = obj.bool("queue_held") == true,
        promptImages = obj.obj("prompt_caps")?.bool("image") == true,
        promptMentions = obj.obj("prompt_caps")?.bool("mentions") == true,
        turnStartedAt = obj.str("turn_started_at"),
        cancelling = obj.bool("cancelling") == true,
        steering = obj.bool("steering") == true,
        background = ChatBackgroundWork.normalize(obj.str("background")),
        limitWait = obj.obj("limit_wait")?.let { wait ->
            val queueId = wait.str("queue_id") ?: return@let null
            val continuesAt = wait.str("continues_at") ?: return@let null
            ChatLimitWait(queueId, wait.str("resets_at"), continuesAt, wait.str("limit_type"))
        },
        retry = obj.obj("retry")?.let { retry ->
            val attempt = retry.long("attempt")?.takeIf { it >= 1 }?.coerceAtMost(Int.MAX_VALUE.toLong())?.toInt() ?: return@let null
            ChatRetry(
                attempt = attempt,
                retryAt = retry.str("retry_at"),
                reason = retry.str("reason").orEmpty(),
                message = retry.str("message")?.takeIf { it.isNotBlank() },
            )
        },
        planUsage = obj.obj("plan_usage")?.objects("meters").orEmpty().mapNotNull(::planMeter),
        newConversation = obj.bool("new_conversation") == true,
        promptSuggestions = obj.objects("prompt_suggestions").mapNotNull { suggestion ->
            suggestion.str("text")?.takeIf { it.isNotBlank() }
        },
        forkChat = obj.obj("fork")?.bool("chat") == true,
        forkAtAnswer = obj.obj("fork")?.bool("at_answer") == true,
    )

    private fun planMeter(meter: JsonObject): ChatPlanMeter? {
        val label = meter.str("label") ?: return null
        val percent = meter.long("percent") ?: return null
        val windowMinutes = meter.long("window_minutes")?.takeIf { it > 0 } ?: return null
        return ChatPlanMeter(
            label = label,
            percent = percent.coerceIn(0, 100).toInt(),
            windowMinutes = windowMinutes.coerceAtMost(Int.MAX_VALUE.toLong()).toInt(),
            level = when (meter.str("level")) {
                "warning" -> ChatPlanLevel.Warning
                "danger" -> ChatPlanLevel.Danger
                else -> ChatPlanLevel.Ok
            },
            resetsAt = meter.str("resets_at"),
        )
    }

    private fun planEntry(entry: JsonObject): ChatPlanEntry? {
        val content = entry.str("content") ?: return null
        return ChatPlanEntry(
            content = content,
            status = entry.str("status") ?: "pending",
            priority = entry.str("priority") ?: "medium",
        )
    }

    private fun configOption(obj: JsonObject): ChatConfigOption? {
        val id = obj.str("id") ?: return null
        val type = obj.str("type")
        if (type != "select" && type != "boolean") return null
        val value = obj["value"] as? JsonPrimitive
        return ChatConfigOption(
            id = id,
            name = obj.str("name") ?: id,
            description = obj.str("description"),
            category = obj.str("category"),
            isBoolean = type == "boolean",
            selectValue = value?.takeIf { it.isString }?.content,
            boolValue = value?.takeIf { !it.isString }?.booleanOrNull == true,
            options = obj.objects("options").mapNotNull { opt ->
                val v = opt.str("value") ?: return@mapNotNull null
                ChatConfigValue(
                    value = v,
                    name = opt.str("name") ?: v,
                    description = opt.str("description"),
                    group = opt.str("group"),
                )
            },
        )
    }

    private fun request(obj: JsonObject): ChatRequest? {
        val id = obj.str("id") ?: return null
        val toolCallId = obj.str("tool_call_id")
        val title = obj.str("title").orEmpty()
        return when (obj.str("kind")) {
            "permission" -> ChatRequest.Permission(
                id = id,
                toolCallId = toolCallId,
                title = title,
                toolKind = ToolKind.normalize(obj.str("tool_kind")),
                subtitle = obj.str("subtitle"),
                content = obj.objects("content").mapNotNull(::contentPart),
                options = obj.objects("options").mapNotNull { opt ->
                    val optId = opt.str("id") ?: return@mapNotNull null
                    ChatPermissionOption(id = optId, name = opt.str("name") ?: optId, kind = opt.str("kind").orEmpty())
                },
            )
            "form" -> ChatRequest.Form(
                id = id,
                toolCallId = toolCallId,
                title = title,
                fields = obj.objects("fields").mapNotNull(::formField),
            )
            "sign_in" -> ChatRequest.SignIn(
                id = id,
                toolCallId = toolCallId,
                title = title,
                text = obj.str("text").orEmpty(),
                stage = obj.str("stage") ?: "choose",
                methods = obj.objects("methods").mapNotNull { method ->
                    val methodId = method.str("id") ?: return@mapNotNull null
                    ChatSignInMethod(
                        id = methodId,
                        name = method.str("name") ?: methodId,
                        description = method.str("description").orEmpty(),
                    )
                },
                url = obj.str("url")?.takeIf { it.startsWith("https://") },
                userCode = obj.str("user_code"),
                input = obj.obj("input")?.let { input ->
                    ChatSignInInput(label = input.str("label").orEmpty(), secret = input.bool("secret") == true)
                },
                busy = obj.bool("busy") == true,
                error = obj.str("error"),
            )
            else -> ChatRequest.Other(id = id, toolCallId = toolCallId, title = title)
        }
    }

    private fun formField(obj: JsonObject): ChatFormField? {
        val key = obj.str("key") ?: return null
        return ChatFormField(
            key = key,
            title = obj.str("title") ?: key,
            description = obj.str("description"),
            required = obj.bool("required") == true,
            type = when (obj.str("type")) {
                "select" -> ChatFieldType.Select
                "multiselect" -> ChatFieldType.MultiSelect
                "text" -> ChatFieldType.Text
                "boolean" -> ChatFieldType.Boolean
                "number" -> ChatFieldType.Number
                "integer" -> ChatFieldType.Integer
                else -> ChatFieldType.Unknown
            },
            options = obj.objects("options").mapNotNull { opt ->
                val value = opt.str("value") ?: return@mapNotNull null
                ChatFormOption(value = value, label = opt.str("label") ?: value, description = opt.str("description"))
            },
            default = obj["default"]?.takeIf { it !is JsonNull },
        )
    }

    fun contentPart(obj: JsonObject): ChatContentPart? = when (obj.str("type")) {
        "text" -> ChatContentPart.Text(text = obj.str("text").orEmpty(), truncated = obj.bool("truncated") == true)
        "diff" -> ChatContentPart.Diff(
            path = obj.str("path").orEmpty(),
            newFile = obj.bool("new_file") == true,
            diff = obj.str("diff").orEmpty(),
            added = obj.long("added")?.toInt() ?: 0,
            removed = obj.long("removed")?.toInt() ?: 0,
            truncated = obj.bool("truncated") == true,
        )
        "image" -> ChatContentPart.Image(mime = obj.str("mime").orEmpty(), data = obj.str("data"))
        "link" -> obj.str("uri")?.let { ChatContentPart.Link(uri = it, name = obj.str("name") ?: it) }
        "resource" -> obj.str("uri")?.let {
            ChatContentPart.Resource(uri = it, name = obj.str("name") ?: it, text = obj.str("text"))
        }
        "terminal" -> ChatContentPart.Terminal(terminalId = obj.str("terminal_id").orEmpty())
        else -> null
    }

    fun item(obj: JsonObject): ChatItem? {
        val id = obj.str("id") ?: return null
        return when (obj.str("type")) {
            "user" -> ChatItem.User(
                id = id,
                text = obj.str("text").orEmpty(),
                attachments = obj.objects("attachments").mapNotNull { att ->
                    when (att.str("kind")) {
                        "image" -> ChatAttachment(isImage = true, label = "Image")
                        "file" -> ChatAttachment(isImage = false, label = att.str("name") ?: "File")
                        else -> null
                    }
                },
            )
            "agent" -> ChatItem.Agent(
                id = id,
                text = obj.str("text").orEmpty(),
                forkPoint = obj.bool("fork_point") == true,
            )
            "thought" -> ChatItem.Thought(id = id, text = obj.str("text").orEmpty())
            "tool" -> {
                val rawCard = obj["card"] as? JsonObject
                val card = rawCard?.let(ChatCard::decode)
                ChatItem.Tool(
                    id = id,
                    title = obj.str("title").orEmpty(),
                    kind = ToolKind.normalize(obj.str("kind")),
                    status = obj.str("status") ?: ToolStatus.PENDING,
                    subtitle = obj.str("subtitle"),
                    locations = obj.objects("locations").mapNotNull { loc ->
                        val path = loc.str("path") ?: return@mapNotNull null
                        ChatLocation(path = path, line = loc.long("line"))
                    },
                    content = obj.objects("content").mapNotNull(::contentPart),
                    input = obj.str("input"),
                    subagentId = obj.str("subagent_id"),
                    card = card,
                    unreadCard = rawCard != null && card == null,
                )
            }
            "subagent" -> {
                val state = SubagentState.normalize(obj.str("state"))
                ChatItem.Subagent(
                    id = id,
                    subagentId = obj.str("subagent_id") ?: id.removePrefix("sa:"),
                    parentSubagentId = obj.str("parent_subagent_id"),
                    title = obj.str("title")?.takeIf { it.isNotBlank() } ?: "Subagent",
                    description = obj.str("description")?.takeIf { it.isNotBlank() },
                    task = obj.str("task")?.takeIf { it.isNotBlank() },
                    state = state,
                    stopReason = obj.str("stop_reason"),
                    result = obj.str("result")?.takeIf { it.isNotBlank() },
                    canCancel = obj.bool("can_cancel") == true,
                    plan = obj.objects("plan").mapNotNull(::planEntry),
                )
            }
            "notice" -> ChatItem.Notice(
                id = id,
                severity = obj.str("severity") ?: "info",
                title = obj.str("title").orEmpty(),
                text = obj.str("text").orEmpty(),
            )
            "compaction" -> ChatItem.Compaction(
                id = id,
                status = obj.str("status") ?: "completed",
                text = obj.str("text").orEmpty(),
            )
            "turn_end" -> ChatItem.TurnEnd(
                id = id,
                stopReason = obj.str("stop_reason").orEmpty(),
                text = obj.str("text").orEmpty(),
            )
            "error" -> ChatItem.Error(id = id, text = obj.str("text").orEmpty())
            else -> null
        }
    }
}

internal fun JsonObject.str(key: String): String? = (this[key] as? JsonPrimitive)?.takeIf { it.isString }?.content

internal fun JsonObject.bool(key: String): Boolean? =
    (this[key] as? JsonPrimitive)?.takeIf { !it.isString }?.booleanOrNull

internal fun JsonObject.long(key: String): Long? =
    (this[key] as? JsonPrimitive)?.takeIf { !it.isString }?.let { it.longOrNull ?: it.doubleOrNull?.toLong() }

internal fun JsonObject.double(key: String): Double? =
    (this[key] as? JsonPrimitive)?.takeIf { !it.isString }?.doubleOrNull

internal fun JsonObject.obj(key: String): JsonObject? = this[key] as? JsonObject

internal fun JsonObject.objects(key: String): List<JsonObject> =
    (this[key] as? JsonArray)?.mapNotNull { it as? JsonObject }.orEmpty()
