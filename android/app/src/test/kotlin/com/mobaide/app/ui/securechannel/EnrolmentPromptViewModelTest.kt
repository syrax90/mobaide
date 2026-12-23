package com.mobaide.app.ui.securechannel

import com.mobaide.app.data.securechannel.EnrolmentPrompt
import com.mobaide.app.data.securechannel.PromptComputer
import com.mobaide.app.testing.MainDispatcherRule
import io.mockk.every
import io.mockk.mockk
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.test.TestScope
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Rule
import org.junit.Test

/** The computers that the open prompt of [EnrolmentPromptViewModel] names. */
@OptIn(ExperimentalCoroutinesApi::class)
class EnrolmentPromptViewModelTest {

    @get:Rule
    val mainDispatcherRule = MainDispatcherRule()

    private val candidates = MutableStateFlow(emptyList<PromptComputer>())

    private fun TestScope.openPrompt(vararg computers: PromptComputer): EnrolmentPromptViewModel {
        candidates.value = computers.toList()
        val prompt = mockk<EnrolmentPrompt> { every { candidates } returns this@EnrolmentPromptViewModelTest.candidates }
        val vm = EnrolmentPromptViewModel(prompt, mockk())
        backgroundScope.launch { vm.uiState.collect { } }
        vm.setAllowed(true)
        runCurrent()
        return vm
    }

    @Test
    fun aComputerThatIsEnrolledWhileThePromptIsOpen_leavesIt_andTheLastOneClosesIt() = runTest {
        val vm = openPrompt(MAC, LINUX)
        assertEquals(listOf(MAC, LINUX), vm.uiState.value.prompt)

        // LINUX turned strict mode on, and WINDOWS came after the prompt opened.
        candidates.value = listOf(LINUX.copy(strict = true), WINDOWS)
        runCurrent()
        assertEquals(listOf(LINUX.copy(strict = true)), vm.uiState.value.prompt)

        candidates.value = emptyList()
        runCurrent()
        assertNull(vm.uiState.value.prompt)
    }

    private companion object {
        val MAC = PromptComputer("agent-1", "Mac", strict = false)
        val LINUX = PromptComputer("agent-2", "Linux", strict = false)
        val WINDOWS = PromptComputer("agent-3", "Windows", strict = false)
    }
}
