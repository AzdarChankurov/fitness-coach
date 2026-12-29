"""Offline regression and integration checks. No external API or real user data."""
import contextlib
import datetime as dt
import json
import logging
import os
import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo
import bot
import gymup_sync as sync
from test_menu import Telegram, AI, update


class UpgradeTests(unittest.TestCase):
    def setUp(self):
        logger = logging.getLogger("gymup")
        self.addCleanup(logger.setLevel, logger.level)
        logger.setLevel(logging.WARNING)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.signal = self.root / sync.REQUEST
        self.backup = self.root / "example.db"
        self.env = {"STATE_DIRECTORY":str(self.root), "TZ_NAME":"Etc/GMT-7",
                    "GYMUP_FOLDER_URL":"https://drive.google.com/drive/folders/fictional-123"}
        with contextlib.closing(sqlite3.connect(self.backup)) as c:
            c.executescript("""
            CREATE TABLE training(_id INTEGER,startDateTime INTEGER,finishDateTime INTEGER,name TEXT);
            CREATE TABLE workout(_id INTEGER,training_id INTEGER,th_exercise_id INTEGER,order_num INTEGER,
              isMeasureWeight INTEGER,isMeasureReps INTEGER,isMeasureTime INTEGER,isMeasureDistance INTEGER);
            CREATE TABLE set_(_id INTEGER,workout_id INTEGER,weight REAL,reps REAL,time REAL,
              distance REAL,finishDateTime INTEGER);
            CREATE TABLE th_exercise(_id INTEGER,name TEXT,isAddedByUser INTEGER);
            INSERT INTO training VALUES(1,1798200000000,1798200060000,NULL);
            INSERT INTO th_exercise VALUES(171,NULL,0),(542,'  ',0),(555,'Моя тяга',1);
            INSERT INTO workout VALUES(1,1,171,2,0,0,1,0),(2,1,542,1,1,1,0,0),(3,1,555,3,1,1,0,0);
            INSERT INTO set_ VALUES(1,1,0,0,4,0,1798200010000),(2,2,0,8,0,0,1798200020000),
                (3,3,10,5,0,0,1798200030000),(4,1,0,0,77,0,0);
            """)
        self.db = bot.DB(self.root/"bot.sqlite3")
        self.addCleanup(self.db.cx.close)
        self.zone = ZoneInfo(self.env["TZ_NAME"])
        self.tg, self.ai = Telegram(), AI()
        self.coach = bot.Bot(self.db, self.tg, self.ai, "pair", self.zone, 5_000_000)
        self.db.set("owner", 123)

    def send(self, text):
        self.coach.handle(update(text))
        return self.tg.sent[-1][1]

    def rows(self):
        return sync.read_workouts(self.backup, self.zone)

    def fake_download(self, file_id, path):
        shutil.copyfile(self.backup, path)
        return "digest"

    def run_link(self):
        with patch.dict(os.environ, self.env), \
             patch.object(sync, "newest_backup", return_value=("2026.01.01-10.00.00_workout.db", "abc")), \
             patch.object(sync, "download", side_effect=self.fake_download):
            sync.main()

    def test_dictionary_and_own_name(self):
        self.assertEqual(set(sync.catalog()), {str(i) for i in range(1,573)})
        ex = json.loads(self.rows()[0][-1])["exercises"]
        self.assertEqual([x["name"] for x in ex], ["Подтягивания", "Бег на беговой дорожке", "Моя тяга"])
        self.assertEqual(ex[1]["sets"], [{"time":4}])
        self.assertEqual(ex[0]["id"], 542)
        self.assertEqual(ex[0]["sets"], [{"weight":0, "reps":8}])

    def test_no_guesses_for_unknown_or_user_or_missing(self):
        with contextlib.closing(sqlite3.connect(self.backup)) as c, c:
            c.execute("UPDATE th_exercise SET name=NULL,isAddedByUser=1 WHERE _id=555")
            c.execute("UPDATE workout SET th_exercise_id=8000 WHERE _id=1")
            c.execute("UPDATE workout SET th_exercise_id=NULL WHERE _id=2")
        ex = json.loads(self.rows()[0][-1])["exercises"]
        self.assertEqual([x["name"] for x in ex],
                         ["Упражнение из записи №2","Упражнение GymUp №8000","Упражнение GymUp №555"])

    def test_reparse_legacy_even_if_marker_matches(self):
        old = json.loads(self.rows()[0][3])
        for ex in old["exercises"]:
            ex.pop("id")
            ex["name"] = "Без названия"
        self.db.cx.execute("INSERT INTO gymup_workout VALUES(1,1,2,?)", (json.dumps(old),))
        self.db.set("gymup_marker", json.dumps(["abc","digest"]))
        self.db.set("gymup_source", "fictional-123")
        self.run_link()
        last = self.send("/gymup last")
        self.assertIn("Подтягивания",last)
        self.assertNotIn("Без названия",last)
        self.assertNotIn("·  ·",last)
        self.assertNotIn("· ·",last)
        with patch.object(sync, "read_workouts", side_effect=AssertionError):
            self.run_link()
        self.assertEqual(self.db.cx.execute("SELECT COUNT(*) FROM gymup_workout").fetchone()[0],1)

    def test_keyboard_recheck_completed_once(self):
        self.send("🔄 GymUp")
        keys = [b["text"] for r in self.tg.sent[-1][2]["keyboard"] for b in r]
        self.assertIn("🔄 Синхронизировать сейчас",keys)
        self.assertIn("👁 Что видит ИИ",keys)
        self.assertIn("Проверяю", self.send("🔄 Синхронизировать сейчас"))
        self.assertTrue(self.signal.is_file())
        ticket = self.db.get("gymup_manual")
        self.assertIn("уже", self.send("/sync"))
        self.assertEqual(self.db.get("gymup_manual"), ticket)
        self.run_link()
        self.assertFalse(self.signal.exists())
        self.coach.due()
        self.assertIn("исправлено тренировок — 1", self.tg.sent[-1][1])
        self.assertEqual(self.tg.sent[-1][0],123)
        n = len(self.tg.sent)
        self.coach.due()
        self.assertEqual(len(self.tg.sent),n)
        self.send("/gymup sync")
        self.run_link()
        self.coach.due()
        self.assertIn("Изменений",self.tg.sent[-1][1])
        self.assertEqual(self.ai.calls,0)

    def test_service_account_cached_and_manual(self):
        env = dict(self.env, GYMUP_FOLDER_ID="fictional-123", GYMUP_FOLDER_URL="",
                   CREDENTIALS_DIRECTORY=str(self.root))
        meta = {"id":"abc","name":"2026.01.01-10.00.00_workout.db"}
        with patch.dict(os.environ, env), patch.object(sync, "service_token", return_value="token"), \
             patch.object(sync, "api_newest_backup", return_value=meta), \
             patch.object(sync, "api_download", side_effect=lambda f,t,p:self.fake_download(f,p)) as down:
            sync.main()
            sync.main()
            self.assertEqual(down.call_count,1)
            self.send("/sync")
            sync.main()
            self.assertEqual(down.call_count,2)
        self.assertIn("Изменений", sync.pending_result(self.db.cx)[1])

    def test_no_manual_for_stranger_or_group_or_pause(self):
        self.coach.handle(update("/sync",456))
        self.coach.handle(update("🔄 Синхронизировать сейчас",123,"group"))
        self.assertFalse(self.tg.sent)
        self.send("/gymup pause")
        self.assertIn("паузе",self.send("/sync"))
        self.assertFalse(self.signal.exists())
        self.assertEqual(self.ai.calls,0)

    def test_pause_resume_or_forget_during_import(self):
        for command in ["/gymup pause","/forget confirm"]:
            self.send("/sync")
            epoch, ticket, _ = sync.claim(self.db.cx, self.root)
            self.send(command)
            self.send("/gymup resume")
            self.assertIsNone(sync.import_rows(self.db.cx,self.rows(),"m","n","f",epoch=epoch,ticket=ticket))
            self.assertFalse(self.db.get("gymup_manual"))
            self.assertFalse(bot.recent_workouts(self.db))

    def test_manual_queued_while_timer_runs(self):
        epoch, ticket, _ = sync.claim(self.db.cx, self.root)
        self.send("/sync")
        sync.import_rows(self.db.cx,self.rows(),"m","n","fictional-123",epoch=epoch,ticket=ticket)
        self.assertTrue(self.signal.exists())
        self.assertIsNone(sync.pending_result(self.db.cx))
        self.run_link()
        self.assertIsNotNone(sync.pending_result(self.db.cx))

    def test_error_no_private_data_and_retry(self):
        self.run_link()
        self.send("/sync")
        with patch.dict(os.environ, self.env), \
             patch.object(sync,"newest_backup",side_effect=RuntimeError("private-url")), \
             self.assertLogs("gymup",level="ERROR") as logs, self.assertRaises(SystemExit):
            sync.main()
        self.assertNotIn("private-url",str(logs.output))
        self.coach.due()
        self.assertNotIn("private-url",self.tg.sent[-1][1])
        self.assertIn("сохранены",self.tg.sent[-1][1])
        self.assertIn("Подтягивания",self.send("/gymup last"))
        self.send("/sync")
        self.run_link()
        self.assertFalse(self.db.get("gymup_error"))

    def test_timeout_and_retry(self):
        self.send("/sync")
        self.db.set("gymup_requested",1)
        self.coach.due()
        self.assertIn("Нет ответа",self.tg.sent[-1][1])
        self.assertIn("Проверяю",self.send("/sync"))
        self.run_link()
        self.coach.due()
        self.assertIn("обновлён",self.tg.sent[-1][1])

    def test_poll_delivers_result_without_another_message(self):
        self.send("/sync")
        waits = []
        def updates(offset, wait):
            waits.append(wait)
            if len(waits) == 1:
                self.run_link()
                return []
            raise StopIteration
        with patch.object(self.tg, "updates", create=True, side_effect=updates), \
             self.assertRaises(StopIteration):
            self.coach.run()
        self.assertEqual(waits,[3,15])
        self.assertIn("обновлён",self.tg.sent[-1][1])
        self.assertEqual(self.ai.calls,0)

    def test_preview_equal_to_payload(self):
        self.run_link()
        preview = self.send("👁 Что видит ИИ")
        self.assertIn("Бег на беговой дорожке", preview)
        self.assertEqual(self.ai.calls,0)
        with patch.object(self.ai, "answer", wraps=self.ai.answer) as call:
            self.send("🔍 Анализ прогресса (ИИ)")
        payload = json.loads(call.call_args.args[0])
        self.assertEqual(payload["gymup"], bot.gymup_context(self.db,self.zone))
        with patch.dict("os.environ",{"TZ_NAME":self.zone.key}):
            self.assertEqual(payload["gymup"], bot.gymup_context(self.db))
        with patch.dict("os.environ",{},clear=True):
            self.assertEqual(bot.gymup_context(self.db),bot.gymup_context(self.db,ZoneInfo("UTC")))
        self.assertIn("Подтягивания",str(payload["gymup"]))
        for private in ("fictional-123", "digest", "_workout.db", "google-drive.json"):
            self.assertNotIn(private,str(payload))

    def test_context_limit_and_entire_history(self):
        row = json.loads(self.rows()[0][3])
        with self.db.cx:
            for i in range(7):
                row["name"] = str(i)
                self.db.cx.execute("INSERT INTO gymup_workout VALUES(?,?,?,?)",(i,i,i,bot.compact(row)))
        ctx=bot.gymup_context(self.db)
        self.assertEqual(ctx["workouts"],7)
        self.assertEqual(ctx["sets"],21)
        row["exercises"][0]["sets"] *= 700
        with self.db.cx:
            self.db.cx.execute("UPDATE gymup_workout SET body=? WHERE source_id=6",(bot.compact(row),))
        ctx=bot.gymup_context(self.db)
        self.assertLessEqual(len(bot.compact(ctx)),8500)
        self.assertEqual(ctx["mode"],"summary")
        self.assertEqual(ctx["sets"],720)
        self.assertEqual(next(e for e in ctx["exercises"] if e["id"]=="542")["last"][1]["sets"],700)
