package com.mobaide.app.ui.common

import android.content.Context
import android.text.format.DateFormat
import com.mobaide.app.ui.chat.parseIsoMillis
import java.util.Date

/** The short local date and time of the device, with its 12- or 24-hour setting. */
fun shortDateTime(context: Context, timeMs: Long): String {
    val date = Date(timeMs)
    return "${DateFormat.getDateFormat(context).format(date)} ${DateFormat.getTimeFormat(context).format(date)}"
}

/** [shortDateTime] of an ISO time from the relay; an unreadable one shows as it came. */
fun relayDateTime(context: Context, iso: String): String =
    parseIsoMillis(iso)?.let { shortDateTime(context, it) } ?: iso
