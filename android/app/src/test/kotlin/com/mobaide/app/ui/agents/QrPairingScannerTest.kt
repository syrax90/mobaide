package com.mobaide.app.ui.agents

import com.google.mlkit.common.MlKitException
import org.junit.Assert.assertEquals
import org.junit.Assert.assertSame
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [33])
class QrPairingScannerTest {

    @Test
    fun scanFailure_theBackButton_readsAsACancel() {
        // The library reports the close without a result with this code.
        val closed = scanFailure(MlKitException("Failed to scan code.", MlKitException.INTERNAL))

        assertTrue("$closed", closed is CancellationException)
    }

    @Test
    fun scanFailure_aRealScannerError_staysTheError() {
        listOf(
            MlKitException("Waiting for the module", MlKitException.UNAVAILABLE),
            MlKitException("No camera permission", MlKitException.CODE_SCANNER_CAMERA_PERMISSION_NOT_GRANTED),
            IllegalStateException("internal"),
        ).forEach { assertSame(it, scanFailure(it)) }
    }

    @Test
    fun expiresInMessage_countsWholeMinutes_andNeverBelowZero() {
        val now = 1_700_000_000L
        mapOf(
            now - 600 to "in under a minute",
            now to "in under a minute",
            now + 59 to "in under a minute",
            now + 60 to "in 1 minute",
            now + 119 to "in 1 minute",
            now + 120 to "in 2 minutes",
            now + 600 to "in 10 minutes",
        ).forEach { (expUnix, expected) -> assertEquals(expected, expiresInMessage(expUnix, now)) }
    }
}
