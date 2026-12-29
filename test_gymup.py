import datetime as dt
import sys
from types import SimpleNamespace
from contextlib import closing
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo
import bot
import gymup_sync as sync
from test_bot import MockTelegram, MockAI, msg

class GymUpTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.path=Path(self.temp.name)
        self.backup=self.path/"test.db"
        with closing(sqlite3.connect(self.backup)) as c, c:
            c.executescript("""
            CREATE TABLE training(_id INTEGER,startDateTime INTEGER,finishDateTime INTEGER,name TEXT);
            CREATE TABLE workout(_id INTEGER,training_id INTEGER,th_exercise_id INTEGER,order_num INTEGER,isMeasureWeight INTEGER,isMeasureReps INTEGER,isMeasureTime INTEGER,isMeasureDistance INTEGER);
            CREATE TABLE set_(_id INTEGER,workout_id INTEGER,weight REAL,reps REAL,time REAL,distance REAL,finishDateTime INTEGER);
            CREATE TABLE th_exercise(_id INTEGER,name TEXT);
            INSERT INTO training VALUES(1,1798200000000,1798203600000,'Test'),(2,1798210000000,0,'unfinished');
            INSERT INTO th_exercise VALUES(1,'Press'),(2,'Cardio');
            INSERT INTO workout VALUES(1,1,1,0,1,1,0,0),(2,1,2,1,0,0,1,1),(3,2,1,0,1,1,0,0),(4,1,1,2,1,1,0,0);
            INSERT INTO set_ VALUES(1,1,50,8,NULL,NULL,1798200060000),(2,1,100,10,NULL,NULL,0),(3,2,NULL,NULL,5,1.5,1798200120000),(4,3,200,5,NULL,NULL,1798210100000);
            """)
        self.db=bot.DB(self.path/"bot.sqlite3")
        self.zone=ZoneInfo("Asia/Krasnoyarsk")
        self.coach=bot.Bot(self.db,MockTelegram(),MockAI(),"pair",self.zone,5_000_000)
        self.db.set("owner","123")
    def tearDown(self):
        self.db.cx.close()
        self.temp.cleanup()
    def rows(self):
        return sync.read_workouts(self.backup,self.zone)
    def import_it(self,marker="1"):
        return sync.import_rows(self.db.cx,self.rows(),marker,"example.db","folder")
    def test_completed_and_fields(self):
        rows=self.rows()
        self.assertEqual(len(rows),1)
        import json
        body=json.loads(rows[0][3])
        self.assertEqual(len(body["exercises"]),2)
        self.assertEqual(body["exercises"][0]["sets"],[{"weight":50,"reps":8}])
        self.assertEqual(body["exercises"][1]["sets"],[{"time":5,"distance":1.5}])
    def test_repeat_and_edit(self):
        self.assertEqual(self.import_it(),1)
        self.assertEqual(self.import_it("2"),0)
        with closing(sqlite3.connect(self.backup)) as c, c: c.execute("UPDATE set_ SET reps=9 WHERE _id=1")
        self.assertEqual(self.import_it("3"),1)
        self.assertEqual(self.db.cx.execute("select count(*) from gymup_workout").fetchone()[0],1)
        self.coach.handle(msg("/gymup last"))
        self.assertIn("повт.: 9",self.coach.tg.sent[-1][1])
        self.assertEqual(self.coach.ai.calls,0)
    def test_bot_context_and_forget(self):
        self.import_it()
        self.assertIn("Press",bot.context(self.db,"test",dt.datetime.now(self.zone)))
        self.coach.handle(msg("/gymup"))
        self.assertIn("тренировок — 1",self.coach.tg.sent[-1][1])
        self.coach.handle(msg("/forget confirm"))
        self.assertEqual(self.db.cx.execute("select count(*) from gymup_workout").fetchone()[0],0)
        self.assertIsNone(self.import_it("2"))
        self.coach.handle(msg("/gymup resume"))
        self.assertEqual(self.import_it("2"),1)
    def test_folder_selection_link(self):
        from collections import namedtuple
        F=namedtuple("F","id path")
        with patch.dict(sys.modules, gdown=SimpleNamespace(download_folder=None)), patch("gdown.download_folder",return_value=[
            F("photo","photo.jpg"),F("nested","photos/2026.12.29-01.17.06_workout.db"),
            F("old","2026.12.24-01.17.06_workout.db"),F("new","2026.12.26-01.17.06_workout.db")]) as request:
            self.assertEqual(sync.newest_backup("abc",self.path),("2026.12.26-01.17.06_workout.db","new"))
            self.assertTrue(request.call_args.kwargs["skip_download"])
            self.assertFalse(request.call_args.kwargs["use_cookies"])
    def test_link_validation(self):
        self.assertEqual(sync.parse_folder_link("https://drive.google.com/drive/u/0/folders/test-folder-123?usp=sharing"),"test-folder-123")
        for u in ["http://drive.google.com/drive/folders/test-folder-123","https://evil.example/drive/folders/test-folder-123","https://drive.google.com/drive/folders/test-folder-123?resourcekey=abc","https://drive.google.com/file/d/test-folder-123"]:
            with self.assertRaises(sync.SyncError): sync.parse_folder_link(u)
    def test_download_digest(self):
        import hashlib
        dest=self.path/"download.db"
        def fake(**kwargs):
            Path(kwargs["output"]).write_bytes(b"test")
            return kwargs["output"]
        with patch.dict(sys.modules, gdown=SimpleNamespace(download=None)), patch("gdown.download",side_effect=fake):
            self.assertEqual(sync.download("file",dest),hashlib.sha256(b"test").hexdigest())
    def test_folder_selection(self):
        with patch("gymup_sync.json_request",return_value={"files":[
            {"id":"photo","name":"photo.jpg"},
            {"id":"folder","name":"2026.12.26-01.17.06_workout.db","mimeType":"application/vnd.google-apps.folder"},
            {"id":"old","name":"2026.12.24-01.17.06_workout.db"},
            {"id":"new","name":"2026.12.26-01.17.06_workout.db"}]}) as request:
            self.assertEqual(sync.api_newest_backup("abc","token")["id"],"new")
            self.assertIn("in+parents",request.call_args.args[0])
    def test_source_change_protected(self):
        self.import_it()
        with self.assertRaises(sync.SyncError):
            sync.import_rows(self.db.cx,self.rows(),"2","file.db","different")
    def test_bad_backup(self):
        p=self.path/"bad.db"; p.write_bytes(b"not sqlite")
        with self.assertRaises(sync.SyncError): sync.read_workouts(p,self.zone)

if __name__=="__main__": unittest.main()
