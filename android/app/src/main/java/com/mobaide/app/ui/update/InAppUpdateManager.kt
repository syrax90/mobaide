package com.mobaide.app.ui.update

import android.app.Activity
import android.content.Context
import com.google.android.play.core.appupdate.AppUpdateManager
import com.google.android.play.core.appupdate.AppUpdateManagerFactory
import com.google.android.play.core.appupdate.AppUpdateOptions
import com.google.android.play.core.install.model.AppUpdateType
import com.google.android.play.core.install.model.InstallStatus
import com.google.android.play.core.install.model.UpdateAvailability
import com.google.android.play.core.ktx.requestAppUpdateInfo
import dagger.hilt.android.qualifiers.ApplicationContext
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import javax.inject.Inject
import javax.inject.Singleton

/**
 * Wraps the Play Core in-app update API. Two flows:
 *
 * * **Flexible** ([checkForUpdate]) — non-blocking download for normal
 *   releases. Checked every [Activity.onResume], but one version is offered only
 *   once per process: the close of Play's dialog is itself a resume. Play never
 *   installs the download by itself, so [updateReady] asks the user to restart.
 * * **Immediate** ([requestImmediateUpdate]) — used only when the
 *   server-driven version gate ([com.mobaide.app.data.repository.VersionGateRepository])
 *   declares the current build incompatible AND the Play Store reports an
 *   update is available. Server gate stays authoritative when Play has nothing.
 */
@Singleton
class InAppUpdateManager internal constructor(
    private val manager: AppUpdateManager,
) {
    @Inject
    constructor(@ApplicationContext context: Context) : this(AppUpdateManagerFactory.create(context))

    private val checkInFlight = java.util.concurrent.atomic.AtomicBoolean(false)
    private var offeredVersionCode: Int? = null

    private val _updateReady = MutableStateFlow(false)

    /** True while a downloaded flexible update waits for [installDownloadedUpdate]. */
    val updateReady: StateFlow<Boolean> = _updateReady.asStateFlow()

    init {
        // Never unregistered: this singleton lives as long as the process.
        manager.registerListener { state ->
            _updateReady.value = state.installStatus() == InstallStatus.DOWNLOADED
            // The user accepted this version, so a failed download is offered again.
            if (state.installStatus() == InstallStatus.FAILED) offeredVersionCode = null
        }
    }

    suspend fun checkForUpdate(activity: Activity) {
        if (!checkInFlight.compareAndSet(false, true)) return
        try {
            val info = try {
                manager.requestAppUpdateInfo()
            } catch (_: Throwable) {
                return
            }
            if (info.installStatus() == InstallStatus.DOWNLOADED) {
                _updateReady.value = true
                return
            }
            if (info.updateAvailability() == UpdateAvailability.UPDATE_AVAILABLE
                && info.isUpdateTypeAllowed(AppUpdateType.FLEXIBLE)
                && info.availableVersionCode() != offeredVersionCode
            ) {
                try {
                    val offered = manager.startUpdateFlowForResult(
                        info,
                        activity,
                        AppUpdateOptions.newBuilder(AppUpdateType.FLEXIBLE).build(),
                        REQUEST_CODE_FLEXIBLE,
                    )
                    if (offered) offeredVersionCode = info.availableVersionCode()
                } catch (_: Throwable) {
                }
            }
        } finally {
            checkInFlight.set(false)
        }
    }

    /** Installs the downloaded update: Play covers the app and restarts it. */
    fun installDownloadedUpdate() {
        manager.completeUpdate()
    }

    suspend fun requestImmediateUpdate(activity: Activity) {
        val info = try {
            manager.requestAppUpdateInfo()
        } catch (_: Throwable) {
            return
        }
        if (info.updateAvailability() == UpdateAvailability.UPDATE_AVAILABLE
            && info.isUpdateTypeAllowed(AppUpdateType.IMMEDIATE)
        ) {
            try {
                manager.startUpdateFlowForResult(
                    info,
                    activity,
                    AppUpdateOptions.newBuilder(AppUpdateType.IMMEDIATE).build(),
                    REQUEST_CODE_IMMEDIATE,
                )
            } catch (_: Throwable) {
            }
        }
    }

    companion object {
        private const val REQUEST_CODE_FLEXIBLE = 0xCA42
        private const val REQUEST_CODE_IMMEDIATE = 0xCA43
    }
}
