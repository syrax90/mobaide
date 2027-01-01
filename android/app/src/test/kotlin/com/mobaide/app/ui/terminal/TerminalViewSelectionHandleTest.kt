package com.mobaide.app.ui.terminal

import android.app.Activity
import android.graphics.Bitmap
import android.graphics.Canvas
import android.os.Looper
import android.os.SystemClock
import android.view.KeyEvent
import android.view.MotionEvent
import android.view.View
import android.view.ViewGroup
import android.view.WindowManager
import com.termux.terminal.TerminalSession
import com.termux.view.TerminalView
import com.termux.view.TerminalViewClient
import com.termux.view.textselection.TextSelectionHandleView
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.Robolectric
import org.robolectric.RobolectricTestRunner
import org.robolectric.Shadows.shadowOf
import org.robolectric.android.controller.ActivityController
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import org.robolectric.shadow.api.Shadow
import org.robolectric.shadows.ShadowWindowManagerImpl

/**
 * Robolectric tests for the popup windows of the selection drag handles in the forked
 * `TextSelectionHandleView`.
 *
 * `TerminalView.onDraw` moves the handles on every frame, and the first frame can come before
 * the popups had a layout. The paused main looper pins that order: nothing is laid out until the
 * test idles it. The assertions read the popup window, not the handle view, because the handle
 * measures to its drawable size even inside a 0 x 0 window.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [33])
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class TerminalViewSelectionHandleTest {

    private lateinit var controller: ActivityController<Activity>
    private lateinit var host: TerminalHorizontalScrollView
    private lateinit var view: TerminalView
    private lateinit var session: TerminalSession

    @Before
    fun setUp() {
        controller = Robolectric.buildActivity(Activity::class.java)
        session = TerminalSession(TerminalSessionCallback())
        view = TerminalView(controller.get(), null).apply {
            isFocusable = true
            isFocusableInTouchMode = true
            setTerminalViewClient(NoOpClient())
            setTextSize(24)
            attachSession(session)
        }
        host = TerminalHorizontalScrollView(controller.get()).apply { addView(view) }
        controller.create()
        controller.get().setContentView(host)
        controller.start().resume().visible()
        idle()
        assertNotNull("precondition: layout must have initialized the emulator", session.emulator)
        val bytes = "alpha bravo charlie".toByteArray(Charsets.UTF_8)
        requireNotNull(session.emulator).append(bytes, bytes.size)
    }

    @After
    fun tearDown() {
        controller.pause().stop().destroy()
    }

    @Test
    fun handlesMovedBeforeFirstLayout_keepTheirDrawableSize() {
        selectSecondWord()
        assertEquals("precondition: the long press must open both handles", 2, handles().size)
        assertTrue("precondition: no handle has a layout yet", handles().all { it.width == 0 })

        drawFrame()
        idle()

        val handles = handles()
        assertEquals("both handles must stay open", 2, handles.size)
        handles.forEach {
            assertTrue("precondition: the handle drawable has a size", it.handleWidth > 0 && it.handleHeight > 0)
            assertEquals("handle window width", it.handleWidth, it.rootView.width)
            assertEquals("handle window height", it.handleHeight, it.rootView.height)
        }
    }

    @Test
    fun panWithSelection_movesHandleWindowsWithTheText() {
        view.layoutParams = view.layoutParams.apply { width = host.width * 2 }
        idle()
        selectSecondWord()
        drawFrame()
        idle()
        val before = handles().map(::windowX)
        assertEquals("precondition: both handles are open", 2, before.size)

        host.scrollBy(PAN_PX, 0)
        // Robolectric does not run the frame that follows a pan. No draw here: a pan alone causes none.
        view.viewTreeObserver.dispatchOnPreDraw()
        idle()

        assertEquals("precondition: the host panned", PAN_PX, host.scrollX)
        assertEquals(before.map { it - PAN_PX }, handles().map(::windowX))
    }

    /** Opens the selection the way the long press does, on the word "bravo". */
    private fun selectSecondWord() {
        val now = SystemClock.uptimeMillis()
        val x = 8.5f * view.mRenderer.fontWidth
        val event = MotionEvent.obtain(now, now, MotionEvent.ACTION_DOWN, x, 1f, 0)
        view.startTextSelectionMode(event)
        event.recycle()
    }

    private fun drawFrame() {
        val bitmap = Bitmap.createBitmap(view.width, view.height, Bitmap.Config.ARGB_8888)
        view.draw(Canvas(bitmap))
        bitmap.recycle()
    }

    private fun handles(): List<TextSelectionHandleView> {
        val windowManager = controller.get().getSystemService(WindowManager::class.java)
        return Shadow.extract<ShadowWindowManagerImpl>(windowManager).views.mapNotNull(::findHandle)
    }

    private fun findHandle(root: View): TextSelectionHandleView? = when (root) {
        is TextSelectionHandleView -> root
        is ViewGroup -> (0 until root.childCount).firstNotNullOfOrNull { findHandle(root.getChildAt(it)) }
        else -> null
    }

    private fun windowX(handle: View) = (handle.rootView.layoutParams as WindowManager.LayoutParams).x

    private fun idle() = shadowOf(Looper.getMainLooper()).idle()

    private companion object {
        const val PAN_PX = 20
    }

    private class NoOpClient : TerminalViewClient {
        override fun onScale(scale: Float): Float = scale
        override fun onSingleTapUp(e: MotionEvent?) {}
        override fun shouldBackButtonBeMappedToEscape(): Boolean = false
        override fun shouldEnforceCharBasedInput(): Boolean = true
        override fun shouldUseCtrlSpaceWorkaround(): Boolean = false
        override fun isTerminalViewSelected(): Boolean = true
        override fun copyModeChanged(copyMode: Boolean) {}
        override fun onKeyDown(keyCode: Int, e: KeyEvent?, session: TerminalSession?): Boolean = false
        override fun onKeyUp(keyCode: Int, e: KeyEvent?): Boolean = false
        override fun onLongPress(event: MotionEvent?): Boolean = false
        override fun readControlKey(): Boolean = false
        override fun readAltKey(): Boolean = false
        override fun readShiftKey(): Boolean = false
        override fun readFnKey(): Boolean = false
        override fun onCodePoint(codePoint: Int, ctrlDown: Boolean, session: TerminalSession?): Boolean = false
        override fun onEmulatorSet() {}
        override fun logError(tag: String?, message: String?) {}
        override fun logWarn(tag: String?, message: String?) {}
        override fun logInfo(tag: String?, message: String?) {}
        override fun logDebug(tag: String?, message: String?) {}
        override fun logVerbose(tag: String?, message: String?) {}
        override fun logStackTraceWithMessage(tag: String?, message: String?, e: Exception?) {}
        override fun logStackTrace(tag: String?, e: Exception?) {}
    }
}
