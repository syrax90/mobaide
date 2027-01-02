package com.mobaide.app.ui.common.pixel

import android.os.Build
import android.window.OnBackInvokedCallback
import android.window.OnBackInvokedDispatcher
import androidx.activity.compose.BackHandler
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.BottomSheetDefaults
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.ModalBottomSheet
import androidx.compose.material3.ModalBottomSheetDefaults
import androidx.compose.material3.ModalBottomSheetProperties
import androidx.compose.material3.SheetState
import androidx.compose.material3.SheetValue
import androidx.compose.material3.Snackbar
import androidx.compose.material3.SnackbarHost
import androidx.compose.material3.SnackbarHostState
import androidx.compose.material3.rememberModalBottomSheetState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.drawWithContent
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.RectangleShape
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.platform.LocalView
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import androidx.compose.ui.window.DialogProperties
import com.mobaide.app.ui.theme.pixel

/**
 * Drop-in for M3 [AlertDialog]: square bg-2 plate, surface-2 ring, 4dp hard
 * black shadow, accent title. The end/bottom padding reserves the shadow's
 * room inside the dialog window so it isn't clipped.
 */
@Composable
fun PixelAlertDialog(
    onDismissRequest: () -> Unit,
    confirmButton: @Composable () -> Unit,
    modifier: Modifier = Modifier,
    dismissButton: @Composable (() -> Unit)? = null,
    icon: @Composable (() -> Unit)? = null,
    title: @Composable (() -> Unit)? = null,
    text: @Composable (() -> Unit)? = null,
    properties: DialogProperties = DialogProperties(),
) {
    AlertDialog(
        onDismissRequest = onDismissRequest,
        confirmButton = confirmButton,
        modifier = modifier
            .padding(end = 4.dp, bottom = 4.dp)
            .hardShadow(MaterialTheme.pixel.modalShadow)
            .pixelFrame(MaterialTheme.pixel.surface2),
        dismissButton = dismissButton,
        icon = icon,
        title = title,
        text = text,
        shape = RectangleShape,
        containerColor = MaterialTheme.colorScheme.surfaceContainerHigh,
        titleContentColor = MaterialTheme.colorScheme.primary,
        textContentColor = MaterialTheme.colorScheme.onSurfaceVariant,
        properties = properties,
    )
}

/** The web system has no rounded pill handle: a 32x4dp rule-colored bar. */
@Composable
fun PixelDragHandle(modifier: Modifier = Modifier) {
    Box(
        modifier = modifier
            .padding(vertical = 12.dp)
            .width(32.dp)
            .height(4.dp)
            .background(MaterialTheme.pixel.rule),
    )
}

/**
 * Drop-in for M3 [ModalBottomSheet]: square bg-2 sheet, surface-2 ring,
 * square drag handle, web scrim.
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun PixelBottomSheet(
    onDismissRequest: () -> Unit,
    modifier: Modifier = Modifier,
    sheetState: SheetState = rememberModalBottomSheetState(),
    sheetMaxWidth: Dp = BottomSheetDefaults.SheetMaxWidth,
    dragHandle: @Composable (() -> Unit)? = { PixelDragHandle() },
    contentWindowInsets: @Composable () -> WindowInsets = { BottomSheetDefaults.windowInsets },
    properties: ModalBottomSheetProperties = ModalBottomSheetDefaults.properties,
    content: @Composable ColumnScope.() -> Unit,
) {
    ModalBottomSheet(
        onDismissRequest = onDismissRequest,
        modifier = modifier.sheetFrame(MaterialTheme.pixel.surface2, sheetState),
        sheetState = sheetState,
        sheetMaxWidth = sheetMaxWidth,
        shape = RectangleShape,
        containerColor = MaterialTheme.colorScheme.surfaceContainerLow,
        contentColor = MaterialTheme.colorScheme.onSurface,
        scrimColor = MaterialTheme.pixel.scrim,
        dragHandle = dragHandle,
        contentWindowInsets = contentWindowInsets,
        properties = properties,
        content = content,
    )
}

/**
 * A fully expanded [PixelBottomSheet] that nothing can close while [busy].
 *
 * M3 hides the sheet before it calls `onDismissRequest`, so `confirmValueChange`
 * has to veto the scrim and the swipe. That lambda is a key of the sheet state:
 * one that captured [busy] would recreate the sheet on each change and slide it
 * in again. Back skips the veto, so the content gates it twice.
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun PixelFormSheet(
    busy: Boolean,
    onDismiss: () -> Unit,
    modifier: Modifier = Modifier,
    content: @Composable ColumnScope.() -> Unit,
) {
    val currentBusy = rememberUpdatedState(busy)
    PixelBottomSheet(
        onDismissRequest = { if (!currentBusy.value) onDismiss() },
        modifier = modifier,
        sheetState = rememberModalBottomSheetState(
            skipPartiallyExpanded = true,
            confirmValueChange = { it != SheetValue.Hidden || !currentBusy.value },
        ),
    ) {
        // Not `shouldDismissOnBackPress`: an open M3 sheet ignores a change of it.
        BackHandler(enabled = busy) {}
        if (busy) SwallowSystemBack()
        content()
    }
}

/**
 * With predictive back, M3's own callback outranks [BackHandler], so a
 * callback above it has to take the gesture.
 */
@Composable
private fun SwallowSystemBack() {
    if (Build.VERSION.SDK_INT < Build.VERSION_CODES.TIRAMISU) return
    val view = LocalView.current
    DisposableEffect(view) {
        val dispatcher = view.findOnBackInvokedDispatcher()
        val callback = OnBackInvokedCallback {}
        dispatcher?.registerOnBackInvokedCallback(OnBackInvokedDispatcher.PRIORITY_OVERLAY, callback)
        onDispose { dispatcher?.unregisterOnBackInvokedCallback(callback) }
    }
}

/** [pixelFrame] of a sheet: M3 moves the sheet to its offset inside this modifier, so the frame moves too. */
@OptIn(ExperimentalMaterial3Api::class)
private fun Modifier.sheetFrame(color: Color, sheetState: SheetState, width: Dp = 2.dp): Modifier = drawWithContent {
    drawContent()
    // No offset before the first layout.
    val top = runCatching { sheetState.requireOffset() }.getOrNull() ?: return@drawWithContent
    val stroke = width.toPx()
    drawRect(
        color = color,
        topLeft = Offset(stroke / 2, top + stroke / 2),
        size = Size(size.width - stroke, size.height - stroke),
        style = Stroke(stroke),
    )
}

/**
 * Drop-in for M3 [SnackbarHost]: bg-2 plate, surface-2 ring, 4dp hard black
 * shadow, accent action — the web toast/undo bar.
 */
@Composable
fun PixelSnackbarHost(
    hostState: SnackbarHostState,
    modifier: Modifier = Modifier,
) {
    SnackbarHost(hostState = hostState, modifier = modifier) { data ->
        Snackbar(
            snackbarData = data,
            modifier = Modifier
                .padding(12.dp)
                .padding(end = 4.dp, bottom = 4.dp)
                .hardShadow(MaterialTheme.pixel.modalShadow)
                .pixelFrame(MaterialTheme.pixel.surface2),
            shape = RectangleShape,
            containerColor = MaterialTheme.colorScheme.surfaceContainerLow,
            contentColor = MaterialTheme.colorScheme.onSurface,
            actionColor = MaterialTheme.colorScheme.primary,
            actionContentColor = MaterialTheme.colorScheme.primary,
            dismissActionContentColor = MaterialTheme.colorScheme.onSurfaceVariant,
        )
    }
}
