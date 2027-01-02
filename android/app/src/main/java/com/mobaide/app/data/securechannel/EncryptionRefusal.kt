package com.mobaide.app.data.securechannel

import com.mobaide.app.data.network.ApiException
import com.mobaide.app.data.repository.apiErrorDetail

private val REFUSAL_DETAILS: Set<String> = setOf(
    SecureRequestInterceptor.NOT_ENROLLED_DETAIL,
    SecureRequestInterceptor.KEYS_UNREADABLE_DETAIL,
    SecureRequestInterceptor.OTHER_ACCOUNT_DETAIL,
    SecureRequestChannels.DEVICE_REMOVED_DETAIL,
    SecureRequestChannels.KEY_CHANGED_DETAIL,
    SecureRequestChannels.BROWSERS_REFUSED_DETAIL,
    SecureRequestChannels.APPROVAL_PENDING_DETAIL,
    SecureOrders.UPDATE_COMPUTER_DETAIL,
) + ApprovalRefusal.ALL_TEXTS

/**
 * True for a `503` that this app made itself because the secure channel lets
 * no call through. The notice of the computer already says why, with the way
 * in, so a screen must not also report a failed load.
 */
fun isEncryptionRefusal(error: Throwable): Boolean =
    error is ApiException && error.code == 503 && apiErrorDetail(error.errorBody) in REFUSAL_DETAILS
