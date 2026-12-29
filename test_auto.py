"""Offline integration tests for GymUp, the paid review and Telegram delivery."""
import contextlib
import json
import sqlite3
import threading
import unittest
from unittest.mock import patch
import bot
import auto_review
import gymup_sync as sync
import test_upgrade
from test_menu import update


class AutoReviewTests(unittest.TestCase):
    send=test_upgrade.UpgradeTests.send
    run_link=test_upgrade.UpgradeTests.run_link
    fake_download=test_upgrade.UpgradeTests.fake_download

    def setUp(self):
        test_upgrade.UpgradeTests.setUp(self)
        self.addCleanup(self.coach.review_pool.shutdown)
        self.run_link()  # initial historical snapshot, no charge

    def add(self, n, movement=542, reps=10, *, start=None):
        stamp=start if start is not None else 1798200000000+86400000*n
        with contextlib.closing(sqlite3.connect(self.backup)) as c,c:
            c.execute("INSERT INTO training VALUES(?,?,?,?)",(n,stamp,stamp+3000000,"Занятие "+str(n)))
            c.execute("INSERT INTO workout VALUES(?,?,?,1,1,1,0,0)",(100+n,n,movement))
            c.execute("INSERT INTO set_ VALUES(?,?,?, ?,NULL,NULL,?)",(100+n,100+n,n,reps,stamp+10000))

    def timer(self):
        # The real gdown service supplies a new digest on content changes.
        with patch.object(sync,"unchanged",return_value=False):
            self.run_link()

    def queue(self):
        return list(self.db.cx.execute("SELECT * FROM gymup_review ORDER BY job"))

    def finish(self):
        task=self.coach.review_task
        self.assertIsNotNone(task)
        task[-1].exception(timeout=3)
        self.coach.due()

    def restart(self):
        self.coach=bot.Bot(self.db,self.tg,self.ai,"pair",self.zone,5_000_000)
        self.addCleanup(self.coach.review_pool.shutdown)

    def test_auto_timer_and_followup(self):
        self.coach.due()
        self.assertEqual(self.ai.calls,0)
        self.add(2)
        self.timer()
        self.assertEqual(len(self.queue()),1)
        self.assertEqual(self.ai.calls,0)  # importer never contacts the model
        with patch.object(self.ai,"answer",wraps=self.ai.answer) as call:
            self.coach.due()
            self.finish()
        self.assertFalse(call.call_args.kwargs["lookup"])
        self.assertEqual(self.ai.calls,1)
        self.assertEqual(self.tg.sent[-1][0],123)
        self.assertIn("Разбор тренировки",self.tg.sent[-1][1])
        self.assertIn("Тестовый ответ",self.tg.sent[-1][1])
        self.assertEqual(self.db.history()[-1]["message"],self.tg.sent[-1][1])
        self.assertEqual(self.db.spent(bot.budget_month()),250)
        self.assertFalse(self.queue())
        self.restart()
        self.coach.due()
        self.assertEqual(self.ai.calls,1)
        self.assertIn("Тестовый ответ",self.send("/auto last"))
        self.assertIn("Тестовый ответ",self.send("/review"))
        self.assertEqual(self.ai.calls,1)

    def test_manual_sync_and_edits_do_not_repeat(self):
        self.add(2)
        self.send("/sync")
        self.run_link()
        self.coach.due()
        self.assertIn("отдельным сообщением",self.tg.sent[-1][1])
        self.finish()
        with contextlib.closing(sqlite3.connect(self.backup)) as c,c:
            c.execute("UPDATE set_ SET reps=20 WHERE _id=102")
        self.add(9,start=1798100000000)
        for arg in ("/sync","/gymup sync","/gymup reconcile"):
            self.send(arg)
            self.run_link()
            self.coach.due()
        self.assertIn("повт.: 20",self.send("/gymup last"))
        self.assertEqual(self.ai.calls,1)
        self.assertFalse(self.queue())

    def test_comparison_search_is_not_a_last_five_filter(self):
        self.db.set("profile","Анкета для проверки")
        self.db.set("plan","Сохранённый план")
        self.db.add_history("Старое сообщение","Приватная переписка")
        for i in range(2,15):
            self.add(i,movement=542 if i in (2,4,6,14) else 171)
        self.timer()
        self.assertEqual([r["source_id"] for r in self.queue()],[14])
        with patch.object(self.ai,"answer",wraps=self.ai.answer) as call:
            self.coach.due()
            self.finish()
        raw=call.call_args.args[0]
        self.assertIn("Анкета для проверки",raw)
        self.assertIn("Сохранённый план",raw)
        for secret in ["fictional-123","Приватная переписка","digest","_workout.db"]:
            self.assertNotIn(secret,raw)
        data=json.loads(raw)
        ex=data["current"]["exercises"][0]
        self.assertEqual(ex["sets"][0],{"weight":14,"reps":10})
        self.assertEqual([p["sets"][0]["weight"] for p in ex["previous"]],[6,4,2])
        self.assertEqual(len(data["recent_sessions"]),3)
        self.assertIn("Следующая тренировка",data["new_question"])
        self.assertEqual(self.ai.calls,1)
        self.assertEqual(self.db.get("plan"),"Сохранённый план")

    def test_unknown_ids_are_never_matched_and_input_bounded(self):
        self.add(2)
        self.timer()
        body=json.loads(self.db.cx.execute("SELECT body FROM gymup_workout WHERE source_id=2").fetchone()[0])
        body["exercises"]=[{"name":"Неизвестное","id":None,"sets":[{"time":4}]}]*400
        with self.db.cx:
            self.db.cx.execute("UPDATE gymup_workout SET body=? WHERE source_id=2",(bot.compact(body),))
        row=self.db.cx.execute("SELECT * FROM gymup_workout WHERE source_id=2").fetchone()
        payload=auto_review.payload(self.db,row,self.coach.now())
        self.assertLessEqual(len(payload),auto_review.MAX_CONTEXT)
        self.assertTrue(json.loads(payload)["truncated"])
        self.assertTrue(all(not e["previous"] for e in json.loads(payload)["current"]["exercises"]))

    def test_pause_clear_and_history_reload(self):
        self.add(2)
        self.timer()
        self.send("/gymup pause")
        self.coach.due()
        self.assertFalse(self.queue())
        self.send("/gymup resume")
        self.timer()
        self.add(3)
        self.timer()
        self.assertEqual(len(self.queue()),1)
        self.send("/gymup clear")
        self.send("/confirm "+sync.current_offer(self.db.cx)["code"])
        self.assertFalse(self.queue())
        self.send("/gymup resume")
        self.timer()
        self.coach.due()
        self.assertEqual(self.ai.calls,0)
        self.assertEqual(self.db.cx.execute("SELECT COUNT(*) FROM gymup_workout").fetchone()[0],3)

    def test_off_on_no_catchup_and_owner_only(self):
        self.assertIn("включён",self.send("🤖 Авторазбор"))
        self.coach.handle(update("/auto off",456))
        self.coach.handle(update("/review",123,"group"))
        self.assertFalse(self.queue())
        self.assertIn("включён",self.send("/auto"))
        self.send("⚪ Выключить авторазбор")
        self.add(2)
        self.timer()
        self.assertFalse(self.queue())
        self.restart()
        self.assertIn("выключен",self.send("/auto"))
        self.send("🟢 Включить авторазбор")
        self.timer()
        self.assertFalse(self.queue())
        self.add(3)
        self.timer()
        self.assertEqual([j["source_id"] for j in self.queue()],[3])
        self.send("/auto off")
        self.assertFalse(self.queue())
        self.assertEqual(self.ai.calls,0)

    def test_budget_and_explicit_retry(self):
        self.coach.cap=10
        self.add(2)
        self.timer()
        self.coach.due()
        self.assertIn("лимита",self.tg.sent[-1][1])
        self.assertEqual(self.ai.calls,0)
        self.assertFalse(self.db.spent(bot.budget_month()))
        self.coach.cap=5_000_000
        self.assertIn("Подготовлю",self.send("/review"))
        self.assertIn("уже запрошен",self.send("/review"))
        self.coach.due()
        self.finish()
        self.assertEqual(self.ai.calls,1)

    def test_timeout_keeps_reservation_and_never_retries(self):
        self.add(2)
        self.timer()
        with patch.object(self.ai,"answer",side_effect=bot.APIError()) as api, \
             self.assertLogs("fitness-coach",level="WARNING"):
            self.coach.due()
            self.finish()
            self.timer()
            self.coach.due()
        self.assertEqual(api.call_count,1)
        self.assertIn("Не удалось",self.tg.sent[-1][1])
        self.assertGreater(self.db.spent(bot.budget_month()),0)
        self.assertFalse(self.queue())

    def test_telegram_failure_retries_text_after_restart(self):
        self.add(2)
        self.timer()
        self.coach.due()
        with patch.object(self.tg,"send",side_effect=bot.APIError()),self.assertRaises(bot.APIError):
            self.finish()
        self.assertEqual(self.queue()[0]["state"],"ready")
        self.restart()
        self.coach.due()
        self.assertEqual(self.ai.calls,1)
        self.assertIn("Тестовый ответ",self.tg.sent[-1][1])
        self.assertFalse(self.queue())

    def test_incomplete_job_is_not_paid_twice(self):
        self.add(2)
        self.timer()
        with self.db.cx:
            self.db.cx.execute("UPDATE gymup_review SET state='running'")
        self.restart()
        self.coach.due()
        self.assertIn("перезапустился",self.tg.sent[-1][1])
        self.assertEqual(self.ai.calls,0)
        self.assertFalse(self.queue())

    def test_cancel_during_call_hides_result_but_accounts_usage(self):
        self.add(2)
        self.timer()
        began=threading.Event()
        release=threading.Event()
        def waiting(*a,**kw):
            began.set()
            release.wait(timeout=5)
            return "Не отправлять",{"input_tokens":100,"output_tokens":30}
        with patch.object(self.ai,"answer",side_effect=waiting):
            try:
                self.coach.due()
                self.assertTrue(began.wait(timeout=3))
                self.assertGreater(self.db.spent(bot.budget_month()),250)
                self.assertIn("Авторазбор выключен",self.send("/auto off"))
                self.assertIn("Вес записан",self.send("/weight 80"))
            finally:
                release.set()
            self.finish()
        self.assertNotIn("Не отправлять",str(self.tg.sent))
        self.assertFalse(self.db.history())
        self.assertEqual(self.db.spent(bot.budget_month()),250)

    def test_restore_deleted_workout_no_charge(self):
        self.add(2)
        self.timer()
        self.coach.due()
        self.finish()
        with contextlib.closing(sqlite3.connect(self.backup)) as c,c:
            c.execute("DELETE FROM training WHERE _id=2")
        self.send("/gymup reconcile")
        self.run_link()
        self.coach.due()
        self.send("/confirm "+sync.current_offer(self.db.cx)["code"])
        with contextlib.closing(sqlite3.connect(self.backup)) as c,c:
            c.execute("INSERT INTO training VALUES(2,1798372800000,1798375800000,'Вернулась')")
        self.timer()
        self.coach.due()
        self.assertEqual(self.ai.calls,1)
        self.assertFalse(self.queue())

    def test_responses_payload_and_budget(self):
        self.add(2)
        self.timer()
        self.coach.ai=bot.OpenAI("fake-key",self.ai.model)
        message={"type":"message","content":[{"type":"output_text","text":"Разбор для проверки"}]}
        with patch("bot.req",return_value={"output":[message],"usage":{"input_tokens":320,"output_tokens":34}}) as http:
            self.coach.due()
            self.finish()
        self.assertEqual(http.call_count,1)
        url,data,auth=http.call_args.args
        self.assertEqual(url,"https://api.openai.com/v1/responses")
        self.assertFalse(data["store"])
        self.assertNotIn("tools",data)
        exercise=json.loads(data["input"])["current"]["exercises"][0]
        self.assertEqual(exercise["id"],542)
        self.assertEqual(exercise["previous"][0]["sets"][0]["reps"],8)
        self.assertIn("Разбор для проверки",self.tg.sent[-1][1])
        self.assertEqual(self.db.spent(bot.budget_month()),490)

    def test_empty_model_output_does_not_replace_saved_review(self):
        self.coach.ai=bot.OpenAI("fake-key",self.ai.model)
        self.add(2)
        self.timer()
        with patch("bot.req",return_value={"output":[],"usage":{"input_tokens":100,"output_tokens":10}}):
            self.coach.due()
            self.finish()
        self.assertIn("Не удалось",self.tg.sent[-1][1])
        self.assertEqual(self.db.spent(bot.budget_month()),150)
        self.assertFalse(self.db.get("gymup_last_review"))
        self.assertIn("Подготовлю",self.send("/review"))

    def test_manual_review_of_initial_archive_and_chat_cleanup(self):
        self.send("🏋️ Разобрать последнее занятие (ИИ)")
        self.coach.due()
        self.finish()
        self.assertIn("Тестовый ответ",self.send("📌 Последний разбор"))
        self.send("/memory")
        self.send("/confirm "+sync.current_offer(self.db.cx)["code"])
        self.assertNotIn("Тестовый ответ",self.send("/auto last"))
        self.assertEqual(self.ai.calls,1)
