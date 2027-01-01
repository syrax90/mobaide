package com.mobaide.app.ui.chat

import android.content.ActivityNotFoundException
import android.content.Context
import android.content.Intent
import android.os.Build
import android.text.format.DateFormat
import android.text.format.DateUtils
import android.widget.Toast
import androidx.compose.ui.hapticfeedback.HapticFeedback
import androidx.compose.ui.hapticfeedback.HapticFeedbackType
import androidx.core.net.toUri
import com.mobaide.app.data.chat.ChatBackgroundWork
import com.mobaide.app.data.chat.ChatCost
import com.mobaide.app.data.chat.ChatPlanLevel
import com.mobaide.app.data.chat.ChatPlanMeter
import com.mobaide.app.data.chat.ChatRetry
import com.mobaide.app.data.chat.ChatState
import com.mobaide.app.data.chat.ChatStatus
import com.mobaide.app.data.chat.ChatUsage
import com.mobaide.app.ui.chat.markdown.Markdown
import com.mobaide.app.ui.common.copyToClipboard
import com.mobaide.app.ui.util.openUrlInCustomTab
import java.text.NumberFormat
import java.time.Instant
import java.time.LocalDateTime
import java.time.OffsetDateTime
import java.time.ZoneId
import java.time.ZoneOffset
import java.util.Date
import java.util.Locale
import kotlin.math.roundToInt

enum class ChatStatusTone { Muted, Accent, Danger }

/** [spoken]: what screen readers announce; by default without the ticking elapsed time. */
data class ChatStatusLine(
    val text: String,
    val tone: ChatStatusTone,
    val spoken: String = text.substringBefore(" · "),
)

/**
 * The top bar's second line: the first matching condition wins. [reconnecting]
 * is the text while not live: the blocking state of the computer when there is
 * one. [clock] formats a local time of day.
 */
fun chatStatusLine(
    live: Boolean,
    state: ChatState,
    nowMs: Long,
    reconnecting: String = "Reconnecting…",
    clock: (Long) -> String,
): ChatStatusLine = when {
    !live -> ChatStatusLine(reconnecting, ChatStatusTone.Muted)
    state.requests.isNotEmpty() -> ChatStatusLine("Waiting for you", ChatStatusTone.Accent)
    state.status == ChatStatus.STARTING -> ChatStatusLine("Starting…", ChatStatusTone.Muted)
    state.status == ChatStatus.LOADING -> ChatStatusLine("Opening the session…", ChatStatusTone.Muted)
    state.cancelling -> ChatStatusLine("Stopping…", ChatStatusTone.Muted)
    state.status == ChatStatus.RUNNING && state.retry != null -> {
        val text = retryStatusText(state.retry, clock)
        ChatStatusLine(text, ChatStatusTone.Muted, spoken = text)
    }
    state.status == ChatStatus.RUNNING -> {
        val elapsed = parseIsoMillis(state.turnStartedAt)?.let { formatElapsed(nowMs - it) }
        // The turn waits only on background work it started (a Copilot async shell).
        val label = if (state.background == ChatBackgroundWork.WAITING) "Background task" else "Working"
        ChatStatusLine(if (elapsed != null) "$label · $elapsed" else label, ChatStatusTone.Muted)
    }
    state.status == ChatStatus.ERROR -> ChatStatusLine("Stopped", ChatStatusTone.Danger)
    state.status == ChatStatus.STOPPED -> ChatStatusLine("Session closed", ChatStatusTone.Muted)
    // The turn ended but left work running; the composer still takes a message.
    state.background == ChatBackgroundWork.WORKING -> ChatStatusLine("Working in background", ChatStatusTone.Muted)
    state.background == ChatBackgroundWork.WAITING -> ChatStatusLine("Background task", ChatStatusTone.Muted)
    else -> ChatStatusLine("Ready", ChatStatusTone.Muted)
}

/**
 * "Retry 2 at 14:05 · Rate limit": the model call failed and the agent retries it then.
 * The time comes first: a narrow header cuts the end of the line.
 */
fun retryStatusText(retry: ChatRetry, clock: (Long) -> String): String {
    val reason = when (retry.reason) {
        ChatRetry.RATE_LIMIT -> "Rate limit"
        ChatRetry.OVERLOADED -> "Model overloaded"
        // Not the agent's message: it can be long.
        else -> "Model error"
    }
    val at = parseIsoMillis(retry.retryAt)?.let { " at ${clock(it)}" }.orEmpty()
    return "Retry ${retry.attempt}$at · $reason"
}

/** A time of day in local time, in the user's 12/24-hour setting. */
fun localTimeOfDay(context: Context, epochMs: Long): String = DateFormat.getTimeFormat(context).format(Date(epochMs))

/** "12s", "3m 05s", "1h 02m". */
fun formatElapsed(ms: Long): String {
    val total = (ms.coerceAtLeast(0) / 1000)
    val hours = total / 3600
    val minutes = (total % 3600) / 60
    val seconds = total % 60
    return when {
        hours > 0 -> "${hours}h ${"%02d".format(Locale.ROOT, minutes)}m"
        minutes > 0 -> "${minutes}m ${"%02d".format(Locale.ROOT, seconds)}s"
        else -> "${seconds}s"
    }
}

fun parseIsoMillis(iso: String?): Long? {
    if (iso.isNullOrBlank()) return null
    return runCatching { OffsetDateTime.parse(iso).toInstant().toEpochMilli() }.getOrNull()
        ?: runCatching { Instant.parse(iso).toEpochMilli() }.getOrNull()
        ?: runCatching { LocalDateTime.parse(iso).toInstant(ZoneOffset.UTC).toEpochMilli() }.getOrNull()
}

/** The queued automatic continue, at the device's local time (the date first when not today). */
fun limitWaitText(continuesAt: String?, nowMs: Long, context: Context): String {
    val at = parseIsoMillis(continuesAt)
        ?: return "Usage limit reached. Continues automatically when it resets."
    return "Usage limit reached. Continues automatically at ${localDateTime(context, at, nowMs)}."
}

/** A local time of day, with the date first when it is not today. */
private fun localDateTime(context: Context, at: Long, nowMs: Long): String {
    val time = localTimeOfDay(context, at)
    val zone = ZoneId.systemDefault()
    val sameDay = Instant.ofEpochMilli(at).atZone(zone).toLocalDate() ==
        Instant.ofEpochMilli(nowMs).atZone(zone).toLocalDate()
    if (sameDay) return time
    val day = DateUtils.formatDateTime(
        context,
        at,
        DateUtils.FORMAT_SHOW_DATE or DateUtils.FORMAT_ABBREV_MONTH or DateUtils.FORMAT_NO_YEAR,
    )
    return "$day, $time"
}

/** The plan limits that have not reset yet: after its reset, a used percent is out of date. */
fun currentPlanMeters(meters: List<ChatPlanMeter>, nowMs: Long): List<ChatPlanMeter> =
    meters.filter { meter -> parseIsoMillis(meter.resetsAt)?.let { it > nowMs } ?: true }

/** The limit the top bar warns about: the fullest one at warning level. */
fun planAlert(meters: List<ChatPlanMeter>): ChatPlanMeter? =
    meters.filter { it.level != ChatPlanLevel.Ok }.maxByOrNull { it.percent }

/** "5h", "7d". */
fun shortWindow(minutes: Int): String = when {
    minutes % 1440 == 0 -> "${minutes / 1440}d"
    minutes % 60 == 0 -> "${minutes / 60}h"
    else -> "${minutes}m"
}

/** "Resets 5:30 PM", with the date first when it is not today; null without a reset time. */
fun planResetText(meter: ChatPlanMeter, nowMs: Long, context: Context): String? =
    parseIsoMillis(meter.resetsAt)?.let { "Resets ${localDateTime(context, it, nowMs)}" }

fun usageFraction(usage: ChatUsage): Float =
    if (usage.size <= 0) 0f else (usage.used.toFloat() / usage.size).coerceIn(0f, 1f)

fun usagePercent(usage: ChatUsage): Int = (usageFraction(usage) * 100).roundToInt()

fun formatUsage(usage: ChatUsage): String {
    val numbers = NumberFormat.getIntegerInstance(Locale.US)
    return "${numbers.format(usage.used)} of ${numbers.format(usage.size)} tokens (${usagePercent(usage)} %)"
}

fun formatCost(cost: ChatCost): String = if (cost.currency.equals("USD", ignoreCase = true)) {
    "≈ $" + "%.2f".format(Locale.US, cost.amount)
} else {
    "≈ " + "%.2f".format(Locale.US, cost.amount) + " " + cost.currency
}

/** Opens http, https and mailto links outside the app; anything else is ignored. */
fun openExternalLink(context: Context, url: String) {
    if (!Markdown.isSafeUrl(url)) return
    val trimmed = url.trim()
    if (trimmed.lowercase().startsWith("mailto:")) {
        try {
            context.startActivity(Intent(Intent.ACTION_VIEW, trimmed.toUri()).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
        } catch (_: ActivityNotFoundException) {
        }
    } else {
        openUrlInCustomTab(context, trimmed)
    }
}

fun copyWithFeedback(context: Context, haptic: HapticFeedback, label: String, text: String) {
    context.copyToClipboard(label = label, text = text)
    haptic.performHapticFeedback(HapticFeedbackType.LongPress)
    // Android 13+ shows its own clipboard confirmation.
    if (Build.VERSION.SDK_INT < Build.VERSION_CODES.TIRAMISU) {
        Toast.makeText(context, "Copied", Toast.LENGTH_SHORT).show()
    }
}
