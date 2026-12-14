package com.mobaide.app.data.network.dto

import kotlinx.serialization.Serializable

/** One entry in the user's `GET /api/devices` listing. */
@Serializable
data class DeviceResponse(
    val device_id: String,
    val name: String? = null,
    val created_at: String,
    val last_seen_at: String? = null,
)

/** `POST /api/device-links`: a link that a new device shows in its approval code. */
@Serializable
data class DeviceLinkCreatedResponse(
    val link_id: String,
    val expires_at: Long,
)

/** `GET /api/device-links/{link_id}`: `waiting`, or `ready` with the sealed agent keys. */
@Serializable
data class DeviceLinkStateResponse(
    val status: String,
    val sealed: String? = null,
) {
    override fun toString(): String = "DeviceLinkStateResponse($status)"
}

@Serializable
data class DeviceLinkSealRequest(val sealed: String) {
    override fun toString(): String = "DeviceLinkSealRequest"
}

/** One record of an agent's device list (`GET /api/secure/devices` on the request channel). */
@Serializable
data class SecureDeviceRecord(
    val device_key: String,
    val name: String = "",
    val platform: String = "",
    val device_id: String = "",
    val added_at: String? = null,
    val added_by: String = "",
    val approved_by: String? = null,
    val last_seen_at: String? = null,
)

@Serializable
data class SecureDeviceListResponse(
    val devices: List<SecureDeviceRecord> = emptyList(),
    val refuse_browsers: Boolean = false,
    /** Null from an agent that is older than strict mode: the client then shows no switch. */
    val strict_mode: Boolean? = null,
    val this_device: String? = null,
)
