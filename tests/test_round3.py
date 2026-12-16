"""Round 3 tests: the uncommitted openNovel / relink cooldown / legacy mirror fixes, plus coverage gaps in the fetch
wrapper, settings resend and reconcile error field. Library-list tests live in test_library_load_guard.py and the
server read gate in test_read_gate.py. Scenarios run in tests/reader_sync_harness.js (real public/js files in Node)."""
import unittest

from tests.test_reader_sync_audit import run, NODE
from tests.test_library_load_guard import run as run_library


@unittest.skipIf(NODE is None, "node is not installed on this machine")
class OpenNovelOfflineCopyTests(unittest.TestCase):
    def test_401_with_the_book_saved_opens_it_and_says_unlinked(self):
        res = run("r3-open-novel", "401-in-idb")
        self.assertEqual(res["opened"], ["c1"])
        self.assertEqual(res["noted"], [["unlinked", True]])
        self.assertEqual(res["alerts"], [])

    def test_401_with_no_saved_copy_says_the_device_is_not_linked(self):
        res = run("r3-open-novel", "401-no-copy")
        self.assertEqual(res["opened"], [])
        self.assertEqual(len(res["alerts"]), 1)
        self.assertIn("not linked", res["alerts"][0])

    def test_404_with_the_book_saved_says_it_is_only_on_this_device(self):
        # Round 4 (engine review): a book the server lost opened from the device copy with no sign at all.
        res = run("r3-open-novel", "404-in-idb")
        self.assertEqual(res["opened"], ["c1"])
        self.assertEqual(res["noted"], [["missing", True]])

    def test_404_with_no_saved_copy_says_not_found(self):
        res = run("r3-open-novel", "404-no-copy")
        self.assertEqual(res["opened"], [])
        self.assertEqual(len(res["alerts"]), 1)
        self.assertIn("not found", res["alerts"][0].lower())

    def test_a_live_open_clears_the_saved_copy_mark(self):
        res = run("r3-open-novel", "live")
        self.assertEqual(res["opened"], ["c1"])
        self.assertEqual(res["noted"], [])
        self.assertEqual(res["cleared"], 1, "a live book open left the badge saying SAVED COPY")

    def test_stalled_body_settles_after_the_15s_timer_and_opens_the_saved_copy(self):
        res = run("r3-open-novel", "stall-in-idb")
        self.assertFalse(res["hung"], "openNovel never settled after the 15 s timer fired")
        self.assertEqual(res["opened"], ["c1"])
        self.assertEqual(res["noted"], [["unreachable", True]])


@unittest.skipIf(NODE is None, "node is not installed on this machine")
class RelinkCooldownTests(unittest.TestCase):
    def test_outage_answers_allow_a_retry_after_15s(self):
        for mode in ("503", "throws"):
            res = run("r3-cooldown", mode)
            self.assertEqual((res["afterFirst"], res["after15s"]), (1, 2), mode)

    def test_refusals_keep_the_60s_cooldown(self):
        for mode in ("400", "success-false"):
            res = run("r3-cooldown", mode)
            self.assertEqual((res["afterFirst"], res["after15s"], res["after61s"]), (1, 1, 2), mode)


@unittest.skipIf(NODE is None, "node is not installed on this machine")
class LegacyMirrorTests(unittest.TestCase):
    def test_legacy_copy_is_returned_even_when_moving_it_fails(self):
        res = run("r3-legacy-mirror")
        self.assertEqual(res["saveCalls"], 1)
        self.assertEqual(res["got"], ["a"])


@unittest.skipIf(NODE is None, "node is not installed on this machine")
class FetchWrapperTests(unittest.TestCase):
    def test_two_gets_share_one_relink_and_a_third_30s_later_does_not_relink(self):
        res = run("r3-wrapper", "shared")
        self.assertEqual((res["statusA"], res["statusB"]), (200, 200))
        self.assertEqual(res["registersAfterTwo"], 1)
        self.assertEqual(res["statusC"], 401)
        self.assertEqual(res["registersAfterThird"], 1)

    def test_a_retry_that_still_answers_401_is_returned_once(self):
        res = run("r3-wrapper", "always-401")
        self.assertEqual(res["status"], 401)
        self.assertEqual(res["gets"], 2)
        self.assertEqual(res["registers"], 1)


@unittest.skipIf(NODE is None, "node is not installed on this machine")
class SettingsResendTests(unittest.TestCase):
    def test_401_with_failed_relink_keeps_settings_pending_and_local(self):
        res = run("r3-settings", "fail-relink")
        self.assertTrue(res["pending"])
        self.assertEqual(res["localFontSize"], 20)

    def test_successful_relink_sends_one_pending_settings_post(self):
        res = run("r3-settings", "resend-after-relink")
        self.assertTrue(res["ok"])
        self.assertEqual(res["settingsPosts"], 1)
        self.assertFalse(res["pendingAfter"])

    def test_successful_relink_sends_no_settings_when_nothing_is_pending(self):
        res = run("r3-settings", "none-pending")
        self.assertTrue(res["ok"])
        self.assertEqual(res["settingsPosts"], 0)

    def test_online_event_resends_pending_settings(self):
        res = run("r3-settings", "online-event")
        self.assertEqual(res["bound"], ["offline", "online"])
        self.assertEqual(res["resendCalls"], 1)
        self.assertEqual(res["settingsPosts"], 1)


@unittest.skipIf(NODE is None, "node is not installed on this machine")
class ReconcileErrorFieldTests(unittest.TestCase):
    def test_state_read_that_throws_is_unreachable(self):
        res = run("r3-reconcile-error", "read-throws")
        self.assertEqual(res["result"]["error"], "unreachable")

    def test_401_with_failed_relink_is_unauthorized(self):
        res = run("r3-reconcile-error", "read-401-relink-fails")
        self.assertEqual(res["result"]["error"], "unauthorized")
        self.assertEqual(res["registers"], 1)

    def test_push_401_after_failed_relink_pushes_nothing(self):
        res = run("r3-reconcile-error", "push-401-relink-fails")
        self.assertEqual(res["result"]["pushed"], 0)
        self.assertEqual(res["progressPosts"], 1)


@unittest.skipIf(NODE is None, "node is not installed on this machine")
class BadgeRecoveryTests(unittest.TestCase):
    """Cold review (Gemini, round 3): the badge stayed on NOT LINKED / SAVED COPY, with a red dot, after recovery."""

    def test_red_dot_clears_when_back_online(self):
        res = run("r3-dot")
        self.assertEqual(res["red"], "#ef4444")
        self.assertEqual(res["afterOnline"], "", "the dot stayed red after coming back online")
        self.assertEqual(res["afterSyncing"], "")

    def test_good_library_load_resets_the_saved_copy_badge(self):
        for first, shown in (("timeout", "SAVED COPY"), ("401", "NOT LINKED")):
            with self.subTest(first=first):
                res = run_library("seq:%s,ok" % first)
                self.assertIn(["offline", shown], res["statuses"])
                self.assertEqual(res["badgeText"], "SYNCED", "badge still said the saved copy was shown")

    def test_good_library_load_leaves_a_waiting_save_badge_alone(self):
        res = run_library("seq:mark-local-only,ok")
        self.assertEqual(res["badgeText"], "LOCAL ONLY")


@unittest.skipIf(NODE is None, "node is not installed on this machine")
class SyncPillTests(unittest.TestCase):
    """Round 4: the sync badge never existed in the page (every updateStatus was a no-op). It is now a pill next to the
    library count, shown only when something needs attention, and one tap tries again (relinking first if needed)."""

    def test_pill_shows_for_attention_states_and_hides_when_all_is_well(self):
        res = run_library("seq:401")
        self.assertFalse(res["pillHidden"], "NOT LINKED pill not shown")
        self.assertEqual(res["badgeText"], "NOT LINKED")
        res = run_library("seq:401,ok")
        self.assertTrue(res["pillHidden"], "pill still shown after a good load")

    def test_tap_on_not_linked_relinks_despite_the_cooldown_and_reloads(self):
        res = run_library("seq:401,tap")
        self.assertEqual(res["registers"], 1, "the tap did not relink (cooldown not skipped)")
        self.assertEqual(res["badgeText"], "SYNCED")
        self.assertTrue(res["pillHidden"])
        self.assertEqual(res["novels"], ["a", "b"])

    def test_tap_with_a_failing_relink_keeps_not_linked_and_says_so(self):
        res = run_library("seq:401,tap-fail")
        self.assertEqual(res["badgeText"], "NOT LINKED")
        self.assertFalse(res["pillHidden"])
        self.assertTrue(any("Could not link" in t for t in res["toastsPerStep"][1]), res["toastsPerStep"])

    def test_coming_back_online_reloads_a_saved_copy_instead_of_saying_online(self):
        res = run_library("seq:timeout,online")
        self.assertNotIn(["synced", "ONLINE"], res["statuses"], "ONLINE was put over the saved copy")
        self.assertEqual(res["badgeText"], "SYNCED")
        self.assertTrue(res["pillHidden"])
        self.assertEqual(res["novels"], ["a", "b"])

    def test_missing_book_note_names_the_server(self):
        res = run_library("seq:note-missing")
        self.assertEqual(res["badgeText"], "SAVED COPY")
        self.assertTrue(any("not on the server" in t for t in res["toastsPerStep"][0]), res["toastsPerStep"])

    def test_good_load_clears_a_stale_offline_label(self):
        res = run_library("seq:mark-offline,ok")
        self.assertEqual(res["badgeText"], "SYNCED")
        self.assertTrue(res["pillHidden"])


if __name__ == "__main__":
    unittest.main()
