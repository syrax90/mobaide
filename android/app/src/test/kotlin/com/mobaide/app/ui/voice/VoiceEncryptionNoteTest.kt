package com.mobaide.app.ui.voice

import androidx.activity.ComponentActivity
import androidx.compose.ui.test.hasAnyAncestor
import androidx.compose.ui.test.hasTestTag
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.junit4.createAndroidComposeRule
import androidx.compose.ui.test.onNodeWithTag
import com.mobaide.app.data.network.dto.CloudVoiceLimits
import com.mobaide.app.data.network.dto.CloudVoiceStatus
import com.mobaide.app.data.network.dto.CloudVoiceUsage
import com.mobaide.app.data.network.dto.VoiceHostInfo
import com.mobaide.app.data.network.dto.VoiceModelInfo
import com.mobaide.app.data.network.dto.VoiceStatusResponse
import com.mobaide.app.data.voice.VoiceRoute
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

/**
 * Every place where the user can choose Mobaide Cloud says, before the first
 * recording, that its audio is not end-to-end encrypted.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [33])
class VoiceEncryptionNoteTest {

    @get:Rule
    val composeRule = createAndroidComposeRule<ComponentActivity>()

    private val cloudNote = hasText("Mobaide Cloud audio is not end-to-end encrypted", substring = true)

    private val cloud = CloudVoiceStatus(
        state = CloudVoiceStatus.STATE_READY,
        limits = CloudVoiceLimits(sample_rate = 16_000, max_seconds = 120, max_chunk_bytes = 65_536),
        usage = CloudVoiceUsage(used_seconds = 0, limit_seconds = 600, resets_at = "2026-12-24T00:00:00Z"),
        engines = emptyMap(),
    )
    private val notInstalled = VoiceStatusResponse(
        state = VoiceStatusResponse.STATE_NOT_INSTALLED,
        enabled = false,
        model = VoiceModelInfo(
            id = "parakeet",
            name = "Parakeet",
            languages = listOf("en"),
            download_bytes = 670_000_000,
            disk_bytes = 700_000_000,
            ram_bytes = 1_200_000_000,
        ),
        host = VoiceHostInfo(recommendation = "ok"),
    )

    @Test
    fun theFirstChoiceOfAnEngine_saysItOnTheCloudCard_andThatTheComputersVoiceIsEncrypted() {
        composeRule.setContent {
            VoiceEngineChooser(
                cloud = cloud,
                agentName = "workstation",
                localSupported = true,
                status = notInstalled,
                loadFailed = false,
                saving = false,
                saveError = null,
                onContinue = {},
                onNotNow = {},
                onHideMic = {},
            )
        }

        fun inCard(tag: String) = hasAnyAncestor(hasTestTag(tag))
        composeRule.onNode(cloudNote and inCard("voice_engine_card_cloud"), useUnmergedTree = true).assertExists()
        composeRule.onNode(
            hasText("workstation end-to-end encrypted", substring = true) and inCard("voice_engine_card_local"),
            useUnmergedTree = true,
        ).assertExists()
    }

    @Test
    fun theVoiceSettings_sayItForBothEngines_whateverIsChosen() {
        composeRule.setContent {
            VoiceEngineSetting(route = VoiceRoute.Local, localBlocker = null, saveError = null, onEngineChange = {})
        }

        composeRule.onNode(cloudNote and hasTestTag("voice_encryption_note")).assertExists()
        composeRule.onNode(
            hasTestTag("voice_encryption_note") and
                hasText("voice input on this computer is end-to-end encrypted", substring = true),
        ).assertExists()
    }

    @Test
    fun theSwitchToTheCloud_thatSkipsTheChooser_saysItToo() {
        composeRule.setContent {
            VoicePanel(
                status = notInstalled,
                agentName = "workstation",
                settings = false,
                action = VoiceActionState(),
                micHidden = false,
                onUseCloud = {},
            )
        }

        composeRule.onNodeWithTag("voice_use_cloud_button").assertExists()
        composeRule.onNode(cloudNote).assertExists()
    }
}
