package org.nexus.core

import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertTrue

/** The same cases as tests/test_slow_link.py. */
class SendWindowTest {
    private var now = 0L
    private val window = SendWindow { now }
    private var next = 0

    /** Sends one message as large as allowed, in events of 1 KiB, and returns their ids. */
    private fun fill(): List<String> = List(minOf(window.room(), window.messageBytes / 1024)) { "e${next++}".also { id -> window.sending(id, 1024) } }

    @Test fun startsWithTwoShortMessagesAndThenWaits() {
        assertEquals(16, fill().size); assertTrue(window.room() > 0)
        assertEquals(16, fill().size); assertEquals(0, window.room())
    }

    @Test fun growsToTheOldBatchSizeWhileAnswersComeQuickly() {
        repeat(12) { val ids = fill(); now += 20; window.acked(ids) }
        assertEquals(256 * 1024, window.messageBytes)
        assertEquals(SendWindow.WINDOW, window.room())
    }

    @Test fun shrinksWhenAnswersTakeLongAndStaysUsable() {
        repeat(12) { val ids = fill(); now += 20; window.acked(ids) }
        repeat(12) { val ids = fill(); now += 7_000; window.acked(ids) }
        assertEquals(SendWindow.MIN_BYTES / 2, window.messageBytes)
        assertEquals(8, fill().size)
    }

    @Test fun offersEventsAgainWhenNoAnswerComes() {
        val ids = fill() + fill()
        now += 9_000; window.written(ids)              // writing alone took nine seconds
        now += 9_000; assertEquals(0, window.room()); assertTrue(window.holds(ids[0]))
        now += 2_000; assertEquals(SendWindow.WINDOW, window.room()); assertTrue(!window.holds(ids[0]))
        assertEquals(8 * 1024, window.messageBytes)
    }

    @Test fun anEventLargerThanTheLimitStillGoesAlone() {
        window.sending("big", 24 * 1024); assertEquals(0, window.room())
        now += 6_000; window.acked(listOf("big", "never sent")); assertEquals(SendWindow.WINDOW, window.room())
    }
}
