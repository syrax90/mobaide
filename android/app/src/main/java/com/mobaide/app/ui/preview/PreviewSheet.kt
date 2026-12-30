package com.mobaide.app.ui.preview

import androidx.compose.foundation.border
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.defaultMinSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.Explore
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.rememberModalBottomSheetState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.compositionLocalOf
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.error
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.tooling.preview.Preview
import androidx.compose.ui.unit.dp
import androidx.hilt.navigation.compose.hiltViewModel
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.mobaide.app.data.network.dto.PreviewCandidate
import com.mobaide.app.data.network.dto.PreviewGrant
import com.mobaide.app.data.securechannel.AgentSecurityState
import com.mobaide.app.ui.chat.openExternalLink
import com.mobaide.app.ui.common.pixel.PixelAlertDialog
import com.mobaide.app.ui.common.pixel.PixelBottomSheet
import com.mobaide.app.ui.common.pixel.PixelButton
import com.mobaide.app.ui.common.pixel.PixelButtonStyle
import com.mobaide.app.ui.common.pixel.PixelTextButton
import com.mobaide.app.ui.common.pixel.PixelTextFieldDefaults
import com.mobaide.app.ui.securechannel.AgentSecurityAction
import com.mobaide.app.ui.securechannel.AgentSecurityHost
import com.mobaide.app.ui.securechannel.AgentSecurityLine
import com.mobaide.app.ui.securechannel.AgentSecurityViewModel
import com.mobaide.app.ui.securechannel.SecureChannelCopy
import com.mobaide.app.ui.theme.ChromeFontFamily
import com.mobaide.app.ui.theme.MobaideTheme
import com.mobaide.app.ui.theme.pixel
import com.mobaide.app.ui.util.openUrlInCustomTab

const val PREVIEW_SHEET_TAG = "preview_sheet"
const val PREVIEW_MENU_ITEM_TAG = "preview_menu_item"
const val PREVIEW_PORT_FIELD_TAG = "preview_port_field"
const val PREVIEW_PORT_OPEN_TAG = "preview_port_open"
const val PREVIEW_ERROR_TAG = "preview_error"
const val PREVIEW_STATUS_TAG = "preview_status"
const val PREVIEW_OFF_ACTION_TAG = "preview_off_action"
const val PREVIEW_RETRY_TAG = "preview_retry"
const val PREVIEW_SECURE_FIRST_TAG = "preview_secure_first"
const val PREVIEW_SECURE_ACTION_TAG = "preview_secure_action"
const val PREVIEW_LINK_DIALOG_TAG = "preview_link_dialog"
const val PREVIEW_LINK_OPEN_PREVIEW_TAG = "preview_link_open_preview"
const val PREVIEW_LINK_OPEN_LINK_TAG = "preview_link_open_link"

fun previewCandidateTag(port: Int) = "preview_candidate_$port"

fun previewGrantOpenTag(grantId: String) = "preview_grant_open_$grantId"

fun previewGrantStopTag(grantId: String) = "preview_grant_stop_$grantId"

/**
 * Handles a tapped link in chat output: true when it took the tap (the link
 * points at a dev server and the screen offers previews). Null outside a
 * session screen, where every link opens as before.
 */
val LocalPreviewLinkHandler = compositionLocalOf<((String) -> Boolean)?> { null }

/** Opens a tapped chat link: one to a dev server goes to [LocalPreviewLinkHandler] first. */
@Composable
fun rememberChatLinkOpener(): (String) -> Unit {
    val context = LocalContext.current
    val previewHandler by rememberUpdatedState(LocalPreviewLinkHandler.current)
    return remember(context) {
        { url -> if (previewHandler?.invoke(url) != true) openExternalLink(context, url) }
    }
}

/**
 * The sheet and the link dialog of one session screen, and the one-shot
 * events of [viewModel]: a launch link opens in a Custom Tab, never in the app.
 */
@Composable
fun PreviewHost(
    state: PreviewUiState,
    viewModel: PreviewViewModel,
    onOpenAgentSettings: () -> Unit,
    onGetApproval: () -> Unit,
    onOpenExternalLink: (String) -> Unit,
) {
    val context = LocalContext.current
    val openSettings by rememberUpdatedState(onOpenAgentSettings)
    LaunchedEffect(viewModel) {
        viewModel.events.collect { event ->
            when (event) {
                is PreviewEvent.OpenUrl -> openUrlInCustomTab(context, event.url)
                PreviewEvent.OpenAgentSettings -> openSettings()
            }
        }
    }
    if (!state.sheetOpen && state.link == null) return
    // Its own key: the connection notice of the same screen has a ViewModel of
    // this class too, and both would show the dialogs of one enrolment.
    val securityViewModel: AgentSecurityViewModel = hiltViewModel(key = "preview_security")
    val securityState by securityViewModel.uiState.collectAsStateWithLifecycle()
    val security = securityState.security
    AgentSecurityHost(
        uiState = securityState,
        canScan = state.secureFirst && security != null && security !is AgentSecurityState.Encrypted,
        onScanResult = securityViewModel::onScanResult,
        onConfirmReplace = securityViewModel::confirmReplace,
        onDismissEnrol = securityViewModel::dismissEnrol,
        onGetApproval = onGetApproval,
    ) { onSecure ->
        val secureFirst = SecureFirst(security, onSecure, securityViewModel::retryKeys).takeIf { state.secureFirst }
        if (state.sheetOpen) {
            PreviewSheet(
                state = state,
                secureFirst = secureFirst,
                onDismiss = viewModel::closeSheet,
                onOpenPort = { port -> viewModel.open(port, null) },
                onStop = viewModel::stop,
                onSubmitPort = viewModel::openTypedPort,
                onPortTextChange = viewModel::clearPortError,
                onRetry = viewModel::retry,
                onOpenAgentSettings = viewModel::openAgentSettings,
            )
        }
        state.link?.let { pending ->
            PreviewLinkDialog(
                url = pending.url,
                link = pending.link,
                opening = state.openingPort != null,
                error = state.error.takeUnless { state.sheetOpen },
                secureFirst = secureFirst,
                onOpenPreview = viewModel::openLinkPreview,
                onOpenLink = {
                    viewModel.dismissLink()
                    onOpenExternalLink(pending.url)
                },
                onDismiss = viewModel::dismissLink,
            )
        }
    }
}

/** The notice for a device that the computer refuses until it is encrypted: its encryption state and the actions. */
data class SecureFirst(
    val security: AgentSecurityState?,
    val onSecure: () -> Unit,
    val onRetryKeys: () -> Unit,
)

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun PreviewSheet(
    state: PreviewUiState,
    onDismiss: () -> Unit,
    onOpenPort: (Int) -> Unit,
    onStop: (PreviewGrant) -> Unit,
    onSubmitPort: (String) -> Unit,
    onPortTextChange: () -> Unit,
    onRetry: () -> Unit,
    onOpenAgentSettings: () -> Unit,
    modifier: Modifier = Modifier,
    secureFirst: SecureFirst? = null,
) {
    PixelBottomSheet(
        onDismissRequest = onDismiss,
        sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true),
        modifier = modifier.testTag(PREVIEW_SHEET_TAG),
    ) {
        PreviewForm(
            state = state,
            onDismiss = onDismiss,
            onOpenPort = onOpenPort,
            onStop = onStop,
            onSubmitPort = onSubmitPort,
            onPortTextChange = onPortTextChange,
            onRetry = onRetry,
            onOpenAgentSettings = onOpenAgentSettings,
            secureFirst = secureFirst,
        )
    }
}

/** `internal` so a test can compose the form without a sheet window. */
@Composable
internal fun PreviewForm(
    state: PreviewUiState,
    onDismiss: () -> Unit,
    onOpenPort: (Int) -> Unit,
    onStop: (PreviewGrant) -> Unit,
    onSubmitPort: (String) -> Unit,
    onPortTextChange: () -> Unit,
    onRetry: () -> Unit,
    onOpenAgentSettings: () -> Unit,
    modifier: Modifier = Modifier,
    secureFirst: SecureFirst? = null,
) {
    Column(
        modifier = modifier
            .fillMaxWidth()
            .verticalScroll(rememberScrollState())
            .padding(start = 20.dp, end = 20.dp, bottom = 24.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        Text(
            text = PreviewCopy.TITLE,
            style = MaterialTheme.typography.titleLarge.copy(fontFamily = ChromeFontFamily),
            color = MaterialTheme.colorScheme.primary,
            modifier = Modifier.semantics { heading() },
        )
        when (val content = state.content) {
            PreviewSheetContent.Checking -> Status(PreviewCopy.CHECKING)
            PreviewSheetContent.Unreachable -> {
                Status(PreviewCopy.UNREACHABLE, error = true)
                PixelButton(
                    text = PreviewCopy.RETRY,
                    onClick = onRetry,
                    modifier = Modifier.testTag(PREVIEW_RETRY_TAG),
                )
            }
            PreviewSheetContent.Outdated -> Status(PreviewCopy.OUTDATED)
            is PreviewSheetContent.Strict -> if (content.canAllow) {
                OffStatus(PreviewCopy.STRICT_OPT_IN, onOpenAgentSettings)
            } else {
                Status(PreviewCopy.STRICT)
            }
            PreviewSheetContent.RelayUnsupported -> Status(PreviewCopy.RELAY_UNSUPPORTED)
            PreviewSheetContent.Off -> OffStatus(PreviewCopy.OFF, onOpenAgentSettings)
            is PreviewSheetContent.Ready -> ReadyContent(
                content = content,
                state = state,
                secureFirst = secureFirst,
                onOpenPort = onOpenPort,
                onStop = onStop,
                onSubmitPort = onSubmitPort,
                onPortTextChange = onPortTextChange,
            )
        }
        Text(
            text = PreviewCopy.NOTE,
            style = MaterialTheme.typography.bodySmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.End,
        ) {
            PixelButton(text = PreviewCopy.CLOSE, onClick = onDismiss)
        }
    }
}

@Composable
private fun ReadyContent(
    content: PreviewSheetContent.Ready,
    state: PreviewUiState,
    secureFirst: SecureFirst?,
    onOpenPort: (Int) -> Unit,
    onStop: (PreviewGrant) -> Unit,
    onSubmitPort: (String) -> Unit,
    onPortTextChange: () -> Unit,
) {
    val busy = state.openingPort != null
    SectionLabel(PreviewCopy.DETECTED)
    if (content.candidates.isEmpty()) {
        Hint(PreviewCopy.NO_CANDIDATES)
    } else {
        content.candidates.forEach { candidate ->
            PortRow(port = candidate.port, detail = candidate.process_name) {
                OpenButton(
                    port = candidate.port,
                    opening = state.openingPort == candidate.port,
                    enabled = !busy,
                    onClick = { onOpenPort(candidate.port) },
                    modifier = Modifier.testTag(previewCandidateTag(candidate.port)),
                )
            }
        }
    }
    SectionLabel(PreviewCopy.OPEN_PREVIEWS)
    if (content.grants.isEmpty()) {
        Hint(PreviewCopy.NO_GRANTS)
    } else {
        content.grants.forEach { grant ->
            PortRow(port = grant.port, detail = null) {
                OpenButton(
                    port = grant.port,
                    opening = state.openingPort == grant.port,
                    enabled = !busy,
                    onClick = { onOpenPort(grant.port) },
                    modifier = Modifier.testTag(previewGrantOpenTag(grant.id)),
                )
                PixelButton(
                    text = PreviewCopy.STOP,
                    onClick = { onStop(grant) },
                    style = PixelButtonStyle.DangerOutline,
                    enabled = state.stoppingGrant == null,
                    modifier = Modifier
                        .semantics { contentDescription = PreviewCopy.stopLabel(grant.port) }
                        .testTag(previewGrantStopTag(grant.id)),
                )
            }
        }
    }
    PortField(
        busy = busy,
        error = state.portError,
        onSubmit = onSubmitPort,
        onTextChange = onPortTextChange,
    )
    if (secureFirst != null) {
        SecureFirstNotice(secureFirst)
    } else state.error?.let { error ->
        Text(
            text = error,
            style = MaterialTheme.typography.bodySmall,
            color = MaterialTheme.colorScheme.error,
            modifier = Modifier
                .semantics { liveRegion = LiveRegionMode.Polite }
                .testTag(PREVIEW_ERROR_TAG),
        )
    }
}

/** Why the computer refused this device, and the action that lets it in. */
@Composable
private fun SecureFirstNotice(notice: SecureFirst, modifier: Modifier = Modifier) {
    val security = notice.security
    if (security is AgentSecurityState.Encrypted) {
        Status(PreviewCopy.SECURED)
        return
    }
    Column(
        modifier = modifier
            .fillMaxWidth()
            .border(2.dp, MaterialTheme.pixel.warning)
            .padding(12.dp)
            .testTag(PREVIEW_SECURE_FIRST_TAG),
        verticalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        Column(
            modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite },
            verticalArrangement = Arrangement.spacedBy(4.dp),
        ) {
            SectionLabel(PreviewCopy.SECURE_FIRST_TITLE)
            Text(text = PreviewCopy.SECURE_FIRST, style = MaterialTheme.typography.bodyMedium)
        }
        when (security) {
            null -> Unit
            AgentSecurityState.NotEncrypted -> PixelButton(
                text = SecureChannelCopy.SECURE_ACTION,
                onClick = notice.onSecure,
                style = PixelButtonStyle.Primary,
                modifier = Modifier.fillMaxWidth().testTag(PREVIEW_SECURE_ACTION_TAG),
            )
            else -> {
                AgentSecurityLine(security)
                AgentSecurityAction(state = security, onSecure = notice.onSecure, onRetryKeys = notice.onRetryKeys)
            }
        }
    }
}

@Composable
private fun PortField(
    busy: Boolean,
    error: String?,
    onSubmit: (String) -> Unit,
    onTextChange: () -> Unit,
) {
    var text by rememberSaveable { mutableStateOf("") }
    SectionLabel(PreviewCopy.ANOTHER_PORT)
    Row(
        modifier = Modifier.fillMaxWidth(),
        horizontalArrangement = Arrangement.spacedBy(8.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        OutlinedTextField(
            colors = PixelTextFieldDefaults.colors(),
            value = text,
            onValueChange = {
                text = it
                onTextChange()
            },
            modifier = Modifier
                .weight(1f)
                .testTag(PREVIEW_PORT_FIELD_TAG),
            label = { Text(PreviewCopy.PORT_LABEL) },
            placeholder = { Text("5173") },
            singleLine = true,
            isError = error != null,
            supportingText = error?.let { message ->
                {
                    Text(message, modifier = Modifier.semantics { error(message) })
                }
            },
            keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number, imeAction = ImeAction.Go),
            keyboardActions = KeyboardActions(onGo = { if (!busy) onSubmit(text) }),
        )
        PixelButton(
            text = PreviewCopy.OPEN,
            onClick = { onSubmit(text) },
            style = PixelButtonStyle.Primary,
            enabled = !busy,
            modifier = Modifier.testTag(PREVIEW_PORT_OPEN_TAG),
        )
    }
}

@Composable
private fun PortRow(port: Int, detail: String?, actions: @Composable () -> Unit) {
    Row(
        modifier = Modifier
            .fillMaxWidth()
            .defaultMinSize(minHeight = 48.dp),
        horizontalArrangement = Arrangement.spacedBy(8.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Text(
            text = port.toString(),
            style = MaterialTheme.typography.titleMedium.copy(fontFamily = FontFamily.Monospace),
        )
        Text(
            text = detail.orEmpty(),
            style = MaterialTheme.typography.bodySmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
            maxLines = 1,
            modifier = Modifier.weight(1f),
        )
        actions()
    }
}

@Composable
private fun OpenButton(
    port: Int,
    opening: Boolean,
    enabled: Boolean,
    onClick: () -> Unit,
    modifier: Modifier = Modifier,
) {
    PixelButton(
        text = if (opening) PreviewCopy.OPENING else PreviewCopy.OPEN,
        onClick = onClick,
        enabled = enabled,
        modifier = modifier.semantics { contentDescription = "Open port $port" },
    )
}

@Composable
private fun SectionLabel(text: String) {
    Text(
        text = text,
        style = MaterialTheme.typography.titleSmall.copy(fontFamily = ChromeFontFamily),
        modifier = Modifier.semantics { heading() },
    )
}

@Composable
private fun Hint(text: String) {
    Text(
        text = text,
        style = MaterialTheme.typography.bodySmall,
        color = MaterialTheme.colorScheme.onSurfaceVariant,
    )
}

@Composable
private fun Status(text: String, error: Boolean = false) {
    Text(
        text = text,
        style = MaterialTheme.typography.bodyMedium,
        color = if (error) MaterialTheme.colorScheme.error else MaterialTheme.colorScheme.onSurface,
        modifier = Modifier
            .semantics { liveRegion = LiveRegionMode.Polite }
            .testTag(PREVIEW_STATUS_TAG),
    )
}

/** Previews are off, and the agent settings can turn them on. */
@Composable
private fun OffStatus(text: String, onOpenAgentSettings: () -> Unit) {
    Status(text)
    PixelButton(
        text = PreviewCopy.OFF_ACTION,
        onClick = onOpenAgentSettings,
        modifier = Modifier.testTag(PREVIEW_OFF_ACTION_TAG),
    )
}

/** A tapped chat link to a dev server: show it through Mobaide, or open the link itself. */
@Composable
fun PreviewLinkDialog(
    url: String,
    link: PreviewLink,
    opening: Boolean,
    error: String?,
    onOpenPreview: () -> Unit,
    onOpenLink: () -> Unit,
    onDismiss: () -> Unit,
    modifier: Modifier = Modifier,
    secureFirst: SecureFirst? = null,
) {
    PixelAlertDialog(
        onDismissRequest = onDismiss,
        modifier = modifier.testTag(PREVIEW_LINK_DIALOG_TAG),
        title = { Text(PreviewCopy.LINK_TITLE) },
        text = {
            Column(
                modifier = Modifier.verticalScroll(rememberScrollState()),
                verticalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                Text(text = url, fontFamily = FontFamily.Monospace, style = MaterialTheme.typography.bodySmall)
                Text(PreviewCopy.linkHint(link.port))
                if (secureFirst != null) {
                    SecureFirstNotice(secureFirst)
                } else error?.let { message ->
                    Text(
                        text = message,
                        color = MaterialTheme.colorScheme.error,
                        modifier = Modifier
                            .semantics { liveRegion = LiveRegionMode.Polite }
                            .testTag(PREVIEW_ERROR_TAG),
                    )
                }
            }
        },
        // Three actions do not fit in one row: they stand one above the other, the main one first.
        confirmButton = {
            Column(
                modifier = Modifier.fillMaxWidth(),
                verticalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                PixelButton(
                    text = if (opening) PreviewCopy.OPENING else PreviewCopy.OPEN_PREVIEW,
                    onClick = onOpenPreview,
                    style = PixelButtonStyle.Primary,
                    enabled = !opening,
                    modifier = Modifier.fillMaxWidth().testTag(PREVIEW_LINK_OPEN_PREVIEW_TAG),
                )
                PixelButton(
                    text = PreviewCopy.OPEN_LINK,
                    onClick = onOpenLink,
                    enabled = !opening,
                    modifier = Modifier.fillMaxWidth().testTag(PREVIEW_LINK_OPEN_LINK_TAG),
                )
                PixelTextButton(
                    onClick = onDismiss,
                    enabled = !opening,
                    modifier = Modifier.fillMaxWidth(),
                ) { Text(PreviewCopy.CANCEL) }
            }
        },
    )
}

/** The "Preview…" entry of a session's `⋯` menu (chat and terminal). */
@Composable
fun PreviewMenuItem(onClick: () -> Unit, modifier: Modifier = Modifier) {
    DropdownMenuItem(
        text = { Text(PreviewCopy.MENU) },
        leadingIcon = { Icon(Icons.Outlined.Explore, contentDescription = null) },
        modifier = modifier.testTag(PREVIEW_MENU_ITEM_TAG),
        onClick = onClick,
    )
}

private val previewReady = PreviewUiState(
    menuVisible = true,
    linksOffered = true,
    sheetOpen = true,
    content = PreviewSheetContent.Ready(
        candidates = listOf(PreviewCandidate(port = 5173, process_name = "node", session_id = "s1")),
        grants = listOf(
            PreviewGrant(
                id = "q3Jx0mZp8Vb1T7dYwK2sAg",
                port = 3000,
                session_id = "s1",
                created_at = "2026-12-15T10:00:00Z",
                expires_at = "2026-12-16T10:00:00Z",
            ),
        ),
    ),
    portError = PreviewCopy.PORT_OUT_OF_RANGE,
)

@Preview(name = "Preview sheet light", showBackground = true, backgroundColor = 0xFFF4F4F4)
@Composable
private fun PreviewFormPreviewLight() {
    MobaideTheme(darkTheme = false) {
        PreviewForm(previewReady, {}, {}, {}, {}, {}, {}, {})
    }
}

@Preview(name = "Preview sheet dark", showBackground = true, backgroundColor = 0xFF121212)
@Composable
private fun PreviewFormPreviewDark() {
    MobaideTheme(darkTheme = true) {
        PreviewForm(previewReady.copy(content = PreviewSheetContent.Strict(canAllow = true)), {}, {}, {}, {}, {}, {}, {})
    }
}

@Preview(name = "Secure first light", showBackground = true, backgroundColor = 0xFFF4F4F4)
@Composable
private fun SecureFirstNoticePreviewLight() {
    MobaideTheme(darkTheme = false) { SecureFirstNotice(SecureFirst(AgentSecurityState.NotEncrypted, {}, {})) }
}

@Preview(name = "Secure first dark", showBackground = true, backgroundColor = 0xFF121212)
@Composable
private fun SecureFirstNoticePreviewDark() {
    MobaideTheme(darkTheme = true) { SecureFirstNotice(SecureFirst(AgentSecurityState.KeysUnreadable, {}, {})) }
}

@Preview(name = "Preview link light", showBackground = true)
@Composable
private fun PreviewLinkDialogPreviewLight() {
    MobaideTheme(darkTheme = false) {
        PreviewLinkDialog("http://localhost:5173/app", PreviewLink(5173, "/app"), opening = false, error = null, {}, {}, {})
    }
}

@Preview(name = "Preview link dark", showBackground = true)
@Composable
private fun PreviewLinkDialogPreviewDark() {
    MobaideTheme(darkTheme = true) {
        PreviewLinkDialog(
            "http://localhost:5173",
            PreviewLink(5173, null),
            opening = true,
            error = "Nothing listens on port 5173.",
            {},
            {},
            {},
        )
    }
}

@Preview(name = "Preview menu item light", showBackground = true)
@Composable
private fun PreviewMenuItemPreviewLight() {
    MobaideTheme(darkTheme = false) { PreviewMenuItem(onClick = {}) }
}

@Preview(name = "Preview menu item dark", showBackground = true, backgroundColor = 0xFF121212)
@Composable
private fun PreviewMenuItemPreviewDark() {
    MobaideTheme(darkTheme = true) { PreviewMenuItem(onClick = {}) }
}
