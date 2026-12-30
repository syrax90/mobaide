package com.mobaide.app.ui.chat

import androidx.activity.ComponentActivity
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.junit4.createAndroidComposeRule
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import com.mobaide.app.data.chat.ChatPlanLevel
import com.mobaide.app.data.chat.ChatPlanMeter
import com.mobaide.app.data.chat.ChatUsage
import com.mobaide.app.ui.theme.MobaideTheme
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

/** The top bar warns about the fullest plan limit that is close and has not reset yet. */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [33])
class ChatPlanUsageTest {

    @get:Rule
    val composeRule = createAndroidComposeRule<ComponentActivity>()

    private val meters = listOf(
        ChatPlanMeter("5-hour limit", 97, 300, ChatPlanLevel.Danger, "2026-11-07T12:00:00+00:00"),
        ChatPlanMeter("Weekly limit", 85, 10_080, ChatPlanLevel.Warning, "2026-11-07T13:00:00+00:00"),
        ChatPlanMeter("Opus weekly", 12, 10_080, ChatPlanLevel.Ok, null),
    )

    private fun at(iso: String) = currentPlanMeters(meters, parseIsoMillis(iso)!!)

    @Test
    fun aLimitPastItsReset_isGone_andTheNextFullestTakesTheWarning() {
        val before = at("2026-11-07T11:59:59+00:00")
        assertEquals(meters, before)
        assertEquals("5-hour limit", planAlert(before)?.label)
        assertEquals("5-hour limit", planAlert(before.reversed())?.label)

        assertEquals("Weekly limit", planAlert(at("2026-11-07T12:00:00+00:00"))?.label)

        val after = at("2026-11-07T14:00:00+00:00")
        assertEquals(listOf("Opus weekly"), after.map { it.label })
        assertNull(planAlert(after))
    }

    @Test
    fun aMenuOpenWhileTheLastLimitGoes_staysClosedWhenTheContextUseArrives() {
        var usage by mutableStateOf<ChatUsage?>(null)
        var planUsage by mutableStateOf(listOf(meters.first().copy(resetsAt = null)))
        composeRule.setContent {
            MobaideTheme(darkTheme = true) { ChatUsageIndicator(usage, planUsage = planUsage) }
        }
        composeRule.onNodeWithContentDescription("5-hour limit: 97 percent used").performClick()
        composeRule.onNodeWithText("97% used").assertExists()

        planUsage = emptyList()
        composeRule.onNodeWithText("97% used").assertDoesNotExist()
        usage = ChatUsage(used = 50_000, size = 200_000, cost = null)

        val button = composeRule.onNodeWithContentDescription("Context used: 25 percent").assertExists()
        composeRule.onNodeWithText("tokens", substring = true).assertDoesNotExist()
        button.performClick()
        composeRule.onNodeWithText("tokens", substring = true).assertExists()
    }
}
