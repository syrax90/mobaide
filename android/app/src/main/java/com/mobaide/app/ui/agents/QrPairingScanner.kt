package com.mobaide.app.ui.agents

import androidx.compose.runtime.Composable
import androidx.compose.runtime.remember
import androidx.compose.ui.platform.LocalContext
import com.google.android.gms.common.moduleinstall.ModuleInstall
import com.mobaide.app.data.securechannel.APPROVAL_CODE_TAG
import com.mobaide.app.data.securechannel.APPROVAL_CODE_TAG_CAPS
import com.mobaide.app.data.securechannel.isValidAgentId
import com.google.android.gms.common.moduleinstall.ModuleInstallRequest
import com.google.mlkit.common.MlKitException
import com.google.mlkit.vision.barcode.common.Barcode
import com.google.mlkit.vision.codescanner.GmsBarcodeScanner
import com.google.mlkit.vision.codescanner.GmsBarcodeScannerOptions
import com.google.mlkit.vision.codescanner.GmsBarcodeScanning

/**
 * Composable launcher that wraps Google's Code Scanner.
 *
 * The Code Scanner module renders its own UI in a separate process, so
 * this app does NOT need the `CAMERA` permission. The first scan on a
 * device may trigger a one-time Play Services module install — surface
 * that to the user via [QrScanLauncher.warmUp].
 */
data class ParsedQrPairingPayload(
    val version: String,
    val relayUrl: String,
    val nonce: String,
    val trustKeyFp: String,
    val expUnix: Long,
    /** `MOBA2` only: the agent public key, 64 lowercase hex characters. */
    val agentKey: String = "",
    /** `MOBA2` only: the one-time pairing secret. Never log it and never store it. */
    val pairingSecret: String = "",
    /** `MOBA2` only: set for an enrolment code of a paired computer, where [nonce] is empty. */
    val agentId: String = "",
) {
    /** An enrolment code enrols this device with a paired computer and makes no relay claim. */
    val isEnrolmentCode: Boolean get() = agentId.isNotBlank()

    /** True when the code carries an agent key and a pairing secret. */
    val hasAgentKey: Boolean get() = agentKey.isNotEmpty()

    // A code holds a secret: no log and no crash report gets its text.
    override fun toString(): String = "ParsedQrPairingPayload($version)"
}

/** Parse `MOBA1|relay|nonce|fp|exp`. Returns null on any malformedness. */
fun parseMoba1(raw: String): ParsedQrPairingPayload? {
    val parts = raw.split("|")
    if (parts.size != 5) return null
    val (version, relayUrl, nonce, trustKeyFp, expStr) = parts
    if (version != "MOBA1") return null
    if (relayUrl.isBlank() || nonce.isBlank() || trustKeyFp.isBlank()) return null
    val expUnix = expStr.toLongOrNull() ?: return null
    return ParsedQrPairingPayload(
        version = version,
        relayUrl = relayUrl,
        nonce = nonce,
        trustKeyFp = trustKeyFp,
        expUnix = expUnix,
    )
}

private val HEX_32_BYTES = Regex("[0-9a-f]{64}")
private const val PAIRING_LINK_MARK = "/pair#"

/**
 * Parse `MOBA2|relay|nonce|fp|exp|agent_key|pairing_secret|agent_id`. Returns
 * null on any malformedness. Exactly one of the nonce and the agent ID is not
 * blank, and an agent ID that is not blank matches the agent ID rule. `tests/protocol_fixtures/pairing/qr_payload_v2.json` holds the rules.
 */
fun parseMoba2(raw: String): ParsedQrPairingPayload? {
    val parts = raw.split("|")
    if (parts.size != 8 || parts[0] != "MOBA2") return null
    val relayUrl = parts[1]
    val nonce = parts[2]
    val trustKeyFp = parts[3]
    val agentKey = parts[5]
    val pairingSecret = parts[6]
    val agentId = parts[7]
    if (relayUrl.isBlank() || trustKeyFp.isBlank()) return null
    if (nonce.isBlank() == agentId.isBlank()) return null
    if (agentId.isNotBlank() && !isValidAgentId(agentId)) return null
    if (!HEX_32_BYTES.matches(agentKey) || !HEX_32_BYTES.matches(pairingSecret)) return null
    val expUnix = parts[4].toLongOrNull() ?: return null
    return ParsedQrPairingPayload(
        version = parts[0],
        relayUrl = relayUrl,
        nonce = nonce,
        trustKeyFp = trustKeyFp,
        expUnix = expUnix,
        agentKey = agentKey,
        pairingSecret = pairingSecret,
        agentId = agentId,
    )
}

/**
 * Parse what a scan gives: a `MOBA1` or `MOBA2` text, or a pairing link
 * `{web origin}/pair#{base64url(text), no padding}`. Returns null for
 * anything else.
 */
fun parsePairingCode(raw: String): ParsedQrPairingPayload? {
    val mark = raw.indexOf(PAIRING_LINK_MARK)
    val text = if (mark < 0) {
        raw
    } else {
        try {
            val fragment = raw.substring(mark + PAIRING_LINK_MARK.length).trim().trimEnd('=')
            val bytes = java.util.Base64.getUrlDecoder().decode(fragment)
            Charsets.UTF_8.newDecoder().decode(java.nio.ByteBuffer.wrap(bytes)).toString()
        } catch (e: IllegalArgumentException) {
            return null
        } catch (e: java.nio.charset.CharacterCodingException) {
            return null
        }
    }
    return parseMoba1(text) ?: parseMoba2(text)
}

/** When a pairing code ends, in the words of the web client. The code is still valid here. */
internal fun expiresInMessage(expUnix: Long, nowSeconds: Long): String =
    when (val minutes = (expUnix - nowSeconds).coerceAtLeast(0) / 60) {
        0L -> "in under a minute"
        1L -> "in 1 minute"
        else -> "in $minutes minutes"
    }

/** What the paste box gives, as a scan result: [NOT_A_CODE] for text that is no pairing code. */
fun pastedPairingCode(text: String): Result<ParsedQrPairingPayload> =
    parsePairingCode(text.trim())?.let { Result.success(it) }
        ?: Result.failure(IllegalArgumentException(NOT_A_CODE))

/**
 * True for the text of a device approval code (`MOBAE`, or the `MOBAD` of an
 * older client): it goes to the approval flow, not to a pairing.
 */
fun isApprovalCodeText(raw: String): Boolean =
    raw.trim().let { it.startsWith("$APPROVAL_CODE_TAG_CAPS|") || it.startsWith("$APPROVAL_CODE_TAG|") }

class QrScanLauncher internal constructor(
    private val scanner: GmsBarcodeScanner,
    private val moduleInstaller: () -> Unit,
) {
    /**
     * Trigger the Code Scanner module install proactively, if not already
     * cached on-device. Best-effort; failures are silently dropped — the
     * scanner still works on first scan, just with a brief UX delay.
     */
    fun warmUp() = moduleInstaller()

    /** A scan that gives the text as it is, for a caller that also takes an approval code. */
    fun launchText(onResult: (Result<String>) -> Unit) {
        scanner.startScan()
            .addOnSuccessListener { barcode ->
                val raw = barcode.rawValue
                onResult(
                    if (raw == null) {
                        Result.failure(IllegalStateException("scanner returned no payload"))
                    } else {
                        Result.success(raw)
                    },
                )
            }
            .addOnCanceledListener {
                onResult(Result.failure(CancellationException("scan cancelled")))
            }
            .addOnFailureListener { exc ->
                onResult(Result.failure(scanFailure(exc)))
            }
    }

    fun launch(onResult: (Result<ParsedQrPairingPayload>) -> Unit) {
        scanner.startScan()
            .addOnSuccessListener { barcode ->
                val raw = barcode.rawValue
                if (raw == null) {
                    onResult(Result.failure(IllegalStateException("scanner returned no payload")))
                    return@addOnSuccessListener
                }
                val parsed = parsePairingCode(raw)
                if (parsed == null) {
                    onResult(Result.failure(IllegalArgumentException(
                        "Scanned QR is not a Mobaide pairing code"
                    )))
                    return@addOnSuccessListener
                }
                onResult(Result.success(parsed))
            }
            .addOnCanceledListener {
                onResult(Result.failure(CancellationException("scan cancelled")))
            }
            .addOnFailureListener { exc ->
                onResult(Result.failure(scanFailure(exc)))
            }
    }
}

/** Wraps the platform scanner so the cancel-from-user flow surfaces cleanly. */
class CancellationException(message: String) : Exception(message)

/**
 * The system Back button closes the scanner with no result, and the library
 * reports that as `INTERNAL`, not as a cancel. A real scanner error has its own code.
 */
internal fun scanFailure(exc: Exception): Exception =
    if (exc is MlKitException && exc.errorCode == MlKitException.INTERNAL) CancellationException("scan closed") else exc

@Composable
fun rememberQrPairingScanner(): QrScanLauncher {
    val context = LocalContext.current
    return remember(context) {
        val options = GmsBarcodeScannerOptions.Builder()
            .setBarcodeFormats(Barcode.FORMAT_QR_CODE)
            .enableAutoZoom()
            .build()
        val scanner = GmsBarcodeScanning.getClient(context, options)
        val moduleInstaller: () -> Unit = {
            val request = ModuleInstallRequest.newBuilder()
                .addApi(scanner)
                .build()
            ModuleInstall.getClient(context)
                .installModules(request)
        }
        // Trigger module install during first composition (earlier than a
        // LaunchedEffect, which runs after the first frame). Idempotent —
        // a second warmUp() call from a later LaunchedEffect is a no-op
        // when the module is already installing/installed.
        QrScanLauncher(scanner = scanner, moduleInstaller = moduleInstaller)
            .also { it.warmUp() }
    }
}
