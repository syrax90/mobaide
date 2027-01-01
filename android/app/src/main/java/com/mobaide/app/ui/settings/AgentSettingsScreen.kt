package com.mobaide.app.ui.settings

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LifecycleEventEffect
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.mobaide.app.data.securechannel.AgentSecurityState
import com.mobaide.app.ui.common.pixel.PixelScaffold
import com.mobaide.app.ui.common.pixel.PixelTopBar
import com.mobaide.app.ui.securechannel.AgentSecurityHost
import com.mobaide.app.ui.securechannel.AgentSecuritySection
import com.mobaide.app.ui.securechannel.AgentSecurityViewModel
import com.mobaide.app.ui.securechannel.DeviceApprovalHost
import com.mobaide.app.ui.securechannel.DeviceApprovalViewModel
import com.mobaide.app.ui.securechannel.OnAccessRestored
import com.mobaide.app.ui.common.pixel.PixelSnackbarHost
import androidx.compose.material3.SnackbarHostState
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.remember
import androidx.hilt.navigation.compose.hiltViewModel
import com.mobaide.app.ui.voice.DEFAULT_AGENT_NAME
import com.mobaide.app.ui.voice.VoiceSettingsSection
import com.mobaide.app.ui.voice.VoiceViewModel

/**
 * The settings of the connected agent (web `AgentSettingsDialog` and
 * `VoiceSettingsDialog`), opened from the agent's Settings action in My
 * Agents: encryption, devices, previews, keep awake, interrupted chats, voice input and the Antigravity key.
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun AgentSettingsScreen(
    voiceViewModel: VoiceViewModel,
    keepAwakeViewModel: KeepAwakeViewModel,
    antigravityKeyViewModel: AntigravityKeyViewModel,
    securityViewModel: AgentSecurityViewModel,
    onBack: () -> Unit,
    devicesViewModel: ComputerDevicesViewModel = hiltViewModel(),
    previewsSettingViewModel: PreviewsSettingViewModel = hiltViewModel(),
    continueChatsViewModel: ContinueChatsViewModel = hiltViewModel(),
    approvalViewModel: DeviceApprovalViewModel = hiltViewModel(),
    onGetApproval: () -> Unit = {},
) {
    val voiceState by voiceViewModel.uiState.collectAsStateWithLifecycle()
    val keepAwakeState by keepAwakeViewModel.uiState.collectAsStateWithLifecycle()
    val previewsState by previewsSettingViewModel.uiState.collectAsStateWithLifecycle()
    val continueChatsState by continueChatsViewModel.uiState.collectAsStateWithLifecycle()
    val securityState by securityViewModel.uiState.collectAsStateWithLifecycle()
    val antigravityState by antigravityKeyViewModel.uiState.collectAsStateWithLifecycle()
    val devicesState by devicesViewModel.uiState.collectAsStateWithLifecycle()
    val snackbarHostState = remember { SnackbarHostState() }
    LaunchedEffect(devicesViewModel) {
        devicesViewModel.messages.collect { snackbarHostState.showSnackbar(it) }
    }
    // Voice input is drawn from the cached cloud status: read it again each
    // time this screen comes on screen (opened, returned to, app foregrounded).
    LifecycleEventEffect(Lifecycle.Event.ON_START) {
        voiceViewModel.refreshCloudIfStale()
        keepAwakeViewModel.refresh()
        previewsSettingViewModel.refresh()
        continueChatsViewModel.refresh()
        antigravityKeyViewModel.refresh()
        devicesViewModel.refresh()
    }
    OnAccessRestored {
        voiceViewModel.onAccessRestored()
        keepAwakeViewModel.refresh()
        previewsSettingViewModel.refresh()
        continueChatsViewModel.refresh()
        antigravityKeyViewModel.refresh()
    }
    val blocked = securityState.security?.isBlocking == true
    val agentName = keepAwakeState.agentName

    PixelScaffold(
        topBar = {
            PixelTopBar(
                title = {
                    Text(
                        text = if (agentName == DEFAULT_AGENT_NAME) "Agent settings" else "Settings · $agentName",
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                    )
                },
                navigationIcon = {
                    IconButton(onClick = onBack) {
                        Icon(
                            Icons.AutoMirrored.Filled.ArrowBack,
                            contentDescription = "Back",
                        )
                    }
                },
            )
        },
        snackbarHost = { PixelSnackbarHost(snackbarHostState) },
    ) { padding ->
        Column(
            modifier = Modifier
                .fillMaxSize()
                .padding(padding)
                .verticalScroll(rememberScrollState())
                .padding(top = 16.dp, bottom = 24.dp),
            verticalArrangement = Arrangement.spacedBy(20.dp),
        ) {
            AgentSecurityHost(
                uiState = securityState,
                canScan = blocked && securityState.security != AgentSecurityState.UpdateComputer,
                onScanResult = securityViewModel::onScanResult,
                onConfirmReplace = securityViewModel::confirmReplace,
                onDismissEnrol = securityViewModel::dismissEnrol,
                onGetApproval = onGetApproval,
            ) { onSecure ->
                if (securityState.security != null) {
                    AgentSecuritySection(
                        state = securityState.security,
                        onSecure = onSecure,
                        onRetryKeys = securityViewModel::retryKeys,
                        onGetApproval = onGetApproval,
                    )
                }
            }

            // No setting of a computer can be read while this device has no access to it.
            if (blocked) return@Column

            if (devicesState.visible) {
                ComputerDevicesSection(
                    state = devicesState,
                    onRetry = devicesViewModel::refresh,
                    onAskRemove = devicesViewModel::askRemove,
                    onConfirmRemove = devicesViewModel::confirmRemove,
                    onDismissRemove = devicesViewModel::dismissRemove,
                    onAllowBrowsersChange = devicesViewModel::setAllowBrowsers,
                    onApprove = approvalViewModel::open,
                    onAskStrictMode = devicesViewModel::askStrictMode,
                    onStrictRefuseBrowsersChange = devicesViewModel::setStrictRefuseBrowsers,
                    onConfirmStrictMode = devicesViewModel::confirmStrictMode,
                    onDismissStrictMode = devicesViewModel::dismissStrictMode,
                    previewsOffered = previewsState.visible,
                    previewsStrictOptIn = previewsState.strictOptIn,
                    previewsAllowed = previewsState.strictOptIn && previewsState.allowed,
                )
            }

            if (previewsState.visible) {
                PreviewsSettingSection(
                    state = previewsState,
                    onAllowedChange = previewsSettingViewModel::setAllowed,
                    onConfirmConsent = previewsSettingViewModel::confirmConsent,
                    onDismissConsent = previewsSettingViewModel::dismissConsent,
                    onStop = previewsSettingViewModel::stop,
                )
            }

            KeepAwakeSection(
                state = keepAwakeState,
                onKeepAwakeChange = keepAwakeViewModel::setKeepAwake,
            )

            if (continueChatsState.visible) {
                ContinueChatsSection(
                    state = continueChatsState,
                    agentName = agentName,
                    onEnabledChange = continueChatsViewModel::setEnabled,
                )
            }

            VoiceSettingsSection(
                state = voiceState,
                onEnable = voiceViewModel::install,
                onCancelInstall = voiceViewModel::cancelInstall,
                onRetry = voiceViewModel::install,
                onRemove = voiceViewModel::remove,
                onReinstall = voiceViewModel::reinstall,
                onShowMicChange = { show -> voiceViewModel.setMicHidden(!show) },
                onCleanUpChange = voiceViewModel::setCleanUp,
                onEngineChange = voiceViewModel::setEngine,
                onRecheckCloud = voiceViewModel::recheckCloud,
            )

            antigravityState.settings?.let { settings ->
                AntigravityKeySection(
                    state = antigravityState,
                    settings = settings,
                    onOpenForm = antigravityKeyViewModel::openForm,
                    onCancelForm = antigravityKeyViewModel::cancelForm,
                    onSaveKey = antigravityKeyViewModel::saveKey,
                    onAskRemove = antigravityKeyViewModel::askRemove,
                    onDismissRemove = antigravityKeyViewModel::dismissRemove,
                    onConfirmRemove = antigravityKeyViewModel::removeKey,
                    onUseForChange = antigravityKeyViewModel::setUseFor,
                )
            }
        }
    }
    DeviceApprovalHost(approvalViewModel)
}
