package com.mobaide.app.ui.common

import androidx.compose.material3.SnackbarDuration
import androidx.compose.material3.SnackbarHostState
import androidx.compose.material3.SnackbarResult
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.staticCompositionLocalOf
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.repeatOnLifecycle
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.collectLatest

/**
 * The snackbar state for app-scoped notices, drawn by each `PixelScaffold` in
 * its own snackbar slot so the notice sits above that screen's FAB and bottom
 * bar. Null inside a scaffold's content, so a nested scaffold does not draw it twice.
 */
val LocalAppSnackbarHostState = staticCompositionLocalOf<SnackbarHostState?> { null }

/**
 * Shows app-scoped [notices] on whichever screen is on. A notice that comes
 * while the app is in the background waits until the app is visible again.
 *
 * While [updateReady], each return of the app to the foreground offers the
 * restart that installs the downloaded app update.
 */
@Composable
internal fun AppNotices(
    notices: Flow<String>,
    updateReady: Flow<Boolean>,
    onInstallUpdate: () -> Unit,
    content: @Composable () -> Unit,
) {
    val hostState = remember { SnackbarHostState() }
    val lifecycleOwner = LocalLifecycleOwner.current
    val currentOnInstallUpdate by rememberUpdatedState(onInstallUpdate)
    LaunchedEffect(notices, lifecycleOwner) {
        lifecycleOwner.repeatOnLifecycle(Lifecycle.State.STARTED) {
            notices.collect { hostState.showSnackbar(it) }
        }
    }
    LaunchedEffect(updateReady, lifecycleOwner) {
        lifecycleOwner.repeatOnLifecycle(Lifecycle.State.STARTED) {
            updateReady.collectLatest { ready ->
                if (!ready) return@collectLatest
                val result = hostState.showSnackbar(
                    message = "An app update is ready to install.",
                    actionLabel = "Restart",
                    withDismissAction = true,
                    duration = SnackbarDuration.Long,
                )
                if (result == SnackbarResult.ActionPerformed) currentOnInstallUpdate()
            }
        }
    }
    CompositionLocalProvider(LocalAppSnackbarHostState provides hostState, content = content)
}
