package com.mobaide.app.ui.terminal

import androidx.activity.ComponentActivity
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.junit4.createAndroidComposeRule
import com.mobaide.app.data.local.TerminalDisplayConfig
import com.mobaide.app.data.local.TerminalDisplayMode
import com.termux.terminal.TerminalSession
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [33])
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class TerminalSurfaceViewTest {

    @get:Rule
    val composeRule = createAndroidComposeRule<ComponentActivity>()

    /**
     * The window outlives every terminal shown in it. A layout listener left on its
     * observer keeps the closed session, its transcript and the ViewModel in memory.
     */
    @Test
    fun layoutListener_reportsTheGridWhileShown_andLeavesTheWindowWithTheTerminal() {
        val callback = TerminalSessionCallback()
        val session = TerminalSession(callback)
        val cursorReveal = TerminalCursorReveal()
        var shown by mutableStateOf(true)
        var resizes = 0
        composeRule.setContent {
            if (shown) {
                TerminalSurfaceView(
                    session = session,
                    sessionCallback = callback,
                    displayConfig = TerminalDisplayConfig(TerminalDisplayMode.Full, 80),
                    cursorReveal = cursorReveal,
                    onResize = { _, _ -> resizes++ },
                )
            }
        }

        fun resizesOnALayoutPass(): Int = composeRule.runOnIdle {
            resizes = 0
            composeRule.activity.window.decorView.viewTreeObserver.dispatchOnGlobalLayout()
            resizes
        }

        assertEquals(1, resizesOnALayoutPass())
        assertNotNull("pre-condition: the listener reports only a session with an emulator", session.emulator)

        shown = false

        assertEquals(0, resizesOnALayoutPass())
    }
}
