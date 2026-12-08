package com.mobaide.app.ui.common

import android.graphics.Bitmap
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.runtime.Composable
import androidx.compose.runtime.remember
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.FilterQuality
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.tooling.preview.Preview
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import com.google.zxing.BarcodeFormat
import com.google.zxing.EncodeHintType
import com.google.zxing.WriterException
import com.google.zxing.qrcode.QRCodeWriter
import com.google.zxing.qrcode.decoder.ErrorCorrectionLevel
import com.mobaide.app.ui.theme.MobaideTheme

/**
 * A QR code of [text], dark on white also in the dark theme, so that every
 * camera reads it. One pixel for each module: the scale keeps the edges hard.
 */
@Composable
fun QrCodeImage(
    text: String,
    contentDescription: String,
    modifier: Modifier = Modifier,
    size: Dp = 240.dp,
) {
    val bitmap = remember(text) { qrBitmap(text) } ?: return
    Image(
        bitmap = bitmap,
        contentDescription = contentDescription,
        filterQuality = FilterQuality.None,
        modifier = modifier
            .background(Color.White)
            .padding(8.dp)
            .size(size),
    )
}

private fun qrBitmap(text: String): ImageBitmap? {
    val matrix = try {
        QRCodeWriter().encode(
            text,
            BarcodeFormat.QR_CODE,
            0,
            0,
            mapOf(
                EncodeHintType.MARGIN to 1,
                EncodeHintType.ERROR_CORRECTION to ErrorCorrectionLevel.M,
                EncodeHintType.CHARACTER_SET to "UTF-8",
            ),
        )
    } catch (e: WriterException) {
        return null
    } catch (e: IllegalArgumentException) {
        return null
    }
    val width = matrix.width
    val height = matrix.height
    val pixels = IntArray(width * height) { i ->
        if (matrix.get(i % width, i / width)) android.graphics.Color.BLACK else android.graphics.Color.WHITE
    }
    return Bitmap.createBitmap(pixels, width, height, Bitmap.Config.ARGB_8888).asImageBitmap()
}

@Preview(name = "QR light", showBackground = true)
@Composable
private fun QrCodeImagePreviewLight() {
    MobaideTheme(darkTheme = false) { QrCodeImage("MOBAD|preview", "QR code", size = 160.dp) }
}

@Preview(name = "QR dark", showBackground = true, backgroundColor = 0xFF121212)
@Composable
private fun QrCodeImagePreviewDark() {
    MobaideTheme(darkTheme = true) { QrCodeImage("MOBAD|preview", "QR code", size = 160.dp) }
}
