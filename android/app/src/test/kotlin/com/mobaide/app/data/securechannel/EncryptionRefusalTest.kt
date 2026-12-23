package com.mobaide.app.data.securechannel

import com.mobaide.app.data.network.ApiException
import java.io.IOException
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** [isEncryptionRefusal] tells the app's own refusal apart from every failure that the user must still hear about. */
class EncryptionRefusalTest {

    private fun answered(code: Int, detail: String) =
        ApiException(code, SecureResponse.detail(code, detail).body.toString())

    private fun assertRefusal(expected: Boolean, detail: String) =
        if (expected) {
            assertTrue(detail, isEncryptionRefusal(answered(503, detail)))
        } else {
            assertFalse(detail, isEncryptionRefusal(answered(503, detail)))
        }

    @Test
    fun aChannelThatThisDeviceMayNotUse_isARefusal() {
        listOf(
            BlockReason.NotEnrolled,
            BlockReason.KeysUnreadable,
            BlockReason.NoDeviceKey,
            BlockReason.OtherAccount,
        ).forEach { assertRefusal(true, SecureRequestInterceptor.blockDetail(it)) }
        listOf(
            SecureRequestChannels.DEVICE_REMOVED_DETAIL,
            SecureRequestChannels.KEY_CHANGED_DETAIL,
            SecureRequestChannels.BROWSERS_REFUSED_DETAIL,
            SecureRequestChannels.APPROVAL_PENDING_DETAIL,
            SecureOrders.UPDATE_COMPUTER_DETAIL,
        ).forEach { assertRefusal(true, it) }
    }

    @Test
    fun everyReasonWhyTheComputerRefusedAnApproval_isARefusal() {
        listOf(
            ApprovalRefusal.TICKET_INVALID,
            ApprovalRefusal.APPROVER_NOT_ENROLLED,
            ApprovalRefusal.APPROVER_IS_BROWSER,
            ApprovalRefusal.ORDER_OUT_OF_DATE,
            ApprovalRefusal.DEVICE_REMOVED_LATER,
            "a_reason_of_a_newer_agent",
        ).forEach { assertRefusal(true, ApprovalRefusal.text(it)) }
    }

    @Test
    fun anOfflineComputer_andEveryOtherFailure_isNoRefusal() {
        assertRefusal(false, "Agent is offline")
        assertRefusal(false, "")
        assertFalse(isEncryptionRefusal(answered(500, SecureRequestInterceptor.NOT_ENROLLED_DETAIL)))
        assertFalse(isEncryptionRefusal(ApiException(503, "<html>Service Unavailable</html>")))
        assertFalse(isEncryptionRefusal(IOException(SecureRequestInterceptor.NOT_ENROLLED_DETAIL)))
    }
}
