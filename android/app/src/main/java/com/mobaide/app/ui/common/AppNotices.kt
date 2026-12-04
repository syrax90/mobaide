package com.mobaide.app.ui.common

import androidx.compose.material3.SnackbarHostState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.remember
import androidx.compose.runtime.staticCompositionLocalOf
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.repeatOnLifecycle
import kotlinx.coroutines.flow.Flow

/**
 * The snackbar state for app-scoped notices, drawn by each `PixelScaffold` in
 * its own snackbar slot so the notice sits above that screen's FAB and bottom
 * bar. Null inside a scaffold's content, so a nested scaffold does not draw it twice.
 */
val LocalAppSnackbarHostState = staticCompositionLocalOf<SnackbarHostState?> { null }

/**
 * Shows app-scoped [notices] on whichever screen is on. A notice that comes
 * while the app is in the background waits until the app is visible again.
 */
@Composable
internal fun AppNotices(notices: Flow<String>, content: @Composable () -> Unit) {
    val hostState = remember { SnackbarHostState() }
    val lifecycleOwner = LocalLifecycleOwner.current
    LaunchedEffect(notices, lifecycleOwner) {
        lifecycleOwner.repeatOnLifecycle(Lifecycle.State.STARTED) {
            notices.collect { hostState.showSnackbar(it) }
        }
    }
    CompositionLocalProvider(LocalAppSnackbarHostState provides hostState, content = content)
}
