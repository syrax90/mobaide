package com.mobaide.app.ui.autoscan

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.wrapContentHeight
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.ArrowBack
import androidx.compose.material.icons.filled.KeyboardArrowDown
import androidx.compose.material.icons.filled.PlayArrow
import androidx.compose.material.icons.filled.Stop
import com.mobaide.app.ui.common.pixel.PixelButton
import com.mobaide.app.ui.common.pixel.PixelButtonStyle
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.ExtendedFloatingActionButton
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.FloatingActionButtonDefaults
import com.mobaide.app.ui.common.pixel.PixelStatusDot
import com.mobaide.app.ui.common.pixel.hardShadow
import com.mobaide.app.ui.securechannel.LocalSecureChannelBlock
import com.mobaide.app.ui.theme.TerminalBackground
import com.mobaide.app.ui.theme.TerminalForeground
import com.mobaide.app.ui.theme.pixel
import com.mobaide.app.ui.common.pixel.PixelScaffold
import com.mobaide.app.ui.common.pixel.PixelSnackbarHost
import androidx.compose.material3.SnackbarHostState
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import com.mobaide.app.ui.common.pixel.PixelTopBar
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.derivedStateOf
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.runtime.collectAsState
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.testTag
import com.mobaide.app.ui.theme.ChromeFontFamily
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlinx.coroutines.launch


@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun AutoScanDetailScreen(
    workspaceName: String,
    onBack: () -> Unit,
    viewModel: AutoScanDetailViewModel,
    connectionNotice: @Composable () -> Unit = {},
) {
    val ui by viewModel.uiState.collectAsState()
    val snackbarHostState = remember { SnackbarHostState() }

    LaunchedEffect(viewModel) {
        viewModel.errors.collect { msg ->
            snackbarHostState.showSnackbar(msg)
        }
    }

    PixelScaffold(
        snackbarHost = { PixelSnackbarHost(snackbarHostState) },
        topBar = {
            PixelTopBar(
                title = { Text(workspaceName) },
                navigationIcon = {
                    IconButton(onClick = onBack) {
                        Icon(Icons.Default.ArrowBack, contentDescription = "Back")
                    }
                },
            )
        },
    ) { padding ->
        // A blocked computer sends no scan: its notice is the whole screen.
        if (LocalSecureChannelBlock.current != null) {
            Box(modifier = Modifier.padding(padding)) { connectionNotice() }
            return@PixelScaffold
        }
        Column(
            modifier = Modifier.fillMaxSize().padding(padding),
        ) {
            HeaderCard(
                statusText = if (ui.stopped) "stopped" else ui.instance?.status ?: ui.connection.name,
                sourceAndAgent = ui.instance?.sourceAndAgent,
                nextScanAtIso = ui.nextScanAt,
                cycleNumber = ui.cycleNumber,
                showControls = !ui.stopped,
                onRunNow = viewModel::runNow,
                onStop = viewModel::stop,
            )

            PhaseTimeline(
                phases = ui.phases,
                activePhase = ui.activePhase,
                recentIssues = ui.recentIssues,
            )

            LogPane(
                lines = ui.logLines,
                isPaused = ui.isPausedAutoscroll,
                newLineCount = ui.newLineCount,
                onPaused = viewModel::setPaused,
                onResume = viewModel::resumeAutoscroll,
                modifier = Modifier.fillMaxSize(),
            )
        }
    }
}

@Composable
private fun HeaderCard(
    statusText: String,
    sourceAndAgent: String?,
    nextScanAtIso: String?,
    cycleNumber: Int,
    showControls: Boolean,
    onRunNow: () -> Unit,
    onStop: () -> Unit,
) {
    Card(
        modifier = Modifier.fillMaxWidth().padding(12.dp),
        colors = CardDefaults.cardColors(),
    ) {
        Column(modifier = Modifier.padding(12.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                StatusDot(statusText)
                Text(
                    text = statusText.replaceFirstChar { it.titlecase() },
                    style = MaterialTheme.typography.titleMedium,
                    modifier = Modifier.padding(start = 8.dp),
                )
                Text(
                    text = "  · cycle #$cycleNumber",
                    style = MaterialTheme.typography.bodySmall,
                )
            }
            if (sourceAndAgent != null) {
                Text(
                    text = sourceAndAgent,
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    modifier = Modifier
                        .padding(top = 4.dp)
                        .testTag("autoscan_detail_source_agent"),
                )
            }
            if (showControls) CountdownText(
                nextScanAtIso = nextScanAtIso,
                modifier = Modifier.padding(top = 6.dp),
                style = MaterialTheme.typography.bodyMedium,
            )
            if (showControls) Row(
                modifier = Modifier.fillMaxWidth().padding(top = 8.dp),
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                PixelButton(onClick = onRunNow, style = PixelButtonStyle.Primary) {
                    Icon(Icons.Default.PlayArrow, contentDescription = null)
                    Text("Run Now", modifier = Modifier.padding(start = 4.dp))
                }
                PixelButton(onClick = onStop, style = PixelButtonStyle.Danger) {
                    Icon(Icons.Default.Stop, contentDescription = null)
                    Text("Stop", modifier = Modifier.padding(start = 4.dp))
                }
            }
        }
    }
}

@Composable
private fun StatusDot(status: String) {
    val color = when (status.lowercase()) {
        "scanning", "running", "connected" -> MaterialTheme.pixel.statusRunning
        "idle", "connecting", "replaying" -> MaterialTheme.pixel.statusStarting
        "error", "failed", "disconnected" -> MaterialTheme.pixel.statusCrashed
        "stopped" -> MaterialTheme.pixel.statusStopped
        else -> MaterialTheme.pixel.statusStopped
    }
    PixelStatusDot(color = color)
}

@Composable
private fun PhaseTimeline(
    phases: Map<String, AutoScanDetailViewModel.PhaseState>,
    activePhase: String?,
    recentIssues: List<AutoScanDetailViewModel.IssueRow>,
) {
    Card(
        modifier = Modifier.fillMaxWidth().padding(horizontal = 12.dp),
    ) {
        Column(modifier = Modifier.padding(8.dp)) {
            PHASE_ORDER.forEach { phase ->
                val state = phases[phase] ?: AutoScanDetailViewModel.PhaseState()
                val isActive = phase == activePhase
                Row(
                    verticalAlignment = Alignment.CenterVertically,
                    modifier = Modifier.padding(vertical = 2.dp),
                ) {
                    Icon(
                        Icons.Default.KeyboardArrowDown,
                        contentDescription = null,
                        tint = phaseColor(state.status),
                    )
                    Text(
                        text = phase.replaceFirstChar { it.titlecase() },
                        style = if (isActive) MaterialTheme.typography.bodyLarge
                                else MaterialTheme.typography.bodyMedium,
                        modifier = Modifier.padding(start = 4.dp),
                    )
                    Text(
                        text = "  ${state.status}",
                        style = MaterialTheme.typography.bodySmall,
                        color = phaseColor(state.status),
                    )
                }
            }
            if (recentIssues.isNotEmpty()) {
                Text(
                    text = "Recent issues:",
                    style = MaterialTheme.typography.labelMedium,
                    modifier = Modifier.padding(top = 6.dp),
                )
                recentIssues.takeLast(5).forEach { row ->
                    Text(
                        text = "${row.identifier}: ${row.title} (${row.step}/${row.status})",
                        style = MaterialTheme.typography.bodySmall,
                        color = phaseColor(row.status),
                    )
                }
            }
        }
    }
}

@Composable
private fun phaseColor(status: String): Color = when (status) {
    "active" -> MaterialTheme.pixel.statusStarting
    "ok" -> MaterialTheme.pixel.statusRunning
    "failed" -> MaterialTheme.pixel.statusCrashed
    "skipped" -> MaterialTheme.pixel.statusStopped
    else -> MaterialTheme.pixel.statusStopped
}

@Composable
private fun LogPane(
    lines: List<AutoScanDetailViewModel.LogLine>,
    isPaused: Boolean,
    newLineCount: Int,
    onPaused: (Boolean) -> Unit,
    onResume: () -> Unit,
    modifier: Modifier = Modifier,
) {
    val listState = rememberLazyListState()
    val scope = rememberCoroutineScope()

    val isScrolledFromBottom by remember {
        derivedStateOf {
            val total = listState.layoutInfo.totalItemsCount
            val lastVisible = listState.layoutInfo.visibleItemsInfo.lastOrNull()?.index ?: -1
            total > 0 && lastVisible < total - 2
        }
    }
    LaunchedEffect(isScrolledFromBottom) {
        onPaused(isScrolledFromBottom)
    }

    // Keyed on the last line, not the count: a full ring keeps its size as it rolls.
    LaunchedEffect(lines.lastOrNull()?.id) {
        if (!isPaused && lines.isNotEmpty()) {
            listState.animateScrollToItem(lines.lastIndex)
        }
    }

    Box(modifier = modifier) {
        Surface(
            color = TerminalBackground,
            modifier = Modifier.fillMaxSize(),
        ) {
            LazyColumn(
                state = listState,
                contentPadding = PaddingValues(8.dp),
                modifier = Modifier.fillMaxSize(),
            ) {
                items(lines, key = { it.id }) { line ->
                    Text(
                        text = line.text,
                        color = TerminalForeground,
                        fontFamily = ChromeFontFamily,
                        fontSize = 12.sp,
                        modifier = Modifier.fillMaxWidth(),
                    )
                }
            }
        }
        if (isPaused && newLineCount > 0) {
            ExtendedFloatingActionButton(
                onClick = {
                    onResume()
                    if (lines.isNotEmpty()) scope.launch { listState.scrollToItem(lines.lastIndex) }
                },
                modifier = Modifier
                    .align(Alignment.BottomCenter)
                    .padding(16.dp)
                    .hardShadow(MaterialTheme.pixel.btnShadow),
                elevation = FloatingActionButtonDefaults.elevation(0.dp, 0.dp, 0.dp, 0.dp),
            ) {
                Text("▼ $newLineCount new")
            }
        }
    }
}
