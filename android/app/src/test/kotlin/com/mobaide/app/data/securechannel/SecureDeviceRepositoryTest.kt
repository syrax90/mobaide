package com.mobaide.app.data.securechannel

import com.mobaide.app.data.events.AgentEventBus
import io.mockk.coEvery
import io.mockk.every
import io.mockk.mockk
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.test.TestScope
import kotlinx.coroutines.test.runTest
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

/**
 * The order that turns strict mode on, of PROTOCOL.md "Secure channel strict
 * mode": with the browser choice it carries both keys in one
 * `PUT /api/secure/settings`, and the kept list shows both values after the
 * agent's 200.
 */
@OptIn(ExperimentalCoroutinesApi::class)
class SecureDeviceRepositoryTest {

    /** The bodies of the settings orders, in the order they went out. */
    private val sent = ArrayList<JsonElement?>()

    private fun TestScope.repository(refuseBrowsers: Boolean): SecureDeviceRepository {
        val orders = mockk<SecureOrders>()
        coEvery { orders.call(AGENT, "GET", SecureOrderPaths.DEVICES, any(), any()) } returns SecureResponse(
            200,
            buildJsonObject {
                put("devices", JsonArray(emptyList()))
                put("refuse_browsers", refuseBrowsers)
                put("strict_mode", false)
                put("this_device", "a".repeat(64))
            },
            fromAgent = true,
        )
        coEvery { orders.call(AGENT, "PUT", SecureOrderPaths.SETTINGS, any(), any()) } answers {
            sent += arg<JsonElement?>(3)
            SecureResponse(200, arg<JsonElement?>(3), fromAgent = true)
        }
        val bus = mockk<AgentEventBus> { every { events } returns MutableSharedFlow() }
        return SecureDeviceRepository(orders, bus, { AGENT }, backgroundScope)
    }

    private fun SecureDeviceRepository.kept() =
        (lists.value[AGENT] as SecureDeviceListState.Loaded).list.let { it.strict_mode to it.refuse_browsers }

    @Test
    fun strictModeWithTheBrowserChoice_sendsBothKeysInOneOrder_andKeepsBothValues() = runTest {
        val repository = repository(refuseBrowsers = false)
        repository.refresh(AGENT)

        assertNull(repository.turnOnStrictMode(AGENT, refuseBrowsers = true))

        assertEquals(
            listOf(buildJsonObject { put("strict_mode", true); put("refuse_browsers", true) }),
            sent,
        )
        assertEquals(true to true, repository.kept())
    }

    @Test
    fun strictModeWithoutTheBrowserChoice_sendsStrictModeAlone_andLeavesTheBrowserValue() = runTest {
        val repository = repository(refuseBrowsers = false)
        repository.refresh(AGENT)

        assertNull(repository.turnOnStrictMode(AGENT))

        assertEquals(listOf(buildJsonObject { put("strict_mode", true) }), sent)
        assertEquals(true to false, repository.kept())
    }

    private companion object {
        const val AGENT = "agent-1"
    }
}
