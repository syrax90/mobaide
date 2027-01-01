package com.mobaide.app.ui.terminal

import android.os.SystemClock
import android.view.MotionEvent
import android.view.View
import android.view.ViewGroup
import androidx.activity.ComponentActivity
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.junit4.createAndroidComposeRule
import com.mobaide.app.data.local.TerminalDisplayConfig
import com.mobaide.app.data.local.TerminalDisplayMode
import com.termux.terminal.TerminalSession
import com.termux.view.TerminalView
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import org.robolectric.shadows.ShadowSystemClock
import java.time.Duration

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

    /**
     * Android 16 reports back only to the dispatcher, never to the view as a key.
     * The selection ignores a close in its first 300 ms, hence the clock step;
     * `instrumentedPackages` puts its `System.currentTimeMillis` on the Robolectric clock.
     */
    @Test
    @Config(instrumentedPackages = ["com.termux.view.textselection"])
    fun back_closesTheSelectionFirst_thenLeavesTheTerminal() {
        val callback = TerminalSessionCallback()
        val session = TerminalSession(callback)
        composeRule.setContent {
            TerminalSurfaceView(
                session = session,
                sessionCallback = callback,
                displayConfig = TerminalDisplayConfig(TerminalDisplayMode.Full, 80),
                cursorReveal = TerminalCursorReveal(),
                onResize = { _, _ -> },
            )
        }
        val view = composeRule.runOnIdle { requireNotNull(findTerminal(composeRule.activity.window.decorView)) }
        composeRule.runOnIdle {
            val bytes = "alpha bravo".toByteArray(Charsets.UTF_8)
            requireNotNull(session.emulator).append(bytes, bytes.size)
            val now = SystemClock.uptimeMillis()
            val press = MotionEvent.obtain(now, now, MotionEvent.ACTION_DOWN, 1f, 1f, 0)
            view.startTextSelectionMode(press)
            press.recycle()
            assertTrue("precondition: the long press selects", view.isSelectingText)
        }
        composeRule.waitForIdle()
        ShadowSystemClock.advanceBy(Duration.ofMillis(300))

        pressBack()

        assertFalse("back must close the selection", view.isSelectingText)
        assertFalse("and must not leave the terminal", composeRule.activity.isFinishing)

        pressBack()

        assertTrue("without a selection back leaves as before", composeRule.activity.isFinishing)
    }

    private fun pressBack() {
        composeRule.runOnIdle { composeRule.activity.onBackPressedDispatcher.onBackPressed() }
        composeRule.waitForIdle()
    }

    private fun findTerminal(root: View): TerminalView? = when (root) {
        is TerminalView -> root
        is ViewGroup -> (0 until root.childCount).firstNotNullOfOrNull { findTerminal(root.getChildAt(it)) }
        else -> null
    }
}
