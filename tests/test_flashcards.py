"""Testes unitários para Flashcards: algoritmo SM-2, persistência SQLite e interface."""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone

from mdnotes.flashcards.scheduler import (
    DEFAULT_EASE_FACTOR,
    MIN_EASE_FACTOR,
    STATE_LEARNING,
    STATE_NEW,
    STATE_RELEARNING,
    STATE_REVIEW,
    Rating,
    ScheduleState,
    format_interval,
    preview_intervals,
    schedule_card,
)


class SchedulerSM2Tests(unittest.TestCase):
    def setUp(self) -> None:
        self.now = datetime(2026, 12, 7, 12, 0, 0, tzinfo=timezone.utc)

    def test_new_card_learning_steps_and_graduation(self) -> None:
        new_card = ScheduleState(state=STATE_NEW, ease_factor=DEFAULT_EASE_FACTOR)

        # Preview inicial: Again=1 min, Hard=6 min, Good=10 min, Easy=4 dias
        previews = preview_intervals(new_card, now=self.now)
        self.assertEqual(previews[Rating.AGAIN], "1 min")
        self.assertEqual(previews[Rating.HARD], "6 min")
        self.assertEqual(previews[Rating.GOOD], "10 min")
        self.assertEqual(previews[Rating.EASY], "4 dias")

        # Good -> avança para passo 1 (10 min)
        s1 = schedule_card(new_card, Rating.GOOD, now=self.now)
        self.assertEqual(s1.state, STATE_LEARNING)
        self.assertEqual(s1.step, 1)
        self.assertEqual(s1.due_at, self.now + timedelta(minutes=10))
        self.assertEqual(format_interval(s1.interval), "10 min")

        # Again no passo 1 volta ao passo 0 (1 min)
        s_again = schedule_card(s1, Rating.AGAIN, now=self.now)
        self.assertEqual(s_again.state, STATE_LEARNING)
        self.assertEqual(s_again.step, 0)
        self.assertEqual(s_again.due_at, self.now + timedelta(minutes=1))

        # Good no passo 1 gradua para revisão (1 dia)
        s_grad = schedule_card(s1, Rating.GOOD, now=self.now)
        self.assertEqual(s_grad.state, STATE_REVIEW)
        self.assertEqual(s_grad.repetitions, 1)
        self.assertEqual(s_grad.interval, 1.0)
        self.assertEqual(s_grad.due_at, self.now + timedelta(days=1))

    def test_new_card_easy_graduates_immediately(self) -> None:
        new_card = ScheduleState(state=STATE_NEW)
        s = schedule_card(new_card, Rating.EASY, now=self.now)
        self.assertEqual(s.state, STATE_REVIEW)
        self.assertEqual(s.repetitions, 1)
        self.assertEqual(s.interval, 4.0)
        self.assertGreater(s.ease_factor, DEFAULT_EASE_FACTOR)
        self.assertEqual(s.due_at, self.now + timedelta(days=4))

    def test_review_progression_lapses_and_ease_bounds(self) -> None:
        # 1ª revisão graduada (interval=1, reps=1) -> Good vai para 6 dias
        rev1 = ScheduleState(state=STATE_REVIEW, ease_factor=2.5, interval=1.0, repetitions=1)
        rev2 = schedule_card(rev1, Rating.GOOD, now=self.now)
        self.assertEqual(rev2.state, STATE_REVIEW)
        self.assertEqual(rev2.repetitions, 2)
        self.assertEqual(rev2.interval, 6.0)
        self.assertEqual(format_interval(rev2.interval), "6 dias")

        # 2ª revisão -> Good multiplica por ease_factor (6 * 2.5 = 15 dias)
        rev3 = schedule_card(rev2, Rating.GOOD, now=self.now)
        self.assertEqual(rev3.repetitions, 3)
        self.assertEqual(rev3.interval, 15.0)

        # Hard reduz ease e aplica fator 1.2
        rev_hard = schedule_card(rev3, Rating.HARD, now=self.now)
        self.assertEqual(rev_hard.state, STATE_REVIEW)
        self.assertLess(rev_hard.ease_factor, rev3.ease_factor)
        self.assertEqual(rev_hard.interval, 18.0)

        # Easy aumenta ease e supera o intervalo de Good
        rev_easy = schedule_card(rev3, Rating.EASY, now=self.now)
        rev_good = schedule_card(rev3, Rating.GOOD, now=self.now)
        self.assertGreater(rev_easy.ease_factor, rev3.ease_factor)
        self.assertGreater(rev_easy.interval, rev_good.interval)

        # Again em revisão incrementa lapses, reduz ease e entra em relearning (10 min)
        lapsed = schedule_card(rev3, Rating.AGAIN, now=self.now)
        self.assertEqual(lapsed.state, STATE_RELEARNING)
        self.assertEqual(lapsed.lapses, 1)
        self.assertEqual(lapsed.repetitions, 0)
        self.assertAlmostEqual(lapsed.ease_factor, 2.3, places=3)
        self.assertEqual(lapsed.due_at, self.now + timedelta(minutes=10))

        # Relearning -> Good volta para review (1 dia)
        recovered = schedule_card(lapsed, Rating.GOOD, now=self.now)
        self.assertEqual(recovered.state, STATE_REVIEW)
        self.assertEqual(recovered.interval, 1.0)
        self.assertEqual(recovered.lapses, 1)

        # Ease nunca cai abaixo de MIN_EASE_FACTOR (1.3)
        low = ScheduleState(state=STATE_REVIEW, ease_factor=MIN_EASE_FACTOR, interval=5.0, repetitions=3)
        low_again = schedule_card(low, Rating.AGAIN, now=self.now)
        self.assertEqual(low_again.ease_factor, MIN_EASE_FACTOR)

    def test_format_interval_human_labels(self) -> None:
        self.assertEqual(format_interval(1 / 1440), "1 min")
        self.assertEqual(format_interval(10 / 1440), "10 min")
        self.assertEqual(format_interval(0.5), "12 h")
        self.assertEqual(format_interval(1.0), "1 dia")
        self.assertEqual(format_interval(4.0), "4 dias")
        self.assertEqual(format_interval(60.0), "2 meses")
        self.assertEqual(format_interval(365.0), "1 ano")


if __name__ == "__main__":
    unittest.main()
