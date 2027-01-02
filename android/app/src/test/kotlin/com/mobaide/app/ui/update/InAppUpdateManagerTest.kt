package com.mobaide.app.ui.update

import android.app.Activity
import com.google.android.play.core.appupdate.testing.FakeAppUpdateManager
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.Robolectric
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config

/** Each [InAppUpdateManager.checkForUpdate] stands for one `MainActivity.onResume`. */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [33])
class InAppUpdateManagerTest {

    private val play = FakeAppUpdateManager(RuntimeEnvironment.getApplication())
    private val activity = Robolectric.buildActivity(Activity::class.java).get()

    @Test
    fun declinedVersion_isNotOfferedAgain_butANewerOneIs() = runTest {
        val manager = InAppUpdateManager(play)
        play.setUpdateAvailable(101)
        manager.checkForUpdate(activity)
        assertTrue(play.isConfirmationDialogVisible)

        // The close of Play's dialog resumes the activity.
        play.userRejectsUpdate()
        manager.checkForUpdate(activity)
        assertFalse(play.isConfirmationDialogVisible)

        play.setUpdateAvailable(102)
        manager.checkForUpdate(activity)
        assertTrue(play.isConfirmationDialogVisible)

        // A download that the user cancels is a no too.
        play.userAcceptsUpdate()
        play.downloadStarts()
        play.userCancelsDownload()
        manager.checkForUpdate(activity)
        assertFalse(play.isConfirmationDialogVisible)
    }

    @Test
    fun acceptedUpdate_isOfferedAgainAfterAFailedDownload_thenWaitsForTheUsersRestart() = runTest {
        val manager = InAppUpdateManager(play)
        play.setUpdateAvailable(101)
        manager.checkForUpdate(activity)
        play.userAcceptsUpdate()
        play.downloadStarts()
        play.downloadFails()
        manager.checkForUpdate(activity)
        assertTrue(play.isConfirmationDialogVisible)

        play.userAcceptsUpdate()
        play.downloadStarts()
        assertFalse(manager.updateReady.value)

        play.downloadCompletes()
        assertTrue(manager.updateReady.value)
        assertFalse(play.isInstallSplashScreenVisible)

        manager.installDownloadedUpdate()
        assertTrue(play.isInstallSplashScreenVisible)
        assertFalse(manager.updateReady.value)
    }

    @Test
    fun updateDownloadedBeforeThisProcess_isReadyOnTheNextResume() = runTest {
        play.setUpdateAvailable(101)
        InAppUpdateManager(play).checkForUpdate(activity)
        play.userAcceptsUpdate()
        play.downloadStarts()
        play.downloadCompletes()

        val restarted = InAppUpdateManager(play)
        restarted.checkForUpdate(activity)

        assertTrue(restarted.updateReady.value)
        assertFalse(play.isConfirmationDialogVisible)
    }
}
