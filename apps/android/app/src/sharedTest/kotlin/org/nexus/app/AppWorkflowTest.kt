package org.nexus.app

import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.junit4.createAndroidComposeRule
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import androidx.compose.ui.test.performTextInput
import androidx.test.core.app.ApplicationProvider
import androidx.test.ext.junit.runners.AndroidJUnit4
import kotlinx.coroutines.runBlocking
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.nexus.core.Envelope
import org.nexus.core.Event
import org.nexus.core.GroupConfig
import org.nexus.core.Identity
import org.nexus.core.Json
import org.nexus.core.Loc
import java.io.File
import java.util.Base64

/**
 * Critical first-launch workflows, run against the real app (MainActivity, Engine, the Kotlin
 * node and its on-disk log). The same file runs on the JVM under Robolectric
 * (`./gradlew :app:testDebugUnitTest`) and on a phone (`./gradlew :app:connectedDebugAndroidTest`).
 *
 * On a phone these tests RESET the app's group data: run them only on a test device.
 * All data is synthetic.
 */
@RunWith(AndroidJUnit4::class)
class AppWorkflowTest {
    @get:Rule val ui = createAndroidComposeRule<MainActivity>()

    private val admin = Identity.generate()
    private val group = GroupConfig("g-apptest-" + System.nanoTime(), "Drill group (SYNTHETIC)", admin.publicKeyHex, "Control room")
    private val now = System.currentTimeMillis()
    private val day = 86_400_000L

    /** A join code in the format NexusNode.join_code() produces (no addresses: nothing to dial). */
    private fun joinCode(): String {
        val m = mapOf("v" to 1L, "g" to group.groupId, "n" to group.name, "k" to admin.publicKeyHex, "an" to group.adminName, "a" to emptyList<String>())
        return "NEXUS1:" + Base64.getUrlEncoder().withoutPadding().encodeToString(Json.canonical(m).toByteArray(Charsets.UTF_8))
    }

    /** What the administrator's device signs when it approves this phone. */
    private fun approve(role: String = "rescue_volunteer"): String {
        val s = Engine.state.value
        val (body, sig) = Envelope.build(admin, "MEMBERSHIP_GRANTED", mapOf(
            "group_id" to group.groupId, "node_id" to s.nodeId, "public_key" to Engine.node!!.identity.publicKeyHex, "role" to role,
            "display_name" to s.name, "valid_from" to now - day, "valid_until" to now + 7 * day, "key_epoch" to 0L),
            authorSeq = 1, logicalClock = 1, createdAt = now)
        return Engine.node!!.replica.ingest(Event(body, sig).wire(), null)
    }

    private fun waitFor(what: String, timeoutMs: Long = 10_000, f: () -> Boolean) {
        try { ui.waitUntil(timeoutMs) { f() } } catch (e: Throwable) { throw AssertionError("timed out waiting for: $what", e) }
    }

    @Before fun clean() { if (Engine.node != null) Engine.leave() }
    @After fun tearDown() { if (Engine.node != null) Engine.leave() }

    @Test fun firstLaunchShowsOnboardingAndKeepsOneIdentity() {
        ui.onNodeWithText("Offline disaster coordination").assertIsDisplayed()
        val fp = Engine.state.value.fingerprint
        assertTrue("fingerprint shown", fp.isNotEmpty())
        val ctx = ApplicationProvider.getApplicationContext<android.content.Context>()
        val cfg = File(ctx.filesDir, "node.json").readText()
        assertTrue("signing seed stored on the device", cfg.contains("\"seed\""))
        // A restart (Engine.init again, as after process death) keeps the same identity.
        val id = Engine.state.value.nodeId
        Engine.init(ctx)
        assertEquals(id, Engine.state.value.nodeId)
    }

    @Test fun invalidJoinCodeShowsAClearMessage() {
        ui.onNodeWithText("How others see you").performTextInput("Test phone")
        ui.onNodeWithText("Join code").performTextInput("hello")
        ui.onNodeWithText("Join with code").performScrollTo().performClick()
        waitFor("error message") { ui.onAllNodes(androidx.compose.ui.test.hasText("This is not a NEXUS join code")).fetchSemanticsNodes().isNotEmpty() }
        assertNull("no node started for a bad code", Engine.node)
    }

    @Test fun typedOnboardingTextSurvivesRotation() {
        ui.onNodeWithText("How others see you").performTextInput("Boat Team (SYNTHETIC)")
        ui.activityRule.scenario.recreate()   // what a rotation does to the activity
        ui.onNodeWithText("Boat Team (SYNTHETIC)").assertIsDisplayed()
    }

    @Test fun validCodeWaitsForApprovalThenOpensTheApp() {
        ui.onNodeWithText("How others see you").performTextInput("Test phone")
        ui.onNodeWithText("Join code").performTextInput(joinCode())
        ui.onNodeWithText("Join with code").performScrollTo().performClick()
        waitFor("waiting screen") { Engine.node != null && ui.onAllNodes(androidx.compose.ui.test.hasText("Waiting for approval")).fetchSemanticsNodes().isNotEmpty() }
        assertEquals("new", approve())
        waitFor("main screen") { ui.onAllNodes(androidx.compose.ui.test.hasText(group.name)).fetchSemanticsNodes().isNotEmpty() }
    }

    @Test fun reportIsSavedLocallyMarkedUnsentAndSurvivesRestart() {
        val ctx = ApplicationProvider.getApplicationContext<android.content.Context>()
        runBlocking { Engine.join(joinCode(), "Test phone") }
        assertEquals("new", approve())
        val title = "Family on rooftop (SYNTHETIC)"
        val err = runBlocking { Engine.act { it.report("stranded_people", title, "test", Loc(12.9776, 80.2210, 15, "gps"), 5, 5, emptyList()) } }
        assertNull(err)
        // No peer has acknowledged it: it must count as waiting to send, not as delivered.
        waitFor("unsent count") { Engine.state.value.waitingToSend == 1 }
        waitFor("incident in the list") { ui.onAllNodes(androidx.compose.ui.test.hasText("Incidents", substring = true)).fetchSemanticsNodes().isNotEmpty() }
        ui.onNodeWithText("Incidents (1)").performClick()
        ui.onNodeWithText(title).assertIsDisplayed()
        // Process restart: stop the node and start again from what is on disk.
        Engine.node!!.stop()
        Engine.init(ctx)
        val n = Engine.node
        assertNotNull("node restarts from saved group config", n)
        assertTrue("incident replayed from the on-disk log", n!!.graph().incidents.values.any { it.title == title })
        assertEquals("approval replayed too", "rescue_volunteer", n.replica.role)
    }
}
